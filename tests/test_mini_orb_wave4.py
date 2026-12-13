"""Wave 4 mini orb — Context-aware quick actions (plan §4.5).

Offscreen Qt tests (QT_QPA_PLATFORM=offscreen). No real mic, no
real audio, no live session, no main window, no real browser, no
real Word:

* Foreground (pure) — Chrome / Word / Excel / Notepad / Sekiro /
  Dino-in-Chrome / unknown / VYUK's own window classify right;
  an unreadable foreground is unknown, never a guess.
* Menu shape (pure) — Chrome gets Summarise; Word gets Save +
  Read aloud; a game gets the reflex row; unknown gets the
  generic rows only; Stop appears only while a chain runs; the
  menu is rebuilt from a fresh read (switch apps, reopen, the
  rows change).
* Reflex (pure) — the seam is verified narrowly (U-1): Dino /
  clicker toggle (start when off, stop when running); any other
  game is a READ-ONLY status row, never a toggle on an assumed
  seam. Real reflex_is_running with no run is (False, None).
* Actions (pure, fakes) — summarise caps the page at 6,000
  chars and returns the real summary shape; an empty page
  refuses honestly; Save sends exactly ctrl+s; Read aloud
  resolves via Phase 21, reads the saved copy, speaks at most
  1,000 chars and says so; ambiguous / missing / unknown
  documents ask instead of guessing.
* Real seams (light) — real summarise_text over a real
  paragraph returns sentences from that paragraph; real
  resolve_foreground_document resolves a real tmp .docx title.
* Widget (real MiniOrb) — build_context_menu renders the rows
  in order, triggers fire the right callbacks, the disabled
  reflex-status row cannot fire, and the Wave 2 pointer rows
  still coexist.
* Window dispatch (presence mixin on a fake host) — the window's
  context action runs each row and speaks + flashes the outcome;
  Talk opens when disconnected and talks when connected; Stop
  stops a running chain and says "Nothing running" when none is.
* Wiring — the real MainWindow (chat-UI harness) wires the Wave 4
  callbacks in _init_presence, beside the Wave 1/2 callbacks.

Qt tests skip on system python3 (no PySide6 there); pure checks
run on both interpreters.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

TREE = Path(__file__).resolve().parent.parent

_ADDED_VA_MODULES = []


def setUpModule():
    for key, path in (
        ("voice_assistant", str(TREE)),
        ("voice_assistant.core", str(TREE / "core")),
        ("voice_assistant.gui", str(TREE / "gui")),
    ):
        if key not in sys.modules:
            pkg = types.ModuleType(key)
            pkg.__path__ = [path]
            sys.modules[key] = pkg
            _ADDED_VA_MODULES.append(key)


def tearDownModule():
    for key in _ADDED_VA_MODULES:
        if not any(name.startswith(key + ".")
                   for name in sys.modules):
            sys.modules.pop(key, None)
    _ADDED_VA_MODULES.clear()


try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    _QT_IMPORTABLE = True
except Exception:  # noqa: BLE001 — system python3 has no PySide6
    _QT_IMPORTABLE = False


def _qt_available():
    if not _QT_IMPORTABLE:
        return False
    try:
        if QApplication.instance() is None:
            QApplication([])
        return True
    except Exception:  # noqa: BLE001
        return False


QT_AVAILABLE = _qt_available()

from core import mini_orb_context as ctx


def _src(rel):
    return (TREE / rel).read_text(encoding="utf-8")


def _fg(process, title):
    """A foreground_fn returning (process, title)."""
    return lambda: (process, title)


def _ids(rows):
    return [r["id"] for r in rows]


def _labels(menu):
    return [a.text() for a in menu.actions()
            if not a.isSeparator()]


# --------------------------------------------------------------------------
# Foreground classification — pure (C-01)
# --------------------------------------------------------------------------

class ForegroundTests(unittest.TestCase):
    def test_chrome_by_process_and_by_title(self):
        self.assertEqual(
            ctx.detect_foreground(_fg("chrome.exe", "News - Google Chrome"))
            ["kind"], "chrome")
        self.assertEqual(
            ctx.detect_foreground(_fg(None, "News - Google Chrome"))
            ["kind"], "chrome")

    def test_word_by_process_and_by_title(self):
        fg = ctx.detect_foreground(
            _fg("WINWORD.EXE", "Report.docx - Word"))
        self.assertEqual(fg["kind"], "word")
        self.assertEqual(fg["app"], "Word")
        fg = ctx.detect_foreground(_fg(None, "Report.docx - Word"))
        self.assertEqual(fg["kind"], "word")

    def test_document_apps(self):
        for proc, app in (("excel.exe", "Excel"),
                          ("powerpnt.exe", "PowerPoint"),
                          ("notepad.exe", "Notepad")):
            fg = ctx.detect_foreground(_fg(proc, "Untitled"))
            self.assertEqual(fg["kind"], "document", proc)
            self.assertEqual(fg["app"], app, proc)

    def test_document_by_filename_in_title(self):
        fg = ctx.detect_foreground(_fg("someapp.exe", "Budget.xlsx"))
        self.assertEqual(fg["kind"], "document")

    def test_game_by_process(self):
        fg = ctx.detect_foreground(_fg("sekiro.exe", "Sekiro"))
        self.assertEqual(fg["kind"], "game")
        self.assertEqual(fg["game"], "Sekiro")

    def test_dino_tab_is_a_game_not_a_page(self):
        # Dino runs inside Chrome — its tab is a game, never a page
        # to summarise.
        fg = ctx.detect_foreground(
            _fg("chrome.exe", "Dino - Google Chrome"))
        self.assertEqual(fg["kind"], "game")
        self.assertEqual(fg["game"], "dino")

    def test_unknown_app_is_unknown(self):
        fg = ctx.detect_foreground(_fg("spotify.exe", "Spotify"))
        self.assertEqual(fg["kind"], "unknown")
        self.assertEqual(fg["game"], "")

    def test_vyuk_own_window_is_unknown(self):
        fg = ctx.detect_foreground(_fg("vyuk.exe", "VYUK"))
        self.assertEqual(fg["kind"], "unknown")
        fg = ctx.detect_foreground(_fg("python.exe", "VYUK — Chat"))
        self.assertEqual(fg["kind"], "unknown")

    def test_unreadable_foreground_is_unknown(self):
        self.assertEqual(ctx.detect_foreground(lambda: None)["kind"],
                         "unknown")
        self.assertEqual(
            ctx.detect_foreground(lambda: (_ for _ in ()).throw(
                RuntimeError("probe broke")))["kind"], "unknown")


# --------------------------------------------------------------------------
# Menu shape — pure (C-02/C-03)
# --------------------------------------------------------------------------

class MenuShapeTests(unittest.TestCase):
    def test_chrome_menu(self):
        model = ctx.build_menu(_fg("chrome.exe", "News - Google Chrome"))
        self.assertEqual(
            _ids(model["rows"]),
            ["summarise-page", "talk", "open", "connect", "hide"])
        self.assertEqual(model["foreground"]["kind"], "chrome")

    def test_word_menu(self):
        model = ctx.build_menu(_fg("winword.exe", "Report.docx - Word"))
        self.assertEqual(
            _ids(model["rows"]),
            ["save-document", "read-aloud", "talk", "open",
             "connect", "hide"])

    def test_unknown_menu_is_generic_only(self):
        # Unknown app → generic menu, never a guessed action.
        model = ctx.build_menu(_fg("spotify.exe", "Spotify"))
        self.assertEqual(
            _ids(model["rows"]),
            ["talk", "open", "connect", "hide"])
        self.assertEqual(model["foreground"]["kind"], "unknown")

    def test_stop_row_only_while_a_chain_runs(self):
        plain = ctx.build_menu(_fg("chrome.exe", "News"))
        self.assertNotIn("stop-chain", _ids(plain["rows"]))
        running = ctx.build_menu(_fg("chrome.exe", "News"),
                                 chain_running=True)
        rows = _ids(running["rows"])
        self.assertIn("stop-chain", rows)
        # Stop sits above Talk, below the context rows.
        self.assertLess(rows.index("summarise-page"),
                        rows.index("stop-chain"))
        self.assertLess(rows.index("stop-chain"), rows.index("talk"))

    def test_menu_rebuilt_from_a_fresh_read(self):
        # C-01: switch apps, reopen, the menu changes — the rows
        # come from the app in front at open time, never a cache.
        chrome = ctx.build_menu(_fg("chrome.exe", "News"))
        word = ctx.build_menu(_fg("winword.exe", "Report.docx - Word"))
        self.assertNotEqual(_ids(chrome["rows"]), _ids(word["rows"]))
        self.assertIn("summarise-page", _ids(chrome["rows"]))
        self.assertIn("save-document", _ids(word["rows"]))
        again = ctx.build_menu(_fg("chrome.exe", "News"))
        self.assertEqual(_ids(again["rows"]), _ids(chrome["rows"]))


# --------------------------------------------------------------------------
# Reflex row — pure (C-02, U-1)
# --------------------------------------------------------------------------

class ReflexRowTests(unittest.TestCase):
    def test_dino_offers_start_when_no_run(self):
        fg = {"kind": "game", "game": "dino", "title": "Dino",
              "process": "chrome.exe", "app": "Dino"}
        rows = ctx.build_context_rows(
            fg, reflex={"running": False, "game": None})
        self.assertEqual(_ids(rows), ["reflex-start"])
        self.assertEqual(rows[0]["label"], "Start reflex — Dino")
        self.assertTrue(rows[0]["enabled"])

    def test_dino_offers_stop_when_running(self):
        fg = {"kind": "game", "game": "dino", "title": "Dino",
              "process": "chrome.exe", "app": "Dino"}
        rows = ctx.build_context_rows(
            fg, reflex={"running": True, "game": "dino"})
        self.assertEqual(_ids(rows), ["reflex-stop"])
        self.assertEqual(rows[0]["label"], "Stop reflex — Dino")

    def test_other_game_is_read_only_status(self):
        # U-1: Sekiro has no reflex loop — the row reports that
        # and cannot be toggled; never a toggle on an assumed seam.
        fg = {"kind": "game", "game": "Sekiro", "title": "Sekiro",
              "process": "sekiro.exe", "app": "Sekiro"}
        rows = ctx.build_context_rows(
            fg, reflex={"running": False, "game": None})
        self.assertEqual(_ids(rows), ["reflex-status"])
        self.assertFalse(rows[0]["enabled"])
        self.assertIn("Sekiro", rows[0]["label"])
        self.assertIn("not available", rows[0]["label"])

    def test_running_dino_still_stops_from_another_game(self):
        # A live Dino run names itself on the stop row even when a
        # different game is in front — the label never lies about
        # which loop it stops.
        fg = {"kind": "game", "game": "Sekiro", "title": "Sekiro",
              "process": "sekiro.exe", "app": "Sekiro"}
        rows = ctx.build_context_rows(
            fg, reflex={"running": True, "game": "dino"})
        self.assertEqual(_ids(rows), ["reflex-stop"])
        self.assertIn("Dino", rows[0]["label"])

    def test_real_reflex_state_with_no_run(self):
        # The real seam, no run live: not running, no game.
        from core.skills_games import reflex_is_running

        self.assertEqual(reflex_is_running(), (False, None))

    def test_reflex_start_refuses_a_non_reflex_game(self):
        result = ctx.reflex_start("sekiro")
        self.assertFalse(result["ok"])
        self.assertIn("no reflex loop", result["message"].lower())

    def test_reflex_start_and_stop_call_the_seam(self):
        seen = {}

        def _start(game):
            seen["start"] = game
            return "Dino is running."

        def _stop():
            seen["stop"] = True
            return "Stopped Dino."

        self.assertTrue(ctx.reflex_start("dino", start_fn=_start)["ok"])
        self.assertEqual(seen["start"], "dino")
        self.assertTrue(ctx.reflex_stop(stop_fn=_stop)["ok"])
        self.assertTrue(seen["stop"])


# --------------------------------------------------------------------------
# Actions — pure, fakes (C-02)
# --------------------------------------------------------------------------

class SummariseActionTests(unittest.TestCase):
    def test_page_text_capped_at_6000_before_summarising(self):
        # The plan's cap: the summariser sees at most 6,000 chars
        # of the page, however long the page is.
        seen = {}

        def _page_text():
            return ("Word. " * 2000, "")  # 12,000 chars

        def _summarise(text):
            seen["len"] = len(text)
            return {"summary": "A short summary."}

        result = ctx.summarise_page(page_text_fn=_page_text,
                                    summarise_fn=_summarise)
        self.assertTrue(result["ok"], result)
        self.assertEqual(seen["len"], 6000)
        self.assertEqual(result["chars_read"], 12000)
        self.assertTrue(result["capped"])
        self.assertIn("6,000", result["message"])
        self.assertEqual(result["summary"], "A short summary.")

    def test_short_page_is_not_capped(self):
        def _page_text():
            return ("Cats sleep most of the day. They wake to hunt. "
                    "They sleep again.", "")

        result = ctx.summarise_page(
            page_text_fn=_page_text,
            summarise_fn=lambda t: {"summary": "Cats sleep a lot."})
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["capped"])
        self.assertIn("Cats sleep a lot.", result["message"])

    def test_empty_page_refuses_honestly(self):
        result = ctx.summarise_page(
            page_text_fn=lambda: ("   ", ""),
            summarise_fn=lambda t: {"summary": "x"})
        self.assertFalse(result["ok"])
        self.assertIn("no readable text", result["message"])

    def test_no_page_refuses_with_the_reason(self):
        result = ctx.summarise_page(
            page_text_fn=lambda: (None, "no browser tab is open"),
            summarise_fn=lambda t: {"summary": "x"})
        self.assertFalse(result["ok"])
        self.assertIn("no browser tab is open", result["message"])

    def test_real_summariser_over_a_real_paragraph(self):
        # No fakes: summarise_text over real text returns
        # sentences FROM that text — nothing invented.
        text = ("The river rose after the rain. The bridge was "
                "closed by noon. Farmers moved their cattle to high "
                "ground. The town waited for the water to fall. "
                "By evening the river was back in its banks.")
        result = ctx.summarise_page(
            page_text_fn=lambda: (text, ""),
            summarise_fn=None)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["summary"])
        self.assertIn("river", result["summary"].lower())


class SaveActionTests(unittest.TestCase):
    def test_save_sends_ctrl_s(self):
        seen = {}

        def _hotkey(keys):
            seen["keys"] = keys
            return "Pressed ctrl+s."

        result = ctx.save_document(hotkey_fn=_hotkey)
        self.assertTrue(result["ok"], result)
        self.assertEqual(seen["keys"], "ctrl+s")

    def test_save_failure_is_honest(self):
        result = ctx.save_document(
            hotkey_fn=lambda keys: (_ for _ in ()).throw(
                RuntimeError("no input hub")))
        self.assertFalse(result["ok"])
        self.assertIn("no input hub", result["message"])


class ReadAloudActionTests(unittest.TestCase):
    def _fg(self):
        return {"kind": "word", "title": "Report.docx - Word",
                "process": "winword.exe", "game": "", "app": "Word"}

    def test_reads_saved_copy_and_caps_at_1000(self):
        seen = {}
        text = "Hello world. " * 200  # 2,600 chars

        def _resolve(title):
            return {"kind": "file", "path": "/docs/Report.docx"}

        def _extract(path):
            seen["path"] = path
            return text, ""

        def _speak(spoken):
            seen["spoken"] = spoken
            return "Reading aloud now."

        result = ctx.read_document_aloud(
            self._fg(), resolve_fn=_resolve, extract_fn=_extract,
            speak_fn=_speak)
        self.assertTrue(result["ok"], result)
        self.assertEqual(seen["path"], "/docs/Report.docx")
        self.assertEqual(len(seen["spoken"]), 1000)
        self.assertIn("saved copy", result["message"])
        self.assertIn("first 1,000 characters", result["message"])

    def test_ambiguous_document_asks_never_guesses(self):
        def _resolve(title):
            return {"kind": "ambiguous", "filename": "Report.docx",
                    "candidates": ["/a/Report.docx", "/b/Report.docx"]}

        result = ctx.read_document_aloud(
            self._fg(), resolve_fn=_resolve,
            extract_fn=lambda p: ("x", ""),
            speak_fn=lambda t: "spoken")
        self.assertFalse(result["ok"])
        self.assertIn("more than one place", result["message"])
        self.assertIn("/a/Report.docx", result["message"])

    def test_missing_document_refuses_honestly(self):
        def _resolve(title):
            return {"kind": "none", "filename": "Report.docx"}

        result = ctx.read_document_aloud(
            self._fg(), resolve_fn=_resolve,
            extract_fn=lambda p: ("x", ""),
            speak_fn=lambda t: "spoken")
        self.assertFalse(result["ok"])
        self.assertIn("couldn't find", result["message"])

    def test_unknown_document_refuses_honestly(self):
        result = ctx.read_document_aloud(
            {"kind": "word", "title": "Untitled - Word",
             "process": "winword.exe", "game": "", "app": "Word"},
            resolve_fn=lambda t: {"kind": "unknown", "title": t},
            extract_fn=lambda p: ("x", ""),
            speak_fn=lambda t: "spoken")
        self.assertFalse(result["ok"])
        self.assertIn("can't tell what document", result["message"])

    def test_empty_document_refuses_honestly(self):
        result = ctx.read_document_aloud(
            self._fg(),
            resolve_fn=lambda t: {"kind": "file",
                                  "path": "/docs/Empty.docx"},
            extract_fn=lambda p: ("   ", ""),
            speak_fn=lambda t: "spoken")
        self.assertFalse(result["ok"])
        self.assertIn("no readable text", result["message"])

    def test_real_resolver_resolves_a_real_tmp_docx(self):
        # No fakes for the resolver: Phase 21 resolves a real
        # title to a real file under the given search roots.
        from core.phase21_tools import resolve_foreground_document

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Report.docx"
            path.write_text("Quarterly numbers.", encoding="utf-8")
            resolved = resolve_foreground_document(
                "Report.docx - Word", search_roots=[Path(tmp)])
            self.assertEqual(resolved["kind"], "file", resolved)
            self.assertEqual(resolved["path"], str(path.resolve()))


# --------------------------------------------------------------------------
# Widget — the real MiniOrb offscreen (C-03)
# --------------------------------------------------------------------------

@unittest.skipUnless(QT_AVAILABLE, "PySide6 not available")
class OrbMenuWidgetTests(unittest.TestCase):
    def setUp(self):
        from gui.mini_orb import MiniOrb

        self.app = QApplication.instance() or QApplication([])
        self.orb = MiniOrb()
        self.addCleanup(self.orb.deleteLater)

    def _menu_texts(self):
        menu = self.orb.build_context_menu()
        self.addCleanup(menu.deleteLater)
        return menu, _labels(menu)

    def test_chrome_menu_offers_summarise_and_fires_it(self):
        fired = []
        self.orb.foreground_fn = _fg("chrome.exe", "News - Google Chrome")
        self.orb.on_context_action = lambda aid, fg: fired.append((aid, fg))
        menu, texts = self._menu_texts()
        self.assertEqual(
            texts, ["Summarise this page", "Talk to VYUK", "Open VYUK",
                    "Connect/Disconnect", "Hide mini orb"])
        action = [a for a in menu.actions()
                  if a.text() == "Summarise this page"][0]
        action.trigger()
        self.assertEqual(len(fired), 1)
        self.assertEqual(fired[0][0], "summarise-page")
        self.assertEqual(fired[0][1]["kind"], "chrome")

    def test_word_menu_with_running_chain(self):
        fired = []
        self.orb.foreground_fn = _fg("winword.exe", "Report.docx - Word")
        self.orb.chain_running_fn = lambda: True
        self.orb.on_stop_chain = lambda: fired.append("stop")
        self.orb.on_talk = lambda: fired.append("talk")
        menu, texts = self._menu_texts()
        self.assertEqual(
            texts, ["Save", "Read aloud", "Stop", "Talk to VYUK",
                    "Open VYUK", "Connect/Disconnect", "Hide mini orb"])
        [a for a in menu.actions() if a.text() == "Stop"][0].trigger()
        self.assertEqual(fired, ["stop"])

    def test_unknown_menu_is_generic(self):
        self.orb.foreground_fn = _fg("spotify.exe", "Spotify")
        _menu, texts = self._menu_texts()
        self.assertEqual(
            texts, ["Talk to VYUK", "Open VYUK", "Connect/Disconnect",
                    "Hide mini orb"])

    def test_game_menu_shows_read_only_reflex_status(self):
        self.orb.foreground_fn = _fg("sekiro.exe", "Sekiro")
        self.orb.reflex_state_fn = lambda: (False, None)
        fired = []
        self.orb.on_context_action = lambda aid, fg: fired.append(aid)
        menu, texts = self._menu_texts()
        self.assertIn("Reflex: not available for Sekiro", texts)
        action = [a for a in menu.actions()
                  if "not available" in a.text()][0]
        self.assertFalse(action.isEnabled())
        action.trigger()
        self.assertEqual(fired, [])

    def test_menu_rebuilds_when_the_foreground_changes(self):
        # C-01 at the widget: switch apps, rebuild, rows change.
        self.orb.foreground_fn = _fg("chrome.exe", "News")
        _m1, first = self._menu_texts()
        self.orb.foreground_fn = _fg("winword.exe", "Report.docx - Word")
        _m2, second = self._menu_texts()
        self.assertIn("Summarise this page", first)
        self.assertIn("Save", second)
        self.assertNotIn("Summarise this page", second)

    def test_pointer_rows_still_coexist_with_context_rows(self):
        # Wave 2 untouched: a pending candidate still gets its
        # "Look here" row, between the context rows and Talk.
        self.orb.foreground_fn = _fg("chrome.exe", "News")
        self.orb.set_pointer_candidate(
            {"title": "Browser", "handle": 7})
        _menu, texts = self._menu_texts()
        self.assertEqual(
            texts, ["Summarise this page", "Look here: Browser",
                    "Talk to VYUK", "Open VYUK", "Connect/Disconnect",
                    "Hide mini orb"])


# --------------------------------------------------------------------------
# Window dispatch — presence mixin on a fake host
# --------------------------------------------------------------------------

@unittest.skipUnless(QT_AVAILABLE, "PySide6 not available")
class WindowDispatchTests(unittest.TestCase):
    def setUp(self):
        from gui.window_memory_presence import MemoryPresenceMixin
        import gui.window_memory_presence as wmp_mod

        self._wmp_mod = wmp_mod
        self.app = QApplication.instance() or QApplication([])

        class _FakeMini:
            def __init__(outer):
                outer.notes = []

            def flash_status_note(outer, note, ms=2500):
                outer.notes.append(note)

        class _FakeHost(MemoryPresenceMixin):
            def __init__(outer):
                outer.mini_orb = _FakeMini()
                outer.spoken = []
                outer.system_lines = []
                outer._status_raw = "IDLE"
                outer._live_coord = None
                outer.activated = False

            def _mini_orb_say(outer, text):
                outer.spoken.append(text)

            def _add_system(outer, text, msg_id=None):
                outer.system_lines.append(text)

            def _mini_orb_activated(outer):
                outer.activated = True

            def _mini_orb_live_coordinator(outer):
                return outer._live_coord

        self.host = _FakeHost()
        # The mixin imports voice_assistant.core.mini_orb_context
        # (the production path) — patch THAT copy's action
        # functions, or the dispatch reads the real browser/Word.
        import importlib

        self.va_ctx = importlib.import_module(
            "voice_assistant.core.mini_orb_context")
        self._patches = []
        for name, fake in (
                ("summarise_page",
                 lambda: {"ok": True,
                          "message": "Summary: Cats sleep a lot.",
                          "summary": "Cats sleep a lot."}),
                ("save_document",
                 lambda: {"ok": True, "message": "Saved."}),
                ("read_document_aloud",
                 lambda fg: {"ok": True,
                             "message": "Reading the saved copy."}),
                ("reflex_start",
                 lambda game: {"ok": True,
                               "message": "Dino is running."}),
                ("reflex_stop",
                 lambda: {"ok": True, "message": "Stopped Dino."})):
            patch = mock.patch.object(self.va_ctx, name, fake)
            patch.start()
            self._patches.append(patch)
        self.addCleanup(lambda: [p.stop() for p in self._patches])

    def test_context_action_summarise_speaks_and_records(self):
        self.host._mini_orb_context_action(
            "summarise-page", {"kind": "chrome", "title": "News"})
        self.assertTrue(any("Cats sleep" in s for s in self.host.spoken))
        self.assertTrue(any("Cats sleep" in s
                            for s in self.host.system_lines))
        self.assertTrue(any("Summary" in n
                            for n in self.host.mini_orb.notes))

    def test_context_action_save_and_read_aloud(self):
        self.host._mini_orb_context_action(
            "save-document", {"kind": "word", "title": "R.docx"})
        self.assertIn("Saved.", self.host.spoken)
        self.host._mini_orb_context_action(
            "read-aloud", {"kind": "word", "title": "R.docx"})
        self.assertTrue(any("saved copy" in s
                            for s in self.host.spoken))

    def test_context_action_reflex_start_and_stop(self):
        self.host._mini_orb_context_action(
            "reflex-start", {"kind": "game", "game": "dino"})
        self.assertTrue(any("Dino is running" in s
                            for s in self.host.spoken))
        self.host._mini_orb_context_action(
            "reflex-stop", {"kind": "game", "game": "dino"})
        self.assertTrue(any("Stopped Dino" in s
                            for s in self.host.spoken))

    def test_unknown_action_id_refuses_by_name(self):
        self.host._mini_orb_context_action(
            "explode", {"kind": "chrome", "title": "News"})
        self.assertTrue(any("don't know that menu action" in s
                            for s in self.host.spoken))

    def test_menu_talk_opens_when_disconnected(self):
        self.host._status_raw = "DISCONNECTED"
        self.host._mini_orb_menu_talk()
        self.assertTrue(self.host.activated)

    def test_menu_talk_talks_when_connected(self):
        # Connected Talk starts listening (click_talk), never a
        # stop and never an open — the Stop row is separate.
        self.host._status_raw = "IDLE"
        talked = []
        self.host._mini_orb_is_connected = lambda: True
        self.host._mini_orb_click_talk = lambda: talked.append(True)
        self.host._mini_orb_menu_talk()
        self.assertEqual(talked, [True])
        self.assertFalse(self.host.activated)

    def test_menu_stop_says_nothing_running_when_idle(self):
        self.host._live_coord = None
        self.host._mini_orb_menu_stop_chain()
        self.assertTrue(any("Nothing running" in s
                            for s in self.host.spoken))

    def test_chain_running_reads_the_live_coordinator(self):
        self.assertFalse(self.host._mini_orb_chain_running())

        class _Coord:
            def live_task(self):
                return mock.Mock(id="t1")

        self.host._live_coord = _Coord()
        self.assertTrue(self.host._mini_orb_chain_running())


# --------------------------------------------------------------------------
# Source + wiring — the earlier waves stay intact
# --------------------------------------------------------------------------

class SourceTests(unittest.TestCase):
    def test_mini_orb_keeps_wave1_gestures_and_wave2_drop(self):
        src = _src("gui/mini_orb.py")
        # Wave 1 (T-05): the 4 px drag threshold and the hold timer
        # still gate talk vs move; Wave 2: drops still accepted.
        self.assertIn("_DRAG_THRESHOLD = 4", src)
        self.assertIn("self._hold_timer.start(_HOLD_MS)", src)
        self.assertIn("self.setAcceptDrops(True)", src)
        self.assertIn("def build_context_menu(self):", src)
        self.assertIn("def contextMenuEvent(self, event):", src)
        # Wave 4: the menu reads the foreground at open time.
        self.assertIn("foreground_fn", src)
        self.assertIn("chain_running_fn", src)
        self.assertIn("reflex_state_fn", src)
        self.assertIn("on_context_action", src)

    def test_window_wires_wave4_callbacks(self):
        src = _src("gui/window_memory_presence.py")
        for line in ("mini.on_talk = self._mini_orb_menu_talk",
                     "mini.on_stop_chain = self._mini_orb_menu_stop_chain",
                     "mini.on_context_action = self._mini_orb_context_action",
                     "mini.chain_running_fn = self._mini_orb_chain_running",
                     "def _mini_orb_context_action(self, action_id, foreground=None)",
                     "def _mini_orb_menu_talk(self)",
                     "def _mini_orb_chain_running(self)"):
            self.assertIn(line, src)
        # Wave 1/2 wiring still beside it.
        self.assertIn("mini.on_click = self._mini_orb_tap", src)
        self.assertIn("mini.on_drop_files = self._mini_orb_drop_files", src)

    def test_reflex_state_helper_exists_beside_status(self):
        src = _src("core/skills_games.py")
        self.assertIn("def reflex_is_running() -> tuple[bool, str | None]:",
                      src)
        self.assertIn("def reflex_run_status() -> str:", src)


@unittest.skipUnless(QT_AVAILABLE, "PySide6 not available")
class RealWindowWiringTests(unittest.TestCase):
    def test_real_window_wires_wave4_orb_callbacks(self):
        from tests.test_chat_ui import WindowStreamTests

        base = WindowStreamTests(
            "test_chunks_stream_then_finalise_with_the_full_text")
        base.setUp()
        try:
            window = base.window
            mini = getattr(window, "mini_orb", None)
            self.assertIsNotNone(
                mini, "mini orb missing — _init_presence failed")
            self.assertEqual(mini.on_talk.__name__, "_mini_orb_menu_talk")
            self.assertEqual(mini.on_stop_chain.__name__,
                             "_mini_orb_menu_stop_chain")
            self.assertEqual(mini.on_context_action.__name__,
                             "_mini_orb_context_action")
            self.assertEqual(mini.chain_running_fn.__name__,
                             "_mini_orb_chain_running")
            # Wave 1/2 callbacks still wired beside them.
            self.assertEqual(mini.on_click.__name__, "_mini_orb_tap")
            self.assertEqual(mini.on_drop_files.__name__,
                             "_mini_orb_drop_files")
            self.assertEqual(mini.on_pointer_confirm.__name__,
                             "_mini_orb_confirm_pointer")
        finally:
            base.tearDown()
            for key, path in (
                ("voice_assistant", str(TREE)),
                ("voice_assistant.core", str(TREE / "core")),
                ("voice_assistant.gui", str(TREE / "gui")),
            ):
                if key not in sys.modules:
                    pkg = types.ModuleType(key)
                    pkg.__path__ = [path]
                    sys.modules[key] = pkg
                    if key not in _ADDED_VA_MODULES:
                        _ADDED_VA_MODULES.append(key)


if __name__ == "__main__":
    unittest.main()
