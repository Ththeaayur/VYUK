"""Run #29 regression: the settings/Chat UI batch from the owner's
run #27 screenshots, proven by offscreen render (2026-12-08).

The owner reported, from his screen (not code): Chat page narrow
(chat pinned at 400 with an empty void right); Settings pages
with options present and wired but stretched out of view (Voice
card ~1995 px tall, combo at y=1335); all Settings pickers dead;
a white block at the end of every settings page; the hub card's
sentence clipped/overlapping; What's New showing internal 5.57;
a file-read refusal with no on-screen prompt to authenticate.

Root causes, all proven by render/geometry, not by reading code:
- Chat: _fix_chat_width's tier pin (min == max == 400) fought
  the P9 chat-mode exemption; the splitter clamped setSizes.
- Voice card: the QStackedWidget stretches every settings page
  to the tallest page's height; the section layout handed the
  extra height to the first card, whose labels stretched to
  ~258 px each and pushed the combo below the viewport.
- White page end: the scroll viewport / section content used
  the default palette Base (white) below the last card.
- Pickers: unreachable because their combos were pushed out of
  view by the stretch — the popups themselves open fine.
- What's New: pending_entries(None) lists the internal 5.x/6.x
  history; the public list starts at 1.0.0.
- Unlock: the owner-read refusal named Settings but showed no
  on-screen prompt to tap.
"""
from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    import PySide6  # noqa: F401 — availability probe only
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from tests.test_chat_ui import WindowBase
    _QT = True
except Exception:  # noqa: BLE001 — sys interpreter has no Qt
    WindowBase = object  # type: ignore[assignment]
    _QT = False

from core.changelog import public_entries


class TestRun29PublicChangelog(unittest.TestCase):
    def test_public_list_starts_at_1_0_0(self):
        entries = public_entries()
        self.assertTrue(entries)
        self.assertEqual(entries[0]["version"], "1.0.0")

    def test_public_list_has_no_internal_history(self):
        versions = [e["version"] for e in public_entries()]
        for v in versions:
            self.assertFalse(v.startswith("5."),
                             f"internal version {v} in public list")
            self.assertFalse(v.startswith("6."),
                             f"internal version {v} in public list")


@unittest.skipUnless(_QT, "Qt unavailable")
class TestRun29ChatFullWidth(WindowBase):
    def _show(self, width=1536, height=864):
        try:
            self.window._skip_boot_sequence()
        except Exception:  # noqa: BLE001 — boot may already be skipped
            pass
        self.window.resize(width, height)
        self.window.show()
        self.app.processEvents()

    def test_chat_takes_full_width(self):
        self._show()
        self.window._show_chat_page()
        self.app.processEvents()
        panel = self.window.chat_panel
        self.assertGreaterEqual(panel.width(), 1200)
        self.assertFalse(self.window._home_stage.isVisible())
        self.assertEqual(self.window._home_stage.width(), 0)

    def test_chat_messages_start_at_top(self):
        """A lone message parks at the top, not in the middle.

        The transcript used to lead with a stretch that anchored
        it to the bottom; with one message that left a huge void
        above and the conversation floating mid-screen. Now the
        layout is top-aligned and the first bubble sits near the
        top of the transcript."""
        from PySide6.QtWidgets import QSpacerItem
        self._show()
        self.window._show_chat_page()
        self.app.processEvents()
        self.window._add_bubble(
            "VYUK", "Hello — this is a test message.", is_user=False)
        self.app.processEvents()
        # No leading stretch: the first layout item is a real
        # chat row, not a spacer pushing the conversation down.
        first = self.window.chat_layout.itemAt(0)
        self.assertIsNotNone(first)
        self.assertNotIsInstance(first, QSpacerItem)
        bubbles = self.window._chat_bubbles()
        self.assertGreater(len(bubbles), 0)
        top = bubbles[0].mapTo(self.window, bubbles[0].rect().topLeft())
        # The transcript starts just below the page header.
        self.assertLess(top.y(), 300)

    def test_home_returns_chat_to_400(self):
        self._show()
        self.window._show_chat_page()
        self.app.processEvents()
        self.window._show_home_page()
        self.app.processEvents()
        self.window._fix_chat_width()
        self.app.processEvents()
        panel = self.window.chat_panel
        self.assertEqual(panel.width(), 400)
        self.assertTrue(self.window._home_stage.isVisible())


@unittest.skipUnless(_QT, "Qt unavailable")
class TestRun29SettingsCards(WindowBase):
    def _show_section(self, name, width=1536, height=864):
        try:
            self.window._skip_boot_sequence()
        except Exception:  # noqa: BLE001 — boot may already be skipped
            pass
        self.window.resize(width, height)
        self.window.show()
        self.app.processEvents()
        self.window._show_page(4)
        self.app.processEvents()
        self.window._select_settings_section(name)
        self.app.processEvents()

    def test_voice_combo_visible_in_viewport(self):
        self._show_section("Voice & language")
        combo = self.window.combo_voice
        self.assertTrue(combo.isVisible())
        self.assertTrue(combo.isEnabled())
        # The combo sits inside its card, near the top — not
        # pushed thousands of px down by a stretched card.
        self.assertLess(combo.y(), 300)
        card = combo.parent()
        self.assertLess(card.height(), 400)

    def test_voice_picker_popup_opens(self):
        self._show_section("Voice & language")
        combo = self.window.combo_voice
        QTest.mouseClick(combo, Qt.LeftButton, pos=combo.rect().center())
        self.app.processEvents()
        self.assertTrue(combo.view().isVisible())
        self.assertGreater(combo.count(), 0)
        combo.hidePopup()

    def test_cloud_picker_popup_opens(self):
        self._show_section("Advanced")
        combo = self.window.combo_cloud_provider
        self.assertGreater(combo.count(), 0)
        QTest.mouseClick(combo, Qt.LeftButton, pos=combo.rect().center())
        self.app.processEvents()
        self.assertTrue(combo.view().isVisible())
        combo.hidePopup()

    def test_theme_packs_empty_hint(self):
        self._show_section("Appearance")
        combo = self.window._w9_pack_combo
        hint = self.window._w9_pack_hint
        if combo.count() == 0:
            self.assertTrue(hint.isVisible())
            self.assertIn("No saved packs yet", hint.text())
        else:
            self.assertFalse(hint.isVisible())

    def test_settings_page_end_is_not_white(self):
        from PySide6.QtGui import QPalette
        from gui.style import BG
        self._show_section("Usage & cost")
        sections = self.window._settings_sections
        content = sections["Usage & cost"]["content"]
        color = content.palette().color(QPalette.Window)
        self.assertEqual(color.name().lower(), BG.lower())

    def test_empty_state_star_not_clipped(self):
        """The EmptyState star is whole, not half-drawn.

        A squeezed parent used to clip the art label shorter
        than its pixmap, cutting the star's bottom point. The
        label is now pinned to the pixmap size (Fixed policy),
        so the whole star always shows."""
        from PySide6.QtWidgets import QSizePolicy
        from gui.design_system.empty import EmptyState
        state = EmptyState(
            sentence="No reminders yet.",
            suggested_task="Add a reminder",
            action_label="Add a reminder",
            icon="spark",
        )
        art = state._art
        pm = art.pixmap()
        self.assertIsNotNone(pm)
        self.assertGreaterEqual(art.minimumHeight(), pm.height())
        self.assertGreaterEqual(art.minimumWidth(), pm.width())
        self.assertEqual(
            art.sizePolicy().verticalPolicy(),
            QSizePolicy.Policy.Fixed)

    def test_home_download_card_hidden_when_banner_visible(self):
        """The download is shown once, not twice, on first run.

        The slim setup banner above the page stack and the Home
        download card show the same download. While the banner
        is visible the card stays hidden; the banner is the
        single download indicator."""
        from unittest import mock
        self._show()
        self.window._show_home_page()
        self.app.processEvents()
        card = getattr(self.window, "home_download_card", None)
        self.assertIsNotNone(card)
        banner = getattr(self.window, "setup_banner", None)
        self.assertIsNotNone(banner)
        # Fake an incomplete local-pack download so the card
        # would show if not for the banner rule.
        progress = {
            "complete": False,
            "current_stage": "ears",
            "stages": [{"stage": "ears", "done_bytes": 0,
                        "total_bytes": None, "pct": 0}],
            "overall_total_bytes": 325_500_000,
            "overall_done_bytes": 0,
            "overall_pct": 0,
            "state": "downloading",
        }
        fake_assets = mock.Mock()
        fake_assets.pack_progress.return_value = progress
        fake_assets.effective_whisper_model_name.return_value = "small"
        with mock.patch(
                "voice_assistant.core.gui_facade.local_assets",
                fake_assets):
            banner.setVisible(True)
            self.app.processEvents()
            self.window._refresh_home_download_card()
            self.app.processEvents()
            self.assertFalse(card.isVisible())

    def test_home_news_fetch_does_not_block_gui(self):
        """The news fetch never blocks the GUI thread.

        Headlines are a network fetch (Google News RSS, up to a
        10 s timeout). It used to run synchronously inside
        _refresh_home_news, freezing Home for seconds on first
        build. It now returns immediately with a loading line
        and fetches on a worker thread; the rows land in
        _on_home_news_done."""
        import time
        self._show()
        self.window._show_home_page()
        self.app.processEvents()
        self.window._home_news_done = False
        self.window._home_news_last_try = 0.0
        t0 = time.monotonic()
        self.window._refresh_home_news()
        dt = (time.monotonic() - t0) * 1000
        self.assertLess(dt, 500,
                        f"_refresh_home_news blocked {dt:.0f} ms")
        self.assertIsNotNone(
            getattr(self.window, "_home_news_worker", None))
        # Let the worker finish and the rows land.
        for _ in range(50):
            time.sleep(0.1)
            self.app.processEvents()
            w = getattr(self.window, "_home_news_worker", None)
            if w is None or not w.isRunning():
                break
        self.app.processEvents()
        heads = getattr(self.window, "_home_news_heads", [])
        self.assertGreaterEqual(len(heads), 1)

    def test_home_greeting_fetch_does_not_block_gui(self):
        """The greeting's live reads never block the GUI thread.

        The headline counts are live API reads — Calendar events
        (all calendars, paged) and the Gmail unread count — and
        they used to run synchronously inside _refresh_home_greeting,
        freezing Home on every navigation and pill tap while signed
        in. They now run on a worker thread; the headline lands in
        _on_home_greeting_done. This is the persistent lag the owner
        reported — not limited to first setup.
        """
        import time
        from unittest import mock
        self._show()
        self.window._show_home_page()
        self.app.processEvents()
        for _ in range(100):
            w = getattr(self.window, "_home_greeting_worker", None)
            if w is None or not w.isRunning():
                break
            time.sleep(0.1)
            self.app.processEvents()
        # A slow Calendar read proves the GUI thread is not waiting.
        def _slow_events(*args, **kwargs):
            time.sleep(0.5)
            return {"ok": True,
                    "events": [{"id": "1", "summary": "Standup"},
                               {"id": "2", "summary": "Review"}],
                    "report": {"complete": True}}
        t0 = time.monotonic()
        with mock.patch(
                "voice_assistant.core.gui_facade"
                ".google_services_calendar.todays_schedule_data",
                side_effect=_slow_events):
            with mock.patch(
                    "voice_assistant.core.gui_facade.unread_count",
                    return_value=3):
                self.window._refresh_home_greeting()
                dt = (time.monotonic() - t0) * 1000
                self.assertLess(
                    dt, 500,
                    f"_refresh_home_greeting blocked {dt:.0f} ms")
                self.assertIsNotNone(
                    getattr(self.window, "_home_greeting_worker", None))
                # Let the worker finish and the headline land.
                for _ in range(50):
                    time.sleep(0.1)
                    self.app.processEvents()
                    w = getattr(self.window, "_home_greeting_worker",
                                None)
                    if w is not None and not w.isRunning():
                        break
                self.app.processEvents()
                greeting = getattr(self.window, "home_greeting", None)
                self.assertIsNotNone(greeting)
                self.assertIn("2 meetings today", greeting.text())
                self.assertIn("3 unread", greeting.text())

    def test_degradation_banner_hidden_while_pack_incomplete(self):
        """The setup is shown once, not twice, on first run.

        The slim setup banner already says the pack is
        downloading ("Setting VYUK up — downloading her ears").
        While the pack is incomplete the "Voice is degraded"
        banner only repeats the same news ("her ears are not
        ready ... still downloading"), so it stays hidden; it
        comes back once the pack lands, if the voice is still
        degraded for another reason."""
        from unittest import mock
        self._show()
        self.window._show_home_page()
        self.app.processEvents()
        banner = getattr(self.window, "home_degradation_banner", None)
        self.assertIsNotNone(banner)
        progress = {
            "complete": False,
            "current_stage": "ears",
            "stages": [{"stage": "ears", "done_bytes": 0,
                        "total_bytes": None, "pct": 0}],
            "overall_total_bytes": 325_500_000,
            "overall_done_bytes": 0,
            "overall_pct": 0,
            "state": "downloading",
        }
        fake_assets = mock.Mock()
        fake_assets.pack_progress.return_value = progress
        with mock.patch(
                "voice_assistant.core.gui_facade.local_assets",
                fake_assets):
            self.window._refresh_home_banner()
            self.app.processEvents()
            self.assertFalse(banner.isVisible())

    def test_first_task_lives_in_chat_not_home(self):
        """The guided first task is a chat offer, not a Home card.

        "Try your first task" crowded the Home stage (and
        squeezed the side columns into garbled text). It now
        lives in the empty Chat as the first starter chip
        ("Open Notepad and type my name"), and the Home card
        stays hidden while the I4 question is not due. The
        card returns to Home only when that question is due:
        onboarded, guided task undone, first task completed,
        and no answer recorded yet. Every input to that
        decision is pinned here, because the ambient
        QSettings store, milestone log, and feedback records
        are shared across lanes and any lane that completes
        a task makes the question due for this pin."""
        import json
        import tempfile

        from PySide6.QtWidgets import QPushButton

        from voice_assistant.core import milestones as _va_ms
        from voice_assistant.core.gui_facade import (
            qsettings_get, qsettings_set,
            record_family as _va_rf)
        priors = {}
        for key in ("onboarded", "first_run/guided_task_done"):
            try:
                priors[key] = qsettings_get(key)
            except Exception:
                priors[key] = None
        ms_prior = _va_ms._path_override
        tmp = tempfile.TemporaryDirectory(
            prefix="run29_first_task_")
        try:
            _va_ms._path_override = (
                Path(tmp.name) / "milestones.jsonl")
            _va_rf.configure(data_dir=tmp.name)
            qsettings_set("onboarded", True)
            qsettings_set("first_run/guided_task_done", False)
            self.window._first_task_sent_at = None
            self._show()
            self.window._show_home_page()
            self.app.processEvents()
            tcard = getattr(self.window, "first_task_card", None)
            self.assertIsNotNone(tcard)
            self.assertFalse(tcard.isVisible())
            self.assertFalse(
                self.window._first_task_ask_row.isVisible())
            self.window._show_chat_page()
            self.app.processEvents()
            self.window._refresh_chip_row()
            self.app.processEvents()
            texts = []
            for btn in self.window.findChildren(QPushButton):
                if (btn.objectName() == "chipSuggest"
                        and btn.isVisible()):
                    texts.append(btn.text())
            self.assertIn("Open Notepad and type my name", texts)
            _va_ms._path_override.write_text(
                json.dumps({
                    "ts": "2026-12-05T10:00:00",
                    "event": "first_task_completed",
                    "tool": "notepad",
                }) + "\n",
                encoding="utf-8")
            self.window._show_home_page()
            self.app.processEvents()
            self.window._refresh_setup_cards()
            self.app.processEvents()
            self.assertTrue(
                self.window._first_task_ask_row.isVisible())
            self.assertTrue(tcard.isVisible())
        finally:
            _va_ms._path_override = ms_prior
            try:
                _va_rf.reset_configuration()
            except Exception:
                pass
            for key, val in priors.items():
                try:
                    qsettings_set(key, val)
                except Exception:
                    pass
            tmp.cleanup()

    def test_unlock_banner_proves_session(self):
        from voice_assistant.core.gui_facade import (
            consume_owner_read_refused, mark_session_owner_unproven,
            note_owner_read_refused, session_owner_proven)
        self._show()
        mark_session_owner_unproven()
        self.assertFalse(session_owner_proven())
        note_owner_read_refused()
        self.window._chat_turn_landed()
        self.app.processEvents()
        banner = getattr(self.window, "_owner_unlock_banner", None)
        self.assertIsNotNone(banner)
        # Tap "Prove it's you".
        btn = None
        for child in banner.findChildren(type(banner)):
            pass
        from PySide6.QtWidgets import QPushButton
        for b in banner.findChildren(QPushButton):
            if "Prove" in b.text():
                btn = b
        self.assertIsNotNone(btn)
        QTest.mouseClick(btn, Qt.LeftButton)
        self.app.processEvents()
        self.assertTrue(session_owner_proven())
        self.assertFalse(consume_owner_read_refused())

    def _show(self, width=1536, height=864):
        try:
            self.window._skip_boot_sequence()
        except Exception:  # noqa: BLE001 — boot may already be skipped
            pass
        self.window.resize(width, height)
        self.window.show()
        self.app.processEvents()


class TestRun29SetupBannerLabel(WindowBase):
    """The setup banner label takes the free width, so its text
    is not clipped at the top.

    Render-found: the banner label's horizontal policy was
    Preferred, so the row gave it only its sizeHint width
    (~296 px) and the stretch took the rest — the long download
    text wrapped to 3 lines in a 44 px banner and the top line
    clipped. With Expanding, the label takes the free width and
    the text fits on one line at normal widths (two when
    squeezed), and the banner grows to the wrapped height."""

    def test_setup_banner_label_expands_horizontally(self):
        from PySide6.QtWidgets import QSizePolicy
        label = getattr(self.window, "setup_banner_label", None)
        self.assertIsNotNone(label)
        self.assertEqual(
            label.sizePolicy().horizontalPolicy(),
            QSizePolicy.Policy.Expanding)

    def test_combo_shows_a_down_arrow(self):
        # Owner: "where tf is dropdown" — the combo rendered as
        # a plain text field with no arrow, so it did not read
        # as a dropdown. The sheet now gives every QComboBox a
        # real chevron image; the file must exist and the rule
        # must be in the built sheet, or the arrow is invisible
        # again.
        import os
        from gui import style_tokens
        from gui.style_sheet import PREMIUM_STYLE
        self.assertTrue(os.path.exists(style_tokens.COMBO_ARROW))
        self.assertIn("combo_arrow_down.svg", PREMIUM_STYLE)
        self.assertIn("QComboBox::down-arrow", PREMIUM_STYLE)


class TestRun29EmptyStateSentence(unittest.TestCase):
    """The empty-state sentence shows in full, not clipped.

    Owner (Devices): "hell no it isn't [fixed]". The hub card
    showed only "A hub is a Home Assistant instance on your
    network." and lost "Set one up to see your rooms and
    devices." Cause: the sentence label was added to the layout
    with AlignCenter, which pins it to its sizeHint width
    (~176 px) — the text wrapped to 5 lines in a label only
    96 px tall, so the last lines clipped. The headline wrapped
    too ("No home hub connected" / "yet."). Fix: headline and
    sentence expand to the state's full 360 px and the sentence
    is added without the centring alignment (its own text
    alignment is already centred)."""

    def test_hub_sentence_fits_in_full(self):
        from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout
        from gui.design_system.empty import EmptyState
        app = QApplication.instance() or QApplication([])
        w = QWidget()
        QVBoxLayout(w).addWidget(EmptyState(
            sentence="No home hub connected yet.",
            suggested_task="A hub is a Home Assistant instance on "
                           "your network. Set one up to see your "
                           "rooms and devices.",
            action_label="Set up a hub"))
        w.resize(800, 600)
        w.show()
        app.processEvents()
        es = w.findChild(EmptyState)
        self.assertIsNotNone(es)
        s = es._sentence
        h = es._headline
        # Headline fits on one line at the full width.
        self.assertEqual(h.geometry().width(), 360)
        self.assertLessEqual(h.geometry().height(), 32)
        # Sentence takes the full width and is tall enough for
        # its wrapped text — no clipping.
        self.assertEqual(s.geometry().width(), 360)
        self.assertGreaterEqual(
            s.geometry().height(), s.heightForWidth(360))
        w.close()


class TestRun29ConnectGateMessage(unittest.TestCase):
    """Connect opens Settings with a named provider, not garble.

    The owner: signed in with Google, clicks Connect, the app
    opens Settings instead of connecting. Root cause: his cloud
    provider is DeepSeek (no DeepSeek key), so the connect gate
    refuses — correctly — but the gate's message used a hardcoded
    {"groq", "gemini"} map and read "cloud" for every other
    provider, so he saw "Add your cloud key to use the cloud
    cloud brain" and had no idea DeepSeek was selected. The
    gate now names the provider from the provider table
    (DeepSeek), and the caption already says to switch back to
    Gemini or add the key."""

    def test_deepseek_gate_names_deepseek_not_cloud(self):
        from core.config import config
        from core.provider_identity import text_provider_row
        # The provider the owner has selected.
        self.assertEqual(
            text_provider_row("deepseek").get("display"), "DeepSeek")
        # With DeepSeek selected and no DeepSeek key, the gate
        # trips (this is the refusal the owner hit).
        prev_engine = getattr(config, "brain_engine", "gemini")
        prev_provider = getattr(config, "cloud_provider", "gemini")
        try:
            config.brain_engine = "gemini"
            config.cloud_provider = "deepseek"
            self.assertEqual(config.selected_provider(), "deepseek")
            self.assertFalse(config.selected_provider_key_present())
            msg = config.missing_provider_key_message()
            self.assertIn("DeepSeek", msg)
            self.assertIn("Gemini", msg)
        finally:
            config.brain_engine = prev_engine
            config.cloud_provider = prev_provider

    def test_gemini_signin_passes_the_gate(self):
        # The other half: when the provider IS Gemini and the
        # Google sign-in is live, the gate passes — the sign-in
        # IS the credential, no key needed.
        from unittest import mock
        from core.config import config
        prev_engine = getattr(config, "brain_engine", "gemini")
        prev_provider = getattr(config, "cloud_provider", "gemini")
        try:
            config.brain_engine = "gemini"
            config.cloud_provider = "gemini"
            self.assertEqual(config.selected_provider(), "gemini")
            with mock.patch(
                    "core.gemini_oauth.is_signed_in",
                    return_value=True):
                self.assertTrue(config.selected_provider_key_present())
        finally:
            config.brain_engine = prev_engine
            config.cloud_provider = prev_provider


@unittest.skipUnless(_QT, "Qt unavailable")
class TestRun29HomeOnlyFinishSetup(WindowBase):
    """Home's only setup surface is "Finish setting up".

    The owner said it twice: only keep "Finish setting up", and
    move "Try your first task" to the Chat panel. What he was
    seeing on Home was three setup surfaces at once — the top
    download banner, the "Connect my browser" strip, and the
    "Finish setting up" card — plus the first-task chip in the
    Home chat dock (the dock IS the chat panel, so "moved to
    Chat" still showed on Home). And two download indicators:
    the banner and the Home download card. Now: the banner hides
    on Home (download status leads the "Finish setting up" list),
    the browser strip offers nothing, the download card stays
    hidden, and the first-task chip only exists on the Chat page.
    """

    def _show(self, width=1536, height=864):
        try:
            self.window._skip_boot_sequence()
        except Exception:  # noqa: BLE001 — boot may already be skipped
            pass
        self.window.resize(width, height)
        self.window.show()
        self.app.processEvents()

    def _chip_texts(self):
        from PySide6.QtWidgets import QPushButton
        texts = []
        for btn in self.window.findChildren(QPushButton):
            if btn.objectName() == "chipSuggest" and btn.isVisible():
                texts.append(btn.text())
        return texts

    def test_first_task_chip_absent_on_home_dock(self):
        self._show()
        self.window._show_home_page()
        self.app.processEvents()
        self.window._refresh_chip_row()
        self.app.processEvents()
        self.assertNotIn("Open Notepad and type my name",
                         self._chip_texts())

    def test_first_task_chip_present_on_chat_page(self):
        self._show()
        self.window._show_chat_page()
        self.app.processEvents()
        self.window._refresh_chip_row()
        self.app.processEvents()
        self.assertIn("Open Notepad and type my name",
                      self._chip_texts())

    def test_setup_banner_hidden_on_home(self):
        from unittest import mock
        self._show()
        self.window._show_home_page()
        self.app.processEvents()
        banner = getattr(self.window, "setup_banner", None)
        self.assertIsNotNone(banner)
        progress = {
            "complete": False,
            "current_stage": "ears",
            "stages": [{"stage": "ears", "done_bytes": 10,
                        "total_bytes": None, "pct": 0}],
            "overall_total_bytes": 325_500_000,
            "overall_done_bytes": 0,
            "overall_pct": 0,
            "state": "downloading",
        }
        fake_assets = mock.Mock()
        fake_assets.pack_progress.return_value = progress
        with mock.patch(
                "voice_assistant.core.gui_facade.local_assets",
                fake_assets):
            self.window._refresh_setup_banner()
            self.app.processEvents()
            self.assertFalse(banner.isVisible())

    def test_home_download_card_stays_hidden(self):
        self._show()
        self.window._show_home_page()
        self.app.processEvents()
        self.window._brain_engine = lambda: "gemini"
        self.window._local_pack_wanted = lambda: False
        self.window._refresh_home_download_card()
        self.app.processEvents()
        card = getattr(self.window, "home_download_card", None)
        self.assertIsNotNone(card)
        self.assertFalse(card.isVisible())

    def test_browser_strip_offers_no_connect(self):
        self._show()
        self.window._show_home_page()
        self.app.processEvents()
        self.window._refresh_settings_voice_strip()
        self.app.processEvents()
        strip = getattr(self.window, "settings_voice_strip", None)
        self.assertIsNotNone(strip)
        if strip.isVisible():
            label = getattr(self.window,
                            "settings_voice_strip_label", None)
            self.assertIsNotNone(label)
            self.assertNotIn("Connect my browser", label.text())


class TestBundledKokoro(unittest.TestCase):
    """First-impression plan Phase 1: the voice rides in the installer.

    Kokoro (the voice that speaks) is staged into assets/voices/kokoro/
    and bundled into the frozen app, so a first-time user hears her
    speak on first launch instead of waiting for a download. The
    resolver already prefers a bundled copy when it clears the
    readiness floor; these tests prove that preference holds, and
    that the build gate (check_lite_pack --kokoro-only) passes on
    the real staged files.
    """

    def _make_bundled(self, model_size, voices_size):
        import tempfile
        tmp = tempfile.mkdtemp()
        kokoro = Path(tmp) / "assets" / "voices" / "kokoro"
        kokoro.mkdir(parents=True)
        model = kokoro / "kokoro-v1.0.onnx"
        voices = kokoro / "voices-v1.0.bin"
        model.write_bytes(b"\0" * model_size)
        voices.write_bytes(b"\0" * voices_size)
        return tmp, kokoro

    def test_bundled_kokoro_wins_over_download(self):
        """A bundled copy above the floors is what kokoro_paths uses."""
        from core.voice import local_assets_kokoro as _k
        tmp, kokoro = self._make_bundled(2_000_000, 200_000)
        assets = Path(tmp) / "assets"
        # _bundled_child lives in local_assets_model and reads
        # bundled_assets_dir() there — that is the seam to patch.
        import core.voice.local_assets_model as _m
        with mock.patch.object(
                _m, "bundled_assets_dir", return_value=assets):
            model, voices = _k.kokoro_paths()
            self.assertEqual(model, kokoro / "kokoro-v1.0.onnx")
            self.assertEqual(voices, kokoro / "voices-v1.0.bin")
            self.assertTrue(_k.kokoro_ready())

    def test_short_bundled_kokoro_falls_back_to_download(self):
        """A bundled copy below the floor does NOT win — it downloads."""
        from core.voice import local_assets_kokoro as _k
        tmp, kokoro = self._make_bundled(100, 100)
        assets = Path(tmp) / "assets"
        import core.voice.local_assets_model as _m
        with mock.patch.object(
                _m, "bundled_assets_dir", return_value=assets):
            model, voices = _k.kokoro_paths()
            self.assertNotEqual(model, kokoro / "kokoro-v1.0.onnx")
            self.assertNotEqual(voices, kokoro / "voices-v1.0.bin")
            self.assertFalse(_k.kokoro_ready())

    def test_kokoro_gate_passes_on_real_staged_files(self):
        """The build gate passes on the real Kokoro release files."""
        import subprocess
        import sys
        staged = Path(__file__).resolve().parent.parent / "assets"
        # The gate reads the staged files from the repo assets dir;
        # on this machine they are not staged, so point it at the
        # downloaded release files when present, else skip.
        release = Path.home() / "workspace" / "test-assets"
        if not (release / "voices" / "kokoro" / "kokoro-v1.0.onnx").is_file():
            self.skipTest("Kokoro release files not downloaded here")
        result = subprocess.run(
            [sys.executable, "installer/check_lite_pack.py",
             "--kokoro-only", "--require", "--verify-sha",
             "--assets-dir", str(release)],
            cwd=str(Path(__file__).resolve().parent.parent),
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("SHA-256 matches the pinned release", result.stdout)


if __name__ == "__main__":
    unittest.main()
