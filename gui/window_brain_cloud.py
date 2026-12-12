"""MainWindow brain mixin — API keys, cloud switch, providers, key tests (GUI split #4).

Part of the composed BrainMixin in gui/window_brain.py;
methods moved verbatim from there.
"""

import threading
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)
from voice_assistant.core.gui_facade import config


class BrainCloudMixin:

    def _save_api_key(self):
        # Thin wrapper over the generic save (the Gemini legacy
        # path inside it is unchanged); kept so existing callers
        # keep working after the key box moved into the BYOK card.
        self._save_provider_key("gemini")

    def _offer_cloud_switch(self) -> bool:
        """v5.29: the modal switch offer after a key save on the
        local brain. True only on an explicit yes; a broken popup
        answers no (never switch silently). Test suites stub this
        method — a modal would block them."""
        try:
            dlg = QDialog(self)
            dlg.setWindowTitle("VYUK — use the cloud brain?")
            dlg.setModal(True)
            layout = QVBoxLayout(dlg)
            title = QLabel("Key saved. Switch her brain to Gemini in the cloud?")
            title.setStyleSheet("font-size: 14px; font-weight: 600;")
            layout.addWidget(title)
            detail = QLabel(
                "Right now she's set to think on this PC, so Connect "
                "won't use the key you just saved. Switch to the "
                "cloud brain to use it — you can change back any "
                "time in Settings, under “How VYUK thinks”.")
            detail.setWordWrap(True)
            layout.addWidget(detail)
            row = QHBoxLayout()
            row.addStretch(1)
            btn_keep = QPushButton("Keep on this PC")
            btn_switch = QPushButton("Switch to cloud")
            row.addWidget(btn_keep)
            row.addWidget(btn_switch)
            layout.addLayout(row)
            # UI interaction slice: the safe choice is the default
            # and holds initial focus — Enter keeps, never switches.
            btn_keep.setDefault(True)
            btn_keep.setFocus()
            btn_keep.clicked.connect(dlg.reject)
            btn_switch.clicked.connect(dlg.accept)
            return dlg.exec() == QDialog.DialogCode.Accepted
        except Exception:  # noqa: BLE001 — a broken popup must not switch silently
            return False

    def _switch_engine_to(self, engine: str):
        """v5.29: move the brain engine through the Settings combo
        (its change handler persists BRAIN_ENGINE — one source of
        truth); fall back to a direct persist if the combo is not
        built yet."""
        combo = getattr(self, "combo_brain_engine", None)
        if combo is not None:
            idx = combo.findData(engine)
            if idx >= 0:
                combo.setCurrentIndex(idx)
                return
            # The combo is built but holds no such engine: say so
            # and change nothing — persisting here would leave the
            # stored engine and the combo showing different brains.
            self._notify(
                "I couldn't switch the brain — pick it in Settings "
                "under \u201cHow VYUK thinks\u201d.")
            return
        config.brain_engine = engine
        if not self._persist_config_setting("BRAIN_ENGINE", engine):
            # v5.54.1: same no-silent-failure rule as the combo
            # handler — the session value stands, the user is
            # told it will not survive a restart.
            try:
                self._notify(
                    "I couldn't save that brain choice — it "
                    "works for now, but it won't survive a "
                    "restart. Check that voice_assistant\\.env "
                    "isn't read-only or locked, then pick the "
                    "brain again.")
            except Exception:  # noqa: BLE001 — the log line stands
                pass

    def _switch_cloud_provider_to(self, provider: str):
        """Session-design Fix E: move the cloud service through the
        Settings combo (its change handler persists CLOUD_PROVIDER
        — one source of truth), mirroring _switch_engine_to; fall
        back to a direct persist if the combo is not built yet."""
        combo = getattr(self, "combo_cloud_provider", None)
        if combo is not None:
            idx = combo.findData(provider)
            if idx >= 0:
                combo.setCurrentIndex(idx)
                return
            self._notify(
                "I couldn't switch the cloud service — pick it in "
                "Settings under \u201cYour own model keys\u201d.")
            return
        config.cloud_provider = provider
        try:
            from voice_assistant.core.gui_facade import (
                save_env_setting)
            save_env_setting("CLOUD_PROVIDER", provider)
        except Exception:  # noqa: BLE001 — the session value stands; the pick is re-derived on next launch
            pass

    def _offer_provider_switch(self, provider: str, display: str,
                               *, to_cloud: bool) -> bool:
        """Session-design Fix E: the modal switch offer after a key
        save, generalized from _offer_cloud_switch (Gemini-only).
        to_cloud=True: she's on the on-PC brain, so the offer is
        to switch the brain to this provider in the cloud.
        to_cloud=False: she's already thinking in the cloud, but
        another service is selected, so the offer is to switch
        the cloud service to this provider. True only on an
        explicit yes; a broken popup answers no (never switch
        silently). Test suites stub this method — a modal would
        block them."""
        try:
            dlg = QDialog(self)
            dlg.setWindowTitle("VYUK — use the key you just saved?")
            dlg.setModal(True)
            layout = QVBoxLayout(dlg)
            if to_cloud:
                title = (f"Key saved. Switch her brain to {display} "
                         "in the cloud?")
                detail = (
                    "Right now she's set to think on this PC, so "
                    "Connect won't use the key you just saved. "
                    "Switch to the cloud brain to use it — you can "
                    "change back any time in Settings, under "
                    "“How VYUK thinks”.")
                switch_label = "Switch to cloud"
            else:
                title = (f"Key saved. Switch her cloud service to "
                         f"{display}?")
                detail = (
                    "Right now another cloud service is selected, "
                    "so Connect won't use the key you just saved. "
                    "Switch the cloud service to use it — you can "
                    "change back any time in Settings → Advanced.")
                switch_label = f"Switch to {display}"
            title_lbl = QLabel(title)
            title_lbl.setStyleSheet("font-size: 14px; font-weight: 600;")
            layout.addWidget(title_lbl)
            detail_lbl = QLabel(detail)
            detail_lbl.setWordWrap(True)
            layout.addWidget(detail_lbl)
            row = QHBoxLayout()
            row.addStretch(1)
            btn_keep = QPushButton("Keep as it is")
            btn_switch = QPushButton(switch_label)
            row.addWidget(btn_keep)
            row.addWidget(btn_switch)
            layout.addLayout(row)
            # UI interaction slice: the safe choice is the default
            # and holds initial focus — Enter keeps, never switches.
            btn_keep.setDefault(True)
            btn_keep.setFocus()
            btn_keep.clicked.connect(dlg.reject)
            btn_switch.clicked.connect(dlg.accept)
            return dlg.exec() == QDialog.DialogCode.Accepted
        except Exception:  # noqa: BLE001 — a broken popup must not switch silently
            return False

    # -------------------------------- cloud provider (v5.15, Groq)
    @staticmethod
    def _cloud_text_module():
        """core.voice.cloud_text_client, imported lazily and guarded (the
        _live_client_module pattern)."""
        try:
            from voice_assistant.core.gui_facade import cloud_text_client  # Phase 3 V1b: moved to core/voice/
            return cloud_text_client
        except Exception:  # noqa: BLE001
            return None

    def _cloud_provider(self) -> str:
        combo = getattr(self, "combo_cloud_provider", None)
        if combo is not None and combo.currentIndex() >= 0:
            value = combo.itemData(combo.currentIndex())
            if value in ("gemini", "groq"):
                return str(value)
            # Fix-up (11-7, D-A36): the two-provider literal
            # above silently dropped every BYOK pick — a switch
            # to Claude (or any table provider) fell through to
            # the stored value, so the picker never switched the
            # cloud service. Any provider in the table is a real
            # pick now; an unknown value still falls back to the
            # stored setting, never to a guess.
            try:
                from voice_assistant.core.gui_facade import (
                    TEXT_PROVIDER_TABLE as _table)

                if value in _table:
                    return str(value)
            except Exception:  # noqa: BLE001 — fall back to stored
                pass
        return str(getattr(config, "cloud_provider", "gemini")
                   or "gemini").strip().lower()

    def _on_cloud_provider_changed(self):
        provider = self._cloud_provider()
        if provider != "gemini":
            try:
                from voice_assistant.core.gui_facade import (
                    _provider_key_source as _source)
                has_key = _source(provider) != "missing"
            except Exception:
                has_key = True
            if not has_key:
                self._byok_notify(
                    "No %s key is saved yet, so VYUK will use the "
                    "on-device brain until you save one below. "
                    "Your own key is not counted against the "
                    "shared free Gemini limit."
                    % self._byok_display(provider))
        config.cloud_provider = provider
        try:
            from voice_assistant.core.gui_facade import save_env_setting
            save_env_setting("CLOUD_PROVIDER", provider)
        except Exception:  # noqa: BLE001
            pass
        self._sync_cloud_provider()
        self._refresh_settings_summary()
        # Phase 4 (D-P4-33): the service truth line re-reads the file.
        self._refresh_brain_truth()
        # Session-design Fix E: the pick changed the brain path, so
        # the idle caption re-derives (only while idle — the method
        # itself guards against touching a live session's label).
        try:
            self._apply_idle_listening_text()
        except Exception:  # noqa: BLE001 — cosmetics, guarded
            pass

    def _sync_cloud_provider(self):
        # Wave 2 Track A (Phase 11, 11-7): the provider picker +
        # key boxes moved out of the think card into the Advanced
        # BYOK card — the think card keeps only the Google
        # sign-in box, which is provider-independent (the sign-in
        # is for the free Gemini brain whatever the picked cloud
        # service is). The picker lives in the BYOK card now and
        # still carries the combo_cloud_provider attribute, so
        # _cloud_provider() above keeps reading it.
        gemini_box = getattr(self, "think_gemini_box", None)
        if gemini_box is not None:
            gemini_box.setVisible(True)

    # --------------------------------------- BYOK providers (Phase 11, 11-7)
    # One generic save/test/remove per provider, driven by the
    # provider table — the old per-provider methods at the end of
    # this section are thin wrappers over these, kept so existing
    # callers keep working.

    @staticmethod
    def _byok_table():
        """The provider table, through the facade (GUI never imports
        core directly). A missing table reads as empty — the card
        simply builds no rows, never a crash."""
        try:
            from voice_assistant.core.gui_facade import (
                TEXT_PROVIDER_TABLE as _table)

            return dict(_table)
        except Exception:  # noqa: BLE001
            return {}

    def _byok_display(self, provider: str) -> str:
        if provider == "gemini":
            return "Gemini"
        row = self._byok_table().get(provider)
        return str(row["display"]) if row else provider

    def _byok_row(self, provider: str) -> dict:
        rows = getattr(self, "_byok_rows", None)
        if isinstance(rows, dict):
            return rows.get(provider, {}) or {}
        return {}

    def _byok_notify(self, text: str):
        """A notify that never breaks the caller (a bare mixin in
        tests has no strip to write to)."""
        try:
            self._notify(text)
        except Exception:  # noqa: BLE001
            pass

    def _byok_refresh_truth(self):
        refresh = getattr(self, "_refresh_brain_truth", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:  # noqa: BLE001
                pass

    def _save_provider_key(self, provider, field=None, label=None):
        """Save one typed key. Gemini keeps its legacy path
        (config.save_api_key + the cloud-switch offer); a BYOK
        provider goes through save_provider_key (vault-first,
        the result names the backend). The field is cleared on
        a successful save — a key never sits in a widget after
        it is stored. Never raises: a failed save says so in
        the label instead."""
        provider = str(provider or "").strip().lower()
        display = self._byok_display(provider)
        row = self._byok_row(provider)
        if field is None:
            field = row.get("field")
        if field is None and provider == "gemini":
            field = getattr(self, "input_api_key", None)
        if field is None and provider == "groq":
            field = getattr(self, "input_groq_key", None)
        if label is None:
            label = row.get("status_label")
        if label is None and provider == "gemini":
            label = getattr(self, "key_test_label", None)
        if label is None and provider == "groq":
            label = getattr(self, "groq_key_test_label", None)
        key = ""
        if field is not None:
            try:
                key = field.text().strip()
            except Exception:  # noqa: BLE001
                key = ""
        if not key:
            if label is not None:
                label.setText(
                    "Paste a key first — there's nothing to save yet.")
            return
        try:
            engine = self._brain_engine()
        except Exception:  # noqa: BLE001
            engine = "local"
        if provider == "gemini":
            # Legacy path, unchanged: remember the attempt (the
            # truth line can say the save didn't land), save, and
            # offer the cloud switch when she's on the local brain.
            self._api_key_save_attempt = key
            try:
                config.save_api_key(key)
            except Exception as exc:  # noqa: BLE001
                if label is not None:
                    label.setText(f"Couldn't save that key — {exc}")
                return
            if field is not None:
                field.clear()
            if engine == "local":
                if self._offer_cloud_switch():
                    self._switch_engine_to("gemini")
                    self._byok_notify(
                        "Key saved, and she's now set to think "
                        "with Gemini in the cloud. You're ready to "
                        "Connect.")
                else:
                    self._byok_notify(
                        "Key saved. Right now she's set to think on "
                        "this PC, so Connect will use the on-PC brain "
                        "— the cloud key works once she's set to think "
                        "in the Cloud (Settings → “How VYUK thinks”).")
            else:
                # Session-design Fix E: on the cloud brain, the key
                # only drives Connect when Gemini is the SELECTED
                # cloud service — a DeepSeek pick leaves it sitting
                # unused, exactly the flaw the owner hit. Offer the
                # switch on the spot instead of going quiet.
                try:
                    selected = self._cloud_provider()
                except Exception:  # noqa: BLE001
                    selected = "gemini"
                if selected != "gemini":
                    if self._offer_provider_switch(
                            "gemini", "Gemini", to_cloud=False):
                        self._switch_cloud_provider_to("gemini")
                        self._byok_notify(
                            "Key saved, and she's now set to use "
                            "Gemini. You're ready to Connect.")
                    else:
                        self._byok_notify(
                            "Key saved. Another cloud service is "
                            "selected right now, so Connect won't use "
                            "this key until Gemini is picked in "
                            "Settings → Advanced.")
                else:
                    self._byok_notify("Key saved. You're ready to Connect.")
            self._sync_test_key_button()
            self._byok_refresh_truth()
            self._refresh_byok_row("gemini")
            return
        # BYOK provider: vault-first, honestly labelled.
        try:
            from voice_assistant.core.gui_facade import (
                save_provider_key as _save)

            result = _save(provider, key)
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "reason": str(exc),
                      "provider": provider}
        if not (isinstance(result, dict) and result.get("ok")):
            reason = (result.get("reason", "could not store the key")
                      if isinstance(result, dict)
                      else "could not store the key")
            if label is not None:
                label.setText(f"Couldn't save that key — {reason}")
            return
        if field is not None:
            field.clear()
        source = result.get("source", "keyring")
        if source == "keyring":
            saved_line = f"{display} key saved in your OS vault."
        else:
            saved_line = (f"{display} key saved — stored in the app's "
                          "settings file, not the OS vault.")
        warning = result.get("warning")
        if warning:
            saved_line += f" {warning}"
        # Session-design Fix E: the key only drives Connect when
        # she's thinking in the cloud AND this provider is the
        # selected cloud service — so a save that can't serve
        # offers the switch on the spot instead of only saying
        # so. (The old Groq save just notified; the key then sat
        # unused until the user found the picker themselves.)
        try:
            selected = self._cloud_provider()
        except Exception:  # noqa: BLE001
            selected = "gemini"
        if engine == "local":
            if self._offer_provider_switch(
                    provider, display, to_cloud=True):
                self._switch_engine_to("gemini")
                self._switch_cloud_provider_to(provider)
                self._byok_notify(
                    saved_line + f" She's now set to think with "
                    f"{display} in the cloud. You're ready to "
                    "Connect.")
            else:
                self._byok_notify(
                    saved_line + " Right now she's set to think on "
                    "this PC, so Connect will use the on-PC brain — "
                    "the key applies when she's set to Cloud with "
                    f"{display} as the cloud service (Settings → "
                    "Advanced → Your own model keys).")
        elif selected != provider:
            if self._offer_provider_switch(
                    provider, display, to_cloud=False):
                self._switch_cloud_provider_to(provider)
                self._byok_notify(
                    saved_line + f" She's now set to use {display}. "
                    "You're ready to Connect.")
            else:
                current = self._byok_display(selected)
                self._byok_notify(
                    saved_line + f" {current} is the selected cloud "
                    "service right now — the key applies when "
                    f"{display} is picked in Settings → Advanced.")
        else:
            self._byok_notify(saved_line + " You're ready to Connect.")
        self._byok_refresh_truth()
        self._refresh_byok_row(provider)

    def _remove_provider_key(self, provider):
        """Delete one provider key from both backends (verified
        scan) and refresh the row. The provider choice is
        untouched — the provider simply becomes unservable."""
        provider = str(provider or "").strip().lower()
        display = self._byok_display(provider)
        try:
            from voice_assistant.core.gui_facade import (
                delete_provider_key as _delete)

            result = _delete(provider)
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "reason": str(exc),
                      "provider": provider}
        if isinstance(result, dict) and result.get("ok"):
            self._byok_notify(f"Removed the {display} key.")
        else:
            reason = (result.get("reason", "could not remove the key")
                      if isinstance(result, dict)
                      else "could not remove the key")
            self._byok_notify(
                f"Couldn't remove the {display} key — {reason}")
        self._byok_refresh_truth()
        self._refresh_byok_row(provider)

    def _save_byok_cap(self, provider, field=None):
        """Save one provider's monthly cap (USD). Empty clears
        it (no cap — BYOK use stays blocked until one is set);
        a non-number leaves the saved cap untouched and says so."""
        provider = str(provider or "").strip().lower()
        table = self._byok_table()
        prow = table.get(provider)
        if prow is None:
            return
        row = self._byok_row(provider)
        if field is None:
            field = row.get("cap_field")
        if field is None:
            return
        raw = ""
        try:
            raw = field.text().strip()
        except Exception:  # noqa: BLE001
            raw = ""
        display = self._byok_display(provider)
        cap_field = prow["model_field"].replace(
            "_model", "_monthly_cap_usd")
        cap_env = prow["model_env"].replace(
            "_MODEL", "_MONTHLY_CAP_USD")
        try:
            from voice_assistant.core.gui_facade import (
                save_env_setting as _save_env)
        except Exception:  # noqa: BLE001
            self._byok_notify(
                f"Couldn't save the {display} cap — the settings "
                "store isn't available.")
            return
        if not raw:
            try:
                setattr(config, cap_field, None)
                _save_env(cap_env, "")
            except Exception as exc:  # noqa: BLE001
                self._byok_notify(
                    f"Couldn't clear the {display} cap — {exc}")
                return
            self._refresh_byok_row(provider)
            return
        try:
            value = float(raw)
        except ValueError:
            self._byok_notify(
                f"'{raw}' isn't a number of dollars — the {display} "
                "cap is unchanged.")
            self._refresh_byok_row(provider)
            return
        if value <= 0:
            self._byok_notify(
                f"The {display} cap has to be more than $0 a month — "
                "the cap is unchanged.")
            self._refresh_byok_row(provider)
            return
        try:
            setattr(config, cap_field, value)
            _save_env(cap_env, str(value))
        except Exception as exc:  # noqa: BLE001
            self._byok_notify(
                f"Couldn't save the {display} cap — {exc}")
            return
        self._refresh_byok_row(provider)

    def _on_byok_model_picked(self, provider):
        """The model picker writes the ACTIVE model (the
        <provider>_model field the session reads per turn) —
        the default id or the fast id (D-A28). The fast-model
        field itself is the fast path's model and is not
        rewritten by this pick."""
        provider = str(provider or "").strip().lower()
        table = self._byok_table()
        prow = table.get(provider)
        row = self._byok_row(provider)
        combo = row.get("model_combo")
        if prow is None or combo is None:
            return
        try:
            model = combo.currentData()
        except Exception:  # noqa: BLE001
            return
        if not model:
            return
        try:
            setattr(config, prow["model_field"], str(model))
            from voice_assistant.core.gui_facade import (
                save_env_setting as _save_env)

            _save_env(prow["model_env"], str(model))
        except Exception as exc:  # noqa: BLE001
            self._byok_notify(
                f"Couldn't save the {self._byok_display(provider)} "
                f"model — {exc}")

    def _sync_byok_model_combo(self, provider):
        """Point the model picker at the stored active model. A
        stored id that is neither the default nor the fast id is
        kept as a '(current)' item — never silently overwritten."""
        table = self._byok_table()
        prow = table.get(provider)
        row = self._byok_row(provider)
        combo = row.get("model_combo")
        if prow is None or combo is None:
            return
        try:
            current = str(getattr(
                config, prow["model_field"], "") or "").strip() \
                or prow["default_model"]
        except Exception:  # noqa: BLE001
            current = prow["default_model"]
        for _i in range(combo.count()):
            if combo.itemData(_i) == current:
                combo.blockSignals(True)
                combo.setCurrentIndex(_i)
                combo.blockSignals(False)
                return
        combo.blockSignals(True)
        combo.addItem(f"{current} — current", current)
        combo.setCurrentIndex(combo.count() - 1)
        combo.blockSignals(False)

    def _byok_meter_line(self, provider) -> str:
        """One plain-words meter line for the card, from
        byok_spend_meter (all figures ESTIMATE — the meter says
        so). No cap set reads as blocked, never as $0 spent."""
        display = self._byok_display(provider)
        try:
            from voice_assistant.core.gui_facade import (
                byok_spend_meter as _meter)

            meter = _meter(provider)
        except Exception as exc:  # noqa: BLE001
            return (f"Couldn't read this month's {display} spend — "
                    f"{exc}")
        if not isinstance(meter, dict) or meter.get("error"):
            detail = (meter.get("error") if isinstance(meter, dict)
                      else "no meter")
            return (f"Couldn't read this month's {display} spend — "
                    f"{detail}")
        spent = meter.get("spent_usd")
        cap = meter.get("cap_usd")
        remaining = meter.get("remaining_usd")
        projected = meter.get("projected_usd")
        if cap is None:
            return (f"No monthly cap set — set one above to use "
                    f"{display}.")
        if spent is None or remaining is None or projected is None:
            return (f"Couldn't read this month's {display} spend — "
                    "the meter came back incomplete.")
        stale = (" (prices checked a while ago — see Doctor)"
                 if meter.get("price_table_stale") else "")
        return (f"Spent ${spent:.2f} of ${cap:.2f} this month "
                f"(estimate) — ${remaining:.2f} left. Projected "
                f"${projected:.2f}.{stale}")

    def _sync_byok_test_button(self, provider):
        """Test is enabled exactly when there's a key to test —
        the field's current text. The saved key is never pulled
        into the field to test it (D-A33): it is proven when you
        connect, not from a widget."""
        row = self._byok_row(provider)
        button = row.get("test_button")
        if button is None:
            if provider == "groq":
                button = getattr(self, "btn_test_groq_key", None)
            if button is None:
                return
        testing = getattr(self, "_byok_key_testing", None)
        if isinstance(testing, dict) and testing.get(provider):
            button.setEnabled(False)
            button.setText("Testing…")
            return
        button.setText("Test key")
        field = row.get("field")
        if field is None and provider == "groq":
            field = getattr(self, "input_groq_key", None)
        text = ""
        if field is not None:
            try:
                text = field.text().strip()
            except Exception:  # noqa: BLE001
                text = ""
        button.setEnabled(bool(text))

    def _test_provider_key(self, provider, field=None, label=None):
        """One cheap validation call per provider, off the UI
        thread (the Groq Test-key shape). Tests the TYPED key
        only — the saved key is never read into the GUI for a
        test (D-A33). The result lands via
        byok_key_test_completed."""
        provider = str(provider or "").strip().lower()
        display = self._byok_display(provider)
        row = self._byok_row(provider)
        if field is None:
            field = row.get("field")
        if field is None and provider == "groq":
            field = getattr(self, "input_groq_key", None)
        if label is None:
            label = row.get("status_label")
        if label is None and provider == "groq":
            label = getattr(self, "groq_key_test_label", None)
        testing = getattr(self, "_byok_key_testing", None)
        if not isinstance(testing, dict):
            testing = {}
            self._byok_key_testing = testing
        if testing.get(provider):
            return
        key = ""
        if field is not None:
            try:
                key = field.text().strip()
            except Exception:  # noqa: BLE001
                key = ""
        if not key:
            if label is not None:
                label.setText(
                    "Paste a key first — there's nothing to test yet.")
            return
        try:
            from voice_assistant.core.gui_facade import (
                validate_provider_key as _validate)
        except Exception:  # noqa: BLE001
            if label is not None:
                label.setText(
                    "The key check isn't available in this build — "
                    "the key will be checked when you connect.")
            return
        testing[provider] = True
        self._sync_byok_test_button(provider)
        if label is not None:
            label.setText(f"Testing the key with {display}…")

        def run():
            try:
                _ok, kind, message = _validate(provider, key)
            except Exception as exc:  # noqa: BLE001
                kind, message = "unknown", str(exc)
            try:
                self.signals.byok_key_test_completed.emit(
                    provider, str(kind), str(message))
            except Exception:  # noqa: BLE001 — no signal bus here
                pass

        threading.Thread(target=run, daemon=True).start()

    def _on_byok_key_test_completed(self, provider, kind, message):
        testing = getattr(self, "_byok_key_testing", None)
        if isinstance(testing, dict):
            testing.pop(provider, None)
        self._sync_byok_test_button(provider)
        row = self._byok_row(provider)
        label = row.get("status_label")
        if label is None and provider == "groq":
            label = getattr(self, "groq_key_test_label", None)
        if label is None:
            return
        display = self._byok_display(provider)
        if kind == "ok":
            label.setText((message or "").strip()
                          or f"{display} answered — key works.")
        elif kind == "auth":
            label.setText(
                f"{display} rejected that key — check it for typos, "
                "or make a new one.")
        elif kind == "network":
            label.setText(
                f"Couldn't reach {display} — check the internet "
                "connection and try again.")
        else:
            label.setText(
                f"{display} answered unexpectedly: {message}")

    def _refresh_byok_row(self, provider):
        """Re-read one BYOK row's live state: key presence (+
        backend), test-button enablement, cap field, model picker,
        meter line. Never raises — a row that cannot be read
        keeps its last text."""
        row = self._byok_row(provider)
        if not row:
            return
        try:
            from voice_assistant.core.gui_facade import (
                _provider_key_source as _source)

            source = _source(provider)
        except Exception:  # noqa: BLE001
            source = "missing"
        label = row.get("status_label")
        if label is not None:
            if source == "keyring":
                label.setText("Key saved in your OS vault.")
            elif source == "envelope":
                label.setText(
                    "Key saved — stored in the app's settings file, "
                    "not the OS vault.")
            else:
                label.setText("No key saved.")
        # Gemini's Test button is owned by _sync_test_key_button
        # (it also enables on a SAVED key); the generic sync only
        # enables on typed text, so it must not touch that button.
        if provider != "gemini":
            self._sync_byok_test_button(provider)
        cap_field = row.get("cap_field")
        if cap_field is not None:
            table = self._byok_table()
            prow = table.get(provider)
            if prow is not None:
                try:
                    cap = getattr(config, prow["model_field"].replace(
                        "_model", "_monthly_cap_usd"), None)
                except Exception:  # noqa: BLE001
                    cap = None
                try:
                    # Fix-up (11-7, D-A37): a whole-dollar cap
                    # shows as "25", not the float repr "25.0"
                    # — the field echoes dollars the user typed,
                    # never a Python float spelling. %g keeps
                    # fractional caps ("25.5") intact.
                    cap_field.setText(
                        "" if cap is None else "%g" % float(cap))
                except Exception:  # noqa: BLE001
                    pass
        meter = row.get("meter_label")
        if meter is not None:
            try:
                meter.setText(self._byok_meter_line(provider))
            except Exception:  # noqa: BLE001
                pass
        self._sync_byok_model_combo(provider)

    def _refresh_byok_rows(self):
        rows = getattr(self, "_byok_rows", None)
        if not isinstance(rows, dict):
            return
        for provider in list(rows):
            self._refresh_byok_row(provider)

    # --- thin wrappers over the generic handlers (kept so
    # existing callers keep working after the move).
    def _save_groq_key(self):
        self._save_provider_key("groq")

    def _sync_test_groq_button(self):
        self._sync_byok_test_button("groq")

    def _test_groq_key(self):
        self._test_provider_key("groq")

    def _on_groq_key_test_completed(self, kind: str, message: str):
        # Kept for the groq signal (window_shell_frame connects
        # it); forwards to the generic handler.
        self._on_byok_key_test_completed("groq", kind, message)

    # --------------------------------------- cloud key test (v3.2)
    @staticmethod
    def _live_client_module():
        """core.voice.live_client, imported lazily and guarded (the same
        pattern as _google_services): a build without the module
        simply can't test keys — never a crash."""
        try:
            from voice_assistant.core.gui_facade import live_client  # Phase 3 V1b: moved to core/voice/
            return live_client
        except Exception:  # noqa: BLE001
            return None

    def _sync_test_key_button(self):
        """Test key is enabled exactly when there's a key to test —
        the field's current text, or the saved one — and no test is
        already running."""
        btn = getattr(self, "btn_test_key", None)
        if btn is None:
            return
        if getattr(self, "_key_testing", False):
            btn.setEnabled(False)
            btn.setText("Testing…")
            return
        btn.setText("Test key")
        field = ""
        if hasattr(self, "input_api_key"):
            field = self.input_api_key.text().strip()
        btn.setEnabled(bool(field or str(config.api_key or "").strip()))

    def _test_api_key(self):
        if getattr(self, "_key_testing", False):
            return
        key = ""
        if hasattr(self, "input_api_key"):
            key = self.input_api_key.text().strip()
        if not key:
            key = str(config.api_key or "").strip()
        label = getattr(self, "key_test_label", None)
        if not key:
            if label is not None:
                label.setText("Paste a key first — there's nothing to test yet.")
            return
        module = self._live_client_module()
        helper = getattr(module, "validate_api_key", None) if module is not None else None
        if helper is None:
            if label is not None:
                label.setText(
                    "The Google library isn't installed here, so the key "
                    "can't be tested — it will be checked when you connect.")
            return
        self._key_testing = True
        self._sync_test_key_button()
        if label is not None:
            label.setText("Testing the key with Google…")
        model = str(config.model_name or "")

        def run():
            # Fix 5: the key test is now the cloud diagnostic —
            # ONE probe, TWO doors (REST + Live, cloud_diag).
            # A REST pass no longer presents as "key works" when
            # the Live door is refused for this key+model.
            try:
                from voice_assistant.core.gui_facade import cloud_diag as _cd
                report = _cd.diagnose_cloud(key, model)
            except Exception as exc:  # noqa: BLE001
                kind, message = "unknown", str(exc)
            else:
                rest, live = report["rest"], report["live"]
                if (rest["status"] == "pass"
                        and live["status"] == "pass"):
                    kind = "ok"
                    message = (f"Key works \u2713 — REST passed, Live "
                               f"passed for '{model}'. Tier: unknown "
                               "(Google does not expose it).")
                elif live["status"] == "fail":
                    kind = live["kind"]
                    message = (f"REST: {rest['detail']} "
                               f"Live: {live['detail']}")
                elif rest["status"] == "fail":
                    kind = rest["kind"]
                    message = rest["detail"]
                else:
                    kind = "unknown"
                    message = (report["summary"] + " "
                               + live["detail"])
            self.signals.key_test_completed.emit(str(kind), str(message))

        threading.Thread(target=run, daemon=True).start()

    def _on_key_test_completed(self, kind: str, message: str):
        """Test-key verdict (worker thread → signal): one honest
        sentence per outcome, shown under the key buttons — the
        world-card feedback-label pattern, no page-jumping notify."""
        self._key_testing = False
        self._sync_test_key_button()
        label = getattr(self, "key_test_label", None)
        if label is None:
            return
        if kind == "ok":
            # Fix 5: the message is the two-door verdict from the
            # cloud diagnostic ("REST passed, Live passed ..."),
            # not the old single-door line.
            label.setText((message or "").strip()
                          or f"Key works ✓ — model '{config.model_name}' is available.")
        elif kind == "model":
            if "bidi" in (message or "").lower():
                label.setText(
                    "Key works for normal requests, but Google refused "
                    "it for live voice (not supported for "
                    "bidiGenerateContent) — try another voice model, "
                    "or a key from a project with the Gemini API "
                    "enabled.")
            else:
                label.setText(
                    "Key works, but the voice model name is wrong — VYUK "
                    "will auto-try alternates when you connect.")
        elif kind == "quota":
            # Fix 5: a quota refusal is its own verdict — it used
            # to read as "couldn't verify the key" (or "auth").
            label.setText(
                "Google refused with a quota / rate limit — this key "
                "has hit its Live usage limit for now. Wait a while, "
                "or use the on-device brain meanwhile.")
        elif kind == "auth":
            label.setText(
                "That key was rejected by Google — check it in AI "
                "Studio and paste it again.")
        elif kind == "network":
            label.setText("Couldn't reach Google from this PC.")
        elif kind == "library":
            label.setText(
                "The Google library isn't installed here, so the key "
                "can't be tested — it will be checked when you connect.")
        else:
            detail = (message or "").strip()
            if detail:
                label.setText(f"Couldn't verify the key — {detail[:160]}")
            else:
                label.setText("Couldn't verify the key.")

    def _refresh_gemini_signin_row(self):
        """Syncs the Settings Gemini sign-in row with the stored
        sign-in: the status line, the primary button's job (sign
        in, or re-test when already signed in), and the Sign out
        button. Read-only — refreshing never signs anyone in or
        out."""
        try:
            from voice_assistant.core.gui_facade import gemini_oauth as _oauth

            signed_in = _oauth.is_signed_in()
            email = _oauth.signed_in_email() if signed_in else None
        except Exception:  # noqa: BLE001 — no sign-in readable = signed out
            signed_in, email = False, None
        status = getattr(self, "gemini_signin_status", None)
        if status is not None:
            if signed_in and email:
                status.setText(f"Signed in as {email}.")
            elif signed_in:
                status.setText("Signed in with Google.")
            else:
                status.setText("Not signed in yet.")
        btn = getattr(self, "btn_gemini_signin", None)
        if btn is not None:
            btn.setText("Test sign-in" if signed_in
                        else "Continue with Google")
        signout = getattr(self, "btn_gemini_signout", None)
        if signout is not None:
            signout.setVisible(signed_in)

    def _on_gemini_signin_clicked(self):
        """The Settings sign-in button: when signed out it runs
        the OAuth flow (browser + consent) on a worker thread,
        then validates; when signed in it just re-validates. The
        verdict lands on gemini_signin_completed.
        Commercial Phase 1 (2026-12-03): the flow is the ONE
        Google consent (core/google_signin.py) — the same
        consent the wizard and the world card run. The sign-out
        below stays Gemini-only on purpose: signing out of the
        cloud brain must not disconnect Calendar."""
        if getattr(self, "_gemini_signin_running", False):
            return
        try:
            from voice_assistant.core.gui_facade import gemini_oauth as _oauth

            already = _oauth.is_signed_in()
        except Exception:  # noqa: BLE001 — unreadable = signed out
            already = False
        self._gemini_signin_running = True
        btn = getattr(self, "btn_gemini_signin", None)
        if btn is not None:
            btn.setEnabled(False)
            btn.setText("Testing…" if already else "Waiting for Google…")
        status = getattr(self, "gemini_signin_status", None)
        if status is not None and not already:
            status.setText(
                "Your browser should have opened Google's sign-in — "
                "approve it there, then come back here.")

        def run():
            try:
                from voice_assistant.core.gui_facade import (
                    google_signin as _signin)
                from voice_assistant.core.gui_facade import (
                    gemini_oauth as _oauth)

                if not already:
                    message = _signin.connect_all()
                    if not _oauth.is_signed_in():
                        self.signals.gemini_signin_completed.emit(
                            "auth", message)
                        return
                ok, kind, detail = _oauth.validate_token()
                self.signals.gemini_signin_completed.emit(
                    "ok" if ok else kind,
                    "" if ok else detail)
            except Exception as exc:  # noqa: BLE001
                self.signals.gemini_signin_completed.emit(
                    "unknown", str(exc))

        threading.Thread(target=run, daemon=True).start()

    def _on_gemini_signin_completed(self, kind: str, message: str):
        self._gemini_signin_running = False
        btn = getattr(self, "btn_gemini_signin", None)
        if btn is not None:
            btn.setEnabled(True)
        self._refresh_gemini_signin_row()
        if kind != "ok":
            status = getattr(self, "gemini_signin_status", None)
            if status is not None:
                status.setText(message)

    def _on_gemini_signout_clicked(self):
        """Signs out of Google (revokes + deletes the local token)
        and refreshes the row. Sync — disconnect() is local work
        plus one best-effort revoke with a 3 s timeout."""
        try:
            from voice_assistant.core.gui_facade import gemini_oauth as _oauth

            message = _oauth.disconnect()
        except Exception as exc:  # noqa: BLE001
            message = f"Couldn't sign out ({exc})."
        self._refresh_gemini_signin_row()
        status = getattr(self, "gemini_signin_status", None)
        if status is not None:
            status.setText(message)
