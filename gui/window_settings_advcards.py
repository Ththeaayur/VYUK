# Refactor Phase 1 step 5: SettingsMixin card-group mixin, moved verbatim from gui/window_settings.py.
import sys

from .window_widgets import (
    SHORTCUT_ROWS,
    _KOKORO_VOICE_ROSTER,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QAbstractScrollArea,
    QAbstractSpinBox,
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
    QSlider,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtCore import (
    QEvent,
    QThread,
    Signal,
    QObject,
    QPointF,
    QSettings,
    Qt,
    QTime,
    QTimer,
)
from voice_assistant.core.gui_facade import VERSION
from .plain_error import clean_count, clean_display_text, plain_error_text
from .design_system.flowlayout import FlowLayout
from .design_system.switches import HudSwitch, toggle_row

from .style import (
    # E-F201: the Theme-packs box is a QPlainTextEdit, and the app
    # sheet styles the QLineEdit family only — the same tokens the
    # Voice card's hand-fix uses (gui/window_settings_voice.py),
    # so the two boxes match.
    TEXT,
    INPUT_BG,
    INPUT_BG_FOCUS,
    LINE_SUBTLE,
    FOCUS_BORDER,
    SELECTION_BG,
    RADIUS_BTN,
)



# Main stack page index for Doctor (order in window_shell_sidebar.py).
PAGE_DOCTOR = 7


def _hud_text_input(parent, title, prompt, password=False):
    """One-line text input on a HudDialog (the stock input dialog is banned).

    Returns (text, ok): ok is False when the user cancels.
    """
    try:
        from .design_system.dialogs import HudDialog
    except Exception:  # noqa: BLE001 — standalone import fallback
        from voice_assistant.gui.design_system.dialogs import HudDialog
    dialog = HudDialog(parent, title=title)
    dialog.add_title(title)
    dialog.add_body(prompt)
    edit = QLineEdit(dialog)
    if password:
        edit.setEchoMode(QLineEdit.EchoMode.Password)
    dialog.content_layout().addWidget(edit)
    dialog.add_buttons([("ok", "OK", "accept", True, False),
                        ("cancel", "Cancel", "reject", False, False)])
    dialog.finished.connect(dialog.deleteLater)
    if dialog.exec() == QDialog.DialogCode.Accepted:
        return edit.text(), True
    return "", False


class _HaWorker(QThread):
    """Home Assistant network calls off the GUI thread (Tier 2
    Group B): client.health() / client.get_states() freeze the UI
    on a slow or unreachable hub. The worker runs ONLY the network
    calls; the GUI slot applies the results (staging, saves,
    status lines). Same shape as gui/doctor_worker.py."""

    done = Signal(dict)

    def __init__(self, parent, kind, client):
        super().__init__(parent)
        self._kind = kind
        self._client = client

    def run(self):
        result = {"kind": self._kind, "health_error": None,
                  "states": [], "states_error": None}
        try:
            self._client.health()
        except Exception as err:  # noqa: BLE001 — failed test: nothing saved
            result["health_error"] = err
            self.done.emit(result)
            return
        try:
            result["states"] = self._client.get_states() or []
        except Exception as err:  # noqa: BLE001 — discovery failing
            result["states_error"] = err
        self.done.emit(result)

def _help_details_lines(version: str, doctor_text: str,
                        summary: dict | None) -> list[str]:
    """The Help card's "Copy details" text (Phase 18 §6b,
    installer plan I3): version + Doctor summary + ledger
    counts. Pure (no Qt, no clipboard) so the content rule is
    testable without a window: Doctor lines are check statuses,
    ledger lines are counts + sentences, never prompt/reply/
    memory or screen content."""
    lines = ["VYUK %s" % (
        clean_display_text(version, limit=60) or "unknown")]
    doctor_lines = [
        clean_display_text(line, limit=200) for line in
        (doctor_text.splitlines()
         if isinstance(doctor_text, str) else [])
        if clean_display_text(line, limit=200)][:10]
    if doctor_lines:
        lines.append("")
        lines.append("Doctor summary:")
        lines.extend(doctor_lines)
    else:
        lines.append("Doctor: not run yet — open the Doctor "
                     "page and run the checks.")
    if isinstance(summary, dict):
        try:
            lines.append("")
            lines.append("Ledger: %d entries recorded" % clean_count(
                summary.get("total")))
            newest = summary.get("newest")
            for sentence in (newest[:3] if isinstance(
                    newest, (list, tuple)) else []):
                cleaned = clean_display_text(sentence, limit=200)
                if cleaned:
                    lines.append("- %s" % cleaned)
        except Exception:  # noqa: BLE001 — no ledger lines
            pass
    return lines


class SettingsAdvCardsMixin:

    def _build_adv_cards1(self, _g_appearance, _g_privacy, _g_voice,
                            _g_cost, _g_advanced):
        # UI P6 (§4.7): the Advanced drawer is gone — its cards
        # move to the section they belong to. This builder takes
        # one layout per section it touches: Your settings file
        # + Backup passphrase -> Privacy & permissions;
        # Keyboard shortcuts -> Voice & language; Settings store
        # + the Help widget -> Advanced; Theme packs stays in
        # Appearance. (_g_cost is unused here; it is kept in the
        # signature so adv_cards1/2 take the same shape.)
        # Refactor Phase 1 step 5: section moved verbatim from SettingsMixin._build_settings_page.

        # UI P6: Your settings file lives in Privacy &
        # permissions now (it is about taking your data away).
        settings_file = self._settings_card(
            _g_privacy, "Your settings file",
            "Take your choices to another PC, or keep a backup. "
            "Keys and secrets are never included.")
        sf_row = QHBoxLayout()
        self.btn_export_settings = QPushButton("Export settings")
        self.btn_export_settings.setObjectName("chipBtn")
        self.btn_export_settings.clicked.connect(self._export_settings)
        sf_row.addWidget(self.btn_export_settings)
        self.btn_import_settings = QPushButton("Import settings")
        self.btn_import_settings.setObjectName("chipBtn")
        self.btn_import_settings.clicked.connect(self._import_settings)
        sf_row.addWidget(self.btn_import_settings)
        sf_row.addStretch()
        settings_file.addLayout(sf_row)
        self.settings_file_label = QLabel("")
        self.settings_file_label.setObjectName("cardHint")
        self.settings_file_label.setWordWrap(True)
        self.settings_file_label.setVisible(False)
        settings_file.addWidget(self.settings_file_label)
        # Loophole batch 3 (#10): the backup passphrase card.
        # Backups are encrypted with a passphrase the user sets;
        # without one, every backup (scheduled or exported)
        # refuses. The passphrase itself is protected by the
        # secrets store and never enters a backup.
        # UI P6: Backup passphrase lives in Privacy &
        # permissions now (it guards your data).
        backup_pp = self._settings_card(
            _g_privacy, "Backup passphrase",
            "Backups are encrypted with this passphrase — without "
            "one, no backup runs. Keep it somewhere safe: a "
            "backup cannot be restored without it, and VYUK "
            "cannot recover it for you.")
        pp_row = QHBoxLayout()
        self.btn_set_backup_passphrase = QPushButton("Set passphrase")
        self.btn_set_backup_passphrase.setObjectName("chipBtn")
        self.btn_set_backup_passphrase.clicked.connect(
            self._set_backup_passphrase)
        pp_row.addWidget(self.btn_set_backup_passphrase)
        self.btn_clear_backup_passphrase = QPushButton("Clear passphrase")
        self.btn_clear_backup_passphrase.setObjectName("chipBtn")
        self.btn_clear_backup_passphrase.clicked.connect(
            self._clear_backup_passphrase)
        pp_row.addWidget(self.btn_clear_backup_passphrase)
        pp_row.addStretch()
        backup_pp.addLayout(pp_row)
        self.backup_passphrase_label = QLabel("")
        self.backup_passphrase_label.setObjectName("cardHint")
        self.backup_passphrase_label.setWordWrap(True)
        backup_pp.addWidget(self.backup_passphrase_label)
        self._refresh_backup_passphrase_status()
        # S12 (S3): the real shortcuts, in one place. Only
        # what the code actually binds is listed here.
        # UI P6: Keyboard shortcuts lives in Voice &
        # language now (it is how you talk to her).
        shortcuts = self._settings_card(
            _g_voice, "Keyboard shortcuts",
            "The keys VYUK listens for.")
        # v5.57 (redo, A9.2): the one list (SHORTCUT_ROWS) — the
        # "?" overlay renders from the same rows, so the two can
        # never drift apart.
        for _keys, _what in SHORTCUT_ROWS:
            _line = QLabel(f"<b>{_keys}</b> — {_what}")
            _line.setObjectName("cardHint")
            _line.setWordWrap(True)
            shortcuts.addWidget(_line)

        # Conversion Wave 9 (PF-8 + PF-9): shortcuts (the one
        # SHORTCUT_ROWS list) and Help cards in Advanced, per the
        # PF placement table. No sidebar button. UI rethink Build 3
        # (§3.4): the "What each setting does" card is GONE — its
        # content (SETTING_EXPLANATIONS) now lives in the Settings
        # search empty-state (43 → 42 cards); the class stays in
        # pf_settings_help.py as the content's home.
        try:
            from voice_assistant.gui import pf_surfaces as _pf
            # S4 (settings audit): the ShortcutsWidget is NOT added
            # here anymore — it rendered the same SHORTCUT_ROWS
            # under the same "Keyboard shortcuts" sectionTitle as
            # the native card above, so the palette listed the
            # row twice and show_settings_card had two matches.
            # The native card + the "?" sheet are the one list
            # now; the class stays in pf_surfaces for reuse.
            self._w9_help_widget = _pf.HelpWidget()
            _g_advanced.addWidget(self._w9_help_widget)
        except Exception:  # noqa: BLE001 — Settings must still build
            pass

        # Conversion Wave 9: theme packs (load -> validate -> apply).
        # An invalid pack fails validation and changes nothing;
        # a valid pack's accent becomes the live Custom accent and
        # its full tokens are stored under theme_pack/*.
        try:
            from voice_assistant.core.gui_facade import w9_wiring as _w9
            from .w9_wiring_theme import searchable_combo
            _pack_card = self._settings_card(
                _g_appearance, "Theme packs",
                "Paste a theme-pack JSON (schema version 1, "
                "tokens only). Invalid packs are rejected whole — "
                "nothing changes. A valid pack applies its accent "
                "live; its full tokens are stored, not reduced.")
            self._w9_pack_combo = searchable_combo(
                _w9.saved_theme_pack_names(self.settings))
            self._w9_pack_combo.setAccessibleName("Saved theme pack")
            _pack_card.addWidget(self._w9_pack_combo)
            # Run #29 (theme packs): on a fresh install there are
            # no saved packs, so the combo is legitimately empty —
            # but nothing says so, and the page reads as broken.
            # Name the empty state; it hides once a pack is saved.
            self._w9_pack_hint = QLabel(
                "No saved packs yet — paste a theme-pack JSON "
                "below to add one.")
            self._w9_pack_hint.setObjectName("cardHint")
            self._w9_pack_hint.setWordWrap(True)
            self._w9_pack_hint.setVisible(
                self._w9_pack_combo.count() == 0)
            _pack_card.addWidget(self._w9_pack_hint)
            self._w9_pack_input = QPlainTextEdit()
            self._w9_pack_input.setAccessibleName("Theme pack JSON")
            self._w9_pack_input.setTabChangesFocus(True)
            # E-F201: the app sheet styles the QLineEdit family
            # only; a bare QPlainTextEdit would render as a white
            # box on the dark theme, so it carries the same well
            # by hand — byte-identical to the Voice card's
            # pronunciations box (gui/window_settings_voice.py),
            # values mirror the sheet's input rule.
            self._w9_pack_input.setStyleSheet(
                f"QPlainTextEdit {{ background-color: {INPUT_BG};"
                f" border: 1px solid {LINE_SUBTLE};"
                f" border-radius: {RADIUS_BTN}px; padding: 8px 12px; color: {TEXT};"
                f" selection-background-color: {SELECTION_BG};"
                f" selection-color: {TEXT}; }}"
                f"QPlainTextEdit:focus {{ border: {FOCUS_BORDER};"
                f" background-color: {INPUT_BG_FOCUS}; }}")
            self._w9_pack_input.setPlaceholderText(
                'Paste theme-pack JSON here…')
            self._w9_pack_input.setMaximumHeight(90)
            _pack_card.addWidget(self._w9_pack_input)
            self._w9_pack_status = QLabel("")
            self._w9_pack_status.setObjectName("cardHint")
            self._w9_pack_status.setWordWrap(True)
            _pack_card.addWidget(self._w9_pack_status)

            def _w9_apply_pack(_self=self):
                _text = _self._w9_pack_input.toPlainText().strip()
                if not _text:
                    _self._w9_pack_status.setText(
                        "Paste a theme-pack JSON first.")
                    return
                try:
                    _applied = _w9.apply_theme_pack_text(
                        _text, _self.settings)
                except Exception as _exc:  # noqa: BLE001 — pack refused
                    _self._w9_pack_status.setText(
                        "Pack rejected \u2014 nothing changed: "
                        + plain_error_text(_exc))
                    return
                if not isinstance(_applied, dict):
                    _self._w9_pack_status.setText(
                        "Pack rejected \u2014 nothing changed.")
                    return
                _requested = clean_display_text(
                    _applied.get("requested_accent"), limit=40)
                _note = (
                    f" Pack accent {_requested} did not pass the "
                    f"contrast gate, so the live accent is "
                    f"{_applied['accent']}."
                    if _requested
                    and _requested.upper()
                    != clean_display_text(
                        _applied.get("accent"), limit=40).upper()
                    else "")
                _self._w9_pack_status.setText(
                    f"Applied pack \u201c{clean_display_text(_applied.get('name'), limit=80)}\u201d \u2014 accent "
                    f"{clean_display_text(_applied.get('accent'), limit=40)} is live as Custom.{_note}")
                _self._w9_pack_combo.clear()
                _self._w9_pack_combo.addItems(
                    _w9.saved_theme_pack_names(_self.settings))
                _self._w9_pack_hint.setVisible(
                    _self._w9_pack_combo.count() == 0)
                try:
                    _self._apply_theme_to_orb()
                    _self._apply_appearance()
                except Exception:  # noqa: BLE001
                    pass

            def _w9_select_saved_pack(_index=None, _self=self):
                _name = _self._w9_pack_combo.currentText().strip()
                if not _name:
                    return
                try:
                    import json as _json
                    _raw_tokens = str(
                        _self.settings.value(
                            "theme_pack/tokens", "") or "")
                    if len(_raw_tokens) > 65536:
                        raise ValueError("saved pack tokens are invalid")
                    _tokens = _json.loads(
                        _raw_tokens,
                        object_pairs_hook=lambda pairs: (
                            (_ for _ in ()).throw(ValueError(
                                "duplicate keys"))
                            if len({k for k, _v in pairs}) != len(pairs)
                            else dict(pairs)))
                    if not isinstance(_tokens, dict):
                        raise ValueError("saved pack tokens are invalid")
                    from voice_assistant.core.gui_facade import (
                        gate_custom_accent as _gate_accent)
                    _requested = str(_tokens.get("accent") or "")
                    _accent = _gate_accent(_requested)
                    _saved = str(_self.settings.value(
                        "theme_pack/name", "") or "")
                    if _name != _saved or not _requested:
                        raise ValueError("saved pack not found")
                    _self.settings.setValue("theme", "Custom")
                    _self.settings.setValue(
                        "appearance/custom_hex", _accent)
                    _self.settings.sync()
                except Exception as _exc:
                    _self._w9_pack_status.setText(
                        "Saved pack could not apply \u2014 nothing "
                        "changed: " + plain_error_text(_exc))
                    return
                _note = (
                    f" Pack accent {_requested} did not pass the "
                    f"contrast gate, so the live accent is {_accent}."
                    if _requested.upper() != _accent.upper() else "")
                _self._w9_pack_status.setText(
                    f"Applied saved pack \u201c{clean_display_text(_name, limit=80)}\u201d \u2014 accent "
                    f"{clean_display_text(_accent, limit=40)} is live as Custom.{_note}")
                try:
                    _self._apply_theme_to_orb()
                    _self._apply_appearance()
                except Exception:
                    pass

            _pack_signal = getattr(
                self._w9_pack_combo, "activated", None)
            if _pack_signal is not None:
                _pack_signal.connect(_w9_select_saved_pack)

            self._w9_pack_apply_btn = QPushButton("Apply theme pack")
            # NB: clicked passes a bool; the lambda keeps it from
            # overwriting _w9_apply_pack's _self default (a real
            # bug caught by the W9 suite's card-click test).
            self._w9_pack_apply_btn.clicked.connect(
                lambda _checked=False: _w9_apply_pack())
            _pack_card.addWidget(
                self._w9_pack_apply_btn,
                alignment=Qt.AlignmentFlag.AlignLeft)
        except Exception:  # noqa: BLE001 — Settings must still build
            pass

        # Conversion Wave 9: shared settings model (SettingsStore)
        # behind the live settings path, with migration from the
        # existing shape (appearance/density -> density) and
        # per-row reset. Non-QSettings-backed rows show their
        # model default and offer no reset (their owner path
        # persists them, not this store).
        try:
            from voice_assistant.core.gui_facade import w9_wiring as _w9s
            _store = _w9s.settings_store(self.settings)
            _migrated = _w9s.migrate_settings_store(_store)
            _model_card = self._settings_card(
                _g_advanced, "Settings store",
                "The shared settings model, live: one row per "
                "setting, its current value, and a reset where "
                "the store owns the key. Reset removes the key "
                "so the default returns.")
            if isinstance(_migrated, (list, tuple)) and _migrated:
                _mig = QLabel(clean_display_text(
                    "Migrated from the existing shape: "
                    + ", ".join(
                        clean_display_text(name, limit=60)
                        for name in _migrated
                        if clean_display_text(name, limit=60))
                    + ".", limit=400))
                _mig.setObjectName("cardHint")
                _mig.setWordWrap(True)
                _model_card.addWidget(_mig)
            self._w9_model_rows = {}
            self._w9_model_reset_btns = {}
            for _row in _w9s.settings_schema_rows(_store):
                if getattr(_row, "value_known", True):
                    _text = (
                        f"{clean_display_text(_row.label, limit=80)}: "
                        f"{clean_display_text(repr(_row.value), limit=160)}"
                        + (" (changed)" if _row.modified is True
                           else ""))
                else:
                    _text = (
                        f"{clean_display_text(_row.label, limit=80)}: "
                        "managed elsewhere "
                        f"({clean_display_text(_row.owner, limit=80)}); "
                        "default "
                        f"{clean_display_text(repr(_row.default), limit=160)}")
                _line = QLabel(_text)
                _line.setObjectName("cardHint")
                _line.setWordWrap(True)
                _model_card.addWidget(_line)
                self._w9_model_rows[_row.name] = _line
                if _row.qsettings_key is not None:
                    _btn = QPushButton(f"Reset {_row.label}")
                    _btn.setObjectName("chipBtn")

                    def _w9_reset(_checked=False, _name=_row.name,
                                  _label=_row.label, _lbl=_line,
                                  _self=self, _btn_ref=None):
                        try:
                            _w9s.reset_settings_row(
                                _w9s.settings_store(_self.settings),
                                _name)
                            _note = (
                                " (restart VYUK for this to "
                                "take effect)"
                                if "restart" in _label.lower()
                                else "")
                            _lbl.setText(
                                f"{_label}: "
                                f"{_w9s.settings_store(_self.settings).read(_name)!r}"
                                + _note)
                            if _btn_ref is not None:
                                _btn_ref.setVisible(False)
                            _self._apply_saved_settings()
                            _self._apply_appearance()
                            _apply_sug = getattr(
                                _self,
                                "_apply_suggestion_settings",
                                None)
                            if callable(_apply_sug):
                                _apply_sug()
                            if _name in ("theme", "orb_style"):
                                from voice_assistant.core.gui_facade import qsettings_remove_noted as _remove

                                for _key in (
                                        "theme", "orb_style",
                                        "orb_style_chosen"):
                                    if (_name == "theme"
                                            and _key != "theme"):
                                        continue
                                    if (_name == "orb_style"
                                            and _key == "theme"):
                                        continue
                                    _remove(
                                        _key,
                                        settings=_self.settings)
                            _sync = getattr(
                                _self, "_sync_appearance_controls", None)
                            if callable(_sync):
                                _sync()
                            _open = getattr(
                                _self, "_refresh_settings_on_open", None)
                            if callable(_open):
                                _open()
                            _rows = getattr(
                                _self, "_refresh_settings_store_rows", None)
                            if callable(_rows):
                                _rows()
                            if _note:
                                _lbl.setText(_lbl.text() + _note)
                        except Exception as _exc:
                            _lbl.setText(
                                f"{_label}: reset failed, the "
                                "changed value is still stored. "
                                f"{plain_error_text(_exc)}")

                    _btn.clicked.connect(
                        lambda _checked=False, _b=_btn,
                        _fn=_w9_reset: _fn(_btn_ref=_b))
                    _btn.setVisible(_row.modified is True)
                    self._w9_model_reset_btns[_row.name] = _btn
                    _model_card.addWidget(
                        _btn, alignment=Qt.AlignmentFlag.AlignLeft)
        except Exception:  # noqa: BLE001 — Settings must still build
            pass

    def _refresh_settings_store_rows(self):
        rows = getattr(self, "_w9_model_rows", None)
        if not rows:
            return
        try:
            from voice_assistant.core.gui_facade import w9_wiring as _w9s
            store = _w9s.settings_store(self.settings)
            for row in _w9s.settings_schema_rows(store):
                label = rows.get(row.name)
                if label is None:
                    continue
                if getattr(row, "value_known", True):
                    label.setText(
                        f"{clean_display_text(row.label, limit=80)}: "
                        f"{clean_display_text(repr(row.value), limit=160)}"
                        + (" (changed)" if row.modified is True
                           else ""))
                else:
                    label.setText(
                        f"{clean_display_text(row.label, limit=80)}: "
                        "managed elsewhere "
                        f"({clean_display_text(row.owner, limit=80)}); "
                        "default "
                        f"{clean_display_text(repr(row.default), limit=160)}")
                btn = getattr(
                    self, "_w9_model_reset_btns", {}).get(row.name)
                if btn is not None:
                    btn.setVisible(
                        row.modified is True
                        and row.qsettings_key is not None)
        except Exception:
            pass

    def _refresh_backup_passphrase_status(self):
        """Loophole batch 3 (#10): the backup-passphrase card's
        status line — set or not set, never the passphrase itself."""
        try:
            from voice_assistant.core.gui_facade import backup as _backup
            from voice_assistant.core.gui_facade import config_module as _cfg_mod
            from voice_assistant.core.gui_facade import effective_data_dir

            has = _backup.has_backup_passphrase(
                str(effective_data_dir())) is True
            self.backup_passphrase_label.setText(
                "A backup passphrase is set — backups are encrypted "
                "with it." if has else
                "No backup passphrase is set — backups are refused "
                "until you set one.")
        except Exception:  # noqa: BLE001 — a status line never
            try:
                self.backup_passphrase_label.setText(
                    "Backup passphrase state could not be read — "
                    "backups are treated as refused.")
            except Exception:
                pass

    def _set_backup_passphrase(self):
        """Loophole batch 3 (#10): ask for a passphrase (typed
        twice, masked), store it protected, refresh the status.

        P8: ONE in-theme dialog (HudDialog.prompt_confirm),
        not two sequential stock text-input prompts.
        A mismatch shows the §4.5 error in place inside the
        dialog and nothing is stored; cancelling stores
        nothing either.
        """
        try:
            from .design_system.dialogs import HudDialog
            from voice_assistant.core.gui_facade import backup as _backup
            from voice_assistant.core.gui_facade import config_module as _cfg_mod
            value = HudDialog.prompt_confirm(
                self, "Set backup passphrase",
                "Backups will be encrypted with this passphrase.\n"
                "Keep it somewhere safe — a backup cannot be "
                "restored without it.",
                "Type the passphrase again to confirm.",
                placeholder="Backup passphrase",
                masked=True, ok_label="Set passphrase")
            if value is None or not value.strip():
                return
            from voice_assistant.core.gui_facade import effective_data_dir

            if _backup.set_backup_passphrase(
                    str(effective_data_dir()), value) is False:
                raise ValueError("passphrase not stored")
            self._refresh_backup_passphrase_status()
        except Exception:  # noqa: BLE001 — Settings must still work
            try:
                self.backup_passphrase_label.setText(
                    "The backup passphrase could not be set — "
                    "the previous state is unchanged.")
            except Exception:
                pass

    def _clear_backup_passphrase(self):
        """Loophole batch 3 (#10): clear the stored passphrase.
        Existing bundles keep working only with the passphrase
        they were written under; new backups refuse until a new
        one is set."""
        try:
            from voice_assistant.core.gui_facade import backup as _backup
            from voice_assistant.core.gui_facade import config_module as _cfg_mod
            from voice_assistant.core.gui_facade import effective_data_dir

            if _backup.set_backup_passphrase(
                    str(effective_data_dir()), "") is False:
                raise ValueError("passphrase not cleared")
            self._refresh_backup_passphrase_status()
        except Exception:  # noqa: BLE001 — Settings must still work
            try:
                self.backup_passphrase_label.setText(
                    "The backup passphrase could not be cleared — "
                    "it may still be set.")
            except Exception:
                pass

    def _build_adv_cards2(self, _g_privacy, _g_cost, _g_advanced):
        # UI P6 (§4.7): Advanced holds ONLY the local brain,
        # diagnostics, updates, and BYOK — plus Help/About,
        # which are support/meta and have no other home.
        # Feedback & crash reports + Data portability move to
        # Privacy & permissions; Power & network moves to
        # Usage & cost. System status, Doctor, Report a
        # problem, Help, Models & storage, What's new and
        # About stay in Advanced.
        # Refactor Phase 1 step 5: section moved verbatim from SettingsMixin._build_settings_page.

        # v5.56 (Wave 2, Stream F — PF-7 / PF-10 / PF-12):
        # three cards wiring the trust surfaces. The About card
        # below is untouched.
        trust = self._settings_card(
            _g_advanced, "System status",
            "What is down, what still works, what to do — and "
            "how power and network are throttling VYUK right now.")
        self.trust_status_label = QLabel("")
        self.trust_status_label.setObjectName("cardHint")
        self.trust_status_label.setWordWrap(True)
        trust.addWidget(self.trust_status_label)
        try:
            from voice_assistant.gui.window_trust import (
                degraded_mode_summary as _trust_summary)
            _summary = _trust_summary()
            if not isinstance(_summary, dict):
                raise ValueError("status unavailable")
            self.trust_status_label.setText(clean_display_text(
                f"{clean_display_text(_summary.get('headline'), limit=200)} "
                f"{clean_display_text(_summary.get('power'), limit=200)}",
                limit=400) or "System status is unavailable right now.")
        except Exception:  # noqa: BLE001 — the card must build
            self.trust_status_label.setText(
                "System status is unavailable right now.")
        trust_row = QHBoxLayout()
        self.btn_trust_status = QPushButton("View system status…")
        self.btn_trust_status.clicked.connect(self._open_trust_status)
        trust_row.addWidget(self.btn_trust_status)
        self.btn_activity_feed = QPushButton("Activity feed…")
        self.btn_activity_feed.clicked.connect(self._open_activity_feed)
        trust_row.addWidget(self.btn_activity_feed)
        self.btn_egress_ledger = QPushButton("Egress ledger…")
        self.btn_egress_ledger.clicked.connect(self._open_egress_ledger)
        trust_row.addWidget(self.btn_egress_ledger)
        trust.addLayout(trust_row)
        # GAPS-27 (M-V4/M-V6/M-V9): the unified activity view,
        # the cost ledger and the memory panel sit beside the
        # Activity feed — same read-only dialogs, same lazy-open
        # discipline. A second row: six buttons in one row would
        # crowd the card.
        # E-F205: this row wraps (FlowLayout) instead of forcing
        # five buttons onto one line — at 908 the row's 666 px
        # minimum drove the System status card (698) past the
        # 624 px viewport, so opening Advanced put a horizontal
        # scrollbar under the Settings page. Single-row
        # equivalent at wide widths (same 6 px spacing, same
        # order, same buttons).
        trust_row2 = FlowLayout(spacing=6)
        self.btn_unified_activity = QPushButton("All activity…")
        self.btn_unified_activity.clicked.connect(
            self._open_unified_activity)
        trust_row2.addWidget(self.btn_unified_activity)
        self.btn_cost_ledger = QPushButton("Cost ledger…")
        self.btn_cost_ledger.clicked.connect(self._open_cost_ledger)
        trust_row2.addWidget(self.btn_cost_ledger)
        self.btn_today = QPushButton("Today…")
        self.btn_today.clicked.connect(self._open_today)
        trust_row2.addWidget(self.btn_today)
        self.btn_templates = QPushButton("Routine templates…")
        self.btn_templates.clicked.connect(self._open_templates)
        trust_row2.addWidget(self.btn_templates)
        self.btn_memory_panel = QPushButton("What I remember…")
        self.btn_memory_panel.clicked.connect(self._open_memory_panel)
        trust_row2.addWidget(self.btn_memory_panel)
        trust.addLayout(trust_row2)

        # v5.57 owner override (2026-10-24 18:20 IST): Doctor
        # moved out of the sidebar into Advanced, beside
        # the health/trust cluster (System status above, Report
        # a problem below). The full view is unchanged — this
        # card only opens it (page 7, still in the stack, just
        # without a sidebar entry).
        doctor = self._settings_card(
            _g_advanced, "Doctor",
            "Her health, at a glance — what passed, what needs a "
            "look, and what to do next.")
        self.btn_doctor_card = QPushButton("Open Doctor")
        self.btn_doctor_card.clicked.connect(lambda: self._show_page(PAGE_DOCTOR))
        doctor.addWidget(self.btn_doctor_card)

        report = self._settings_card(
            _g_advanced, "Report a problem",
            "Bundle diagnostics, preview exactly what is inside, "
            "and export it only with your consent. Nothing is "
            "sent anywhere automatically - there is no support "
            "backend. Export the file and attach it, or open an "
            "email draft addressed to vyuk.support@gmail.com "
            "and send it yourself.")
        self.btn_report_problem = QPushButton("Report a problem…")
        self.btn_report_problem.clicked.connect(self._open_report_problem)
        report.addWidget(self.btn_report_problem)

        # Phase 18 §6b (installer plan I3): the Help entry. The
        # support page itself does not exist yet — no support
        # page on the Pages site, so the external URL is OWED
        # (owner creates it; the card gains an "Open support
        # page" button once it exists). Until then the card is
        # the in-app help surface: the version, already filled
        # in and visible; "Copy details" puts version + Doctor
        # summary + ledger counts on the clipboard for pasting
        # into any support channel; the two buttons open the
        # Doctor page (where Send diagnostics lives) and the
        # Report a problem dialog. No GitHub issues, no logs to
        # find by hand — that is the I3 bar, and this card meets
        # it in-app.
        try:
            from voice_assistant.core.gui_facade import VERSION \
                as _help_version
            _help_version = str(_help_version)
        except Exception:  # noqa: BLE001 — unknown is honest
            _help_version = "unknown"
        help_card = self._settings_card(
            _g_advanced, "Help",
            f"VYUK {_help_version} — get help without hunting "
            "for logs. Copy your details (version included) and "
            "paste them wherever support asks, or send "
            "diagnostics from the Doctor page.")
        self.help_version_label = QLabel(f"Version: {_help_version}")
        self.help_version_label.setObjectName("cardHint")
        self.help_version_label.setWordWrap(True)
        help_card.addWidget(self.help_version_label)
        help_row = QHBoxLayout()
        self.btn_help_copy = QPushButton("Copy details for support")
        self.btn_help_copy.clicked.connect(
            self._on_help_copy_details)
        help_row.addWidget(self.btn_help_copy)
        self.btn_help_doctor = QPushButton("Open Doctor")
        self.btn_help_doctor.clicked.connect(
            lambda: self._show_page(7))
        help_row.addWidget(self.btn_help_doctor)
        self.btn_help_report = QPushButton("Report a problem…")
        self.btn_help_report.clicked.connect(self._open_report_problem)
        help_row.addWidget(self.btn_help_report)
        help_card.addLayout(help_row)
        self._help_copy_status = QLabel("")
        self._help_copy_status.setObjectName("cardHint")
        self._help_copy_status.setWordWrap(True)
        help_card.addWidget(self._help_copy_status)

        # Loophole batch 7 (#6): feedback & crash reporting —
        # opt-in, off by default, separate from sign-in. The
        # toggle writes the config field + FEEDBACK_REPORTING_ENABLED
        # in .env (the same persist shape as the Privacy card's
        # private-mode toggle). The status line says what is
        # recorded right now, and how many crash signatures sit
        # locally.
        # UI P6: Feedback & crash reports lives in Privacy &
        # permissions now (it is about what leaves the PC).
        feedback = self._settings_card(
            _g_privacy, "Feedback & crash reports",
            "Recorded on this PC only: answer feedback is a label "
            "plus a hash of the turn (never the words), crash "
            "reports are a signature only, and problem reports "
            "keep your redacted words. Nothing leaves this PC "
            "until you preview a pending report below, approve "
            "it, and send it yourself to vyuk.support@gmail.com "
            "or export it to a file. Off unless you turn it on; "
            "separate from sign-in.")
        self.chk_feedback_reporting = HudSwitch(
            text="Record feedback and crash reports on this PC")
        try:
            from voice_assistant.core.gui_facade import config as _cfg

            self.chk_feedback_reporting.setChecked(
                bool(getattr(_cfg, "feedback_reporting_enabled", False)))
        except Exception:  # noqa: BLE001 — a broken read reads off
            self.chk_feedback_reporting.setChecked(False)
        self.chk_feedback_reporting.toggled.connect(
            self._on_feedback_reporting_toggled)
        feedback.addWidget(toggle_row(self.chk_feedback_reporting))
        self._feedback_reporting_status = QLabel("")
        self._feedback_reporting_status.setObjectName("cardHint")
        self._feedback_reporting_status.setWordWrap(True)
        feedback.addWidget(self._feedback_reporting_status)
        self._feedback_pending_label = QLabel("")
        self._feedback_pending_label.setObjectName("cardHint")
        self._feedback_pending_label.setWordWrap(True)
        feedback.addWidget(self._feedback_pending_label)
        self.lst_feedback_pending = QListWidget()
        self.lst_feedback_pending.setAccessibleName(
            "Pending feedback reports")
        self.lst_feedback_pending.setMaximumHeight(110)
        self.lst_feedback_pending.currentRowChanged.connect(
            self._on_feedback_pending_selected)
        feedback.addWidget(self.lst_feedback_pending)
        self._feedback_preview = QPlainTextEdit()
        self._feedback_preview.setReadOnly(True)
        self._feedback_preview.setAccessibleName(
            "Feedback report preview")
        self._feedback_preview.setPlaceholderText(
            "Select a pending report to preview exactly what "
            "would be sent. Nothing is sent from this card until "
            "you approve a report and open the email draft or "
            "export it yourself.")
        self._feedback_preview.setMaximumHeight(150)
        feedback.addWidget(self._feedback_preview)
        _feedback_row = FlowLayout(spacing=6)
        self.btn_feedback_approve = QPushButton("Approve")
        self.btn_feedback_approve.clicked.connect(
            self._on_feedback_approve)
        _feedback_row.addWidget(self.btn_feedback_approve)
        self.btn_feedback_email = QPushButton(
            "Open email draft to support")
        self.btn_feedback_email.clicked.connect(
            self._on_feedback_email)
        _feedback_row.addWidget(self.btn_feedback_email)
        self.btn_feedback_export = QPushButton("Export to file")
        self.btn_feedback_export.clicked.connect(
            self._on_feedback_export)
        _feedback_row.addWidget(self.btn_feedback_export)
        self.btn_feedback_delete = QPushButton("Delete")
        self.btn_feedback_delete.clicked.connect(
            self._on_feedback_delete)
        _feedback_row.addWidget(self.btn_feedback_delete)
        self.btn_feedback_refresh = QPushButton("Refresh list")
        self.btn_feedback_refresh.clicked.connect(
            lambda: self._refresh_feedback_pending())
        _feedback_row.addWidget(self.btn_feedback_refresh)
        feedback.addLayout(_feedback_row)
        self._feedback_action_status = QLabel("")
        self._feedback_action_status.setObjectName("cardHint")
        self._feedback_action_status.setWordWrap(True)
        feedback.addWidget(self._feedback_action_status)
        self._feedback_pending_reports = []
        self._feedback_session_approved = set()
        self._refresh_feedback_reporting_status()
        self._refresh_feedback_pending()

        # v5.65 (Wave 10 — PF-4 / PF-13 / PF-6): distribution cards.
        # Data portability: export a complete bundle (settings +
        # memory + milestones) or import one; a mismatch is
        # reported, never hidden. Models & storage: installed
        # models + sizes, removable with a clean fallback.
        # What's new: the full changelog, always retrievable.
        # UI P6: Data portability lives in Privacy &
        # permissions now (it is about taking your data away).
        port = self._settings_card(
            _g_privacy, "Data portability",
            "Take your data with you: export settings, memory and "
            "milestones as one bundle, or import a bundle into "
            "this install. Nothing is dropped silently — the "
            "import report lists what applied and what didn't. "
            "Your data is a folder; copy it and you keep "
            "everything. Copying the folder copies your memories "
            "and settings. It does not copy your Google sign-in — "
            "you sign in again on the new PC — and it does not "
            "copy your keys unless you export them separately.")
        self._w10_port_status = QLabel("")
        self._w10_port_status.setObjectName("cardHint")
        self._w10_port_status.setWordWrap(True)
        port.addWidget(self._w10_port_status)
        _port_row = QHBoxLayout()
        self.btn_w10_export = QPushButton("Export my data…")
        self.btn_w10_export.clicked.connect(self._w10_export_data)
        _port_row.addWidget(self.btn_w10_export)
        self.btn_w10_import = QPushButton("Import a bundle…")
        self.btn_w10_import.clicked.connect(self._w10_import_data)
        _port_row.addWidget(self.btn_w10_import)
        port.addLayout(_port_row)

        models = self._settings_card(
            _g_advanced, "Models & storage",
            "Installed models and how much space they use. "
            "Removing a model reclaims its space and the app "
            "falls back cleanly to the next available tier — "
            "removal never breaks it.")
        self._w10_models_label = QLabel("")
        self._w10_models_label.setObjectName("cardHint")
        self._w10_models_label.setWordWrap(True)
        models.addWidget(self._w10_models_label)
        _models_row = QHBoxLayout()
        self.btn_w10_models_refresh = QPushButton("Refresh list")
        self.btn_w10_models_refresh.clicked.connect(
            self._w10_refresh_models)
        _models_row.addWidget(self.btn_w10_models_refresh)
        self._w10_model_combo = QComboBox()
        self._w10_model_combo.setAccessibleName("Local model")
        _models_row.addWidget(self._w10_model_combo)
        self.btn_w10_model_remove = QPushButton("Remove selected")
        self.btn_w10_model_remove.clicked.connect(
            self._w10_remove_model)
        _models_row.addWidget(self.btn_w10_model_remove)
        models.addLayout(_models_row)
        try:
            self._w10_refresh_models()
        except Exception:  # noqa: BLE001 — the card must build
            pass

        whatsnew = self._settings_card(
            _g_advanced, "What's new",
            "Every public version's changes, in plain language. "
            "The startup dialog shows only what's new since your "
            "last version; this list always shows everything public.")
        # UI P9 (P4 follow-up): the real ChangelogWidget lives
        # here now — one nested card per pending entry, or the
        # shared EmptyState when up to date — instead of the
        # plain-text blob. Its title label is "cardTitle", not
        # "sectionTitle", so the Settings search map keeps
        # exactly one "What's new" entry (this card).
        try:
            from voice_assistant.gui.changelog_widget import (
                ChangelogWidget as _ChangelogWidget)
            from voice_assistant.core.gui_facade import changelog as _cl
            self._w10_whatsnew_widget = _ChangelogWidget(
                entries=_cl.public_entries())
            whatsnew.addWidget(self._w10_whatsnew_widget)
        except Exception:  # noqa: BLE001 — the card must build
            self._w10_whatsnew_widget = None
            self._w10_whatsnew_label = QLabel(
                "Changelog is unavailable right now.")
            self._w10_whatsnew_label.setObjectName("cardHint")
            self._w10_whatsnew_label.setWordWrap(True)
            whatsnew.addWidget(self._w10_whatsnew_label)

        # UI P6: Power & network lives in Usage & cost now
        # (it is about what the PC spends running her).
        power = self._settings_card(
            _g_cost, "Power & network",
            "On battery, background checks slow down and local "
            "inference throttles; on a metered connection, model "
            "downloads and updates pause. Everything resumes on "
            "AC power and an unmetered connection.")
        self.power_status_label = QLabel("")
        self.power_status_label.setObjectName("cardHint")
        self.power_status_label.setWordWrap(True)
        power.addWidget(self.power_status_label)
        try:
            from voice_assistant.core.gui_facade import power_policy as _pp
            self.power_status_label.setText(clean_display_text(
                _pp.policy_summary(_pp.current_policy()), limit=400)
                or "Power state is unavailable right now.")
        except Exception:  # noqa: BLE001 — the card must build
            self.power_status_label.setText(
                "Power state is unavailable right now.")

        about = self._settings_card(_g_advanced, "About")
        about.addWidget(QLabel(f"VYUK — version {VERSION} · Premium"))
        # UX-safe batch: the skill count and the brain phrase are
        # LIVE, never hard-coded. The count comes from the same
        # registry source the Skills page uses; the brain phrase
        # follows the selected engine (BrainMixin._brain_engine,
        # same MainWindow — no new settings channel). A failed
        # count read shows no count rather than a wrong one (the
        # Skills page's rule). The world-view name left the label
        # with the feature (removed 2026-11-05). NOTE:
        # this label reflects the engine at settings-build time;
        # switching engines in this same page does not rewrite it
        # until the page is rebuilt.
        try:
            from voice_assistant.core.gui_facade import tools as _count_registry  # Phase 4 S1b INTENTIONAL: registry split to funnel
            _skill_count = len(_count_registry.get_declarations())
        except Exception:  # noqa: BLE001 — no count, not a wrong count
            _skill_count = None
        about_hint = QLabel(
            _about_hint_text(_skill_count, self._brain_engine()))
        about_hint.setObjectName("cardHint")
        about_hint.setWordWrap(True)
        about.addWidget(about_hint)
        # Phase 4 (D-P4-26): what Undo covers, stated where the
        # app is described — recorded: settings changes, file
        # writes, extension state; not recorded: a message sent,
        # a payment completed.
        undo_hint = QLabel(
            "Undo covers settings changes, file writes, and "
            "extension state. It can't undo a message sent or a "
            "payment completed.")
        undo_hint.setObjectName("cardHint")
        undo_hint.setWordWrap(True)
        about.addWidget(undo_hint)
        self.btn_updates = QPushButton("Check for updates")
        self.btn_updates.clicked.connect(self._on_updates_clicked)
        about.addWidget(self.btn_updates)
        self.update_label = QLabel("")
        self.update_label.setObjectName("cardHint")
        self.update_label.setWordWrap(True)
        about.addWidget(self.update_label)
        # Updates Phase 3 (U-12): live download progress — a
        # label plus Pause/Cancel, all hidden until a download
        # is actually staging. The label is filled by the
        # 500 ms poll in BrainServicesMixin
        # (_refresh_update_progress); the buttons call
        # _on_pause_update_clicked / _on_cancel_update_clicked
        # there. Nothing here starts a download.
        self.update_progress_label = QLabel("")
        self.update_progress_label.setObjectName("cardHint")
        self.update_progress_label.setWordWrap(True)
        self.update_progress_label.setVisible(False)
        about.addWidget(self.update_progress_label)
        update_progress_row = QHBoxLayout()
        self.btn_pause_update = QPushButton("Pause")
        self.btn_pause_update.clicked.connect(
            self._on_pause_update_clicked)
        self.btn_pause_update.setVisible(False)
        update_progress_row.addWidget(self.btn_pause_update)
        self.btn_cancel_update = QPushButton("Cancel download")
        self.btn_cancel_update.clicked.connect(
            self._on_cancel_update_clicked)
        self.btn_cancel_update.setVisible(False)
        update_progress_row.addWidget(self.btn_cancel_update)
        update_progress_row.addStretch()
        about.addLayout(update_progress_row)
        # Updates Phase 3 (U-11): the metered-unknown choice —
        # "Download anyway" (the only path that sets
        # allow_on_unknown_metered, after this explicit tap)
        # and "Not now" (back to the pre-download state). Both
        # hidden until _on_update_stage_completed shows them
        # for a "metered_unknown" result.
        metered_row = QHBoxLayout()
        self.btn_download_anyway = QPushButton("Download anyway")
        self.btn_download_anyway.clicked.connect(
            self._on_metered_download_anyway_clicked)
        self.btn_download_anyway.setVisible(False)
        metered_row.addWidget(self.btn_download_anyway)
        self.btn_metered_not_now = QPushButton("Not now")
        self.btn_metered_not_now.clicked.connect(
            self._on_metered_not_now_clicked)
        self.btn_metered_not_now.setVisible(False)
        metered_row.addWidget(self.btn_metered_not_now)
        metered_row.addStretch()
        about.addLayout(metered_row)
        # Updates Phase 2 (D-UPD-07): "Join early updates" —
        # the Settings surface for the early cohort. Writes via
        # set_cohort_opt_in("early", ...) through
        # _on_early_updates_toggled (BrainServicesMixin); the
        # voice tool join_early_updates writes the same seam.
        # "internal" is never offered here — the toggle only
        # ever writes "early". The initial state is read from
        # the cohorts file at build; a voice join/leave while
        # Settings is already open shows on the next card
        # refresh (Phase 3: _refresh_early_updates_checkbox
        # re-reads the file after every check/stage completes).
        self.chk_early_updates = HudSwitch(
            text="Join early updates")
        self.chk_early_updates.setToolTip(
            "Get new VYUK versions before the general rollout. "
            "Turn it off any time to go back to the general "
            "rollout.")
        try:
            from voice_assistant.core.gui_facade import (
                updater_policy as _pol)
            self.chk_early_updates.setChecked(
                "early" in _pol.opted_in_cohorts())
        except Exception:  # noqa: BLE001 — unknown reads as off
            self.chk_early_updates.setChecked(False)
        self.chk_early_updates.toggled.connect(
            self._on_early_updates_toggled)
        about.addWidget(toggle_row(self.chk_early_updates))
        # S12 (S1+S2): reach the files behind the app — her
        # data folder, and what she has been doing lately.
        about_row = QHBoxLayout()
        self.btn_open_data = QPushButton("Open data folder")
        self.btn_open_data.clicked.connect(self._open_data_folder)
        about_row.addWidget(self.btn_open_data)
        self.btn_activity = QPushButton("Recent activity")
        self.btn_activity.clicked.connect(self._show_recent_activity)
        about_row.addWidget(self.btn_activity)
        # Installer Phase 4 (I3): the in-app Help entry — the
        # support page with the app version prefilled (the
        # version comes from the real constant, never typed).
        self.btn_help = QPushButton("Get help")
        self.btn_help.setAccessibleName("Get help")
        self.btn_help.setToolTip(
            "Get help — opens the support page with your VYUK "
            f"version ({VERSION}) already filled in.")
        self.btn_help.clicked.connect(self._on_help_clicked)
        about_row.addWidget(self.btn_help)
        about_row.addStretch()
        about.addLayout(about_row)
        self._update_info: dict | None = None
        self._update_busy = False
        # Updates Phase 3 (U-11): set ONLY by the explicit
        # "Download anyway" tap, consumed (and cleared) by the
        # one _on_updates_clicked stage it triggers.
        self._update_allow_unknown_metered = False
        self._update_progress_timer = None
        try:
            from voice_assistant.core.gui_facade import updater as _updater  # Phase 3 H1: moved to core/health/
            _pending = _updater.pending_update()
        except Exception:  # noqa: BLE001 — the About card must build
            _pending = None
        if isinstance(_pending, dict) and _pending.get(
                "manual_install") is True:
            self.update_label.setText(clean_display_text(
                _pending.get("message"), limit=300)
                or "Download the new installer to update.")
        elif isinstance(_pending, dict) and _pending:
            self.update_label.setText(
                f"VYUK {clean_display_text(_pending.get('version'), limit=40)}"
                " is downloaded \u2014 "
                "restart VYUK to install it.")
            self.btn_updates.setEnabled(False)
            self.btn_updates.setText("Ready to install on restart")
        # Loophole batch 6 (#9): the update's two undo seams.
        # Roll back to the previous build (only when an update
        # backup exists) and discard a downloaded update (only
        # when one is staged). Both are plain buttons on this
        # card — never voice-triggered, never automatic. Their
        # visibility is refreshed by _refresh_update_buttons()
        # after any update action.
        update_actions = QHBoxLayout()
        self.btn_rollback = QPushButton("Roll back to previous build")
        self.btn_rollback.clicked.connect(self._on_rollback_clicked)
        update_actions.addWidget(self.btn_rollback)
        self.btn_discard_update = QPushButton("Discard downloaded update")
        self.btn_discard_update.clicked.connect(
            self._on_discard_update_clicked)
        update_actions.addWidget(self.btn_discard_update)
        update_actions.addStretch()
        about.addLayout(update_actions)
        # Updates Phase 4: why the last rollback happened, in
        # plain words ("VYUK 6.4.0 wouldn't start, so you're
        # back on 6.3.0."). Hidden unless a rollback was ever
        # recorded for the build now running; the text is set by
        # _refresh_update_buttons(), which runs at build time
        # (below) and after every update action.
        self.update_rollback_reason_label = QLabel("")
        self.update_rollback_reason_label.setWordWrap(True)
        self.update_rollback_reason_label.setVisible(False)
        about.addWidget(self.update_rollback_reason_label)
        # Mac Phase 7 (Group C): Uninstall VYUK… — darwin only.
        # The button shows the delete-my-data choice (default
        # keep, PF-24) and moves the .app to the Trash via Finder;
        # the handler lives in window_brain_services.py beside
        # the other About-card update actions. Drag-to-Trash
        # remains the primary uninstall on Mac; this is the
        # in-app path for users who look for it in Settings.
        if sys.platform == "darwin":
            self.btn_uninstall_mac = QPushButton("Uninstall VYUK…")
            self.btn_uninstall_mac.clicked.connect(
                self._on_uninstall_clicked)
            about.addWidget(self.btn_uninstall_mac)
        self._refresh_update_buttons()

    def _on_help_clicked(self):
        """About card → Get help (installer Phase 4, I3): open the
        support page with the app version prefilled
        (core/support_link — the version comes from the real
        constant). A failed open is silent — Help must never
        break Settings."""
        try:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices

            from voice_assistant.core import support_link as _sl

            if QDesktopServices.openUrl(QUrl(_sl.support_url())):
                from voice_assistant.core.gui_facade import (
                    record_family as _rf)

                _rf.record_egress_quiet(
                    "browser", "browser-request",
                    purpose="to open the support page")
        except Exception:  # noqa: BLE001 — Help never breaks Settings
            pass

    # ------------------------------------------------- UI Phase 5 Home hub
    # (D-P5-15): the ONE place a hub is configured. Host in .env,
    # token in the secrets store (never plaintext, never shown),
    # allowlist in .env beside the host. ONE button tests the
    # connection and saves — a failed test saves NOTHING (S-P5-03);
    # there is no separate Save button to drift from the test.
    def _build_cost_cards(self, _g_cost):
        """UI P6 (§6.2): Usage & cost — the cost summary card.
        Reads the live ledger (gui/window_cost.cost_summary +
        render_cost_text, 2-decimal dollars) and a "View full
        ledger" button opening the ledger dialog (the same
        dialog the System status card's Cost ledger button
        opens). The card's status line refreshes with the
        Settings summary (see _refresh_cost_card)."""
        cost = self._settings_card(
            _g_cost, "Usage & cost",
            "What VYUK spends, in plain dollars — today, this "
            "month, and per brain. Free tiers stay free; a BYOK "
            "key spends against your own provider account.")
        self._cost_card_label = QLabel("")
        self._cost_card_label.setObjectName("cardHint")
        self._cost_card_label.setWordWrap(True)
        cost.addWidget(self._cost_card_label)
        self.btn_cost_full_ledger = QPushButton("View full ledger…")
        self.btn_cost_full_ledger.clicked.connect(self._open_cost_ledger)
        cost.addWidget(self.btn_cost_full_ledger)
        self._refresh_cost_card()

    def _refresh_cost_card(self):
        """The Usage & cost card's status line — the ledger's
        plain text, or an honest "not yet available". Never
        raises."""
        try:
            from voice_assistant.gui.window_cost import (
                cost_summary as _cost_summary,
                render_cost_text as _render_cost)
            label = getattr(self, "_cost_card_label", None)
            if label is not None:
                label.setText(clean_display_text(
                    _render_cost(_cost_summary()), limit=600)
                    or "Usage could not be read.")
        except Exception:  # noqa: BLE001 — a status line never
            try:
                label = getattr(self, "_cost_card_label", None)
                if label is not None:
                    label.setText("Usage could not be read.")
            except Exception:
                pass

    def _build_devices_cards(self, _g_devices):
        """UI P9 (P6 follow-up): Devices — the live Devices page
        content, in the section, not a link card. The Devices
        page itself (stack 14) is unchanged and still reachable
        from the nav; this is a second DevicesPage instance
        (the page has no timer and no polling — manual refresh
        + on-show re-read only — so a second instance costs
        nothing and the two can never drift apart by more than
        one manual refresh). It renders lazily: the first
        refresh runs when the Devices section is selected (see
        _select_settings_section), so the build-time search map
        sees only this card plus the page's drawer title
        ("Device") — not the page's room titles, which render
        only on refresh (see the P6 census pin note)."""
        devices = self._settings_card(
            _g_devices, "Devices",
            "The devices on your network — this PC, the phone "
            "companion, and anything VYUK can reach. This is the "
            "live Devices page, right here in Settings.")
        try:
            from .window_pages_p5 import DevicesPage as _DevicesPage

            self._settings_devices_page = _DevicesPage(self)
            devices.addWidget(self._settings_devices_page)
        except Exception:  # noqa: BLE001 — the card must build
            self._settings_devices_page = None
            devices.addWidget(QLabel(
                "Devices is unavailable on this machine."))

    def _build_ha_card(self, _g_connect):
        from voice_assistant.core.gui_facade import (
            home_assistant_config as _hac)
        card = self._settings_card(
            _g_connect, "Home hub",
            "Connect a Home Assistant instance on your network. "
            "Public-internet hubs are refused. Enter an address "
            "such as http://192.168.1.10:8123 - plain HTTP is "
            "allowed on your home network, and the token then "
            "travels unencrypted on that network, so anything "
            "else on the network could read it. HTTPS with a "
            "trusted certificate also works. The token is stored "
            "protected, never in plaintext, and never shown "
            "again.")
        self._ha_config_mod = _hac
        host_row = QHBoxLayout()
        host_label = QLabel("Hub address")
        host_label.setObjectName("cardHint")
        host_row.addWidget(host_label)
        self._ha_host_edit = QLineEdit()
        self._ha_host_edit.setPlaceholderText(
            "http://192.168.1.10:8123")
        self._ha_host_edit.setAccessibleName(
            "Home Assistant hub address")
        host_row.addWidget(self._ha_host_edit, stretch=1)
        card.addLayout(host_row)
        self._ha_http_warning = QLabel("")
        self._ha_http_warning.setObjectName("cardHint")
        self._ha_http_warning.setWordWrap(True)
        self._ha_http_warning.setVisible(False)
        card.addWidget(self._ha_http_warning)
        self._ha_host_edit.textChanged.connect(
            lambda _t="": self._ha_update_http_warning())
        token_row = QHBoxLayout()
        token_label = QLabel("Long-lived access token")
        token_label.setObjectName("cardHint")
        token_row.addWidget(token_label)
        self._ha_token_edit = QLineEdit()
        self._ha_token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._ha_token_edit.setPlaceholderText(
            "Paste a token from Home Assistant → Profile → "
            "Long-lived access tokens")
        self._ha_token_edit.setAccessibleName(
            "Home Assistant long-lived access token")
        token_row.addWidget(self._ha_token_edit, stretch=1)
        card.addLayout(token_row)
        btn_row = QHBoxLayout()
        self._ha_test_btn = QPushButton("Test connection and save")
        self._ha_test_btn.setObjectName("chipBtn")
        self._ha_test_btn.clicked.connect(self._ha_test_and_save)
        btn_row.addWidget(self._ha_test_btn)
        self._ha_discover_btn = QPushButton("Discover entities")
        self._ha_discover_btn.setObjectName("chipBtn")
        self._ha_discover_btn.clicked.connect(self._ha_discover)
        btn_row.addWidget(self._ha_discover_btn)
        self._ha_remove_btn = QPushButton("Remove hub")
        self._ha_remove_btn.setObjectName("chipBtn")
        self._ha_remove_btn.clicked.connect(self._ha_remove_hub)
        btn_row.addWidget(self._ha_remove_btn)
        btn_row.addStretch()
        card.addLayout(btn_row)
        self._ha_status = QLabel("")
        self._ha_status.setObjectName("cardHint")
        self._ha_status.setWordWrap(True)
        card.addWidget(self._ha_status)
        # The allowlist editor: one row per discovered entity —
        # Allow checkbox, name + entity id, room field, and the
        # Assist-exposed checkbox. The Assist tick is user-asserted
        # (no REST source exists for it — the Devices page gates
        # controls on it, so only tick it for entities actually
        # exposed to Assist in Home Assistant). Ticks are staged
        # and saved by the next Test & save.
        self._ha_assist_hint = QLabel(
            "Only tick “Exposed to Assist” for entities actually "
            "exposed to Assist in Home Assistant — the Devices "
            "page will only offer controls for ticked entities.")
        self._ha_assist_hint.setObjectName("cardHint")
        self._ha_assist_hint.setWordWrap(True)
        card.addWidget(self._ha_assist_hint)
        self._ha_entities_box = QVBoxLayout()
        self._ha_entities_box.setSpacing(6)
        card.addLayout(self._ha_entities_box)
        self._ha_unsaved_hint = QLabel(
            "Changes not yet saved — Test connection and save to "
            "save them.")
        self._ha_unsaved_hint.setObjectName("muted")
        self._ha_unsaved_hint.setWordWrap(True)
        self._ha_unsaved_hint.setVisible(False)
        card.addWidget(self._ha_unsaved_hint)
        # Configuring a hub and granting the permission are two
        # different steps — say so, with the door to Permissions.
        grant_row = QHBoxLayout()
        grant_hint = QLabel(
            "Setting up a hub does not grant VYUK permission to "
            "use your home devices — grant that in Permissions.")
        grant_hint.setObjectName("cardHint")
        grant_hint.setWordWrap(True)
        grant_row.addWidget(grant_hint, stretch=1)
        self._ha_perm_btn = QPushButton("Open Permissions")
        self._ha_perm_btn.setObjectName("chipBtn")
        self._ha_perm_btn.clicked.connect(
            lambda: self.show_settings_card("Permissions"))
        grant_row.addWidget(self._ha_perm_btn)
        card.addLayout(grant_row)
        self._ha_staged = {}
        self._ha_discovered = {}
        self._ha_refresh_card()

    def _ha_staged_allowlist(self):
        """{entity_id: room} from the staged ticks (allowed only)."""
        staged = getattr(self, "_ha_staged", {})
        if not isinstance(staged, dict):
            return {}
        out = {}
        for eid, entry in staged.items():
            if not isinstance(eid, str) or not isinstance(
                    entry, dict):
                continue
            room = clean_display_text(entry.get("room"), limit=80)
            if entry.get("allow") is True and room:
                out[clean_display_text(eid, limit=160)] = room
        return out

    def _ha_staged_exposed(self):
        """Assist-exposed set from the staged ticks — allowed
        entities only (an exposed-but-unallowed entity can never
        be controlled, so it is not stored as exposed)."""
        staged = getattr(self, "_ha_staged", {})
        if not isinstance(staged, dict):
            return set()
        return {clean_display_text(eid, limit=160)
                for eid, entry in staged.items()
                if isinstance(eid, str) and isinstance(entry, dict)
                and entry.get("allow") is True
                and entry.get("assist") is True}

    def _ha_entered_token(self):
        """The token to test with: the field when filled, else the
        stored token (an empty field reuses it — the token is
        never shown, so it can never be re-typed from here)."""
        entered = self._ha_token_edit.text().strip()
        if entered:
            return entered
        try:
            token, _status = self._ha_config_mod.load_ha_token()
        except Exception:
            return ""
        return token.strip() if isinstance(token, str) else ""

    def _ha_update_http_warning(self):
        warning = ""
        try:
            warning = clean_display_text(
                self._ha_config_mod.ha_plain_http_warning(
                    self._ha_host_edit.text()), limit=300)
        except Exception:
            warning = ("The hub address could not be checked — "
                       "plain HTTP would send the token "
                       "unencrypted on this network.")
        self._ha_http_warning.setText(warning)
        self._ha_http_warning.setVisible(bool(warning))

    def _ha_refresh_card(self):
        """Fill the card from the stored config (on build, and
        after every save/remove)."""
        try:
            cfg = self._ha_config_mod.load_ha_config()
            if not isinstance(cfg, dict):
                raise ValueError("hub config unavailable")
        except Exception:
            try:
                self._ha_status.setText(
                    "Hub settings could not be read — anything "
                    "typed here is kept, and nothing was changed.")
            except Exception:
                pass
            return
        host = clean_display_text(cfg.get("host"), limit=200)
        typed_host = self._ha_host_edit.text().strip()
        if not typed_host:
            self._ha_host_edit.setText(host)
        if cfg.get("has_token") is True:
            self._ha_token_edit.setPlaceholderText(
                "Token saved \u2014 enter a new one to replace it")
        else:
            self._ha_token_edit.setPlaceholderText(
                "Paste a token from Home Assistant \u2192 Profile \u2192 "
                "Long-lived access tokens")
        allowlist_raw = cfg.get("allowlist")
        allowlist = {}
        if isinstance(allowlist_raw, dict):
            for eid, room in allowlist_raw.items():
                clean_eid = clean_display_text(eid, limit=160)
                if clean_eid:
                    allowlist[clean_eid] = clean_display_text(
                        room, limit=80)
        exposed_raw = cfg.get("assist_exposed")
        exposed = {clean_display_text(eid, limit=160)
                   for eid in exposed_raw
                   if isinstance(eid, str)} if isinstance(
                       exposed_raw, (list, tuple, set)) else set()
        discovered = getattr(self, "_ha_discovered", {})
        if not isinstance(discovered, dict):
            discovered = {}
            self._ha_discovered = discovered
        previous = getattr(self, "_ha_staged", {})
        if not isinstance(previous, dict):
            previous = {}
        self._ha_staged = {}
        for eid in sorted(set(discovered) | set(allowlist)
                          | set(previous)):
            if not isinstance(eid, str):
                continue
            old = previous.get(eid)
            if isinstance(old, dict) and (
                    old.get("allow") is True
                    or old.get("assist") is True
                    or clean_display_text(old.get("room"))):
                self._ha_staged[eid] = {
                    "allow": old.get("allow") is True,
                    "room": clean_display_text(
                        old.get("room"), limit=80),
                    "assist": old.get("assist") is True,
                }
            else:
                self._ha_staged[eid] = {
                    "allow": eid in allowlist,
                    "room": allowlist.get(eid, ""),
                    "assist": eid in exposed,
                }
        self._ha_rebuild_entities()
        self._ha_update_unsaved_hint()
        if cfg.get("configured") is True:
            self._ha_status.setText(
                f"Configured \u2014 hub at {host}, "
                f"{len(allowlist)} entit"
                f"{'y' if len(allowlist) == 1 else 'ies'} allowed.")
        elif host:
            self._ha_status.setText(
                "Hub address saved, but no token is stored \u2014 "
                "paste a token and test the connection.")
        else:
            self._ha_status.setText("No hub configured yet.")

    def _ha_rebuild_entities(self):
        """Rebuild the allowlist editor rows from staged + discovered."""
        # The _mem_clear_layout pattern: setParent(None) FIRST, not
        # just deleteLater — until the deferred delete lands, an
        # orphaned widget keeps answering findChildren (the orphan
        # trap from legs 51/54).
        while self._ha_entities_box.count():
            item = self._ha_entities_box.takeAt(0)
            wdg = item.widget()
            if wdg is not None:
                wdg.setParent(None)
                wdg.deleteLater()
                continue
            lay = item.layout()
            if lay is not None:
                while lay.count():
                    sub = lay.takeAt(0)
                    if sub.widget() is not None:
                        sub.widget().setParent(None)
                        sub.widget().deleteLater()
        if not self._ha_discovered and not self._ha_staged:
            return
        for eid in sorted(set(self._ha_discovered)
                          | set(self._ha_staged)):
            staged = self._ha_staged.get(eid) or {
                "allow": False, "room": "", "assist": False}
            self._ha_staged[eid] = staged
            row = QHBoxLayout()
            allow = HudSwitch(text="Allow")
            allow.setChecked(staged.get("allow") is True)
            allow.toggled.connect(
                lambda _c=False, _e=eid, _cb=allow:
                    self._ha_stage_toggle(_e, "allow", _cb.isChecked()))
            row.addWidget(toggle_row(allow))
            name = clean_display_text(
                self._ha_discovered.get(eid), limit=120) or eid
            label = QLabel(
                f"{name}\n{clean_display_text(eid, limit=160)}")
            label.setObjectName("cardHint")
            label.setWordWrap(True)
            row.addWidget(label, stretch=1)
            room = QLineEdit(clean_display_text(
                staged.get("room"), limit=80))
            room.setPlaceholderText("Room")
            room.setAccessibleName(f"Room for {eid}")
            room.textChanged.connect(
                lambda _t="", _e=eid, _f=room:
                    self._ha_stage_toggle(_e, "room", _f.text()))
            row.addWidget(room)
            assist = HudSwitch(text="Exposed to Assist")
            assist.setChecked(staged.get("assist") is True)
            assist.toggled.connect(
                lambda _c=False, _e=eid, _cb=assist:
                    self._ha_stage_toggle(_e, "assist", _cb.isChecked()))
            row.addWidget(toggle_row(assist))
            self._ha_entities_box.addLayout(row)

    def _ha_stage_toggle(self, entity_id, key, value):
        if not isinstance(entity_id, str) or key not in (
                "allow", "room", "assist"):
            return
        if not isinstance(getattr(self, "_ha_staged", None), dict):
            self._ha_staged = {}
        staged = self._ha_staged.setdefault(
            clean_display_text(entity_id, limit=160),
            {"allow": False, "room": "", "assist": False})
        if not isinstance(staged, dict):
            staged = {"allow": False, "room": "", "assist": False}
            self._ha_staged[clean_display_text(
                entity_id, limit=160)] = staged
        staged[key] = (
            clean_display_text(value, limit=80) if key == "room"
            else value is True)
        self._ha_update_unsaved_hint()

    def _ha_update_unsaved_hint(self):
        try:
            stored_allow, stored_exposed = \
                self._ha_config_mod.load_ha_allowlist()
            if not isinstance(stored_allow, dict) or not isinstance(
                    stored_exposed, (list, tuple, set)):
                raise ValueError("allowlist unavailable")
            stored_exposed = set(stored_exposed)
        except Exception:
            stored_allow, stored_exposed = None, None
        staged_allow = self._ha_staged_allowlist()
        staged_exposed = self._ha_staged_exposed()
        self._ha_unsaved_hint.setVisible(
            stored_allow is None
            or staged_allow != stored_allow
            or staged_exposed != stored_exposed)

    def _ha_test_and_save(self):
        """ONE button: validate pre-network, test live, then save
        host + token + allowlist together. A failed test saves
        NOTHING (S-P5-03) — there is no separate Save button.

        The network calls (health / get_states) run on a worker
        thread — on the GUI thread they freeze the UI on a slow
        or unreachable hub. The result lands on
        _on_ha_test_result, which does the staging + saves."""
        if getattr(self, "_ha_busy", False) is True:
            return
        hac = self._ha_config_mod
        host = self._ha_host_edit.text().strip()
        if not host:
            self._ha_status.setText("That needs the hub's address.")
            return
        token = self._ha_entered_token()
        if not token:
            self._ha_status.setText(
                "A token is needed — create a long-lived access "
                "token in Home Assistant first.")
            return
        try:
            client, reason = hac.build_ha_client_for(
                host, token, self._ha_staged_allowlist(),
                self._ha_staged_exposed())
        except Exception:
            client, reason = None, ""
        if client is None:
            self._ha_status.setText(clean_display_text(
                reason, limit=300)
                or "The hub couldn't be reached.")
            return
        self._ha_busy = True
        self._ha_pending = {"host": host, "token": token}
        _btn = getattr(self, "_ha_test_btn", None)
        if _btn is not None:
            _btn.setEnabled(False)
        self._ha_status.setText("Testing the connection…")
        worker = _HaWorker(self, "test", client)
        worker.done.connect(self._on_ha_test_result)
        self._ha_worker = worker
        try:
            worker.start()
        except Exception:
            self._ha_busy = False
            _btn = getattr(self, "_ha_test_btn", None)
            if _btn is not None:
                _btn.setEnabled(True)
            self._ha_status.setText(
                "The hub check could not start \u2014 nothing "
                "was saved.")

    def _on_ha_test_result(self, result):
        """GUI-thread landing for the test worker: stage the
        discovered entities, then save host + token + allowlist
        together. A failed test saves nothing."""
        self._ha_busy = False
        _btn = getattr(self, "_ha_test_btn", None)
        if _btn is not None:
            _btn.setEnabled(True)
        hac = self._ha_config_mod
        if not isinstance(result, dict):
            self._ha_status.setText(
                "The hub check could not be read \u2014 nothing "
                "was saved.")
            return
        err = result.get("health_error")
        if err is not None:
            try:
                line = clean_display_text(
                    hac.ha_error_line(err), limit=300)
            except Exception:
                line = ""
            self._ha_status.setText(
                line or "The hub couldn't be reached.")
            return
        states = result.get("states")
        for state in states if isinstance(
                states, (list, tuple)) else []:
            if not isinstance(state, dict):
                continue
            eid = clean_display_text(
                state.get("entity_id"), limit=160)
            if not eid:
                continue
            attrs = state.get("attributes")
            if not isinstance(attrs, dict):
                attrs = {}
            friendly = clean_display_text(
                attrs.get("friendly_name"), limit=120) or eid
            if not isinstance(
                    getattr(self, "_ha_discovered", None), dict):
                self._ha_discovered = {}
            if not isinstance(
                    getattr(self, "_ha_staged", None), dict):
                self._ha_staged = {}
            self._ha_discovered[eid] = friendly
            self._ha_staged.setdefault(
                eid, {"allow": False, "room": "", "assist": False})
        pending = getattr(self, "_ha_pending", None)
        if not isinstance(pending, dict):
            pending = {}
        host = clean_display_text(pending.get("host"), limit=200)
        token = pending.get("token", "")
        try:
            ok_token, token_msg = hac.save_ha_token(token)
        except Exception:
            ok_token, token_msg = False, ""
        if ok_token is not True:
            self._ha_status.setText(clean_display_text(
                token_msg, limit=300)
                or "The token could not be saved.")
            return
        try:
            host_saved = hac.save_ha_host(host) is True
        except Exception:
            host_saved = False
        if not host_saved:
            self._ha_status.setText(
                "The token is saved, but the hub address couldn't "
                "be saved — check the settings can be written, "
                "then try again.")
            return
        try:
            allow_saved = hac.save_ha_allowlist(
                self._ha_staged_allowlist(),
                self._ha_staged_exposed()) is True
        except Exception:
            allow_saved = False
        if not allow_saved:
            self._ha_status.setText(
                "The hub is saved, but the allowlist couldn't be "
                "saved — check the settings can be written, then "
                "try again.")
            return
        self._ha_token_edit.clear()
        self._ha_refresh_card()
        saved_line = (
            f"Saved — connected to {host}. "
            f"{len(self._ha_discovered)} entit"
            f"{'y' if len(self._ha_discovered) == 1 else 'ies'} "
            "found on the hub.")
        try:
            warning = clean_display_text(
                hac.ha_plain_http_warning(host), limit=300)
        except Exception:
            warning = ""
        if warning:
            saved_line += " " + warning
        self._ha_status.setText(saved_line)
        try:
            self._refresh_settings_card_values()
        except Exception:  # noqa: BLE001 — the value line is a nicety
            pass

    def _ha_discover(self):
        """Refresh the entity list from the hub without saving
        anything (the list is staged until the next Test & save).

        The network call runs on a worker thread; the result
        lands on _on_ha_discover_result."""
        if getattr(self, "_ha_busy", False) is True:
            return
        hac = self._ha_config_mod
        host = self._ha_host_edit.text().strip()
        if not host:
            self._ha_status.setText("That needs the hub's address.")
            return
        token = self._ha_entered_token()
        if not token:
            self._ha_status.setText(
                "A token is needed — create a long-lived access "
                "token in Home Assistant first.")
            return
        client, reason = hac.build_ha_client_for(
            host, token, self._ha_staged_allowlist(),
            self._ha_staged_exposed())
        if client is None:
            self._ha_status.setText(reason or
                                    "The hub couldn't be reached.")
            return
        self._ha_busy = True
        _btn = getattr(self, "_ha_discover_btn", None)
        if _btn is not None:
            _btn.setEnabled(False)
        self._ha_status.setText("Discovering entities…")
        worker = _HaWorker(self, "discover", client)
        worker.done.connect(self._on_ha_discover_result)
        self._ha_worker = worker
        try:
            worker.start()
        except Exception:
            self._ha_busy = False
            _btn = getattr(self, "_ha_discover_btn", None)
            if _btn is not None:
                _btn.setEnabled(True)
            self._ha_status.setText(
                "The hub check could not start \u2014 nothing "
                "was saved.")

    def _on_ha_discover_result(self, result):
        """GUI-thread landing for the discover worker."""
        self._ha_busy = False
        _btn = getattr(self, "_ha_discover_btn", None)
        if _btn is not None:
            _btn.setEnabled(True)
        hac = self._ha_config_mod
        if not isinstance(result, dict):
            self._ha_status.setText(
                "Discovery could not be read \u2014 nothing "
                "was saved.")
            return
        err = result.get("health_error") or result.get("states_error")
        if err is not None:
            try:
                line = clean_display_text(
                    hac.ha_error_line(err), limit=300)
            except Exception:
                line = ""
            self._ha_status.setText(
                line or "The hub couldn't be reached.")
            return
        found_ids = set()
        states = result.get("states")
        for state in states if isinstance(
                states, (list, tuple)) else []:
            if not isinstance(state, dict):
                continue
            eid = clean_display_text(
                state.get("entity_id"), limit=160)
            if not eid:
                continue
            attrs = state.get("attributes")
            if not isinstance(attrs, dict):
                attrs = {}
            if not isinstance(
                    getattr(self, "_ha_discovered", None), dict):
                self._ha_discovered = {}
            if not isinstance(
                    getattr(self, "_ha_staged", None), dict):
                self._ha_staged = {}
            self._ha_discovered[eid] = clean_display_text(
                attrs.get("friendly_name"), limit=120) or eid
            self._ha_staged.setdefault(
                eid, {"allow": False, "room": "", "assist": False})
            found_ids.add(eid)
        found = len(found_ids)
        self._ha_rebuild_entities()
        self._ha_update_unsaved_hint()
        self._ha_status.setText(
            f"Found {found} entit{'y' if found == 1 else 'ies'} on "
            "the hub — tick Allow and a room, then Test connection "
            "and save.")

    def _ha_remove_hub(self):
        """Clear the host, delete the token envelope, clear the
        allowlist. The Devices page reads not-configured after
        this, immediately."""
        hac = self._ha_config_mod
        failed = []
        for label, call in (
                ("address", lambda: hac.save_ha_host("")),
                ("token", hac.clear_ha_token_file),
                ("allowlist",
                 lambda: hac.save_ha_allowlist({}, set()))):
            try:
                result = call()
                if result is False or result == "false":
                    failed.append(label)
                elif label != "token" and result is not True:
                    failed.append(label)
            except Exception:
                failed.append(label)
        if "token" not in failed:
            try:
                cfg = hac.load_ha_config()
                if not isinstance(cfg, dict) or cfg.get(
                        "has_token") is True:
                    failed.append("token")
            except Exception:
                failed.append("token")
        if failed:
            self._ha_status.setText(
                "The hub could not be fully removed \u2014 the "
                + ", ".join(failed)
                + " may still be stored.")
            return
        self._ha_discovered = {}
        self._ha_staged = {}
        self._ha_host_edit.clear()
        self._ha_token_edit.clear()
        self._ha_refresh_card()
        self._ha_status.setText("Hub removed.")
        try:
            self._refresh_settings_card_values()
        except Exception:  # noqa: BLE001 — the value line is a nicety
            pass


    # ------------------------------------------------- v5.56 trust surfaces
    # (Stream F: PF-7 / PF-2 / PF-23 / PF-10 dialogs, opened
    # lazily so a missing trust module never breaks Settings.)
    def _open_trust_status(self):
        """PF-7 degraded-mode status dialog."""
        try:
            from voice_assistant.gui.window_trust import (
                show_degraded_mode_dialog)
            show_degraded_mode_dialog(self)
        except Exception:  # noqa: BLE001 — a dialog must not crash
            pass

    def _open_activity_feed(self):
        """PF-2 activity feed dialog."""
        try:
            from voice_assistant.gui.window_activity import (
                build_activity_dialog)
            dlg, _widgets = build_activity_dialog(self)
            dlg.finished.connect(dlg.deleteLater)
            dlg.exec()
        except Exception:  # noqa: BLE001
            pass

    def _open_egress_ledger(self):
        """PF-23 egress ledger dialog."""
        try:
            from voice_assistant.gui.window_activity import (
                build_ledger_dialog)
            dlg, _widgets = build_ledger_dialog(self)
            dlg.finished.connect(dlg.deleteLater)
            dlg.exec()
        except Exception:  # noqa: BLE001
            pass

    def _open_unified_activity(self):
        """GAPS-27 (M-V4): the unified activity dialog — chain
        human lines + per-tool ledgers + cost turns +
        data/activity.log, newest first."""
        try:
            from voice_assistant.gui.window_activity import (
                build_unified_dialog)
            dlg, _widgets = build_unified_dialog(self)
            dlg.finished.connect(dlg.deleteLater)
            dlg.exec()
        except Exception:  # noqa: BLE001
            pass

    def _open_cost_ledger(self):
        """GAPS-27 (M-V9): the cost ledger dialog."""
        try:
            from voice_assistant.gui.window_cost import (
                build_cost_dialog)
            dlg, _widgets = build_cost_dialog(self)
            dlg.finished.connect(dlg.deleteLater)
            dlg.exec()
        except Exception:  # noqa: BLE001
            pass

    def _open_today(self):
        """RET-3: the Today safety surface — today's actions,
        spend, confirmations, kill-chain state, honest undo."""
        try:
            from voice_assistant.gui.window_today import (
                build_today_dialog)
            dlg, _widgets = build_today_dialog(self)
            dlg.finished.connect(dlg.deleteLater)
            dlg.exec()
        except Exception:  # noqa: BLE001
            pass

    def _open_templates(self):
        """RET-5: the routine-template gallery — bundled
        templates to import as routines, and the user's routines
        to export as templates. Import goes through the funnel's
        confirm-gated save routine action; export shows the exact
        JSON first and only proceeds on yes."""
        try:
            from voice_assistant.gui.window_templates import (
                build_templates_dialog)
            dlg, _widgets = build_templates_dialog(self)
            dlg.finished.connect(dlg.deleteLater)
            dlg.exec()
        except Exception:  # noqa: BLE001
            pass

    def _open_memory_panel(self):
        """GAPS-27 (M-V6): the "What I remember about you"
        panel — facts with their source, recent episodes,
        per-item delete."""
        try:
            from voice_assistant.gui.window_memory_panel import (
                build_memory_dialog)
            dlg, _widgets = build_memory_dialog(self)
            dlg.finished.connect(dlg.deleteLater)
            dlg.exec()
        except Exception:  # noqa: BLE001
            pass

    def _open_report_problem(self):
        """PF-10 report-a-problem dialog. Loophole batch 7 (#6):
        the dialog is given the last assistant turn, so it can
        offer the answer-feedback row (label + turn hash, never
        the words); without a turn the row stays hidden."""
        try:
            from voice_assistant.gui.window_trust import (
                last_assistant_turn,
                show_report_problem_dialog,
            )

            turn = ""
            try:
                _thread_get = getattr(self, "_chat_thread", None)
                if callable(_thread_get):
                    turn = last_assistant_turn(_thread_get())
            except Exception:  # noqa: BLE001 — no turn, no row
                turn = ""
            show_report_problem_dialog(self, turn_text=turn)
        except Exception:  # noqa: BLE001
            pass

    def _on_help_copy_details(self):
        """Phase 18 §6b (installer plan I3): copy the support
        details — version + Doctor summary + ledger counts — to
        the clipboard, so the version is already filled in
        wherever the user pastes it. Content-free by
        construction: Doctor lines are check statuses, ledger
        lines are counts + sentences, never prompt/reply/memory
        or screen content. Never raises."""
        try:
            from PySide6.QtWidgets import QApplication
            from voice_assistant.core.gui_facade import (
                VERSION as _VERSION, record_family as _rf)
            doctor_text = ""
            try:
                page = getattr(self, "doctor_page", None)
                doctor_text = str(
                    getattr(page, "_last_report_text", "") or "")
            except Exception:  # noqa: BLE001 — no Doctor summary
                doctor_text = ""
            try:
                summary = _rf.ledger_summary()
            except Exception:  # noqa: BLE001 — no ledger lines
                summary = None
            text = "\n".join(_help_details_lines(
                str(_VERSION), doctor_text, summary))
            QApplication.clipboard().setText(text)
            label = getattr(self, "_help_copy_status", None)
            if label is not None:
                label.setText(
                    "Details copied — paste them wherever support "
                    "asks.")
        except Exception:  # noqa: BLE001 — a failed copy says so
            label = getattr(self, "_help_copy_status", None)
            if label is not None:
                label.setText("Copy failed — nothing was copied.")

    def _on_feedback_reporting_toggled(self, on: bool):
        # Loophole batch 7 (#6): persists like the Privacy
        # card's private-mode toggle (config field +
        # FEEDBACK_REPORTING_ENABLED in .env). The crash hook
        # reads the config field live at crash time, so flipping
        # it on mid-session arms the hook at once. Lives HERE,
        # beside the card that connects it — a bare
        # SettingsAdvancedCardsMixin builds this card, and a
        # handler on another mixin leaves the build raising
        # AttributeError (loophole batch 5's lesson).
        try:
            from voice_assistant.core.gui_facade import config

            on = on is True
            config.feedback_reporting_enabled = on
        except Exception:  # noqa: BLE001 — the toggle still shows
            pass
        saved = True
        try:
            saved = self._persist_config_setting(
                "FEEDBACK_REPORTING_ENABLED", "true" if on else "false")
        except Exception:
            saved = False
        self._refresh_feedback_reporting_status()
        if saved is False:
            self._note_settings_feedback(
                "Feedback recording is " + ("on" if on else "off")
                + " for this session, but it could not be saved "
                "for the next launch.")

    def _refresh_feedback_reporting_status(self):
        """Loophole batch 7 (#6): the feedback card's status line
        — plain words for what is recorded right now. Never
        raises (a broken read reads as off)."""
        label = getattr(self, "_feedback_reporting_status", None)
        if label is None:
            return
        try:
            from voice_assistant.core.gui_facade import config

            on = getattr(config, "feedback_reporting_enabled",
                         False) is True
        except Exception:  # noqa: BLE001 — a broken read reads off
            on = False
        try:
            from voice_assistant.core.gui_facade import (
                feedback_report as _fr)

            crash_count = clean_count(
                _fr.count_crash_signatures())
        except Exception:
            crash_count = None
        if on:
            text = ("On - feedback and crash signatures may be "
                    "recorded on this PC. Recording sends nothing; "
                    "a report leaves only when you approve it below "
                    "and send or export it yourself.")
        else:
            text = ("Off - nothing is recorded. Turn it on to "
                    "record feedback on this PC or record a crash "
                    "signature. Reports already filed below can "
                    "still be previewed, approved and sent.")
        if crash_count is None:
            text += " Crash signatures could not be counted."
        elif crash_count:
            text += (f" {crash_count} crash signature"
                     f"{'s' if crash_count != 1 else ''} recorded "
                     "locally.")
        try:
            label.setText(clean_display_text(text, limit=400))
        except Exception:  # noqa: BLE001 — a status line never
            pass  # breaks Settings

    def _feedback_report_key(self, report):
        if not isinstance(report, dict):
            return ("", "", "")
        return (
            clean_display_text(report.get("kind"), limit=60),
            clean_display_text(report.get("generated_at"), limit=60),
            clean_display_text(
                report.get("turn_hash")
                or report.get("words_redacted"), limit=200))

    def _feedback_report_ready(self, report):
        try:
            from voice_assistant.core.gui_facade import (
                feedback_report as _fr)

            if _fr.report_is_approved(report) is True:
                return True
        except Exception:
            pass
        approved = getattr(self, "_feedback_session_approved", set())
        if not isinstance(approved, (set, list, tuple)):
            return False
        key = self._feedback_report_key(report)
        return any(key) and key in approved

    def _selected_feedback_report(self):
        listing = getattr(self, "lst_feedback_pending", None)
        reports = getattr(self, "_feedback_pending_reports", [])
        if listing is None or not isinstance(
                reports, (list, tuple)):
            return None, None
        index = listing.currentRow()
        if isinstance(index, bool) or not isinstance(index, int):
            return None, None
        if not 0 <= index < len(reports):
            return None, None
        return index, reports[index]

    def _set_feedback_action_status(self, text):
        label = getattr(self, "_feedback_action_status", None)
        if label is not None:
            try:
                label.setText(text)
            except Exception:
                pass

    def _sync_feedback_pending_buttons(self):
        _index, report = self._selected_feedback_report()
        ready = report is not None and getattr(
            self, "_feedback_preview_ok", False) is True \
            and self._feedback_report_ready(report)
        states = (
            ("btn_feedback_approve",
             report is not None and not ready),
            ("btn_feedback_email", ready),
            ("btn_feedback_export", ready),
            ("btn_feedback_delete", report is not None),
        )
        for name, enabled in states:
            button = getattr(self, name, None)
            if button is not None:
                button.setEnabled(bool(enabled))

    def _refresh_feedback_pending(self, select_index=None):
        listing = getattr(self, "lst_feedback_pending", None)
        if listing is None:
            return
        read_failed = False
        try:
            from voice_assistant.core.gui_facade import (
                feedback_report as _fr)

            reports = _fr.pending_reports()
            if not isinstance(reports, (list, tuple)):
                raise ValueError("pending reports unavailable")
            reports = [report for report in reports
                       if isinstance(report, dict)][:200]
            titles = [clean_display_text(
                _fr.pending_report_title(report), limit=160)
                or "Pending report" for report in reports]
        except Exception:
            reports = []
            titles = []
            read_failed = True
        self._feedback_pending_reports = reports
        listing.blockSignals(True)
        try:
            listing.clear()
            for title in titles:
                listing.addItem(title)
            if reports:
                if isinstance(select_index, bool) or not isinstance(
                        select_index, int):
                    select_index = len(reports) - 1
                select_index = max(
                    0, min(select_index, len(reports) - 1))
                listing.setCurrentRow(select_index)
        finally:
            listing.blockSignals(False)
        label = getattr(self, "_feedback_pending_label", None)
        if label is not None:
            if read_failed:
                label.setText(
                    "Pending reports could not be read — this "
                    "list may be incomplete and nothing was sent.")
            elif reports:
                label.setText(
                    f"Pending reports: {len(reports)} filed on "
                    "this PC and not sent. Select one, preview "
                    "exactly what would be sent, approve it, then "
                    "open the email draft or export it. Delete a "
                    "report here once you have sent it.")
            else:
                label.setText(
                    "Pending reports: none. A report you file by "
                    "voice will wait here, unsent, until you "
                    "preview and approve it.")
        self._on_feedback_pending_selected(listing.currentRow())

    def _on_feedback_pending_selected(self, _row):
        preview = getattr(self, "_feedback_preview", None)
        _index, report = self._selected_feedback_report()
        if preview is not None:
            if report is None:
                self._feedback_preview_ok = False
                preview.setPlainText("")
            else:
                try:
                    from voice_assistant.core.gui_facade import (
                        feedback_report as _fr)

                    text = _fr.report_preview_text(report)
                    if not isinstance(text, str) or not text.strip():
                        raise ValueError("preview unavailable")
                    preview.setPlainText(
                        clean_display_text(text, limit=8000, multiline=True))
                    self._feedback_preview_ok = True
                except Exception:
                    self._feedback_preview_ok = False
                    preview.setPlainText(
                        "This report cannot be previewed safely, "
                        "so it cannot be sent. Delete it here.")
        self._sync_feedback_pending_buttons()

    def _on_feedback_approve(self):
        index, report = self._selected_feedback_report()
        if index is None or report is None:
            return
        try:
            from voice_assistant.core.gui_facade import (
                feedback_report as _fr)

            approved = _fr.approve_pending_report(
                index, expected_key=_fr.report_key(report))
        except Exception:
            approved = None
        if not isinstance(approved, dict) or not any(
                self._feedback_report_key(approved)):
            self._set_feedback_action_status(
                "Approval failed - the report is unchanged and "
                "nothing was sent.")
            return
        if not hasattr(self, "_feedback_session_approved"):
            self._feedback_session_approved = set()
        self._feedback_session_approved.add(
            self._feedback_report_key(approved))
        self._refresh_feedback_pending(select_index=index)
        self._set_feedback_action_status(
            "Approved. Nothing has been sent yet - open the "
            "email draft to vyuk.support@gmail.com and send it "
            "yourself, or export the report to a file.")

    def _on_feedback_email(self):
        _index, report = self._selected_feedback_report()
        if report is None or not self._feedback_report_ready(report):
            self._set_feedback_action_status(
                "Approve the selected report first - nothing "
                "was sent.")
            return
        try:
            from voice_assistant.core.gui_facade import (
                feedback_report as _fr)

            draft = _fr.feedback_mailto(report, approved=True)
        except Exception:
            draft = None
        if not draft:
            self._set_feedback_action_status(
                "The email draft could not be built - nothing "
                "was sent.")
            return
        try:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices

            mailto = draft.get("mailto") if isinstance(
                draft, dict) else None
            if not isinstance(mailto, str) or not mailto.lower(
                    ).startswith("mailto:"):
                raise ValueError("draft unavailable")
            opened = QDesktopServices.openUrl(QUrl(mailto)) is True
        except Exception:
            opened = False
        if opened:
            try:
                from voice_assistant.core.gui_facade import (
                    record_family as _rf)

                _rf.record_egress_quiet(
                    "diagnostics", "diagnostics",
                    purpose="you approved it; it sends when "
                            "you press send in your mail app")
            except Exception:
                pass
            self._set_feedback_action_status(
                "Email draft opened, addressed to "
                "vyuk.support@gmail.com with the previewed text "
                "as the body. It sends only when you press send "
                "in your mail app. Delete the report here once "
                "you have sent it.")
        else:
            self._set_feedback_action_status(
                "No mail app opened the draft - nothing was "
                "sent. Export the report to a file instead and "
                "attach it to an email to "
                "vyuk.support@gmail.com.")

    def _on_feedback_export(self):
        _index, report = self._selected_feedback_report()
        if report is None or not self._feedback_report_ready(report):
            self._set_feedback_action_status(
                "Approve the selected report first - nothing "
                "was exported.")
            return
        try:
            from .design_system.dialogs import HudDialog

            path = HudDialog.pick_file(
                self, "Export feedback report",
                "Choose where to save the approved report. The "
                "file holds exactly the previewed text.",
                "Text files (*.txt)", save=True,
                initial="vyuk-feedback-report.txt")
        except Exception:
            path = None
        if not path:
            return
        try:
            from voice_assistant.core.gui_facade import (
                feedback_report as _fr)

            written = _fr.export_report(report, path, approved=True)
        except Exception:
            written = None
        if written is None or written is False or not str(
                written).strip():
            self._set_feedback_action_status(
                "Export failed - no file was written.")
        else:
            self._set_feedback_action_status(
                f"Exported to {clean_display_text(str(written), limit=200)}"
                ". The file holds exactly "
                "the previewed text; attach it to an email to "
                "vyuk.support@gmail.com when you are ready.")

    def _on_feedback_delete(self):
        index, report = self._selected_feedback_report()
        if index is None or report is None:
            return
        try:
            from voice_assistant.core.gui_facade import (
                feedback_report as _fr)

            deleted = _fr.delete_pending_report(
                index, expected_key=_fr.report_key(report))
        except Exception:
            deleted = False
        if deleted is not True:
            self._set_feedback_action_status(
                "Delete failed - the report is still filed here.")
            return
        approved = getattr(self, "_feedback_session_approved", set())
        if isinstance(approved, set):
            approved.discard(self._feedback_report_key(report))
        self._refresh_feedback_pending(
            select_index=max(0, index - 1))
        self._set_feedback_action_status(
            "Deleted from this PC. Nothing was sent.")

def _about_hint_text(skill_count, engine: str) -> str:
    """About-page hint, pure (no Qt): the count is live-or-absent,
    never hard-coded, and the brain phrase follows the selected
    engine. A failed count read shows no count rather than a wrong
    one (the Skills page's rule). An unknown engine falls back to
    the cloud phrase. UX-safe batch."""
    brain_phrase = {
        "gemini": "Google's cloud brain",
        "local": "the brain on this PC",
    }.get(engine if isinstance(engine, str) else "",
          "Google's cloud brain")
    if isinstance(skill_count, bool) or not isinstance(
            skill_count, int) or not 0 <= skill_count <= 100000:
        skill_count = None
    if skill_count is None:
        return f"Thinks with {brain_phrase}, remembers, and sees."
    return (f"Thinks with {brain_phrase}, remembers, sees, "
            f"and has {skill_count} skills.")
