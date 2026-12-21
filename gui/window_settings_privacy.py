from .plain_error import clean_count, clean_display_text, plain_error_text
# Refactor Phase 1 step 5: SettingsMixin card-group mixin, moved verbatim from gui/window_settings.py.
from voice_assistant.core.gui_facade import confirm_gate
from voice_assistant.core.gui_facade import config
from voice_assistant.core.gui_facade import (
    qsettings_contains,
    qsettings_get,
    qsettings_set,
)



def _percent_of(value, default=50):
    if isinstance(value, bool) or not isinstance(
            value, (int, float)):
        return default
    number = float(value)
    if number != number or number in (
            float("inf"), float("-inf")):
        return default
    return max(0, min(100, int(round(number * 100))))


class SettingsPrivacyMixin:


    # ------------------------------------------- remembered approvals
    def _w10_export_data(self):
        """v5.65 (Wave 10 — PF-4): export settings + memory +
        milestones as one verified bundle. Phase 18 §5e: the GUI
        export calls the same seam the voice tool calls
        (backup.export_my_data) — one bundle path, one format,
        assistant.db included; the Settings-only portability
        bundle (no assistant.db) is no longer written here."""
        try:
            from .design_system.dialogs import HudDialog
            from voice_assistant.core.gui_facade import backup as _backup
            from voice_assistant.core.gui_facade import config_module as _cfg_mod
            _path = HudDialog.pick_file(
                self, "Export my data",
                "Choose where to save your data bundle. It is "
                "encrypted with your backup passphrase — without "
                "one set, the export refuses.",
                "VYUK data bundle (*.vyukbak)", save=True,
                initial="vyuk-data-bundle.vyukbak")
            if not _path:
                return
            # Loophole batch 3 (#10): an export is an encrypted
            # bundle under the stored backup passphrase — without
            # one set, the export refuses and says so (never a
            # plaintext file).
            from voice_assistant.core.gui_facade import effective_data_dir

            _passphrase = _backup.get_backup_passphrase(
                str(effective_data_dir()))
            if not _passphrase:
                self._w10_port_status.setText(
                    "Export refused: no backup passphrase is set — "
                    "set one in Settings (Advanced → Backup "
                    "passphrase) first.")
                return
            _rep = _backup.export_my_data(
                _path,
                qsettings_get=lambda k, d=None: (
                    qsettings_get(k, settings=self.settings)
                    if qsettings_contains(k, settings=self.settings)
                    else None))
            if not isinstance(_rep, dict):
                _rep = {}
            self._w10_port_status.setText(
                f"Exported {clean_count(_rep.get('settings_keys'))} "
                f"settings, "
                f"{clean_count(_rep.get('memory_files'))} memory "
                f"files, "
                f"{clean_count(_rep.get('milestone_lines'))} "
                f"milestone lines "
                f"({clean_count(_rep.get('size_bytes'))} bytes).")
        except Exception as exc:  # noqa: BLE001 — report, don't raise
            try:
                self._w10_port_status.setText(
                    f"Export failed. {plain_error_text(exc)}")
            except Exception:  # noqa: BLE001
                pass

    def _w10_import_data(self):
        """v5.65 (Wave 10 — PF-4): import a bundle; the report
        lists applied / missing / extra / failed — never hidden.
        Phase 18 §5e: the GUI import calls the same seam the
        voice tool calls (backup.import_my_data) — verify first,
        keep the pre-restore folder as a dated backup, then
        restore (assistant.db included)."""
        try:
            from .design_system.dialogs import HudDialog
            from voice_assistant.core.gui_facade import backup as _backup
            from voice_assistant.core.gui_facade import config_module as _cfg_mod
            _path = HudDialog.pick_file(
                self, "Import a data bundle",
                "Choose a data bundle to restore from. Your "
                "current data is kept as a dated backup first.",
                "VYUK data bundle (*.vyukbak *.zip)")
            if not _path:
                return
            # Loophole batch 3 (#10): an import decrypts with the
            # stored backup passphrase; a legacy plain bundle or
            # a wrong passphrase is refused by import_my_data and
            # reported in the status line below.
            _rep = _backup.import_my_data(
                _path,
                qsettings_set=lambda k, v: qsettings_set(
                    k, v, settings=self.settings))
            if not isinstance(_rep, dict):
                _rep = {}

            def _count(key):
                value = _rep.get(key)
                return len(value) if isinstance(
                    value, (list, tuple, set)) else 0
            sentence = clean_display_text(
                _rep.get("sentence"), limit=300)
            self._w10_port_status.setText(
                sentence or (
                    f"Imported: applied {_count('applied')} files, "
                    f"{_count('settings_applied')} settings; "
                    f"failed {_count('failed')}."))
            try:
                self._apply_saved_settings()
            except Exception:
                self._w10_port_status.setText(
                    self._w10_port_status.text()
                    + " Some choices could not be applied until "
                    "VYUK restarts.")
        except Exception as exc:  # noqa: BLE001 — report, don't raise
            try:
                self._w10_port_status.setText(
                    f"Import failed. {plain_error_text(exc)}")
            except Exception:  # noqa: BLE001
                pass

    def _w10_refresh_models(self):
        """v5.65 (Wave 10 — PF-13): list installed models + sizes."""
        try:
            from voice_assistant.core.gui_facade import config_module as _cfg_mod
            from voice_assistant.core.gui_facade import model_manager as _mm
            _found = _mm.discover_models(str(_cfg_mod.DATA_DIR))
            _models = _found.get("models") \
                if isinstance(_found, dict) else _found
            if not isinstance(_models, (list, tuple)):
                raise ValueError("model list unavailable")
            self._w10_model_combo.clear()
            _seen = set()
            _clean_models = []
            for _m in _models:
                _mid = clean_display_text(
                    _m.get("id", _m.get("name")) if isinstance(
                        _m, dict) else _m, limit=120)
                if not _mid or _mid in _seen:
                    continue
                _seen.add(_mid)
                _size = clean_count(
                    _m.get("size_bytes") if isinstance(_m, dict)
                    else None, cap=10 ** 15)
                _clean_models.append((_mid, _size))
            if not _clean_models:
                self._w10_models_label.setText(
                    "No models installed in the scanned locations.")
                return
            _lines = []
            _total = 0
            for _mid, _size in _clean_models:
                _total += _size
                _lines.append(f"{_mid}: {_size} bytes")
                self._w10_model_combo.addItem(_mid)
            _models = _clean_models
            self._w10_models_label.setText(
                f"{len(_models)} model(s), {_total} bytes total.\n"
                + "\n".join(_lines))
        except Exception as exc:  # noqa: BLE001 — report, don't raise
            try:
                self._w10_models_label.setText(
                    f"Model list unavailable. {plain_error_text(exc)}")
            except Exception:  # noqa: BLE001
                pass

    def _w10_remove_model(self):
        """v5.65 (Wave 10 — PF-13): remove the selected model and
        reclaim its space; the tier resolution falls back cleanly."""
        try:
            from .design_system.dialogs import HudDialog
            from voice_assistant.core.gui_facade import config_module as _cfg_mod
            from voice_assistant.core.gui_facade import model_manager as _mm
            _mid = self._w10_model_combo.currentText()
            if not _mid:
                return
            if not HudDialog.confirm(
                self, "Remove model",
                f"Remove '{_mid}' and reclaim its space? VYUK "
                "will fall back to the next available tier.",
                # UI interaction slice: a destructive question must
                # never default to Yes — Enter keeps the model.
                destructive=True):
                return
            _rep = _mm.remove_model(str(_cfg_mod.DATA_DIR), _mid)
            if _rep is False or _rep == "false" or (
                    isinstance(_rep, dict)
                    and _rep.get("ok") is not True):
                self._w10_models_label.setText(
                    f"'{clean_display_text(_mid, limit=120)}' "
                    "could not be removed — it is still installed.")
                return
            self._w10_refresh_models()
            self._w10_models_label.setText(
                f"Removed '{clean_display_text(_mid, limit=120)}'. "
                + self._w10_models_label.text())
        except Exception as exc:  # noqa: BLE001 — report, don't raise
            try:
                self._w10_models_label.setText(
                    f"Removal failed. {plain_error_text(exc)}")
            except Exception:  # noqa: BLE001
                pass

    def _on_autostart_toggled(self, checked):
        """v5.65 (Wave 10 — PF-24): autostart toggle, both ways.

        Checking records consent first (the check IS the consent)
        and then enables through the frozen mechanism; unchecking
        turns it off (removal needs no consent). A failed mechanism
        call reverts the box and reports — never a silent no-op.
        """
        if getattr(self, "_syncing_autostart", False) is True:
            return
        checked = checked is True
        try:
            from voice_assistant.core.gui_facade import lifecycle as _lc
            if checked:
                _lc.record_autostart_consent(True)
            _res = _lc.set_autostart(checked)
            if getattr(_res, "applied", None) is not True:
                self._syncing_autostart = True
                try:
                    self.chk_autostart.setChecked(not checked)
                finally:
                    self._syncing_autostart = False
            _label = getattr(self, "presence_status_label", None)
            if _label is not None:
                _label.setText(clean_display_text(
                    getattr(_res, "message", ""), limit=300)
                    or "Auto-start choice recorded.")
        except Exception as exc:  # noqa: BLE001 — never break Settings
            try:
                self._syncing_autostart = True
                try:
                    self.chk_autostart.setChecked(not checked)
                finally:
                    self._syncing_autostart = False
                _label = getattr(self, "presence_status_label", None)
                if _label is not None:
                    _label.setText(f"Auto-start could not change. {plain_error_text(exc)}")
            except Exception:  # noqa: BLE001
                pass

    # F-F402 reversal (loophole #2): a paused kind is shown with
    # this suffix in the Settings list. Kind names are tool names
    # (snake_case identifiers), so the suffix can never collide
    # with a real kind name.
    _PAUSED_SUFFIX = " — paused"

    def _allowlist_kind_of(self, item):
        """The raw kind for a list item (the paused suffix, if
        any, is display-only)."""
        text = item.text() if item is not None else ""
        if text.endswith(self._PAUSED_SUFFIX):
            return text[:-len(self._PAUSED_SUFFIX)]
        return text

    def _refresh_allowlist(self):
        """Re-read the confirm allowlist into the Settings
        list (v5.54.1). Guarded: _apply_saved_settings also
        calls this, and it may run before the card is built."""
        lst = getattr(self, "allowlist_list", None)
        if lst is None:
            return
        read_failed = False
        try:
            kinds = confirm_gate.list_allowlisted()
            if not isinstance(kinds, (list, tuple, set)):
                raise ValueError("allowlist unavailable")
            kinds = [kind for kind in kinds
                     if isinstance(kind, str)
                     and clean_display_text(kind, limit=120) == kind
                     and kind]
            kinds = list(dict.fromkeys(kinds))
        except Exception:  # noqa: BLE001 — the list says so
            kinds = []
            read_failed = True
        try:
            paused_raw = confirm_gate.list_paused_allowlisted()
            if not isinstance(paused_raw, (list, tuple, set)):
                raise ValueError("paused list unavailable")
            paused = {kind for kind in paused_raw
                      if isinstance(kind, str)}
        except Exception:
            paused = set()
            read_failed = True
        lst.clear()
        for kind in kinds:
            lst.addItem(kind + (self._PAUSED_SUFFIX
                                if kind in paused else ""))
        label = getattr(self, "allowlist_status_label", None)
        if label is not None:
            if read_failed:
                label.setText(
                    "Remembered approvals could not be read — "
                    "this list may be incomplete.")
                label.setVisible(True)
            elif kinds:
                label.setVisible(False)
            else:
                label.setText(
                    "Nothing remembered — VYUK asks before "
                    "every action that needs it.")
                label.setVisible(True)

    def _on_allowlist_remove(self):
        """Forget the selected kind (v5.54.1)."""
        lst = getattr(self, "allowlist_list", None)
        if lst is None:
            return
        item = lst.currentItem()
        if item is None:
            return
        failed = False
        try:
            if confirm_gate.revoke_kind(
                    self._allowlist_kind_of(item)) is False:
                failed = True
        except Exception:
            failed = True
        self._refresh_allowlist()
        if failed:
            label = getattr(self, "allowlist_status_label", None)
            if label is not None:
                label.setText(
                    "That approval could not be removed — it "
                    "may still be remembered.")
                label.setVisible(True)

    def _on_allowlist_resume(self):
        """Resume the selected paused kind (F-F402 reversal):
        the always-allow stands again, and VYUK stops asking
        for that kind."""
        lst = getattr(self, "allowlist_list", None)
        if lst is None:
            return
        item = lst.currentItem()
        if item is None:
            return
        failed = False
        try:
            if confirm_gate.resume_allowlist(
                    self._allowlist_kind_of(item)) is False:
                failed = True
        except Exception:
            failed = True
        self._refresh_allowlist()
        if failed:
            label = getattr(self, "allowlist_status_label", None)
            if label is not None:
                label.setText(
                    "That approval could not be resumed — it "
                    "stays paused.")
                label.setVisible(True)

    def _open_always_allow_screen(self):
        """Open the Always-allow screen (UI rethink Build 4
        §4.4): the Remembered approvals card is the entry.
        Never raises — the card stays the way back."""
        try:
            from .always_allow_dialog import (
                open_always_allow_dialog as _open)

            _open(self)
        except Exception:  # noqa: BLE001 — the card still works
            pass

    def _on_allowlist_forget_all(self):
        """Forget every remembered kind (v5.54.1)."""
        failed = 0
        try:
            kinds = confirm_gate.list_allowlisted()
            if not isinstance(kinds, (list, tuple, set)):
                raise ValueError("allowlist unavailable")
        except Exception:
            kinds = []
            failed = 1
        for kind in kinds:
            try:
                if confirm_gate.revoke_kind(kind) is False:
                    failed += 1
            except Exception:
                failed += 1
        self._refresh_allowlist()
        if failed:
            label = getattr(self, "allowlist_status_label", None)
            if label is not None:
                label.setText(
                    "Some approvals could not be forgotten — "
                    "the list above is what remains.")
                label.setVisible(True)

    def _refresh_settings_summary(self):
        """The Settings header's one live line: where VYUK thinks,
        plus the state that decides whether she can — the offline
        pack for the local brain, a saved key for the cloud brain."""
        label = getattr(self, "settings_summary_label", None)
        if label is None:
            return
        try:
            if self._brain_engine() == "local":
                tail = "her on-PC brain downloads on first connect"
                try:
                    from voice_assistant.core.gui_facade import storage_report

                    report = storage_report()
                    if not isinstance(report, dict):
                        report = {}
                    models = clean_count(
                        report.get("models_bytes"), cap=10 ** 15)
                    partial = clean_count(
                        report.get("partial_bytes"), cap=10 ** 15)
                    if models > partial:
                        tail = "on-PC brain ready on this PC"
                except Exception:  # noqa: BLE001
                    pass
                label.setText(f"Thinking on this PC · {tail}")
            else:
                if self._cloud_provider() == "groq":
                    tail = ("Groq key saved" if clean_display_text(
                        getattr(config, "groq_api_key", ""))
                            else "add a Groq key below to connect")
                else:
                    tail = ("cloud key saved" if clean_display_text(
                        getattr(config, "api_key", ""))
                            else "add a cloud key below to connect")
                label.setText(f"Thinking in the cloud · {tail}")
        except Exception:  # noqa: BLE001
            try:
                label.setText("Brain state could not be read.")
            except Exception:
                pass
        # Settings redesign §4b: the card value + voice lines
        # refresh with the header — same cadence, same callers.
        self._refresh_settings_card_values()

    def _settings_card_value(self, title: str) -> str | None:
        """The current value of one Settings card, in words
        (Settings redesign §4b). None when the card has no
        single readable value — its value line stays hidden.
        Never raises: a missing control reads as no value."""
        try:
            if title == "Voice":
                combo = getattr(self, "combo_voice", None)
                if combo is not None and combo.currentText():
                    return str(combo.currentText())
                return str(getattr(config, "voice_name", "") or "")
            if title == "Whisper hours":
                chk = getattr(self, "chk_whisper_hours", None)
                if chk is None:
                    return None
                if not chk.isChecked():
                    return "Off"
                start = getattr(self, "time_whisper_start", None)
                end = getattr(self, "time_whisper_end", None)
                if start is not None and end is not None:
                    return (f"On, {start.time().toString('HH:mm')}–"
                            f"{end.time().toString('HH:mm')}")
                return "On"
            if title == "Quiet hours":
                chk = getattr(self, "chk_calendar_quiet", None)
                return ("Meeting quiet on"
                        if chk is not None and chk.isChecked()
                        else "Meeting quiet off") if chk is not None else None
            if title == "Privacy & security":
                return ("Private mode on"
                        if getattr(config, "private_mode", False) is True
                        else "Private mode off")
            if title == "Feedback & crash reports":
                return ("Recording on this PC"
                        if getattr(
                            config, "feedback_reporting_enabled",
                            False) is True
                        else "Off")
            if title == "Briefing voice":
                chk = getattr(self, "chk_briefing_preset", None)
                return ("On" if chk is not None and chk.isChecked()
                        else "Off") if chk is not None else None
            if title == "Microphone":
                lbl = getattr(self, "lbl_input_dev", None)
                if lbl is not None and lbl.text():
                    text = str(lbl.text())
                    value = text[len("Microphone: "):] \
                        if text.startswith("Microphone: ") else text
                    return value if value.strip() not in (
                        "", "-", "\u2014") else None
                return None
            if title == "Voice bridge":
                chk = getattr(self, "chk_voice_bridge", None)
                return ("On" if chk is not None and chk.isChecked()
                        else "Off") if chk is not None else None
            if title == "Sounds":
                chk = getattr(self, "chk_sounds", None)
                if chk is None:
                    return None
                if not chk.isChecked():
                    return "Off"
                slider = getattr(self, "slider_volume", None)
                if slider is not None:
                    return f"On, volume {int(slider.value())}%"
                return "On"
            if title == "Appearance":
                lbl = getattr(self, "theme_name_label", None)
                if lbl is not None and lbl.text():
                    return str(lbl.text())
                return None
            if title == "Presence":
                chk = getattr(self, "chk_autostart", None)
                if chk is None:
                    return None
                return ("Starts with Windows"
                        if chk.isChecked() else "Starts by hand")
            if title == "Notices":
                chk = getattr(self, "chk_watch_master", None)
                return ("On" if chk is not None and chk.isChecked()
                        else "Off") if chk is not None else None
            if title == "Suggestions":
                chk = getattr(self, "chk_suggestions_enabled", None)
                return ("On" if chk is not None and chk.isChecked()
                        else "Off") if chk is not None else None
            if title in ("Screen watching", "Browser control"):
                from voice_assistant.core.gui_facade import (
                    permission_grants as _pg)

                pid = ("screen" if title == "Screen watching"
                       else "browser")
                state = str(_pg.get_state(pid) or "")
                return {"granted": "On", "allowed": "On",
                        "denied": "Off", "unknown": "Not set yet",
                        "unset": "Not set yet"}.get(state)
            if title == "Remembered approvals":
                lst = getattr(self, "allowlist_list", None)
                if lst is None:
                    return None
                count = int(lst.count())
                return (f"{count} kind{'s' if count != 1 else ''} "
                        "remembered" if count else "None remembered")
            if title == "How VYUK thinks":
                engine = str(getattr(self, "_brain_engine", lambda: "")()
                             or "") if callable(
                                 getattr(self, "_brain_engine", None)) \
                    else ""
                if engine == "local":
                    return "Thinking on this PC"
                provider = str(getattr(self, "_cloud_provider",
                                       lambda: "gemini")()
                               or "gemini") if callable(
                                   getattr(self, "_cloud_provider", None)) \
                    else "gemini"
                return ("Thinking in the cloud with Groq"
                        if provider == "groq"
                        else "Thinking in the cloud with Gemini")
            if title == "Local brain":
                code = str(getattr(config, "preferred_language", "en-gb")
                           or "en-gb")
                label = code
                try:
                    from voice_assistant.core.gui_facade import (
                        LANGUAGES as _langs)

                    for entry in _langs:
                        if str(getattr(entry, "code", "")) == code:
                            label = str(getattr(entry, "label", code))
                            break
                except Exception:  # noqa: BLE001 — the code stands
                    pass
                voice = str(getattr(config, "local_tts_voice", "") or "")
                return f"{label}" + (f" · {voice}" if voice else "")
            if title == "Backup passphrase":
                lbl = getattr(self, "backup_passphrase_label", None)
                if lbl is not None and lbl.text():
                    return ("Passphrase set" if "is set" in
                            lbl.text() and "No backup" not in
                            lbl.text() else "No passphrase set")
                return None
            if title == "Keyboard shortcuts":
                chk = getattr(self, "chk_summon_hotkey", None)
                if chk is None:
                    return None
                return ("Summon hotkey on" if chk.isChecked()
                        else "Summon hotkey off")
            if title == "A choice about watching what you do":
                chk = getattr(
                    self, "chk_continuous_display", None)
                return ("Allowed" if chk is not None
                        and chk.isChecked() else "Off") \
                    if chk is not None else None
            if title == "Your world":
                edit = getattr(self, "home_city_edit", None)
                city = clean_display_text(
                edit.text(), limit=120) if edit is not None else ""
                return f"Home city: {city}" if city else None
            if title == "What's new":
                from voice_assistant.core.gui_facade import VERSION as _v

                return f"Version {_v}"
            if title == "About":
                from voice_assistant.core.gui_facade import VERSION as _v

                return f"Version {_v}"
            if title == "Home hub":
                # UI Phase 5 (D-P5-15): the host is an address, not
                # a secret — it reads on the card. The token never
                # reads anywhere (presence only, via has_token).
                try:
                    from voice_assistant.core.gui_facade import (
                        home_assistant_config as _hac)
                except Exception:  # noqa: BLE001 — no value, hidden
                    return None
                cfg = _hac.load_ha_config()
                if not isinstance(cfg, dict):
                    return None
                host = clean_display_text(cfg.get("host"), limit=120)
                if not host:
                    return "Not configured"
                allowed = len(cfg["allowlist"]) if isinstance(cfg.get("allowlist"), (dict, list, tuple, set)) else 0
                tail = (f", {allowed} device{'s' if allowed != 1 else ''} "
                        "allowed to be controlled" if allowed else
                        ", nothing allowed to be controlled yet")
                if cfg.get("has_token") is not True:
                    return (f"{host} — no token stored" + tail)
                return f"{host}" + tail
            return None
        except Exception:  # noqa: BLE001 — no value, line hidden
            return None

    def _refresh_settings_card_values(self):
        """Settings redesign §4b: refresh every card's value
        line (current value in words), voice line (whether
        voice can change it, from the registry) and effect
        line (when a change takes effect, from the registry;
        a card whose timing is not established keeps the line
        hidden). Best-effort — a card that can't be read keeps
        its lines hidden."""
        try:
            from voice_assistant.core.gui_facade import (
                settings_search as _ss)
        except Exception:  # noqa: BLE001 — nothing to refresh from
            return
        for title, label in getattr(
                self, "_settings_card_value_labels", {}).items():
            try:
                value = self._settings_card_value(title)
                value = clean_display_text(value, limit=160)
                if value:
                    label.setText(f"Currently: {value}")
                    label.setVisible(True)
                else:
                    label.setVisible(False)
            except Exception:  # noqa: BLE001 — one card never breaks all
                continue
        for title, label in getattr(
                self, "_settings_card_voice_labels", {}).items():
            try:
                label.setText(_ss.card_voice_line(title))
                label.setVisible(True)
            except Exception:  # noqa: BLE001 — one card never breaks all
                continue
        for title, label in getattr(
                self, "_settings_card_effect_labels", {}).items():
            try:
                effect = _ss.card_effect_line(title)
                if effect:
                    label.setText(effect)
                    label.setVisible(True)
                else:
                    label.setVisible(False)
            except Exception:  # noqa: BLE001 — one card never breaks all
                continue
    def _refresh_settings_on_open(self):
        def sync(widget, value):
            if widget is None:
                return
            try:
                widget.blockSignals(True)
                widget.setChecked(value is True)
            except Exception:
                pass
            finally:
                try:
                    widget.blockSignals(False)
                except Exception:
                    pass
        try:
            sync(getattr(self, "chk_private_mode", None),
                 getattr(config, "private_mode", False))
            sync(getattr(self, "chk_feedback_reporting", None),
                 getattr(config, "feedback_reporting_enabled", False))
            sync(getattr(self, "chk_calendar_quiet", None),
                 getattr(config, "calendar_quiet_enabled", True))
            sync(getattr(self, "chk_session_provenance_lock", None),
                 getattr(config, "session_provenance_lock", False))
            sync(getattr(self, "chk_voice_auto_switch", None),
                 getattr(config, "voice_auto_switch", False))
            sync(getattr(self, "chk_browser_real_chrome", None),
                 getattr(config, "browser_allow_real_chrome_attach", False))
        except Exception:
            pass
        for attr, key in (
                ("chk_suggestions_enabled", "suggestions/enabled"),
                ("chk_suggestions_auto_act", "suggestions/auto_act"),
                ("chk_briefing_preset", "voice/briefing_preset"),
                ("chk_glass", "appearance/glass"),
                ("chk_sounds", "sounds_enabled")):
            try:
                sync(getattr(self, attr, None),
                     qsettings_get(key, settings=self.settings))
            except Exception:
                pass
        try:
            for name, widget in getattr(
                    self, "suggestion_class_checks", {}).items():
                sync(widget, qsettings_get(
                    f"suggestions/auto_act_{name}",
                    settings=self.settings))
        except Exception:
            pass
        try:
            slider = getattr(self, "slider_volume", None)
            if slider is not None:
                percent = _percent_of(qsettings_get(
                    "sounds_volume", settings=self.settings))
                slider.blockSignals(True)
                try:
                    slider.setValue(percent)
                finally:
                    slider.blockSignals(False)
                label = getattr(self, "lbl_volume", None)
                if label is not None:
                    label.setText(f"{percent}%")
        except Exception:
            pass
        for attr, key in (
                ("chk_watch_master", "watchers/enabled"),
                ("chk_watch_battery", "watchers/battery"),
                ("chk_watch_downloads", "watchers/downloads"),
                ("chk_watch_network", "watchers/network"),
                ("chk_watch_welcome", "watchers/welcome_back"),
                ("chk_watch_disk", "watchers/disk"),
                ("chk_watch_calendar", "watchers/calendar"),
                ("chk_watch_clipboard", "watchers/clipboard"),
                ("chk_watch_privacy", "watchers/privacy"),
                ("chk_watch_fullscreen", "watchers/fullscreen"),
                ("chk_watch_load", "watchers/load"),
                ("chk_watch_ambient", "watchers/ambient_light"),
                ("chk_watch_foreground", "watchers/foreground_app"),
                ("chk_media_pause", "ears/pause_while_media"),
                ("chk_connect_launch", "presence/connect_on_launch"),
                ("chk_auto_reconnect", "presence/auto_reconnect"),
                ("chk_mini_orb", "presence/mini_orb"),
                ("chk_status_strip", "presence/status_strip"),
                ("chk_summon_hotkey", "presence/summon_hotkey"),
                ("chk_briefing", "presence/briefing_enabled")):
            try:
                sync(getattr(self, attr, None),
                     qsettings_get(key, settings=self.settings))
            except Exception:
                pass
        try:
            for name, widget in getattr(
                    self, "cue_checks", {}).items():
                sync(widget, qsettings_get(
                    f"sounds/cue_{name}", settings=self.settings))
        except Exception:
            pass
        try:
            sync(getattr(self, "chk_whisper_hours", None),
                 getattr(config, "whisper_hours_enabled", False))
            for attr, field, fallback in (
                    ("time_whisper_start", "whisper_start", "22:00"),
                    ("time_whisper_end", "whisper_end", "07:00")):
                edit = getattr(self, attr, None)
                if edit is not None:
                    parsed = type(edit.time()).fromString(
                        str(getattr(config, field, fallback)
                            or fallback), "HH:mm")
                    if parsed.isValid():
                        edit.blockSignals(True)
                        edit.setTime(parsed)
                        edit.blockSignals(False)
            slider = getattr(self, "slider_whisper_factor", None)
            if slider is not None:
                slider.blockSignals(True)
                try:
                    slider.setValue(_percent_of(
                        getattr(config, "whisper_factor", 0.5)))
                finally:
                    slider.blockSignals(False)
            slider = getattr(self, "slider_briefing_speed", None)
            if slider is not None:
                slider.blockSignals(True)
                try:
                    slider.setValue(_percent_of(qsettings_get(
                        "voice/briefing_speed",
                        settings=self.settings), default=100))
                finally:
                    slider.blockSignals(False)
            edit = getattr(self, "time_briefing", None)
            if edit is not None:
                parsed = type(edit.time()).fromString(
                    str(qsettings_get(
                        "presence/briefing_time",
                        settings=self.settings) or "07:30"),
                    "HH:mm")
                if parsed.isValid():
                    edit.blockSignals(True)
                    edit.setTime(parsed)
                    edit.blockSignals(False)
        except Exception:
            pass
        try:
            from voice_assistant.core.gui_facade import (
                daily_count as _dc)

            state = _dc.DailyCountStore().read()
            sync(getattr(self, "chk_nudge", None),
                 state.get("opted_in"))
            edit = getattr(self, "time_nudge", None)
            if edit is not None:
                parsed = type(edit.time()).fromString(
                    str(state.get("nudge_time") or "07:00"),
                    "HH:mm")
                if parsed.isValid():
                    edit.blockSignals(True)
                    edit.setTime(parsed)
                    edit.blockSignals(False)
        except Exception:
            pass
        try:
            from voice_assistant.core.gui_facade import (
                firstopen_surface as _fos)

            stored = {
                _fos.PROMPT_SEEN_KEY: qsettings_get(
                    _fos.PROMPT_SEEN_KEY,
                    settings=self.settings) is True,
                _fos.CHOICE_KEY: str(qsettings_get(
                    _fos.CHOICE_KEY, settings=self.settings)
                    or ""),
            }
            sync(getattr(self, "chk_continuous_display", None),
                 _fos.gate_from_stored(stored)["enabled"])
        except Exception:
            pass
        try:
            from voice_assistant.core.gui_facade import (
                screen_watch as _sw)

            sync(getattr(self, "chk_watch_screen", None),
                 _sw.watch_enabled())
        except Exception:
            pass
        try:
            from voice_assistant.core.gui_facade import (
                voice_text_bridge as _bridge)

            sync(getattr(self, "chk_voice_bridge", None),
                 _bridge.is_voice_bridge_enabled())
            self._sync_voice_bridge_label()
        except Exception:
            pass
        try:
            state = self._autostart_enabled()
            chk = getattr(self, "chk_autostart", None)
            if chk is not None:
                if state is None:
                    chk.setEnabled(False)
                else:
                    chk.setEnabled(True)
                    sync(chk, state)
        except Exception:
            pass
        for name in ("_sync_watcher_sub_enabled",
                     "_sync_earcon_family_buttons",
                     "_sync_pace_buttons",
                     "_sync_listen_timeout_buttons",
                     "_sync_ptt_mode_buttons",
                     "_apply_ambience"):
            try:
                fn = getattr(self, name, None)
                if callable(fn):
                    fn()
            except Exception:
                pass
        for name in ("_refresh_settings_summary",
                     "_refresh_private_mode_status",
                     "_refresh_feedback_reporting_status",
                     "_refresh_calendar_quiet_status",
                     "_refresh_voice_proof_status",
                     "_refresh_cost_card", "_ha_refresh_card",
                     "_refresh_backup_passphrase_status",
                     "_refresh_allowlist",
                     "_refresh_early_updates_checkbox",
                     "_refresh_settings_store_rows"):
            try:
                fn = getattr(self, name, None)
                if callable(fn):
                    fn()
            except Exception:
                pass
