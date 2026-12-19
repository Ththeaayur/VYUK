"""MainWindow chat mixin: navigation (GUI split #9, move only).

Page transitions, show, theme/chips/hero. Bodies moved verbatim from
gui/window_chat.py; behaviour is unchanged.
"""

from PySide6.QtCore import QParallelAnimationGroup, QPropertyAnimation, QSize
from PySide6.QtWidgets import QGraphicsOpacityEffect, QPushButton

from .icons import make_icon, make_icon_filled
from .motion import DURATION_PAGE_MS, DURATION_WINDOW_FADE_MS, EASE_PANEL
from .style_tokens import BG, TEXT_MUTED, WHITE
from .visualizer import THEMES
from .window_widgets import CommandPalette, ShortcutsSheet, _SlideOffset
from .window_widgets_bubble import _repolish
from .window_widgets_chatbits import _painted_icon


class ChatNavMixin:
    def _snap_page_transition(self):
        """Force any in-flight page transition to its final state.

        Stops the animation group, removes the opacity effect and
        restores the page's exact layout position. Idempotent — the
        watchdog, rapid re-switches and the finished handler all
        funnel through here, so a page can never be left
        half-transparent or offset.
        """
        try:
            if getattr(self, "_page_watchdog", None) is not None:
                self._page_watchdog.stop()
        except Exception:  # noqa: BLE001
            pass
        anim = getattr(self, "_page_anim", None)
        if anim is not None:
            self._page_anim = None
            try:
                anim.stop()
            except Exception:  # noqa: BLE001
                pass
            try:
                anim.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        slide = getattr(self, "_page_slide", None)
        if slide is not None:
            self._page_slide = None
            try:
                slide.snap()
            except Exception:  # noqa: BLE001
                pass
            try:
                slide.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        page = getattr(self, "_page_anim_page", None)
        if page is not None:
            try:
                page.setGraphicsEffect(None)
            except Exception:  # noqa: BLE001
                pass
            self._page_anim_page = None
    def _start_page_transition(self, page, direction: int = 0):
        """Fade + slide for the incoming page (~220 ms).

        Visual only: ``_show_page`` has already switched the stack
        synchronously, so callers and harnesses see the new page
        immediately. Any previous transition is snapped to final
        first — rapid switches never stack animations. v5.16:
        ``direction`` (+1/-1) slides the page in from the side you
        navigated toward, with a whisper of the original rise; 0
        keeps the pure original rise.
        """
        self._snap_page_transition()
        if page is None or not self._animate_enabled():
            return
        try:
            effect = QGraphicsOpacityEffect(page)
            effect.setOpacity(0.0)
            page.setGraphicsEffect(effect)
            fade = QPropertyAnimation(effect, b"opacity", self)
            fade.setDuration(DURATION_PAGE_MS)
            fade.setStartValue(0.0)
            fade.setEndValue(1.0)
            fade.setEasingCurve(EASE_PANEL)
            if direction:
                slide = _SlideOffset(page, self, dx=float(direction), dy=0.25)
                start = 16.0
            else:
                slide = _SlideOffset(page, self)
                start = 10.0
            slide._set_offset(start)
            rise = QPropertyAnimation(slide, b"offset", self)
            rise.setDuration(DURATION_PAGE_MS)
            rise.setStartValue(start)
            rise.setEndValue(0.0)
            rise.setEasingCurve(EASE_PANEL)
            group = QParallelAnimationGroup(self)
            group.addAnimation(fade)
            group.addAnimation(rise)
            group.finished.connect(self._snap_page_transition)
            self._page_anim = group
            self._page_slide = slide
            self._page_anim_page = page
            # Watchdog: if the group never finishes (interrupted
            # event loop, offscreen teardown), snap to final state
            # shortly after the animation should have ended.
            self._page_watchdog.start(420)
            group.start()
        except Exception:  # noqa: BLE001
            self._snap_page_transition()
    def _show_page(self, index: int):
        # UI P6: chat mode is a property of stack 0 only, owned
        # by _show_chat_page / _show_home_page (below). A plain
        # _show_page(0) — the palette's "Go to Home", internal
        # callers — lands on Home with the stage, so it clears
        # chat mode; navigating away leaves the mode alone.
        # NOTE: the signature stays (index) — the HUD mixin's
        # _show_page wrapper (window_home_hud.py, P2-owned)
        # calls super()._show_page(index) and does NOT forward
        # extra arguments, so a _chat parameter here would raise
        # TypeError on every Chat navigation (proven by probe:
        # HomeHudMixin._show_page() got an unexpected keyword
        # argument '_chat', swallowed by _show_chat_page).
        if index == 0:
            self._chat_mode = False
        self.pages.setCurrentIndex(index)
        # UI P6: the checked button follows the owning primary,
        # not the stack index — a grouped page highlights its
        # primary (Calendar -> Activity, Contacts -> Memory),
        # and stack 0 highlights Chat in chat mode. The old
        # _nav_page_indices mapping is retired for this (it
        # survives only as the badge lookup in
        # gui/sidebar_badges.py).
        _nav_button_for_page = getattr(
            self, "_nav_button_for_page", None)
        if callable(_nav_button_for_page):
            _primary = _nav_button_for_page(index)
            for i, btn in enumerate(self.nav_buttons):
                btn.setChecked(_primary is not None and i == _primary)
        else:  # bare mixin in tests: identity mapping, as before
            _pages = getattr(self, "_nav_page_indices", None)
            for i, btn in enumerate(self.nav_buttons):
                _page = _pages[i] if _pages and i < len(_pages) else i
                btn.setChecked(_page == index)
        self._refresh_nav_icons(index)
        # UI Phase 5: fifteen buttons overflow the sidebar at
        # short heights — the checked button must be fully
        # visible, not half-cut below the fold (the scroll area
        # never scrolls on its own; the D5 scroll only moves
        # when the user drags it). A no-op when the button is
        # already fully visible; navigation never breaks on it.
        try:
            _scroll = getattr(self, "_sidebar_scroll", None)
            _checked = next(
                (b for b in self.nav_buttons if b.isChecked()), None)
            if _scroll is not None and _checked is not None:
                _scroll.ensureWidgetVisible(_checked)
        except Exception:  # noqa: BLE001 — navigation never breaks
            pass
        # Chat UI (2026-11-16): the composer's draft comes back
        # when the chat page is shown — a half-typed message
        # survives a page switch or a restart.
        if index == 0:
            try:
                self._chat_restore_composer_draft()
            except Exception:  # noqa: BLE001
                pass
        # Keep the offline-pack storage readout honest each time a page opens
        # (no-op until the Brain card has been built; cheap stat calls).
        # A-18: guarded like everything else in this method — a
        # failing refresh must not break navigation.
        try:
            self._refresh_pack_storage()
        except Exception:  # noqa: BLE001 — navigation never breaks
            pass
        # Same for the Your-world connection state (cheap local check).
        try:
            self._refresh_world_status()
        except Exception:  # noqa: BLE001 — navigation never breaks
            pass
        # Same for the Browser-control state (cheap local check).
        try:
            self._refresh_browser_enable_status()
        except Exception:  # noqa: BLE001 — navigation never breaks
            pass
        # UI Phase 2 (D-P2-12): the sidebar badges refresh on
        # every page show — Activity from the shared pending
        # count, Inbox from the cached unread count. No network
        # read from the sidebar; a failed read hides that badge.
        try:
            self._refresh_sidebar_badges()
        except Exception:  # noqa: BLE001 — badges never
            pass  # break navigation.
        if index == 1:
            # Activity page: rebuild the scheduled-routines rows
            # too (they live in the Scheduled tab since S1).
            self._refresh_routines()
            # v5.49 (programme item 32): and the Plans rows.
            self._refresh_plans()
            # S1: and the In progress / History task tabs.
            self._refresh_activity_tabs()
            # UI Phase 2: the Activity refresh may have resolved
            # an approval — re-read the badge now that the page
            # count changed (the _show_page refresh above ran
            # before this refresh).
            try:
                self._refresh_sidebar_badges()
            except Exception:  # noqa: BLE001 — badges never
                pass  # break navigation.
        if index == 2:
            # Memory page: rebuild the learned-fact rows — and having
            # seen them, nothing on the page counts as New next time.
            self._refresh_learned_facts(mark_seen=True)
            # And the header count + hand-saved list: they are set
            # only by _refresh_memories, which nothing on the show
            # path called — so a fact learned since the window was
            # built left the header on its build-time "0 facts
            # remembered" while the card above already listed it.
            self._refresh_memories()
            # Facts learned in conversation since the page was last
            # open appear in the web too (hash-gated, so a no-change
            # visit costs nothing).
            self._refresh_memory_web()
        if index == 3:
            # UI Phase 2: Skills page — rebuild the Centre
            # (count line, catalogue rows, Pinned section) from
            # the live registry, preserving the open view, the
            # filter text and the scroll position (Phase 1 H-12
            # pattern); the galaxy rebuilds lazily as before.
            try:
                self._refresh_skills_page()
            except Exception:  # noqa: BLE001
                pass
        if index == 4:
            # UI Phase 4 (D-P4-08, R-P4-E + D-P4-31/33): the
            # Settings page re-syncs its appearance controls
            # (theme, font, HUD, Pulse cadence mirror) and its
            # card value/effect lines each time it opens, so a
            # change made elsewhere never shows stale.
            try:
                self._sync_appearance_controls()
            except Exception:  # noqa: BLE001
                pass
            try:
                self._refresh_settings_card_values()
            except Exception:  # noqa: BLE001
                pass
            try:
                self._refresh_brain_truth()
            except Exception:  # noqa: BLE001
                pass
            try:
                self._refresh_settings_on_open()
            except Exception:
                pass
        if index == 7:
            # v5.57 (redo): Doctor page — first visit runs the
            # checks; later visits show the last result until
            # Run again is pressed (idempotent).
            doctor_page = getattr(self, "doctor_page", None)
            if doctor_page is not None:
                doctor_page.ensure_initial_run()
        if index == 8:
            # Stage 0 features batch 1 (Group D): Calendar view —
            # re-read the month + next 7 days each time it opens.
            try:
                self._refresh_calendar_page()
            except Exception:  # noqa: BLE001
                pass
        if index == 9:
            # Stage 0 features batch 1 (Group D): Inbox view —
            # re-read the newest mail each time it opens.
            try:
                self._refresh_inbox_page()
            except Exception:  # noqa: BLE001
                pass
            # UI Phase 2: the Inbox refresh cached a fresh unread
            # count — re-read the badge now that it changed (the
            # _show_page refresh above ran before this refresh).
            try:
                self._refresh_sidebar_badges()
            except Exception:  # noqa: BLE001 — badges never
                pass  # break navigation.
        if index == 10:
            # Stage 0 features batch 1 (Group D): Contacts list —
            # re-read the contact cards each time it opens.
            try:
                self._refresh_contacts_page()
            except Exception:  # noqa: BLE001
                pass
        if index == 11:
            # Stage 0 features batch 1 (Group D): Call history —
            # re-read the call ledger each time it opens.
            try:
                self._refresh_calls_page()
            except Exception:  # noqa: BLE001
                pass
        if index == 12:
            # UI Phase 5: Notes — re-read the note list each time
            # it opens (the list is the store; no cache).
            try:
                self._refresh_notes_page()
            except Exception:  # noqa: BLE001
                pass
        if index == 13:
            # UI Phase 5: Finance — re-read every local money store
            # each time it opens.
            try:
                self._refresh_finance_page()
            except Exception:  # noqa: BLE001
                pass
        if index == 14:
            # UI Phase 5: Devices — re-read the hub each time it
            # opens (live health() + areas/devices/states; no timer).
            try:
                self._refresh_devices_page()
            except Exception:  # noqa: BLE001
                pass
        if index == 0:
            # v5.57 (redo): home — refresh the voice chip (the
            # combos exist by now) and the day briefing card.
            try:
                self._ensure_voice_chip_wiring()
            except Exception:  # noqa: BLE001
                pass
            try:
                self._refresh_briefing_card()
            except Exception:  # noqa: BLE001
                pass
            # Round-3 wizard expansion: and the two conditional
            # Home cards (finish-setup / self-test fix-it) — a
            # fault cleared in Diagnostics hides its card the
            # moment Home shows again.
            try:
                self._refresh_setup_cards()
            except Exception:  # noqa: BLE001
                pass
            # UI Phase 1: and the whole Home HUD (all surfaces from
            # live reads — greeting, weather, alerts, attention,
            # Now Doing, vitals, banner, previews, pills).
            try:
                if hasattr(self, "_refresh_home"):
                    self._refresh_home()
            except Exception:  # noqa: BLE001
                pass
        # Premium Wave 2 + SENSES v5.16: incoming page fades/slides in
        # (~220 ms, ease-out), sliding from the direction of travel —
        # visual only, the switch above is synchronous.
        prev = getattr(self, "_page_index", index)
        self._page_index = index
        try:
            self._start_page_transition(
                self.pages.widget(index),
                direction=1 if index >= prev else -1)
        except Exception:  # noqa: BLE001
            pass
    def _show_chat_page(self):
        """UI P6 (D-NAV): the Chat primary — the conversation on
        Home (stack 0) with the composer focused. No new stack
        page: the HUD chat pin fixes the docked chat width on
        every resize, so a stage-hidden full-width Chat needs a
        HUD-pin exemption (P2-owned window_home_hud.py, out of
        P6 scope; P9 follow-up). The button, the checked state
        and the Ctrl+K row are real now; the width is the
        follow-up, not a silent gap.

        Chat mode is set AFTER _show_page(0): the plain show
        clears the mode (see _show_page), and the checked state
        is re-applied here, since _show_page checked Home.
        """
        try:
            self._show_page(0)
        except Exception:  # noqa: BLE001 — navigation never breaks
            return
        try:
            self._chat_mode = True
            for i, btn in enumerate(getattr(self, "nav_buttons", [])):
                btn.setChecked(i == 1)
            self._refresh_nav_icons(0)
        except Exception:  # noqa: BLE001 — checked state is a nicety
            pass
        try:
            # The first-task chip is Chat-page-only: the chip row
            # is rebuilt on entering Chat so the offer appears here
            # (it is hidden while the panel is docked on Home).
            _chips = getattr(self, "_refresh_chip_row", None)
            if callable(_chips):
                _chips()
        except Exception:  # noqa: BLE001 — chips are a nicety
            pass
        try:
            # P9 (HUD-pin exemption): entering Chat mode hides
            # the stage — re-run the pin now so the chat takes
            # the full split instead of waiting for a resize.
            _fix = getattr(self, "_fix_chat_width", None)
            if callable(_fix):
                _fix()
        except Exception:  # noqa: BLE001 — the pin is a nicety
            pass
        try:
            composer = getattr(self, "input_cmd", None)
            if composer is not None:
                composer.setFocus()
        except Exception:  # noqa: BLE001 — focus is a nicety
            pass

    def _show_home_page(self):
        """UI P6: the Home primary — stack 0 with the stage,
        clearing chat mode (see _show_page)."""
        try:
            self._show_page(0)
        except Exception:  # noqa: BLE001 — navigation never breaks
            pass
        try:
            # The first-task chip is Chat-page-only: the chip row
            # is rebuilt on leaving Chat so the offer leaves the
            # Home dock with it.
            _chips = getattr(self, "_refresh_chip_row", None)
            if callable(_chips):
                _chips()
        except Exception:  # noqa: BLE001 — chips are a nicety
            pass
        try:
            # P9 (HUD-pin exemption): leaving Chat mode shows
            # the stage again — re-run the pin now so Home
            # restores its §5 widths instead of waiting for a
            # resize.
            _fix = getattr(self, "_fix_chat_width", None)
            if callable(_fix):
                _fix()
        except Exception:  # noqa: BLE001 — the pin is a nicety
            pass

    def _chat_conversation_days(self, limit: int = 10):
        """UI P6: conversation days for the Ctrl+K palette — the
        same grouping _chat_open_conversations derives (last 500
        rows, grouped on the local calendar date, titled by the
        day's first user question), as plain dicts with keys
        label/title/count/rows, newest first, capped at `limit`
        days. No dialog, no store write — the palette opens a
        day through _chat_open_history_day. Never raises: an
        unreadable store is zero days, never a broken palette."""
        try:
            import datetime

            from voice_assistant.core.gui_facade import memory_store

            rows = memory_store.get_recent_history(500)
        except Exception:  # noqa: BLE001
            return []
        if not rows:
            return []
        by_day = {}
        for entry in rows or []:
            try:
                day = self._history_entry_date(entry)
            except Exception:  # noqa: BLE001 — a bad row is skipped
                day = None
            if day is None:
                continue
            by_day.setdefault(day, []).append(entry)
        days = []
        for day in sorted(by_day, reverse=True):
            entries = by_day[day]
            title = ""
            for entry in entries:
                if str(entry.get("role") or "") == "user":
                    title = str(entry.get("content") or "").strip()
                    if title:
                        break
            if not title:
                first = str(entries[0].get("content") or "").strip()
                title = first.split("\n")[0] if first else ""
            if len(title) > 40:
                title = title[:37] + "…"
            today = datetime.date.today()
            if day == today:
                label = "Today"
            elif day == today - datetime.timedelta(days=1):
                label = "Yesterday"
            else:
                label = day.strftime("%a %d %b")
            days.append({"label": label, "title": title,
                         "count": len(entries), "rows": entries,
                         "key": day.isoformat()})
            if len(days) >= max(0, int(limit)):
                break
        return days

    # ------------------------------------------------------------ Phase 3
    def showEvent(self, event):  # noqa: N802 (Qt naming)
        super().showEvent(event)
        # Launch fade-in: opacity 0 -> 1 over ~450 ms, once, guarded.
        if getattr(self, "_fade_started", False):
            return
        self._fade_started = True
        # v5.57 (redo): pin the chat at the frozen 400 px on first
        # show (the layout has run by now, so the splitter width
        # is final; the fade masks the one-frame adjustment).
        # Clear any pre-resize store a show-time resizeEvent left
        # behind, or its pending guard would undo this pin.
        try:
            self._fix_chat_width(first=True)
            self._chat_width_before_resize = None
        except Exception:  # noqa: BLE001 — the pin is a nicety
            pass
        # UX-safe batch: Motion Off skips the launch fade entirely
        # (same _animate_enabled() the page transitions consult).
        # The chat-width pin above still runs; only the animation
        # is skipped, and the final state is set immediately.
        if not self._animate_enabled():
            try:
                self.setWindowOpacity(1.0)
            except Exception:  # noqa: BLE001
                pass
            return
        try:
            self.setWindowOpacity(0.0)
            anim = QPropertyAnimation(self, b"windowOpacity", self)
            anim.setDuration(DURATION_WINDOW_FADE_MS)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.setEasingCurve(EASE_PANEL)
            anim.finished.connect(lambda: self.setWindowOpacity(1.0))
            anim.start()
            self._fade_anim = anim
        except Exception:  # noqa: BLE001
            try:
                self.setWindowOpacity(1.0)
            except Exception:  # noqa: BLE001
                pass
    def _show_command_palette(self):
        try:
            if self._palette is None:
                self._palette = CommandPalette(self)
            self._palette.open_centered()
        except Exception:  # noqa: BLE001
            pass

    def _open_palette_with(self, query: str):
        """UI Phase 5: open the command palette with a query
        already typed (the Finance calculator launchers). The
        palette rebuilds its commands and CLEARS the input on
        open_centered(), so the query is set AFTER the open."""
        try:
            if self._palette is None:
                self._palette = CommandPalette(self)
            self._palette.open_centered()
            input_widget = getattr(self._palette, "input", None)
            if input_widget is not None:
                input_widget.setText(query or "")
        except Exception:  # noqa: BLE001
            pass

    def _show_shortcuts_sheet(self):
        """v5.57 (redo, A9.2): the "?" sheet — cached like the
        palette, centred over the window on every open."""
        try:
            if getattr(self, "_shortcuts_sheet", None) is None:
                self._shortcuts_sheet = ShortcutsSheet(self)
            self._shortcuts_sheet.open_centered()
        except Exception:  # noqa: BLE001
            pass
    def _cycle_theme(self):
        try:
            names = list(THEMES.keys())
            current = getattr(self.visualizer, "theme_name", names[0])
            nxt = names[(names.index(current) + 1) % len(names)] \
                if current in names else names[0]
            self._on_theme_selected(nxt)
        except Exception:  # noqa: BLE001
            pass
    def _refresh_chip_row(self):
        """Rebuild the contextual chip row for the current chat
        state (Phase 2, chatbox #18).

        Chat UI (2026-11-16): while a reply streams the row is
        NOT rebuilt (move 15 — the transcript is the only thing
        that moves); and the empty chat teaches with exactly
        three starters (move 14), not seven — three things to
        try, not a menu to read."""
        # The quiet rule: a streaming reply freezes the chips.
        if getattr(self, "_chat_quiet_streaming", False):
            return
        empty = getattr(self, "chat_empty_state", None)
        if empty is not None:
            try:
                empty.setVisible(
                    not getattr(self, "_chat_has_messages", False))
            except Exception:
                pass
        layout = getattr(self, "_chip_layout", None)
        if layout is None:
            return
        while layout.count():
            item = layout.takeAt(0)
            wdg = item.widget()
            if wdg is not None:
                # Hide now: leaving a layout does not hide a
                # widget, and deleteLater alone would leave the
                # old chips painted until the event loop collects
                # them.
                wdg.setVisible(False)
                wdg.deleteLater()
        layout.addStretch()
        if getattr(self, "_chat_has_messages", False):
            items = [
                ("What can you do?", None,
                 lambda: self._on_suggestion_clicked(
                     "What can you do?")),
                ("What's on my screen?", None,
                 lambda: self._on_suggestion_clicked(
                     "What's on my screen?")),
                ("Take a screenshot", None,
                 lambda: self._on_quick_action("Take a screenshot")),
                ("Remind me in 10 min", None,
                 lambda: self._on_suggestion_clicked(
                     "Remind me in 10 min")),
            ]
        else:
            # P3 (§4.2): the three starters carry bundled icons —
            # spark for capabilities, clock for a reminder, search
            # for a screen question. Follow-ups stay text-only.
            items = [
                ("What can you do?", "spark",
                 lambda: self._on_suggestion_clicked(
                     "What can you do?")),
                ("Remind me in 10 min", "clock",
                 lambda: self._on_suggestion_clicked(
                     "Remind me in 10 min")),
                ("What's on my screen?", "search",
                 lambda: self._on_suggestion_clicked(
                     "What's on my screen?")),
            ]
            # The guided first task lives here now, not on Home —
            # it is a chat offer ("Open Notepad and type my name"),
            # so a first-run user meets it in the chat, where the
            # command runs. Shown only while the guided task is
            # undone; once done it leaves the starters alone. Chat page
            # only: the same chip row is docked on Home, and showing the
            # offer there puts it back on Home. _chat_mode is True on the
            # Chat page, False when the panel is docked on Home.
            _offer_visible = True
            try:
                from voice_assistant.core.gui_facade import (
                    first_run_feedback as _frf)
                from voice_assistant.core.gui_facade import (
                    qsettings_get as _qt_get,
                    qsettings_set as _qt_set)
                _task_done = bool(
                    _qt_get("first_run/guided_task_done"))
                _offer_visible = _frf.guided_offer_visible(
                    _qt_get, _qt_set)
            except Exception:  # noqa: BLE001 — unreadable: offer it
                _task_done = False
                _offer_visible = True
            if (not _task_done and _offer_visible
                    and getattr(self, "_chat_mode", False)):
                items.insert(0, (
                    "Open Notepad and type my name", "spark",
                    lambda: self._on_suggestion_clicked(
                        "Open Notepad and type my name")))
        for label, icon, fn in items:
            chip = QPushButton(label)
            chip.setObjectName("chipSuggest")
            if icon is not None:
                chip.setIcon(make_icon(icon, TEXT_MUTED, 16))
                chip.setIconSize(QSize(16, 16))
            chip.clicked.connect(lambda _=False, f=fn: f())
            # Round-3 fix #8 (A-UI5): the strip slides on the
            # wheel — the filter must sit on each chip as well as
            # the viewport. A wheel over a button never leaves
            # the button (QWidget's default wheel handler leaves
            # the event accepted, so it never propagates to the
            # scroll area), which is exactly why the strip never
            # slid. Deleted chips uninstall themselves with it.
            _wf = getattr(self, "_chip_wheel_filter", None)
            if _wf is not None:
                chip.installEventFilter(_wf)
            layout.addWidget(chip)
        layout.addStretch()
        # Split layout: the row lives in a non-resizable scroll
        # strip (see _build_assistant_page) — keep its width at
        # its natural size after every rebuild so the chips
        # slide sideways instead of squeezing to nothing.
        # v5.52 (item 1): the one-shot sizeHint() resize that
        # used to sit here was the bug — measured before fonts
        # settled, it froze a too-narrow width and the layout
        # centre-clipped every label on scaled displays. The
        # fit now comes from _ChipRow.fit_chips(): per-chip
        # minimum widths from LIVE font metrics + the row sized
        # to the layout's true total, re-applied on every
        # rebuild and on font/style changes (changeEvent).
        try:
            self._suggest_row.fit_chips()
        except Exception:  # noqa: BLE001 — cosmetics never break chat
            pass
    def _sync_send_button(self):
        """Send becomes Stop while a turn is in flight (move 2),
        and the button is NEVER disabled (P3 §4.1): one button,
        one place, always visible — a filled danger square for
        Stop (a real painted glyph, not the bare text ■), a
        filled accent send when the composer is non-empty, an
        outline send when it is empty (an empty send shakes
        instead of doing nothing — see _chat_shake_empty_send).
        The three icons are cached on the button, so the flip
        never re-renders them; the dynamic properties
        (filled/stop) are re-polished so the QSS fills follow."""
        btn = getattr(self, "btn_send", None)
        if btn is None:
            return
        if not hasattr(btn, "_chat_send_icon"):
            btn._chat_send_icon = btn.icon()
        if not hasattr(btn, "_chat_send_filled_icon"):
            btn._chat_send_filled_icon = make_icon_filled("send", BG, 20)
        if not hasattr(btn, "_chat_stop_icon"):
            btn._chat_stop_icon = _painted_icon(
                "square-filled", WHITE, 20)
        mode = "send"
        try:
            mode = self._chat_send_mode()
        except Exception:  # noqa: BLE001 — a missing mixin reads as Send
            pass
        btn.setText("")
        btn.setIconSize(QSize(20, 20))
        if mode == "stop":
            btn.setIcon(btn._chat_stop_icon)
            btn.setProperty("stop", True)
            btn.setProperty("filled", False)
            btn.setToolTip("Stop reply")
            btn.setAccessibleName("Stop reply")
            btn.setAccessibleDescription(
                "Stop the reply in progress")
            btn.setEnabled(True)
            _repolish(btn)
            return
        # A-18: the composer may not exist yet — read it guarded.
        _input = getattr(self, "input_cmd", None)
        _text = ""
        try:
            _text = _input.toPlainText() if _input is not None else ""
        except Exception:  # noqa: BLE001 — no text reads as empty
            _text = ""
        has_text = bool(_text.strip())
        if has_text:
            btn.setIcon(btn._chat_send_filled_icon)
            btn.setProperty("filled", True)
            btn.setProperty("stop", False)
            btn.setToolTip("Send (Enter)")
            btn.setAccessibleName("Send message")
            btn.setAccessibleDescription(
                "Send the typed message")
        else:
            btn.setIcon(btn._chat_send_icon)
            btn.setProperty("filled", False)
            btn.setProperty("stop", False)
            btn.setToolTip("Type something first")
            btn.setAccessibleName("Send message")
            btn.setAccessibleDescription(
                "Type a message first, then send")
        btn.setEnabled(True)
        _repolish(btn)
    def _set_hero_collapsed(self, collapsed: bool):
        """Split layout (v5.34, Aayur 2026-10-22): RETIRED as a
        visual behaviour. The Phase-2 fold existed to give the
        transcript room; the transcript has its own side panel
        now, so the stage keeps the full hero for the whole
        conversation — orb in the centre, always. The method
        stays as the record of conversation state its callers
        (first message, clear chat) still report."""
        self._hero_collapsed = bool(collapsed)
    def _mark_chat_has_messages(self):
        was_empty = not getattr(self, "_chat_has_messages", False)
        self._chat_has_messages = True
        empty = getattr(self, "chat_empty_state", None)
        if empty is not None:
            try:
                empty.setVisible(False)
            except Exception:
                pass
        if was_empty:
            # The chip row switches from starters to follow-ups —
            # and stays visible (Phase 2, chatbox #18).
            self._refresh_chip_row()
            self._set_hero_collapsed(True)
    def _on_suggestion_clicked(self, text: str):
        if str(text or "").strip() == (
                "Open Notepad and type my name"):
            try:
                import datetime

                self._first_task_sent_at = (
                    datetime.datetime.now().astimezone().isoformat(
                        timespec="seconds"))
            except Exception:
                self._first_task_sent_at = None
        self._mark_chat_has_messages()
        try:
            self.input_cmd.setText(text)
        except Exception:  # noqa: BLE001
            pass
        self._send_typed_message()
    def _on_quick_action(self, command: str):
        # Same real path as _on_suggestion_clicked: the command goes to
        # Gemini exactly as if it were typed. Offline, _send_typed_message
        # answers with its usual "not connected yet" system line, so the
        # tap always gets honest feedback instead of failing silently.
        self._mark_chat_has_messages()
        try:
            self.input_cmd.setText(command)
        except Exception:  # noqa: BLE001
            pass
        self._send_typed_message()
