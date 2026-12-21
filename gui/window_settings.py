"""MainWindow settings mixin: the Settings page builder and
the appearance / audio-preference handlers that live with it.

v5.50 (programme item 43): split out of gui/main_window.py,
which remains as the re-export shim. Bodies moved verbatim;
behaviour is unchanged.
"""
from PySide6.QtCore import (
    QEvent,
    QObject,
    QPointF,
    QSettings,
    QSize,
    Qt,
    QTime,
    QTimer,
)
from PySide6.QtGui import (
    QColor,
    QPalette,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QAbstractScrollArea,
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)
from voice_assistant.core.gui_facade import confirm_gate
from voice_assistant.core.gui_facade import config
from voice_assistant.core.gui_facade import (
    gate_custom_accent, migrate_theme_name)
from voice_assistant.core.gui_facade import (
    LANGUAGES,
    TRANSCRIPTION_PROFILES,
)
from voice_assistant.core.gui_facade import VERSION
from .design_system.panels import HudPanel
from .design_system.switches import HudSwitch
from .icons import make_icon
from .style import (
    build_stylesheet,
    derive_theme,
    TYPE_BODY,
    TYPE_CARD_TITLE,
    # Command Deck Phase E: Settings carries no colour literals of
    # its own — every value below is a style token.
    ACCENT,
    BG,
    TEXT,
    TEXT_MUTED,
    INPUT_BG,
    INPUT_BG_FOCUS,
    LINE_SUBTLE,
    FOCUS_BORDER,
    SELECTION_BG,
    RADIUS_BTN,
)
from .style import THEMES as STYLE_THEMES
from .visualizer import (
    THEMES,
)
from .plain_error import clean_display_text
from .window_widgets import (
    SHORTCUT_ROWS,
    _KOKORO_VOICE_ROSTER,
)

from .window_settings_think import SettingsThinkMixin as _SettingsThinkMixin
from .window_settings_voice import SettingsVoiceMixin as _SettingsVoiceMixin
from .window_settings_groups import SettingsGroupsMixin as _SettingsGroupsMixin
from .window_settings_advbrain import SettingsAdvBrainMixin as _SettingsAdvBrainMixin
from .window_settings_advcards import SettingsAdvCardsMixin as _SettingsAdvCardsMixin
from .window_settings_appearance import SettingsAppearanceMixin as _SettingsAppearanceMixin
from .window_settings_privacy import SettingsPrivacyMixin as _SettingsPrivacyMixin

# Main stack page index for Settings (order in window_shell_sidebar.py).
PAGE_SETTINGS = 4


class _SettingsWheelFilter(QObject):
    """Phase 0 field fix (Settings scroll): Qt routes a wheel event to
    the widget under the cursor, and combo boxes, sliders and spin
    boxes ACCEPT it (changing their own value) instead of letting it
    reach the page scroll area — so scrolling while hovered over any
    of the Settings page's many dropdowns/sliders did nothing to the
    page and silently changed a setting. This filter, installed at
    the Settings page level on every such control in the page's
    content, forwards an unfocused control's wheel event to the page
    scroll area's viewport (same deltas, so smooth/high-resolution
    scrolling behaves identically) and swallows the original, so the
    control's value is untouched and the page scrolls. A control that
    HAS keyboard focus keeps its wheel (the user deliberately put
    focus there). Scrollable text/list controls keep their internal
    scroll first and only forward once at their scroll limit in the
    wheel's direction — otherwise a short list/text box would trap
    the wheel even when it has nothing left to scroll.
    """

    def __init__(self, scroll: QScrollArea):
        super().__init__()
        self._scroll = scroll

    def eventFilter(self, watched, event):  # noqa: N802 (Qt naming)
        if event.type() != QEvent.Type.Wheel:
            return False
        if isinstance(watched, QAbstractScrollArea):
            bar = watched.verticalScrollBar()
            dy = event.pixelDelta().y() or event.angleDelta().y()
            if dy < 0 and bar.value() < bar.maximum():
                return False
            if dy > 0 and bar.value() > bar.minimum():
                return False
        elif watched.hasFocus():
            return False
        viewport = self._scroll.viewport()
        gpos = watched.mapToGlobal(watched.rect().center())
        fwd = QWheelEvent(
            QPointF(viewport.mapFromGlobal(gpos)), gpos,
            event.pixelDelta(), event.angleDelta(), event.buttons(),
            event.modifiers(), event.phase(), event.inverted(),
            event.source())
        QApplication.sendEvent(viewport, fwd)
        return True

from .window_settings_advcards import _about_hint_text  # refactor P1 step 5 (moved verbatim)
from .window_settings_voice import _SoundsEnabledStore  # refactor P1 step 5 (moved verbatim)


# UI P6 (§4.7, §6.2): the Settings sections, in rail order, with
# the one-line description each section page carries under its
# title. Advanced is the last rail item, a first-class section —
# not a collapsed drawer. The rail icons are true Phosphor
# glyphs from the bundle (mic / lock / palette / bell / cloud /
# currency-dollar / house / sliders) — no lookalike reuse.
_SETTINGS_SECTIONS: tuple[tuple[str, str], ...] = (
    ("Voice & language",
     "Voice, wake word, microphone, and language."),
    ("Privacy & permissions",
     "Who VYUK takes orders from, and what needs your OK first."),
    ("Appearance",
     "Theme, text size, density, and motion."),
    ("Notifications",
     "What VYUK keeps an eye on — and mentions only when it matters."),
    ("Connections",
     "How VYUK thinks, your Google account, Chrome, and the home hub."),
    ("Usage & cost",
     "What VYUK spends, and what the PC spends running her."),
    ("Devices",
     "The devices on your network."),
    ("Advanced",
     "For advanced users — the local brain, diagnostics, updates, "
     "and your own keys."),
)
_SETTINGS_SECTION_ICONS = {
    "Voice & language": "mic",
    "Privacy & permissions": "lock",
    "Appearance": "palette",
    "Notifications": "bell",
    "Connections": "cloud",
    "Usage & cost": "currency-dollar",
    "Devices": "house",
    "Advanced": "sliders",
}


class SettingsMixin(_SettingsThinkMixin, _SettingsVoiceMixin, _SettingsGroupsMixin, _SettingsAdvBrainMixin, _SettingsAdvCardsMixin, _SettingsAppearanceMixin, _SettingsPrivacyMixin):

    def _settings_card(self, parent_layout: QVBoxLayout, title: str, hint: str | None = None):
        # Phase C: the card is a HudPanel (chamfer + role line);
        # the returned layout contract is unchanged.
        card = HudPanel()
        card.setObjectName("hudPanel")
        # Run #29 (settings stretch): a section page is a
        # QStackedWidget page, so the stack stretches every page
        # to the tallest page's height — a short section gets
        # thousands of px of extra height, and the section
        # layout hands it to the FIRST card (a Preferred widget
        # absorbs it). The card's labels then stretch to ~258 px
        # each and push the real controls below the viewport
        # (owner's Voice card: title + hint only, combo at
        # y=1335). Cap the card at its content height so the
        # extra space lands on the section's trailing stretch,
        # where it belongs.
        card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        layout = card.content_layout()
        t = QLabel(title)
        t.setObjectName("sectionTitle")
        layout.addWidget(t)
        if hint:
            h = QLabel(hint)
            h.setObjectName("cardHint")
            h.setWordWrap(True)
            layout.addWidget(h)
        # Settings redesign §4b: every card gets the same shape —
        # its current value in words, a line saying whether
        # voice can change it, and (Phase 4, D-P4-31) a line
        # saying when a change on it takes effect. All three
        # labels are refreshed from _refresh_settings_card_values
        # (privacy mixin); the registry supplies the voice and
        # effect lines per title, so a card never has to word
        # its own class or timing.
        value_label = QLabel("")
        value_label.setTextFormat(Qt.TextFormat.PlainText)
        value_label.setObjectName("cardHint")
        value_label.setWordWrap(True)
        value_label.setVisible(False)
        layout.addWidget(value_label)
        voice_label = QLabel("")
        voice_label.setTextFormat(Qt.TextFormat.PlainText)
        voice_label.setObjectName("cardHint")
        voice_label.setWordWrap(True)
        voice_label.setVisible(False)
        layout.addWidget(voice_label)
        effect_label = QLabel("")
        effect_label.setTextFormat(Qt.TextFormat.PlainText)
        effect_label.setObjectName("cardHint")
        effect_label.setWordWrap(True)
        effect_label.setVisible(False)
        layout.addWidget(effect_label)
        try:
            self._settings_card_value_labels[title] = value_label
            self._settings_card_voice_labels[title] = voice_label
            self._settings_card_effect_labels[title] = effect_label
        except Exception:  # noqa: BLE001 — labels still render
            pass
        parent_layout.addWidget(card)
        return layout


    def _select_settings_section(self, name):
        """UI P6: show one Settings section — rail checked state,
        header title + description, and the section's cards in
        the one shared scroll area. Unknown names keep the
        current section. The switch is a 220 ms EASE_ENTER glide
        (plan §4.7, the same transition a page switch uses) when
        the window is visible; at build time it is instant.
        Never raises."""
        try:
            sections = getattr(self, "_settings_sections", None) or {}
            if not isinstance(name, str) or name not in sections:
                return
            info = sections[name]
            self._settings_current_section = name
            for _n, _btn in (
                    getattr(self, "_settings_rail_buttons", None)
                    or {}).items():
                _btn.setChecked(_n == name)
            title_lbl = getattr(self, "_settings_section_title", None)
            if title_lbl is not None:
                title_lbl.setText(name)
            desc_lbl = getattr(self, "_settings_section_desc", None)
            if desc_lbl is not None:
                desc_lbl.setText(info.get("description") or "")
            # UI P9: the Devices section's embedded DevicesPage
            # renders on first selection (lazy — the build-time
            # search map must see only the card, not the page's
            # room titles). Re-render on every selection: the
            # hub state may have changed while Settings was
            # elsewhere, and the page has no timer.
            if name == "Devices":
                try:
                    _dev = getattr(self, "_settings_devices_page", None)
                    if _dev is not None:
                        _dev.refresh()
                except Exception:  # noqa: BLE001 — refresh is a nicety
                    pass
            scroll = getattr(self, "settings_scroll", None)
            content = info.get("content")
            stack = getattr(self, "_settings_stack", None)
            if stack is not None and content is not None:
                stack.setCurrentWidget(content)
                self.settings_content = content
                try:
                    scroll.verticalScrollBar().setValue(0)
                except Exception:  # noqa: BLE001 — scroll is a nicety
                    pass
                try:
                    if self.isVisible():
                        self._start_page_transition(content, direction=0)
                except Exception:  # noqa: BLE001 — glide is a nicety
                    pass
        except Exception:  # noqa: BLE001 — section switch never breaks
            pass

    def _on_settings_rail_clicked(self, name):
        """A rail row: leave any active search (blocked, so the
        results view does not rebuild mid-jump) and show the
        section."""
        try:
            search = getattr(self, "settings_search", None)
            if search is not None and search.text():
                search.blockSignals(True)
                try:
                    search.clear()
                finally:
                    search.blockSignals(False)
            self._settings_searching = False
            self._select_settings_section(name)
        except Exception:  # noqa: BLE001 — rail never breaks Settings
            pass

    def _open_settings_search_result(self, title: str,
                                     section=None):
        """A search-result row: clear the search (blocked, so the
        results view does not rebuild mid-jump) and land on the
        card's section + card."""
        try:
            search = getattr(self, "settings_search", None)
            if search is not None:
                search.blockSignals(True)
                try:
                    search.clear()
                finally:
                    search.blockSignals(False)
            self._settings_searching = False
            self.show_settings_card(title, section=section)
        except Exception:  # noqa: BLE001 — a result row never breaks
            pass

    def _settings_toggle_saved(self, key, on, widget, what):
        from voice_assistant.core.gui_facade import (
            qsettings_set_noted)

        on = on is True
        if qsettings_set_noted(key, on,
                               settings=self.settings):
            return True
        if widget is not None:
            try:
                widget.blockSignals(True)
                widget.setChecked(not on)
            except Exception:
                pass
            finally:
                try:
                    widget.blockSignals(False)
                except Exception:
                    pass
        self._note_settings_feedback(
            f"Couldn't save {what} — it stays "
            f"{'off' if on else 'on'}.")
        return False

    def _note_settings_feedback(self, text: str):
        """UI settings slice: report one honest feedback line for
        a settings change that has no other visible feedback.
        Never called for controls that already report through
        their own label, button state, or live effect, and never
        for a control that drives nothing (those are surfaced as
        not-wired, not confirmed). Guarded: a missing label must
        never break a settings change."""
        try:
            label = getattr(self, "settings_feedback_label", None)
            if label is not None:
                label.setText(clean_display_text(text, limit=300))
                label.setVisible(True)
        except Exception:  # noqa: BLE001 — feedback never breaks a change
            pass

    def _on_settings_search(self, text: str):
        """UI P6: Settings search is a dedicated results view, not
        a rebuild of the page. Cards never move: the query ranks
        the card map (core/settings_search.rank_cards — best tier
        first, page order within a tier) and the results view
        lists the matches grouped by section, each row jumping
        to the section + card. Clearing the search returns to
        the section that was showing. The visible SET is the
        match set — ranking only orders the rows. No card is
        re-parented, hidden, or rebuilt on any keystroke."""
        query = clean_display_text(text, limit=120).lower()
        try:
            if not query:
                self._settings_searching = False
                # Clearing the search empties the results view
                # (rows + count + empty state) before the section
                # returns, so no stale row survives the clear.
                rows_layout = getattr(
                    self, "_settings_search_rows_layout", None)
                if rows_layout is not None:
                    while rows_layout.count():
                        item = rows_layout.takeAt(0)
                        widget = item.widget() if item is not None else None
                        if widget is not None:
                            widget.deleteLater()
                count_lbl = getattr(self, "_settings_search_count", None)
                if count_lbl is not None:
                    count_lbl.setText("")
                empty = getattr(self, "settings_search_empty", None)
                if empty is not None:
                    empty.setVisible(False)
                self._select_settings_section(
                    getattr(self, "_settings_section_before_search", None)
                    or getattr(self, "_settings_current_section", None)
                    or "Voice & language")
                return
            if not getattr(self, "_settings_searching", False):
                self._settings_section_before_search = getattr(
                    self, "_settings_current_section", None)
            self._settings_searching = True
            ranked: list[str] = []
            try:
                self._rebuild_settings_search_map()
            except Exception:
                pass
            try:
                from voice_assistant.core.gui_facade import (
                    settings_search as _ss)

                _titles = list(
                    getattr(self, "_settings_card_titles", {}) or {})
                ranked = _ss.rank_cards(
                    query, _titles,
                    getattr(self, "_settings_card_titles", {}) or {})
            except Exception:  # noqa: BLE001 — literal match stands
                ranked = []
            self._render_settings_search_results(query, ranked)
        except Exception:  # noqa: BLE001 — search never breaks Settings
            pass

    def _render_settings_search_results(self, query, ranked_titles):
        """Rebuild the results view's rows for one query (labels
        + buttons only — the cards never move). Grouped by
        section in rail order; capped at 20 rows with an honest
        +N line. When nothing matches, the empty state below
        carries the explanations instead. The section header
        above the scroll area names the search while results
        show."""
        query = clean_display_text(query, limit=120)
        if isinstance(ranked_titles, (list, tuple)):
            ranked_titles = list(dict.fromkeys(
                title for title in ranked_titles
                if isinstance(title, str) and title))
        else:
            ranked_titles = []
        try:
            rows_layout = getattr(
                self, "_settings_search_rows_layout", None)
            if rows_layout is None:
                return
            while rows_layout.count():
                item = rows_layout.takeAt(0)
                widget = item.widget() if item is not None else None
                if widget is not None:
                    widget.deleteLater()
            title_lbl = getattr(self, "_settings_section_title", None)
            if title_lbl is not None:
                title_lbl.setText("Search results")
            desc_lbl = getattr(self, "_settings_section_desc", None)
            if desc_lbl is not None:
                desc_lbl.setText(
                    f"Settings matching \u201c{query}\u201d — pick one "
                    "to jump to it.")
            for _n, _btn in (
                    getattr(self, "_settings_rail_buttons", None)
                    or {}).items():
                _btn.setChecked(False)
            sections = getattr(self, "_settings_card_sections", {}) or {}
            shown = 0
            cap = 20
            # UI P6: rows are the ranked list, flat — relevance
            # order is the established behaviour (a "battery"
            # search puts Power & network first, not whichever
            # section comes first in the rail). The section each
            # row jumps to rides in its accessible description.
            for title in ranked_titles or []:
                if shown >= cap:
                    break
                btn = QPushButton(title)
                btn.setObjectName("navBtn")
                btn.setAccessibleName(title)
                btn.setAccessibleDescription(
                    f"Open the {title} setting in "
                    f"{sections.get(title, '')}")
                btn.clicked.connect(
                    lambda _checked=False, t=title,
                    sec=sections.get(title):
                    self._open_settings_search_result(t, sec))
                rows_layout.addWidget(btn)
                shown += 1
            total = len(ranked_titles or [])
            count_lbl = getattr(self, "_settings_search_count", None)
            if count_lbl is not None:
                if total == 0:
                    count_lbl.setText(
                        f"No setting matches \u201c{query}\u201d.")
                elif total > shown:
                    count_lbl.setText(
                        f"{total} settings match \u201c{query}\u201d — "
                        f"showing {shown}, keep typing to narrow.")
                elif total == 1:
                    count_lbl.setText(
                        f"1 setting matches \u201c{query}\u201d.")
                else:
                    count_lbl.setText(
                        f"{total} settings match \u201c{query}\u201d.")
            scroll = getattr(self, "settings_scroll", None)
            results = getattr(self, "_settings_search_results", None)
            stack = getattr(self, "_settings_stack", None)
            if stack is not None and results is not None:
                stack.setCurrentWidget(results)
                self.settings_content = results
                try:
                    scroll.verticalScrollBar().setValue(0)
                except Exception:  # noqa: BLE001 — scroll is a nicety
                    pass
            self._render_settings_search_empty(query, total > 0)
        except Exception:  # noqa: BLE001 — results never break search
            pass

    def _render_settings_search_empty(self, query, any_card_visible):
        """UI rethink Build 3 (§3.4): the search empty-state.

        Shown only when a search matches NO card. The header names
        the miss; the rows are the plain-line explanations whose
        title, plain line, or "where" matches the query; the last
        line is the next step. When no explanation matches either,
        the next step says so honestly instead of showing an empty
        list. The "three most-changed cards" the plan sketches for
        this state are NOT here: the tree keeps no most-changed /
        most-used record anywhere, so there is no honest source
        for them (see the Build 3 report).
        """
        query = clean_display_text(query, limit=120)
        empty = getattr(self, "settings_search_empty", None)
        if empty is None:
            return
        rows = self.settings_search_empty_rows
        while rows.count():
            item = rows.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()
        if not query or any_card_visible:
            empty.setVisible(False)
            return
        self.settings_search_empty_line.setText(
            f"No setting matches \u201c{query}\u201d.")
        try:
            from .pf_settings_help import SETTING_EXPLANATIONS
        except Exception:  # noqa: BLE001 — no explanations, next step stands
            SETTING_EXPLANATIONS = ()
        shown = 0
        try:
            from voice_assistant.core.gui_facade import (
                settings_search as _ss_fold)
            _fold = _ss_fold.fold_search_text
        except Exception:
            _fold = lambda text: str(text or "").strip().lower()
        _query = _fold(query)
        for item in SETTING_EXPLANATIONS:
            hay = _fold(
                f"{item.title} {item.plain_line} {item.where}")
            if _query not in hay:
                continue
            row = QWidget()
            row_layout = QVBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(2)
            title = QLabel(item.title)
            title.setStyleSheet(
                f"font-size: {TYPE_CARD_TITLE}px; font-weight: 600;"
                f" color: {TEXT};")
            title.setWordWrap(True)
            row_layout.addWidget(title)
            body = QLabel(item.plain_line)
            body.setStyleSheet(
                f"font-size: {TYPE_BODY}px; color: {TEXT_MUTED};")
            body.setWordWrap(True)
            row_layout.addWidget(body)
            where = QLabel(item.where)
            where.setObjectName("smallMuted")
            where.setWordWrap(True)
            row_layout.addWidget(where)
            rows.addWidget(row)
            shown += 1
        if shown:
            self.settings_search_empty_next.setText(
                "Clear the search to see every setting.")
        else:
            self.settings_search_empty_next.setText(
                "Next step: clear the search to see every setting,"
                " or open Settings and look under Advanced.")
        empty.setVisible(True)

    def show_settings_card(self, title, *, _depth=0, section=None):
        """UI P6: jump to a card by its sectionTitle text — the
        card's section opens (and any active search clears),
        the scroll area glides to the card, and the card flashes
        so the jump lands on something visible. Matches on the
        card's first visible text row; cards that hide their
        title (the Doctor card's title sits in a hidden widget)
        match on the next row. Unknown titles are a no-op (a
        stale deeplink must not crash Settings) — and a missing
        page means the window is not built yet, so _depth stops
        recursion after one retry.
        """
        title = clean_display_text(title, limit=120)
        if not title:
            return
        if not isinstance(section, str) or not section:
            section = None
        if isinstance(_depth, bool) or not isinstance(_depth, int):
            _depth = 1
        ensure = getattr(self, "_ensure_page", None)
        if callable(ensure):
            try:
                ensure(4)
            except Exception:
                pass
        try:
            content = getattr(self, "settings_content", None)
            sections = getattr(self, "_settings_card_sections", None)
            scroll = getattr(self, "settings_scroll", None)
            if content is None or sections is None or scroll is None:
                if _depth == 0:
                    QTimer.singleShot(50, lambda: self.show_settings_card(
                        title, _depth=1))
                return
            try:
                self._show_page(4)
            except Exception:  # noqa: BLE001 — the page may already show
                pass
            if getattr(self, "_settings_searching", False):
                search = getattr(self, "settings_search", None)
                if search is not None:
                    search.blockSignals(True)
                    try:
                        search.clear()
                    finally:
                        search.blockSignals(False)
                self._settings_searching = False
            section = section or sections.get(title)
            if section is None:
                # A title may have moved since the palette or
                # Doctor snapshot — fall back to a rescan.
                for _name, _info in (
                        getattr(self, "_settings_sections", None)
                        or {}).items():
                    for _lbl in _info["content"].findChildren(
                            QLabel, "sectionTitle"):
                        if _lbl.text() == title:
                            section = _name
                            break
                    if section is not None:
                        break
            if section is not None:
                self._select_settings_section(section)
            # UI settings slice: find the card in the section now
            # showing, scroll the scroll area to it, and flash.
            content = getattr(self, "settings_content", None)
            target = None
            if content is not None:
                for _lbl in content.findChildren(QLabel, "sectionTitle"):
                    if _lbl.text() == title:
                        target = _lbl.parentWidget()
                        break
                if target is None:
                    for _lbl in content.findChildren(QLabel):
                        if _lbl.text() == title and _lbl.isVisible():
                            target = _lbl.parentWidget()
                            break
            if target is None:
                return

            def _scroll_to_card():
                try:
                    scroll.ensureWidgetVisible(target, 0, 80)
                except Exception:  # noqa: BLE001 — visibility is a nicety
                    pass

            _scroll_to_card()
            QTimer.singleShot(0, _scroll_to_card)
            try:
                target.setStyleSheet(f"border: 1px solid {ACCENT};")
                QTimer.singleShot(
                    1400, lambda: target.setStyleSheet(""))
            except Exception:  # noqa: BLE001 — flash is a nicety
                pass
        except Exception:  # noqa: BLE001 — a jump never breaks Settings
            pass

    # UI P6: _settings_search_restore_cards and
    # _settings_search_move_results are deleted with the old
    # search — the results view never re-parents a card, so
    # there is nothing to move or restore. The names stay here
    # as a comment so a grep for them finds why they are gone.

    def _build_cards_safely(self, name, builder, *layouts):
        """Run one Settings card builder; a failure degrades to
        a plain note in that section instead of taking the
        whole window down at boot."""
        try:
            builder(*layouts)
        except Exception as exc:
            print(f"[Settings] {name} cards failed to build: {exc!r}")
            try:
                label = QLabel(
                    "This part of Settings could not load. "
                    "The rest of Settings still works.")
                label.setWordWrap(True)
                layouts[0].addWidget(label)
            except Exception:
                pass

    def _rebuild_settings_search_map(self):
        sections = getattr(self, "_settings_sections", None)
        if not sections:
            return
        devices_page = getattr(self, "_settings_devices_page", None)
        texts = {}
        titles = {}
        card_sections = {}
        for name, _desc in _SETTINGS_SECTIONS:
            info = sections.get(name)
            if not info:
                continue
            content = info["content"]
            for lbl in content.findChildren(QLabel, "sectionTitle"):
                card = lbl.parentWidget()
                if card is None:
                    continue
                if devices_page is not None:
                    node = card
                    inside = False
                    while node is not None:
                        if node is devices_page:
                            inside = True
                            break
                        node = node.parentWidget()
                    if inside:
                        continue
                parts = []
                for widget in card.findChildren(QLabel):
                    parts.append(widget.text())
                for widget in card.findChildren(QPushButton):
                    parts.append(widget.text())
                for widget in card.findChildren(QComboBox):
                    for i in range(widget.count()):
                        parts.append(widget.itemText(i))
                for widget in card.findChildren(QCheckBox):
                    parts.append(widget.text())
                for widget in card.findChildren(HudSwitch):
                    parts.append(widget.text())
                for widget in card.findChildren(QLineEdit):
                    parts.append(widget.placeholderText())
                    parts.append(widget.accessibleName())
                for widget in card.findChildren(QPlainTextEdit):
                    parts.append(widget.placeholderText())
                    parts.append(widget.accessibleName())
                for widget in card.findChildren(QTimeEdit):
                    parts.append(widget.accessibleName())
                for widget in card.findChildren(QAbstractSpinBox):
                    parts.append(widget.accessibleName())
                hay = " ".join(parts).lower()
                texts[card] = hay
                prev = titles.get(lbl.text(), "")
                titles[lbl.text()] = (
                    f"{prev} {hay}".strip() if prev else hay)
                if lbl.text() not in card_sections:
                    card_sections[lbl.text()] = name
        if not titles:
            return
        self._settings_card_texts = texts
        self._settings_card_titles = titles
        self._settings_card_sections = card_sections

    def _build_settings_page(self) -> QWidget:
        # UI P6 (§4.7, §6.2): Settings is eight sections behind a
        # left rail, one section per page — the ~40 cards on one
        # endless scroll are grouped, and the Advanced drawer is
        # gone (Advanced is the last rail item, a first-class
        # section). One shared scroll area shows the current
        # section's cards; the search box above opens a dedicated
        # results view instead of moving cards. Every widget keeps
        # its attribute name, handler and persisted key from the
        # pre-P6 layout — only the homes changed, plus the P6
        # regrouping (see _build_adv_cards1/2). The search box,
        # summary header and Top tasks stay at the top of the
        # page, always visible; only the section cards scroll.
        page, layout = self._page_shell("Settings", "Your key, voice, and look — all stored on this device.", kicker=True)
        self._settings_child_links = self._child_page_links((
            ("Devices", 14),))
        layout.addWidget(self._settings_child_links)

        # UI rethink Build 3 (§3.4/§6.4): the search box is FIRST on
        # the page — above the summary header and the Top tasks, not
        # below them. 13 Sora, placeholder "Type what you want to
        # change".
        self.settings_search = QLineEdit()
        self.settings_search.setAccessibleName("Search settings")
        self.settings_search.setPlaceholderText("Type what you want to change")
        self.settings_search.textChanged.connect(self._on_settings_search)
        layout.addWidget(self.settings_search)

        # UI settings slice: one page-level feedback line under the
        # search box. Handlers that previously changed a setting
        # with NO visible feedback report here; controls that
        # already report through their own label, button state,
        # or live effect never double-report through this line.
        self.settings_feedback_label = QLabel("")
        self.settings_feedback_label.setTextFormat(Qt.TextFormat.PlainText)
        self.settings_feedback_label.setObjectName("muted")
        self.settings_feedback_label.setWordWrap(True)
        self.settings_feedback_label.setVisible(False)
        layout.addWidget(self.settings_feedback_label)

        # ---- Summary header (quiet block, not a card): who VYUK is
        # right now, in one line, refreshed whenever the page opens.
        header = QWidget()
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(6, 2, 6, 0)
        header_layout.setSpacing(2)
        # Phase 0: the summary name wears the kicker face now, not
        # the large pageTitle — the page already has its header
        # (the SETTINGS kicker above); a second large title under
        # it is two headers. Same wordmark treatment as Home.
        header_name = QLabel("VYUK")
        header_name.setObjectName("pageKicker")
        header_name.setStyleSheet(
            f"font-size: {TYPE_CARD_TITLE}px; font-weight: 600;")
        header_layout.addWidget(header_name)
        self.settings_summary_label = QLabel("")
        self.settings_summary_label.setObjectName("muted")
        self.settings_summary_label.setWordWrap(True)
        header_layout.addWidget(self.settings_summary_label)
        layout.addWidget(header)

        # Settings redesign §4b: Top tasks — the five things
        # people actually open Settings for, one tap to the
        # exact card (core/settings_search.TOP_TASKS). The 29
        # cards stay as the second way in, below.
        self._settings_card_value_labels: dict = {}
        self._settings_card_voice_labels: dict = {}
        self._settings_card_effect_labels: dict = {}
        # Phase 4 (D-P4-32): the HUD preview session — None
        # outside a preview; _hud_preview_before is the value
        # to restore on Cancel, _hud_preview_current the pick.
        self._hud_preview_before: str | None = None
        self._hud_preview_current: str | None = None
        top_row = QHBoxLayout()
        top_row.setSpacing(6)
        self._settings_top_tasks: dict = {}
        try:
            from voice_assistant.core.gui_facade import (
                settings_search as _ss)

            _top_tasks = list(_ss.TOP_TASKS)
        except Exception:  # noqa: BLE001 — no top tasks, cards stand
            _top_tasks = []
        for _label, _card_title in _top_tasks:
            _btn = QPushButton(_label)
            _btn.setObjectName("chipBtn")
            _btn.setAccessibleName(f"Top task: {_label}")
            _btn.clicked.connect(
                lambda _checked=False, t=_card_title:
                self.show_settings_card(t))
            top_row.addWidget(_btn)
            self._settings_top_tasks[_label] = _btn
        top_row.addStretch()
        layout.addLayout(top_row)

        # UI P6: the rail + content column. The rail is 200 px,
        # one checkable navBtn row per section (icon 20 + label;
        # the checked state is the current section). The content
        # column is the section header — 20 px Orbitron title via
        # the pageTitle rule + one-line muted description — over
        # the ONE shared scroll area, which shows the current
        # section's cards or the results view while searching.
        # The rail is outside the scroll area, so it never scrolls
        # out of view (same rule as the sidebar footer, §8).
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(16)
        rail = QFrame()
        rail.setObjectName("settingsRail")
        rail.setFixedWidth(200)
        rail_layout = QVBoxLayout(rail)
        rail_layout.setContentsMargins(0, 0, 0, 0)
        rail_layout.setSpacing(4)
        self._settings_rail_buttons: dict = {}
        for _name, _desc in _SETTINGS_SECTIONS:
            _btn = QPushButton(_name)
            _btn.setObjectName("navBtn")
            _btn.setAccessibleName(_name)
            _btn.setCheckable(True)
            _btn.setIcon(make_icon(
                _SETTINGS_SECTION_ICONS.get(_name, "sliders"),
                TEXT_MUTED, 20))
            _btn.setIconSize(QSize(20, 20))
            _btn.setAccessibleDescription(
                f"Show the {_name} settings section")
            _btn.clicked.connect(
                lambda _checked=False, n=_name:
                self._on_settings_rail_clicked(n))
            rail_layout.addWidget(_btn)
            self._settings_rail_buttons[_name] = _btn
        rail_layout.addStretch()
        body.addWidget(rail)

        content_col = QVBoxLayout()
        content_col.setContentsMargins(0, 0, 0, 0)
        content_col.setSpacing(8)
        self._settings_section_title = QLabel("")
        self._settings_section_title.setObjectName("pageTitle")
        content_col.addWidget(self._settings_section_title)
        self._settings_section_desc = QLabel("")
        self._settings_section_desc.setTextFormat(Qt.TextFormat.PlainText)
        self._settings_section_desc.setObjectName("muted")
        self._settings_section_desc.setWordWrap(True)
        content_col.addWidget(self._settings_section_desc)
        scroll = QScrollArea()
        scroll.setAccessibleName("Settings")
        scroll.setWidgetResizable(True)
        # Run #29 (white page end): the scroll viewport uses the
        # default palette Base (white) where the section content
        # does not cover it — a short section ends in a white
        # block under the last card (owner's screenshot). Paint
        # the whole scroll area the theme page background.
        scroll.setStyleSheet(
            f"QScrollArea {{ background-color: {BG}; border: none; }}")
        # UI P6: the scroll area holds ONE stacked widget for the
        # life of the page — the section contents + the results
        # view are its pages. QScrollArea.setWidget() DELETES the
        # previous widget, so switching sections by re-setting
        # the scroll widget would destroy the section just left
        # (its cards included) — the stack switches without
        # deleting anything.
        self._settings_stack = QStackedWidget()
        scroll.setWidget(self._settings_stack)
        content_col.addWidget(scroll, stretch=1)
        body.addLayout(content_col, stretch=1)
        layout.addLayout(body, stretch=1)

        # UI P6: one content widget per section — cards join their
        # section's layout, so display order is section order
        # regardless of build order. Builders keep their
        # signatures; only the layout they receive changes.
        self._settings_sections: dict = {}
        for _name, _desc in _SETTINGS_SECTIONS:
            _content = QWidget()
            _content.setObjectName("settingsSection")
            # Run #29 (white page end): the stretch below the last
            # card showed the default palette Base (white). Paint
            # each section the theme page background via palette +
            # autoFillBackground — a stylesheet would cascade into
            # the cards and put black bars behind every label.
            _pal = _content.palette()
            _pal.setColor(QPalette.Window, QColor(BG))
            _content.setPalette(_pal)
            _content.setAutoFillBackground(True)
            _lay = QVBoxLayout(_content)
            _lay.setContentsMargins(2, 2, 2, 2)
            _lay.setSpacing(12)
            self._settings_sections[_name] = {
                "content": _content, "layout": _lay,
                "description": _desc}
        _g_voice = self._settings_sections["Voice & language"]["layout"]
        _g_privacy = self._settings_sections[
            "Privacy & permissions"]["layout"]
        _g_appearance = self._settings_sections["Appearance"]["layout"]
        _g_notices = self._settings_sections["Notifications"]["layout"]
        _g_connect = self._settings_sections["Connections"]["layout"]
        _g_cost = self._settings_sections["Usage & cost"]["layout"]
        _g_devices = self._settings_sections["Devices"]["layout"]
        _g_advanced = self._settings_sections["Advanced"]["layout"]
        # UI P6: the section contents are pages of the one
        # stacked widget (see the scroll-area comment above) —
        # added here, in rail order, before the builders fill
        # them.
        for _name, _desc in _SETTINGS_SECTIONS:
            self._settings_stack.addWidget(
                self._settings_sections[_name]["content"])

        # UI P6: the search results view — built once, rows rebuilt
        # per keystroke (labels + buttons only; the cards never
        # move). It lives in the same scroll area as the sections;
        # the search box swaps it in. The match-count line sits
        # above the rows; the empty state below carries the
        # explanations when nothing matches.
        self._settings_search_results = QWidget()
        self._settings_stack.addWidget(self._settings_search_results)
        _results_layout = QVBoxLayout(self._settings_search_results)
        _results_layout.setContentsMargins(2, 2, 2, 2)
        _results_layout.setSpacing(12)
        self._settings_search_count = QLabel("")
        self._settings_search_count.setTextFormat(Qt.TextFormat.PlainText)
        self._settings_search_count.setObjectName("muted")
        self._settings_search_count.setWordWrap(True)
        _results_layout.addWidget(self._settings_search_count)
        self._settings_search_rows = QWidget()
        self._settings_search_rows_layout = QVBoxLayout(
            self._settings_search_rows)
        self._settings_search_rows_layout.setContentsMargins(0, 0, 0, 0)
        self._settings_search_rows_layout.setSpacing(4)
        _results_layout.addWidget(self._settings_search_rows)
        # UI rethink Build 3 (§3.4): the search empty-state. A search
        # that matches no card used to leave the page blank. Now it
        # shows what the old "Settings, explained" card held — the
        # plain-line explanations (pf_settings_help.
        # SETTING_EXPLANATIONS) filtered by the query — plus the
        # next step. The card itself is gone (43 → 42 cards); its
        # content lives here, in the results view. The rows
        # deliberately do NOT use the "sectionTitle" object name,
        # so the card-text map below never mistakes this block
        # for a card.
        self.settings_search_empty = QWidget()
        empty_layout = QVBoxLayout(self.settings_search_empty)
        empty_layout.setContentsMargins(6, 2, 6, 0)
        empty_layout.setSpacing(6)
        self.settings_search_empty_line = QLabel("")
        self.settings_search_empty_line.setTextFormat(Qt.TextFormat.PlainText)
        self.settings_search_empty_line.setObjectName("muted")
        self.settings_search_empty_line.setWordWrap(True)
        empty_layout.addWidget(self.settings_search_empty_line)
        self.settings_search_empty_rows = QVBoxLayout()
        self.settings_search_empty_rows.setContentsMargins(0, 0, 0, 0)
        self.settings_search_empty_rows.setSpacing(10)
        empty_layout.addLayout(self.settings_search_empty_rows)
        self.settings_search_empty_next = QLabel("")
        self.settings_search_empty_next.setTextFormat(Qt.TextFormat.PlainText)
        self.settings_search_empty_next.setObjectName("muted")
        self.settings_search_empty_next.setWordWrap(True)
        empty_layout.addWidget(self.settings_search_empty_next)
        self.settings_search_empty.setVisible(False)
        _results_layout.addWidget(self.settings_search_empty)
        _results_layout.addStretch()

        # Refactor Phase 1 step 5: card sections live in their group mixins; order unchanged.
        self._build_cards_safely("Brain", self._build_think_cards, _g_connect)
        # UI Phase 5 (D-P5-15): the Home hub card — the one new
        # settings surface, in Connections beside the brain card.
        self._build_cards_safely("Home hub", self._build_ha_card, _g_connect)
        self._build_cards_safely(
            "Voice", self._build_voice_cards,
            _g_voice, _g_appearance, _g_connect)
        self._build_cards_safely("Notices", self._build_notices_cards, _g_notices)
        self._build_cards_safely(
            "Suggestions", self._build_suggestions_cards,
            _g_notices, _g_advanced)
        self._build_cards_safely("Privacy", self._build_privacy_cards, _g_privacy)
        self._build_cards_safely("Eyes", self._build_eyes_cards, _g_privacy)
        self._build_cards_safely("First open", self._build_firstopen_cards, _g_privacy)
        self._build_cards_safely("Browser", self._build_browser_cards, _g_privacy)
        self._build_cards_safely("Audit", self._build_audit_cards, _g_privacy)
        self._build_cards_safely("Approvals", self._build_approvals_cards, _g_privacy)
        self._build_cards_safely("Advanced brain", self._build_adv_brain_cards, _g_advanced)
        # Wave 2 Track A (Phase 11, 11-7): the BYOK card sits in
        # Advanced next to the Local brain card.
        self._build_cards_safely("Own keys", self._build_byok_card, _g_advanced)
        self._build_cards_safely(
            "Appearance", self._build_adv_cards1,
            _g_appearance, _g_privacy, _g_voice,
            _g_cost, _g_advanced)
        # UI P6: the cost summary card comes first in Usage & cost,
        # then Power & network (moved out of Advanced).
        self._build_cards_safely("Cost", self._build_cost_cards, _g_cost)
        self._build_cards_safely(
            "Advanced", self._build_adv_cards2,
            _g_privacy, _g_cost, _g_advanced)
        # UI P6: Devices is a link card for now — its page content
        # move needs window_pages_views.py, out of P6 scope. The
        # section exists in the rail and in search; the card is
        # one tap from the page itself.
        self._build_cards_safely("Devices", self._build_devices_cards, _g_devices)

        # UI P6: cards top-align in each section.
        for _info in self._settings_sections.values():
            _info["layout"].addStretch()
        # v5.57 (redo): keep the scroll/content + a card-text map
        # (titles, hints, buttons, combos, checks — lowercased)
        # for Settings search and show_settings_card. The map
        # covers every section (built in rail order, so ranking
        # ties keep page order); the content widget is the
        # section on screen. _settings_card_titles is the
        # title -> haystack map the search ranks over, and
        # _settings_card_sections is the title -> section map
        # a jump-to-card follows.
        self.settings_scroll = scroll
        self._rebuild_settings_search_map()
        # Phase 0 field fix: forward unfocused wheel events on the
        # page's value controls to the page scroll area (see
        # _SettingsWheelFilter). Installed here, after every card is
        # built, so it covers all controls on the page at once —
        # every section's content, plus the results view.
        self._settings_wheel_filter = _SettingsWheelFilter(scroll)
        # PySide6 findChildren takes a single type, not a tuple.
        for _t in (QComboBox, QSlider, QAbstractSpinBox,
                   QPlainTextEdit, QListWidget):
            for _name, _desc in _SETTINGS_SECTIONS:
                for _w in self._settings_sections[_name][
                        "content"].findChildren(_t):
                    _w.installEventFilter(self._settings_wheel_filter)
            for _w in self._settings_search_results.findChildren(_t):
                _w.installEventFilter(self._settings_wheel_filter)
        # v5.56 (PF-5): the settings opener for failure-script
        # open_setting actions — switching to THIS page (the
        # captured `page` widget, never a hardcoded page index)
        # and scrolling the named card into view when it has a
        # known title ("voice" -> "Voice"; any other
        # target opens the page and names itself honestly).
        def _open_setting_card(card_name):
            titles = {"voice": "Voice"}
            want = titles.get(str(card_name or ""))
            try:
                pages = getattr(self, "pages", None)
                if pages is not None:
                    pages.setCurrentWidget(page)
                if want:
                    self.show_settings_card(want)
            except Exception:  # noqa: BLE001 — opener never raises
                pass
            return {"opened": str(card_name or ""), "page": "settings",
                    "card": want}
        try:
            from voice_assistant.core.gui_facade import failure_script as _fs  # Phase 3 F2b: failure_script moved to core/funnel/
            _fs.register_setting_opener(_open_setting_card)
        except Exception:  # noqa: BLE001 — opener is best-effort
            pass
        self._sync_think_card()
        # Settings redesign §4b: the card value + voice lines
        # are filled on first build (and refreshed with the
        # header whenever the brain choice changes).
        self._refresh_settings_summary()
        # UI P6: land on the first section (no glide at build —
        # the window is not visible yet).
        self._settings_current_section = None
        self._settings_searching = False
        self._settings_section_before_search = None
        self._select_settings_section("Voice & language")
        return page
