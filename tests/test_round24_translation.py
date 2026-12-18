import json
import os
import tempfile
import unittest
from unittest import mock

from core import audio_localise as al
from core import translations as tr


class _Resp:
    def __init__(self, text):
        self.text = text


class _Models:
    def __init__(self, text=None, fail=False):
        self.text = text
        self.fail = fail
        self.calls = 0
        self.prompts = []

    def generate_content(self, model=None, contents=None):
        self.calls += 1
        self.prompts.append(contents)
        if self.fail:
            raise ConnectionError("offline")
        text = self.text() if callable(self.text) else self.text
        return _Resp(text)


class _Client:
    def __init__(self, text=None, fail=False):
        self.models = _Models(text, fail)


def _factory(text=None, fail=False):
    client = _Client(text, fail)
    return (lambda kind, value: client), client


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = os.path.join(self.tmp, "t.sqlite3")
        patcher = mock.patch(
            "core.gemini_oauth.resolve_auth",
            return_value=("oauth", object()))
        patcher.start()
        self.addCleanup(patcher.stop)
        self._t(action="project", kind="add", name="App",
                base_language="en")

    def _t(self, **kw):
        return tr._handler(_db_path=self.db, **kw)

    def _key(self, name, text=None):
        self._t(action="key", kind="add", project="App", name=name)
        if text is not None:
            self._t(action="translation", kind="set", project="App",
                    key=name, language="en", text=text)

    def _get(self, key, lang):
        return self._t(action="translation", kind="get",
                       project="App", key=key, language=lang)

    def _write(self, name, content):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        return path


class TestPlaceholderPreservation(_Base):
    def test_dropped_placeholder_refused_not_stored(self):
        self._key("home.greeting", "Hello {name}, %d messages")
        factory, _ = _factory("Namaste, sandesh hain")
        out = self._t(action="translate", project="App",
                      target_languages=["hi"],
                      _client_factory=factory)
        self.assertEqual(out["translated"], {"hi": []})
        self.assertIn("dropped %d, {name}", out["failed"][0])
        self.assertEqual(self._get("home.greeting", "hi")["status"],
                         "error")

    def test_kept_placeholders_and_tags_stored(self):
        self._key("home.greeting", "Hello {name}, <b>%d</b> new")
        factory, client = _factory("Namaste {name}, <b>%d</b> naye")
        out = self._t(action="translate", project="App",
                      target_languages=["hi"],
                      _client_factory=factory)
        self.assertEqual(out["translated"], {"hi": ["home.greeting"]})
        self.assertIn("Keep every placeholder",
                      client.models.prompts[0])

    def test_added_placeholder_refused(self):
        self._key("a.x", "Hello")
        factory, _ = _factory("Namaste {name}")
        out = self._t(action="translate", project="App",
                      target_languages=["hi"],
                      _client_factory=factory)
        self.assertIn("added {name}", out["failed"][0])

    def test_quoted_and_fenced_answers_unwrapped(self):
        self._key("a.x", "One")
        self._key("b.x", "Two")
        factory, _ = _factory('"Uno"')
        self._t(action="translate", project="App", key="a.x",
                target_languages=["it"], _client_factory=factory)
        self.assertEqual(
            self._get("a.x", "it")["translation"]["text"], "Uno")
        factory, _ = _factory("```\nDue\n```")
        self._t(action="translate", project="App", key="b.x",
                target_languages=["it"], _client_factory=factory)
        self.assertEqual(
            self._get("b.x", "it")["translation"]["text"], "Due")

    def test_unchanged_source_refused_other_language(self):
        self._key("a.x", "Welcome home")
        factory, _ = _factory("Welcome home")
        out = self._t(action="translate", project="App",
                      target_languages=["de"],
                      _client_factory=factory)
        self.assertIn("returned the en text unchanged",
                      out["failed"][0])
        self.assertEqual(self._get("a.x", "de")["status"], "error")

    def test_unchanged_allowed_same_language_variant(self):
        self._key("a.x", "Welcome home")
        factory, _ = _factory("Welcome home")
        out = self._t(action="translate", project="App",
                      target_languages=["en-GB"],
                      _client_factory=factory)
        self.assertEqual(out["translated"], {"en-GB": ["a.x"]})


class TestStaleMachineTranslations(_Base):
    def test_stale_named_in_missing_and_refreshed(self):
        self._key("home.title", "Welcome")
        factory, _ = _factory("Willkommen")
        self._t(action="translate", project="App",
                target_languages=["de"], _client_factory=factory)
        self._t(action="translation", kind="set", project="App",
                key="home.title", language="en", text="Goodbye")
        out = self._t(action="translation", kind="missing",
                      project="App", language="de")
        self.assertEqual(out["missing"], [])
        self.assertEqual(out["stale"], ["home.title"])
        self.assertIn("stale", out["message"])
        factory, client = _factory("Auf Wiedersehen")
        out = self._t(action="translate", project="App",
                      target_languages=["de"],
                      _client_factory=factory)
        self.assertEqual(client.models.calls, 1)
        self.assertEqual(out["retranslated"], ["home.title:de"])
        self.assertEqual(
            self._get("home.title", "de")["translation"]["text"],
            "Auf Wiedersehen")

    def test_fresh_machine_and_human_still_skipped(self):
        self._key("a.x", "One")
        self._key("b.x", "Two")
        factory, _ = _factory("Eins")
        self._t(action="translate", project="App", key="a.x",
                target_languages=["de"], _client_factory=factory)
        self._t(action="translation", kind="set", project="App",
                key="b.x", language="de", text="Zwei")
        self._t(action="translation", kind="set", project="App",
                key="b.x", language="en", text="Two changed")
        factory, client = _factory("Neu")
        out = self._t(action="translate", project="App",
                      target_languages=["de"],
                      _client_factory=factory)
        self.assertEqual(client.models.calls, 0)
        self.assertEqual(out["translated"], {"de": []})


class TestProviderFailureAndBulk(_Base):
    def test_first_provider_failure_stops_the_rest(self):
        for i in range(5):
            self._key("k%d.x" % i, "Text %d" % i)
        factory, client = _factory(fail=True)
        out = self._t(action="translate", project="App",
                      target_languages=["it", "nl"],
                      _client_factory=factory)
        self.assertEqual(client.models.calls, 1)
        self.assertEqual(len(out["failed"]), 1)
        self.assertEqual(out["not_attempted"], 9)
        self.assertIn("not attempted after the first provider"
                      " failure", out["message"])

    def test_remaining_keys_disclosed_past_the_cap(self):
        for i in range(25):
            self._key("m%02d.x" % i, "Text %d" % i)
        factory, client = _factory("Texte")
        out = self._t(action="translate", project="App",
                      target_languages=["fr"],
                      _client_factory=factory)
        self.assertEqual(client.models.calls, 20)
        self.assertEqual(out["remaining_keys"], 5)
        self.assertIn("5 more key(s) still need translation",
                      out["message"])

    def test_missing_total_and_showing(self):
        for i in range(25):
            self._key("m%02d.x" % i)
        out = self._t(action="translation", kind="missing",
                      project="App", language="ja")
        self.assertEqual(out["missing_total"], 25)
        self.assertEqual(len(out["missing"]), 20)
        self.assertIn("showing 20 of 25", out["message"])


class TestLanguageCodes(_Base):
    def test_normalised_and_script_and_numeric_region(self):
        self._key("a.x", "One")
        for given, stored in (("PT-BR", "pt-BR"), ("en_US", "en-US"),
                              ("zh-Hans", "zh-Hans"),
                              ("es-419", "es-419"), ("FIL", "fil")):
            out = self._t(action="translation", kind="set",
                          project="App", key="a.x", language=given,
                          text="x")
            self.assertEqual(out["status"], "ok", out)
            self.assertEqual(
                self._get("a.x", stored)["status"], "ok")

    def test_nonsense_codes_refused(self):
        self._key("a.x", "One")
        for bad in ("zz", "xx", "english", "e1", "en-", "123"):
            out = self._t(action="translation", kind="set",
                          project="App", key="a.x", language=bad,
                          text="x")
            self.assertEqual(out["status"], "error", bad)

    def test_language_cap_on_import_and_translate(self):
        self._key("a.x", "One")
        path = self._write("x.json", json.dumps({"a.x": "uno"}))
        langs = ["a" + chr(97 + i) for i in range(26)]
        langs += ["b" + chr(97 + i) for i in range(24)]
        real = [c for c in langs
                if c.split("-")[0] in tr._ISO_639_1][:50]
        for lang in real:
            self._t(action="import", project="App", file=path,
                    language=lang)
        status = self._t(action="status")
        self.assertLessEqual(status["languages"], 50)
        factory, client = _factory("uno")
        out = self._t(action="translate", project="App",
                      target_languages=["zu"],
                      _client_factory=factory)
        if status["languages"] >= 50:
            self.assertEqual(out["status"], "error")
            self.assertEqual(client.models.calls, 0)


class TestImportHonesty(_Base):
    def test_empty_po_entry_is_untranslated_not_stored(self):
        path = self._write(
            "x.po",
            'msgid "home.title"\nmsgstr ""\n\n'
            'msgid "home.sub"\nmsgstr "Sub"\n')
        out = self._t(action="import", project="App", file=path,
                      language="de")
        self.assertEqual(out["skipped_empty"], 1)
        self.assertIn("untranslated", out["message"])
        missing = self._t(action="translation", kind="missing",
                          project="App", language="de")
        self.assertIn("home.title", missing["missing"])
        self.assertNotIn("home.sub", missing["missing"])

    def test_sentence_msgid_skipped_rest_imports(self):
        path = self._write(
            "x.po",
            'msgid "Welcome home"\nmsgstr "Willkommen"\n\n'
            'msgid "home.title"\nmsgstr "Titel"\n')
        out = self._t(action="import", project="App", file=path,
                      language="de")
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(out["skipped_invalid"], ["Welcome home"])
        self.assertEqual(
            self._get("home.title", "de")["translation"]["text"],
            "Titel")

    def test_json_flatten_collision_refused(self):
        path = self._write(
            "x.json",
            json.dumps({"a.b": "first", "a": {"b": "second"}}))
        out = self._t(action="import", project="App", file=path,
                      language="es")
        self.assertEqual(out["status"], "error")
        self.assertIn("appears twice", out["message"])

    def test_json_duplicate_key_refused(self):
        path = self._write("x.json", '{"a.x": "1", "a.x": "2"}')
        out = self._t(action="import", project="App", file=path,
                      language="es")
        self.assertEqual(out["status"], "error")
        self.assertIn("appears twice", out["message"])

    def test_po_duplicate_entries_disclosed(self):
        path = self._write(
            "x.po",
            'msgid "a.x"\nmsgstr "eins"\n\n'
            'msgid "a.x"\nmsgstr "eins neu"\n')
        out = self._t(action="import", project="App", file=path,
                      language="de")
        self.assertEqual(out["duplicates"], 1)
        self.assertIn("duplicate", out["message"])
        self.assertEqual(
            self._get("a.x", "de")["translation"]["text"],
            "eins neu")

    def test_import_overwriting_human_disclosed(self):
        self._key("a.x", "One")
        self._t(action="translation", kind="set", project="App",
                key="a.x", language="de", text="Eins human")
        path = self._write("x.json", json.dumps({"a.x": "Eins imp"}))
        out = self._t(action="import", project="App", file=path,
                      language="de")
        self.assertEqual(out["overwrote_human"], 1)
        self.assertIn("overwrote 1 human", out["message"])

    def test_xliff_inline_markup_words_kept_and_named(self):
        path = self._write(
            "x.xlf",
            '<?xml version="1.0"?><xliff version="1.2">'
            '<file source-language="en" target-language="pt">'
            '<body><trans-unit id="a.x"><source>Hi</source>'
            '<target>Ola <x id="1"/> mundo</target></trans-unit>'
            '<trans-unit id="b.x"><source>Yo</source>'
            '<target></target></trans-unit>'
            '</body></file></xliff>')
        out = self._t(action="import", project="App", file=path)
        self.assertEqual(out["inline_units"], 1)
        self.assertEqual(out["skipped_empty"], 1)
        text = self._get("a.x", "pt")["translation"]["text"]
        self.assertIn("Ola", text)
        self.assertIn("mundo", text)
        missing = self._t(action="translation", kind="missing",
                          project="App", language="pt")
        self.assertIn("b.x", missing["missing"])


class TestExportHonesty(_Base):
    def test_format_extension_mismatch_refused(self):
        self._key("a.x", "One")
        out = self._t(action="export", project="App", language="en",
                      format="json",
                      file=os.path.join(self.tmp, "out.po"))
        self.assertEqual(out["status"], "error")
        self.assertIn("mislabelled", out["message"])

    def test_overwrite_and_empty_disclosed(self):
        self._key("a.x", "One")
        path = os.path.join(self.tmp, "out.json")
        out = self._t(action="export", project="App", language="fr",
                      format="json", file=path)
        self.assertIn("no fr translations yet", out["message"])
        self.assertFalse(out["replaced"])
        out = self._t(action="export", project="App", language="en",
                      format="json", file=path)
        self.assertTrue(out["replaced"])
        self.assertIn("replaced the file", out["message"])

    def test_po_header_escapes_project_name(self):
        self._t(action="project", kind="add",
                name='My "App"\nInjected: yes', base_language="en")
        self._t(action="key", kind="add",
                project='My "App"\nInjected: yes', name="a.x")
        self._t(action="translation", kind="set",
                project='My "App"\nInjected: yes', key="a.x",
                language="en", text="One")
        path = os.path.join(self.tmp, "out.po")
        self._t(action="export", project='My "App"\nInjected: yes',
                language="en", format="po", file=path)
        with open(path, encoding="utf-8") as fh:
            content = fh.read()
        self.assertNotIn('\nInjected: yes', content)
        pairs = tr._parse_po_bytes(content.encode("utf-8"))
        self.assertEqual(pairs["a.x"], "One")


class TestShapesAndStore(_Base):
    def test_non_string_kind_and_format_refused_not_crash(self):
        self.assertEqual(
            self._t(action="project", kind=123)["status"], "error")
        self.assertEqual(
            self._t(action="export", project="App", language="en",
                    format=123)["status"], "error")
        self.assertEqual(
            self._t(action="events", kind=["list"])["status"],
            "error")

    def test_translation_text_spaces_preserved(self):
        self._key("a.x")
        self._t(action="translation", kind="set", project="App",
                key="a.x", language="en", text="Hello ")
        self.assertEqual(
            self._get("a.x", "en")["translation"]["text"], "Hello ")

    def test_next_id_past_9999(self):
        store = tr._TranslationsStore(self.db)
        conn = store._connect()
        conn.execute(
            "INSERT INTO keys (id, project_id, name, created)"
            " VALUES ('KEY-9999', 'PRJ-0001', 'z.z', 0)")
        conn.execute(
            "INSERT INTO keys (id, project_id, name, created)"
            " VALUES ('KEY-10000', 'PRJ-0001', 'z.y', 0)")
        conn.commit()
        self.assertEqual(store.next_id(conn, "keys", "KEY"),
                         "KEY-10001")
        conn.close()
        out = self._t(action="key", kind="add", project="App",
                      name="after.x")
        self.assertEqual(out["status"], "ok", out)

    def test_list_totals_disclosed(self):
        for i in range(25):
            self._key("m%02d.x" % i, "Text %d" % i)
        out = self._t(action="key", kind="list", project="App")
        self.assertEqual(out["total"], 25)
        self.assertIn("showing 20 of 25", out["message"])
        out = self._t(action="translation", kind="list",
                      project="App", language="en")
        self.assertEqual(out["total"], 25)
        self.assertIn("showing 20 of 25", out["message"])


class TestAudioLocaliseAlignment(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch(
            "core.gemini_oauth.resolve_auth",
            return_value=("oauth", object()))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_multiline_segment_collapsed_alignment_kept(self):
        factory, client = _factory("uno dos\nsegundo")
        out, err = al._translate_segments(
            [{"text": "line one\nline two"}, {"text": "second"}],
            "en", "es", _client_factory=factory)
        self.assertIsNone(err)
        self.assertEqual(out, ["uno dos", "segundo"])
        self.assertIn("line one line two", client.models.prompts[0])

    def test_blank_segments_not_sent_alignment_kept(self):
        factory, client = _factory("hola")
        out, err = al._translate_segments(
            [{"text": ""}, {"text": "hello"}, {"text": "   "}],
            "en", "es", _client_factory=factory)
        self.assertIsNone(err)
        self.assertEqual(out, ["", "hola", ""])
        self.assertEqual(client.models.calls, 1)

    def test_all_blank_no_call(self):
        factory, client = _factory("hola")
        out, err = al._translate_segments(
            [{"text": ""}, {"text": "  "}], "en", "es",
            _client_factory=factory)
        self.assertIsNone(err)
        self.assertEqual(out, ["", ""])
        self.assertEqual(client.models.calls, 0)


if __name__ == "__main__":
    unittest.main()
