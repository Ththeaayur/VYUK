import os
import tempfile
import unittest
from unittest import mock

from core import browser_dispatch as dispatch
from core.browser import denylist as deny
from core.browser import site_grants as grants
from core.desktop import browser_click as click_mod
from core.desktop import browser_gates as gates
from core.desktop import browser_interact as interact
from core.desktop import browser_nav as nav
from core.desktop import browser_session as session


class FakeResponse:
    def __init__(self, status=200):
        self.status = status


class FakePage:
    def __init__(self, title="Page", url="https://a.example/",
                 status=200, goto_error=None, final_url=None):
        self._title = title
        self.url = url
        self._status = status
        self._goto_error = goto_error
        self._final_url = final_url
        self.context = None
        self.listeners = {}
        self.closed = False
        self.fronted = False

    def title(self):
        return self._title

    def is_closed(self):
        return self.closed

    def close(self):
        self.closed = True

    def goto(self, url, **kw):
        if self._goto_error is not None:
            raise self._goto_error
        self.url = self._final_url or url
        return FakeResponse(self._status)

    def wait_for_load_state(self, *a, **kw):
        pass

    def bring_to_front(self):
        self.fronted = True

    def evaluate(self, js):
        if "hasFocus" in js:
            return True
        return None

    def on(self, event, handler):
        self.listeners[event] = handler

    def remove_listener(self, event, handler):
        self.listeners.pop(event, None)


class FakeContext:
    def __init__(self, pages):
        self.pages = list(pages)
        for page in self.pages:
            page.context = self

    def new_page(self):
        page = FakePage(title="", url="about:blank")
        page.context = self
        self.pages.append(page)
        return page


class SessionCase(unittest.TestCase):
    def setUp(self):
        self._saved = dict(session._state)

    def tearDown(self):
        session._state.clear()
        session._state.update(self._saved)

    def install(self, pages, active=None):
        ctx = FakeContext(pages)
        session._state["context"] = ctx
        session._state["page"] = active if active is not None else (
            pages[0] if pages else None)
        session._state["other_context_tabs"] = 0
        return ctx


class AppDataCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("APPDATA")
        os.environ["APPDATA"] = self._tmp.name

    def tearDown(self):
        if self._old is None:
            os.environ.pop("APPDATA", None)
        else:
            os.environ["APPDATA"] = self._old
        self._tmp.cleanup()


class ConfirmTruthinessTests(unittest.TestCase):
    def test_dispatch_only_true_counts(self):
        seen = {}
        with mock.patch.object(dispatch, "_with_bootstrap",
                               lambda fn: fn()), \
                mock.patch.object(dispatch, "_submit",
                                  lambda fn: fn()), \
                mock.patch.object(
                    dispatch, "_impl_click",
                    lambda t, by, c, k: seen.update(click=c)), \
                mock.patch.object(
                    dispatch, "_impl_type",
                    lambda t, x, by, s, c: seen.update(
                        submit=s, type_confirm=c)), \
                mock.patch.object(
                    dispatch, "_impl_press",
                    lambda k, c: seen.update(press=c)):
            dispatch.browser_click("Pay", confirm="false")
            dispatch.browser_type("Name", "x", submit="false",
                                  confirm="no")
            dispatch.browser_press("Enter", confirm=1)
        self.assertIs(seen["click"], False)
        self.assertIs(seen["submit"], False)
        self.assertIs(seen["type_confirm"], False)
        self.assertIs(seen["press"], False)


class GrantScopeTests(AppDataCase):
    def test_idn_grant_matches_punycode_host(self):
        grants.grant_site("münchen.de")
        self.assertEqual(grants.list_grants(),
                         ["xn--mnchen-3ya.de"])
        self.assertTrue(grants.is_granted(
            "https://xn--mnchen-3ya.de/"))
        self.assertTrue(grants.is_granted("https://münchen.de/"))

    def test_wildcard_and_dot_denylist_entries_work(self):
        deny.add_domain("*.bank.example")
        deny.add_domain(".other.example")
        self.assertTrue(deny.is_denied_url(
            "https://www.bank.example/"))
        self.assertTrue(deny.is_denied_url(
            "https://other.example/"))

    def test_idn_denylist_matches_both_spellings(self):
        deny.add_domain("münchen.de")
        self.assertTrue(deny.is_denied_url(
            "https://xn--mnchen-3ya.de/"))
        self.assertTrue(deny.is_denied_url(
            "https://münchen.de/"))

    def test_unusable_denylist_shape_refused(self):
        for bad in ("bank .example", "under_score.example",
                    "*.*.example", "-bad.example"):
            with self.assertRaises(ValueError):
                deny.add_domain(bad)
        self.assertEqual(deny.load_denylist(), [])

    def test_revoke_bare_suffix_removes_nothing(self):
        grants.grant_site("example.com")
        grants.grant_site("foo.co.uk")
        self.assertEqual(sorted(grants.revoke_site("com")),
                         ["example.com", "foo.co.uk"])
        self.assertEqual(sorted(grants.revoke_site("co.uk")),
                         ["example.com", "foo.co.uk"])


class GotoShapeTests(unittest.TestCase):
    def test_protocol_relative_and_bare_scheme_normalised(self):
        self.assertEqual(nav._goto_target("//a.example/x"),
                         ("https://a.example/x", None))
        self.assertEqual(nav._goto_target("https:a.example"),
                         ("https://a.example", None))

    def test_backslash_space_and_credentials_refused(self):
        for bad in (r"https://a.example\@evil.example/",
                    "https://a.example/x y",
                    "java\tscript:alert(1)",
                    "https://user:pass@a.example/",
                    "user@a.example",
                    "https:///path"):
            url, refusal = nav._goto_target(bad)
            self.assertIsNone(url, bad)
            self.assertIn("Refused", refusal)


class NavigationVerifyTests(SessionCase):
    def test_http_error_status_named(self):
        page = FakePage(status=404)
        self.install([page])
        out = nav._impl_goto("https://a.example/missing")
        self.assertIn("HTTP 404", out)

    def test_redirect_to_other_host_named(self):
        page = FakePage(final_url="https://elsewhere.example/")
        self.install([page])
        out = nav._impl_goto("https://a.example/")
        self.assertIn("redirected from a.example to "
                      "elsewhere.example", out)

    def test_download_start_named_not_failure(self):
        page = FakePage(goto_error=Exception(
            "page.goto: Download is starting"))
        self.install([page])
        out = nav._impl_goto("https://a.example/file.zip")
        self.assertIn("started a download", out)
        self.assertNotIn("couldn't open", out)

    def test_new_tab_unreachable_closes_blank(self):
        page = FakePage()
        ctx = self.install([page])
        with mock.patch.object(
                nav, "_impl_goto",
                return_value="Couldn't reach https://x.example/"):
            out = nav._impl_new_tab("https://x.example/")
        self.assertIn("blank new tab was closed", out)
        self.assertTrue(ctx.pages[-1].closed)


class TabTargetTests(SessionCase):
    def test_huge_index_no_crash(self):
        self.install([FakePage()])
        out = nav._impl_switch_tab("9" * 5000)
        self.assertIn("no tab", out)

    def test_identity_matches_past_label_truncation(self):
        long_url = "https://a.example/" + "x" * 250 + "/needle"
        page = FakePage(title="T" * 200, url=long_url)
        other = FakePage(url="https://b.example/")
        self.install([other, page], active=other)
        out = nav._impl_switch_tab("needle")
        self.assertIn("Switched to tab", out)
        self.assertTrue(page.fronted)


class LabelRedactionTests(unittest.TestCase):
    def test_credentials_and_token_params_redacted(self):
        page = FakePage(
            url="https://user:hunter2@a.example/login"
                "?next=/home&access_token=abc123&x=1")
        label = session._page_label(page)
        self.assertNotIn("hunter2", label)
        self.assertNotIn("abc123", label)
        self.assertIn("a.example", label)


class SensitiveFieldTests(unittest.TestCase):
    def test_password_named_text_field_is_sensitive(self):
        for attrs in ({"type": "text", "name": "user_password"},
                      {"type": "text", "aria-label": "Password"},
                      {"type": "text", "name": "passwd"},
                      {"type": "text", "placeholder": "Your pwd"}):
            self.assertIsNotNone(
                gates._sensitive_field_kind(attrs), attrs)


class FakeLocator:
    def __init__(self, rows=None, selected=None):
        self.rows = rows or []
        self.selected = selected
        self.chosen = None

    def count(self):
        return 1

    @property
    def first(self):
        return self

    def nth(self, i):
        return self

    def is_visible(self):
        return True

    def evaluate(self, js):
        if "selectedOptions" in js:
            return self.selected
        if "el.options" in js and "map" in js:
            return self.rows
        if "tagName" in js:
            return "select"
        return None

    def select_option(self, value=None, label=None, timeout=None):
        self.chosen = (value, label)


class SelectTests(SessionCase):
    def run_select(self, rows, selected, value="v"):
        page = FakePage()
        self.install([page])
        loc = FakeLocator(rows=rows, selected=selected)
        with mock.patch.object(interact, "_login_wall_result",
                               return_value=None), \
                mock.patch.object(
                    interact, "_scoped_locator",
                    return_value=(loc, 0)), \
                mock.patch.object(
                    interact, "_narrow_visible",
                    return_value=([loc], 1, False)):
            return interact._impl_select("Choice", value, "label"), loc

    def test_value_label_ambiguity_refused(self):
        rows = [["v", "Alpha", False, False],
                ["w", "v", False, False]]
        out, loc = self.run_select(rows, ["Alpha"])
        self.assertIn("ambiguous", out)
        self.assertIsNone(loc.chosen)

    def test_disabled_option_refused(self):
        rows = [["v", "Alpha", True, False]]
        out, loc = self.run_select(rows, [])
        self.assertIn("disabled", out)
        self.assertIsNone(loc.chosen)

    def test_unreadable_selection_not_claimed(self):
        rows = [["v", "Alpha", False, False]]
        out, loc = self.run_select(rows, [])
        self.assertIn("could not be read back", out)
        self.assertNotIn("Selected 'Alpha'", out)

    def test_multiple_selection_named(self):
        rows = [["v", "Alpha", False, True],
                ["w", "Beta", False, True]]
        out, loc = self.run_select(rows, ["Alpha", "Beta"])
        self.assertIn("2 options selected", out)


class ShapeGuardTests(SessionCase):
    def test_click_kind_and_by_shapes(self):
        self.install([FakePage()])
        self.assertIn("nothing was clicked",
                      click_mod._impl_click("Save", "text", False,
                                            click="rightt"))
        self.assertIn("nothing was clicked",
                      click_mod._impl_click("Save", "banana", False))
        self.assertIn("target as text",
                      click_mod._impl_click(123, "text", False))

    def test_type_and_select_by_shapes(self):
        self.install([FakePage()])
        self.assertIn("nothing was typed",
                      interact._impl_type("Name", "x", "banana",
                                          False))
        self.assertIn("text to type as text",
                      interact._impl_type("Name", 123, "label",
                                          False))
        self.assertIn("nothing was selected",
                      interact._impl_select("Choice", "v", "banana"))

    def test_press_paste_chord_and_shape(self):
        self.assertTrue(interact._press_delivers_text("Shift+Insert"))
        self.install([FakePage()])
        self.assertIn("key as text", interact._impl_press(123))


class DownloadEchoTests(SessionCase):
    def test_download_names_listed_bidi_stripped(self):
        page = FakePage()
        self.install([page])

        class Loc:
            def scroll_into_view_if_needed(self, timeout=None):
                pass

            def click(self, timeout=None):
                for name in ("report‮exe.pdf", "second.zip"):
                    page.listeners["download"](
                        mock.Mock(suggested_filename=name))

        with mock.patch.object(click_mod, "_element_identity",
                               return_value="Download"), \
                mock.patch.object(click_mod, "_element_kind",
                                  return_value={}), \
                mock.patch.object(click_mod, "_page_probe",
                                  return_value={}), \
                mock.patch.object(click_mod, "_change_sentence",
                                  return_value="Changed."), \
                mock.patch.object(click_mod, "_dialogs_since",
                                  return_value=[]):
            out = click_mod._act_on_element(
                page, Loc(), display="'Download'",
                ask="Download", kind="click", confirm=False)
        self.assertIn("2 downloads started", out)
        self.assertIn("second.zip", out)
        self.assertNotIn("‮", out)


if __name__ == "__main__":
    unittest.main()
