"""MainWindow brain mixin — env/browser settings, audit, updates, Google/world (GUI split #4).

Part of the composed BrainMixin in gui/window_brain.py;
methods moved verbatim from there.
"""

import json
import sys
import threading
from pathlib import Path
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from .design_system.dialogs import HudDialog
from voice_assistant.core.gui_facade import config
from voice_assistant.core.gui_facade import VERSION

try:
    from .design_system.dialogs import HudDialog
except Exception:  # noqa: BLE001 — standalone import fallback
    from voice_assistant.gui.design_system.dialogs import HudDialog


class BrainServicesMixin:

    @staticmethod
    def _persist_env_setting(key: str, value: str):
        """v5.49: persist one .env setting through the MODULE-level
        save_env_setting (the working pattern _save_cloud_provider
        uses) — the config object itself carries no such method."""
        try:
            from voice_assistant.core.gui_facade import save_env_setting

            save_env_setting(key, value)
        except Exception:  # noqa: BLE001
            pass

    def _on_browser_real_chrome_toggled(self, on: bool):
        """v5.49 (programme item 33 follow-up): the real-Chrome
        attach opt-in — config field + .env, read live by
        core/browser.py's getattr seam on every attach attempt.
        Batch 3 (2026-11-05, L7): turning it OFF also detaches
        any live session — a flag flip alone left an attached
        session working. The detach runs on a worker thread
        (core.desktop.browser_enable.disable_browser_control);
        turning it ON changes nothing else (no attach attempt —
        that is the Enable button's job)."""
        config.browser_allow_real_chrome_attach = bool(on)
        self._persist_env_setting(
            "BROWSER_ALLOW_REAL_CHROME_ATTACH",
            "true" if on else "false")
        # UI settings slice: read live on every attach attempt
        # (core/browser.py getattr seam) — applies to the next
        # attach, and it had no feedback.
        self._note_settings_feedback(
            "Real-Chrome attach on — applies to the next attach "
            "attempt." if on else
            "Real-Chrome attach off — applied.")
        if not on:
            def _detach():
                try:
                    from voice_assistant.core.gui_facade import browser_enable as _be
                    result = _be.disable_browser_control()
                except Exception as exc:  # noqa: BLE001
                    result = {"state": "failed",
                              "message": f"Couldn't detach ({exc})."}
                try:
                    self.signals.browser_enable_completed.emit(
                        json.dumps(result))
                except Exception:  # noqa: BLE001 — feedback lost, off stands
                    pass

            threading.Thread(target=_detach, daemon=True).start()
        self._refresh_browser_enable_status()

    def _on_browser_debug_port_changed(self):
        """v5.49 (programme item 33 follow-up): the debug port —
        a sane port (1024–65535) persists; anything else snaps
        back to the field's current value, never a garbled save."""
        raw = self.input_browser_debug_port.text().strip()
        try:
            port = int(raw)
        except (TypeError, ValueError):
            port = -1
        if not (1024 <= port <= 65535):
            self.input_browser_debug_port.setText(
                str(getattr(config, "browser_debug_port", 9222)
                    or 9222))
            return
        config.browser_debug_port = port
        self._persist_env_setting("BROWSER_DEBUG_PORT", str(port))
        # UI settings slice: the invalid branch snaps back
        # visibly; the valid save had no feedback.
        self._note_settings_feedback(
            f"Browser debug port {port} saved — applies to the "
            "next attach attempt.")

    # --------------------------------- browser enable (Batch 3)
    def _browser_enable_set_busy(self, busy: bool):
        """Disable the two browser buttons while an enable /
        launch / restart runs on a worker thread. A watchdog
        timer arms on every busy set: if the worker's result
        signal never lands (emit failure), the buttons are
        re-enabled after 90 s instead of staying busy forever."""
        for attr in ("btn_browser_enable", "btn_browser_chrome_action"):
            btn = getattr(self, attr, None)
            if btn is not None:
                btn.setEnabled(not busy)
        if busy:
            token = getattr(self, "_browser_enable_token", 0) + 1
            self._browser_enable_token = token
            QTimer.singleShot(
                90000,
                lambda _t=token: self._browser_enable_busy_watchdog(_t))

    def _browser_enable_busy_watchdog(self, token: int):
        """Watchdog for the browser-enable busy state: re-enable
        only if no completion landed for this run (the completed
        handler bumps the token, so a stale timer is a no-op)."""
        if getattr(self, "_browser_enable_token", None) != token:
            return
        self._browser_enable_set_busy(False)
        label = getattr(self, "browser_enable_status_label", None)
        if label is not None:
            label.setText(
                "Browser control timed out — press Enable again.")

    def _on_browser_enable_clicked(self):
        """Settings → Browser control → Enable browser control.
        The one explicit enable action: runs
        core.desktop.browser_enable.enable_browser_control() on a
        worker thread (the attach can take ~10 s); the result
        dict lands on browser_enable_completed as JSON. Never a
        voice action; the checkbox toggle alone never calls
        this."""
        label = getattr(self, "browser_enable_status_label", None)
        if label is not None:
            label.setText("Enabling browser control…")
        self._browser_enable_set_busy(True)

        def run():
            try:
                from voice_assistant.core.gui_facade import browser_enable as _be
                result = _be.enable_browser_control()
            except Exception as exc:  # noqa: BLE001
                result = {"state": "failed",
                          "message": f"Couldn't enable browser control ({exc})."}
            try:
                self.signals.browser_enable_completed.emit(
                    json.dumps(result))
            except Exception:  # noqa: BLE001 — result lost, buttons stay busy
                pass

        threading.Thread(target=run, daemon=True).start()

    def _on_browser_chrome_action_clicked(self):
        """The launch/restart button, shown only after the enable
        result asked for it. Pressing it IS the confirmation the
        core functions require (confirm=True): for a restart the
        status line has already warned that Chrome will close
        and reopen (tabs come back; unsaved form work may be
        lost)."""
        pending = getattr(self, "_browser_chrome_pending", None)
        if pending not in ("launch", "restart"):
            return
        label = getattr(self, "browser_enable_status_label", None)
        if label is not None:
            label.setText(
                "Launching Chrome with browser control…"
                if pending == "launch" else
                "Restarting Chrome with browser control…")
        self._browser_enable_set_busy(True)

        def run():
            try:
                from voice_assistant.core.gui_facade import browser_enable as _be
                if pending == "launch":
                    result = _be.launch_chrome_for_browser_control(
                        confirm=True)
                else:
                    result = _be.restart_chrome_for_browser_control(
                        confirm=True)
            except Exception as exc:  # noqa: BLE001
                result = {"state": "failed",
                          "message": f"Couldn't start Chrome ({exc})."}
            try:
                self.signals.browser_enable_completed.emit(
                    json.dumps(result))
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=run, daemon=True).start()

    def _on_browser_enable_completed(self, payload: str):
        """GUI-thread slot for an enable/launch/restart/disable
        result (JSON). Renders the state line and shows the
        launch/restart button only when the state asks for it."""
        try:
            result = json.loads(payload) if payload else {}
        except Exception:  # noqa: BLE001 — unparseable payload
            result = {}
        if not isinstance(result, dict):
            result = {}
        state = str(result.get("state", ""))
        message = str(result.get("message", "")).strip()
        label = getattr(self, "browser_enable_status_label", None)
        if label is not None and message:
            label.setText(message)
        btn = getattr(self, "btn_browser_chrome_action", None)
        if state == "needs_launch":
            self._browser_chrome_pending = "launch"
            if btn is not None:
                btn.setText("Launch Chrome with browser control")
                btn.setVisible(True)
        elif state in ("needs_restart", "chrome_state_unknown"):
            # chrome_state_unknown offers the launch button (its
            # message tells the user to close Chrome first when
            # it is open); needs_restart offers the restart one.
            self._browser_chrome_pending = (
                "launch" if state == "chrome_state_unknown" else "restart")
            if btn is not None:
                btn.setText(
                    "Launch Chrome with browser control"
                    if state == "chrome_state_unknown" else
                    "Restart Chrome with browser control")
                btn.setVisible(True)
        else:
            self._browser_chrome_pending = None
            if btn is not None:
                btn.setVisible(False)
        # A completion landed — retire any armed busy watchdog.
        self._browser_enable_token = getattr(
            self, "_browser_enable_token", 0) + 1
        self._browser_enable_set_busy(False)
        # Keep the checkbox honest with the stored opt-in.
        try:
            chk = getattr(self, "chk_browser_real_chrome", None)
            if chk is not None:
                from voice_assistant.core.gui_facade import config as _cfg
                chk.setChecked(bool(
                    getattr(_cfg, "browser_allow_real_chrome_attach",
                            False)))
        except Exception:  # noqa: BLE001 — checkbox sync never breaks
            pass

    def _refresh_browser_enable_status(self):
        """Cheap status line for the browser card: opt-in + connected
        only (two boolean reads — no Playwright call, so it is safe
        to run every time a page opens, the _show_page pattern).
        Batch 2, #4: when the chrome://inspect toggle is still on
        it appends the plain-words toggle line (toggle_notice
        verifies it with one localhost CDP probe, only when a
        toggle flag is recorded — the common flag-absent case is
        still a cheap file read). No-op until the card is built.
        Never raises."""
        label = getattr(self, "browser_enable_status_label", None)
        if label is None:
            return
        try:
            from voice_assistant.core.gui_facade import (
                browser_control_is_connected,
                browser_control_opted_in,
            )
            on = bool(browser_control_opted_in())
            connected = bool(browser_control_is_connected())
            from voice_assistant.core.gui_facade import (
                browser_enable as _be)
            notice = _be.toggle_notice()
        except Exception:  # noqa: BLE001 — status never breaks Settings
            label.setText("Browser status unavailable.")
            return
        if connected:
            text = "Browser control is on — attached to your Chrome."
        elif on:
            text = (
                "Browser control is on, but not attached — press "
                "'Enable browser control' to attach.")
        else:
            text = "Browser control is off."
        if notice.get("toggle_on") and notice.get("toggle_line"):
            text = f"{text} {notice['toggle_line']}"
        label.setText(text)

    def _open_browser_connect_dialog(self):
        """Open the browser-connect dialog from Settings →
        Browser control (first-run onboarding, §3) — the
        wizard's Browser page as a standalone dialog. The shared
        opener (gui/browser_connect_dialog) owns the double-open
        guard and the strip-flag clear. The card's inline Enable
        flow stays as the second way in."""
        try:
            from .browser_connect_dialog import (
                open_browser_connect_dialog as _open)

            _open(self)
        except Exception:  # noqa: BLE001 — the card stands
            pass

    # --------------------------------- audit (v5.49, item 38)
    @staticmethod
    def _audit_line(rec: dict) -> str:
        """One audit record as one human-readable line (v5.49,
        programme item 38): time · tool · the interesting
        verdicts (gate / taint / foreground) · duration."""
        if not isinstance(rec, dict):
            return str(rec)
        ts = rec.get("ts")
        when = str(ts)[:19] if ts else "—"
        parts = [when, str(rec.get("tool") or rec.get("kind")
                           or "tool")]
        args = rec.get("args")
        if args:
            parts.append(str(args)[:60])
        if rec.get("gate"):
            parts.append(f"gate: {rec['gate']}")
        taint = rec.get("taint")
        if isinstance(taint, dict):
            # The real log's taint is a record in itself; the
            # line wants its state word, not the whole dict.
            taint = taint.get("state") or ""
        if taint:
            parts.append(f"taint: {taint}")
        if rec.get("fg"):
            parts.append(f"foreground: {rec['fg']}")
        if rec.get("epoch") is not None:
            parts.append(f"epoch {rec['epoch']}")
        if rec.get("ms") is not None:
            parts.append(f"{rec['ms']} ms")
        return " · ".join(parts)

    def _refresh_audit(self):
        """v5.49 (programme item 38): reload the Audit view from
        core.audit.read_recent(limit=50). A missing module or an
        empty log both read as the one honest line: no audit
        records yet."""
        lst = getattr(self, "audit_list", None)
        if lst is None:
            return
        lst.clear()
        records = []
        try:
            from voice_assistant.core.gui_facade import audit as _audit_mod

            records = list(_audit_mod.read_recent(limit=50) or [])
        except Exception:  # noqa: BLE001 — module may not exist yet
            records = []
        if not records:
            lst.addItem("No audit records yet.")
            return
        for rec in records:
            lst.addItem(self._audit_line(rec))

    def _export_audit(self):
        """v5.49 (programme item 38): export the audit log to a
        file the user picks — defaulting OUTSIDE data/ (the home
        folder), so an export never lands back inside the app's
        own state directory."""
        try:
            default_path = str(
                Path.home() / "vyuk-audit-export.jsonl")
        except Exception:  # noqa: BLE001
            default_path = "vyuk-audit-export.jsonl"
        path = HudDialog.pick_file(
            self, "Export audit log",
            "Choose where to save the audit log. It is written "
            "outside VYUK's own data folder, so an export never "
            "lands back inside the app's own state.",
            "Audit log (*.jsonl *.txt);;All files (*)",
            save=True, initial=default_path)
        if not path:
            return
        label = getattr(self, "audit_status_label", None)
        try:
            from voice_assistant.core.gui_facade import audit as _audit_mod

            written = int(_audit_mod.export_to(path))
            note = (f"Exported {written} audit record(s) to {path}")
        except Exception as exc:  # noqa: BLE001 — no module yet
            note = ("No audit records to export yet — the audit "
                    f"log isn't available ({exc}).")
        if label is not None:
            label.setText(note)
            label.setVisible(True)

    # ------------------------------------------------------- Updates
    def _on_updates_clicked(self):
        """About card update button (v5.2 — a real updater now, not a
        placebo). Two-step by state: with no staged offer it runs the
        feed check on a worker thread; with an 'available' result
        stored, it downloads + stages that build (verified by hash in
        core.health.updater) — installation itself happens at next launch via
        main.py's apply_staged(), never mid-session."""
        if getattr(self, "_update_busy", False):
            return
        label = getattr(self, "update_label", None)
        info = getattr(self, "_update_info", None)
        self._update_busy = True
        _btn_updates = getattr(self, "btn_updates", None)
        if _btn_updates is not None:
            _btn_updates.setEnabled(False)
        if info:
            self.btn_updates.setText("Downloading…")
            if label is not None:
                label.setText(f"Downloading VYUK {info.get('version', '')}…")

            def run_stage():
                try:
                    from voice_assistant.core.gui_facade import updater  # Phase 3 H1: moved to core/health/
                    result = updater.download_and_stage(info)
                    state = str(result.get("state", "error"))
                    payload = str(result.get("message", ""))
                except Exception as exc:  # noqa: BLE001
                    state, payload = "error", str(exc)
                self.signals.update_stage_completed.emit(state, payload)

            threading.Thread(target=run_stage, daemon=True).start()
            return
        self.btn_updates.setText("Checking…")
        if label is not None:
            label.setText("Checking for updates…")

        def run_check():
            try:
                from voice_assistant.core.gui_facade import updater  # Phase 3 H1: moved to core/health/
                result = updater.check()
                state = str(result.get("state", "error"))
                import json as _json
                payload = _json.dumps(result)
            except Exception as exc:  # noqa: BLE001
                state, payload = "error", str(exc)
            self.signals.update_check_completed.emit(state, payload)

        threading.Thread(target=run_check, daemon=True).start()

    def _on_update_check_completed(self, state: str, payload: str):
        self._update_busy = False
        label = getattr(self, "update_label", None)
        btn = getattr(self, "btn_updates", None)
        if label is None or btn is None:
            return
        btn.setEnabled(True)
        btn.setText("Check for updates")
        if state == "available":
            try:
                import json as _json
                info = _json.loads(payload)
            except Exception:  # noqa: BLE001
                info = {}
            self._update_info = info
            version = str(info.get("version", "")).strip()
            notes = str(info.get("notes", "")).strip()
            label.setText(
                f"VYUK {version} is available."
                + (f" {notes}" if notes else ""))
            btn.setText(f"Download VYUK {version}")
        elif state == "up_to_date":
            from voice_assistant.core.gui_facade import VERSION
            label.setText(f"You're up to date — VYUK {VERSION} is the latest build.")
        elif state == "no_feed":
            label.setText("Updates aren't configured for this build yet.")
        elif state == "untrusted":
            label.setText(
                "Update check blocked — the feed's signature didn't "
                "verify, so nothing it offers can be trusted.")
        else:
            detail = ""
            try:
                import json as _json
                detail = str(_json.loads(payload).get("message", "")).strip()
            except Exception:  # noqa: BLE001
                detail = payload.strip()
            label.setText(
                "Couldn't check for updates"
                + (f" — {detail[:160]}" if detail else "."))

    def _on_update_stage_completed(self, state: str, payload: str):
        self._update_busy = False
        label = getattr(self, "update_label", None)
        btn = getattr(self, "btn_updates", None)
        if label is None or btn is None:
            return
        info = getattr(self, "_update_info", None) or {}
        version = str(info.get("version", "")).strip()
        if state == "staged":
            label.setText(
                f"VYUK {version} is downloaded — restart VYUK to install it.")
            btn.setText("Ready to install on restart")
            btn.setEnabled(False)
            self._update_info = None
        elif state == "integrity":
            label.setText(
                "The download didn't match its checksum, so nothing "
                "was installed. You can try again.")
            btn.setText("Check for updates")
            btn.setEnabled(True)
            self._update_info = None
        else:
            detail = (payload or "").strip()
            label.setText(
                "The update download didn't finish"
                + (f" — {detail[:160]}" if detail else "."))
            btn.setText("Check for updates")
            btn.setEnabled(True)
            self._update_info = None
        self._refresh_update_buttons()

    # Loophole batch 6 (#9): the update's two undo seams on the
    # About card. Both are plain Settings buttons — never
    # voice-triggered, never automatic. Rollback only REQUESTS
    # here (it writes the rollback journal); the restore runs at
    # next startup inside apply_staged(), because a running app
    # must not overwrite its own files. Discard removes the
    # staging dir at once — nothing live is staged yet, so there
    # is nothing to protect. Both run synchronously: a journal
    # write is instant, and discarding one staged tree is a
    # single rmtree, not a download.
    def _refresh_update_buttons(self):
        """Show each undo button only when its seam applies:
        Roll back when an update backup exists, Discard when an
        update is staged. Never raises — the About card must
        build and stay usable when the updater is unhappy."""
        try:
            from voice_assistant.core.gui_facade import updater
            rollback = updater.rollback_available()
            pending = updater.pending_update()
        except Exception:  # noqa: BLE001
            rollback, pending = {}, None
        btn_rb = getattr(self, "btn_rollback", None)
        if btn_rb is not None:
            show = bool(isinstance(rollback, dict)
                        and rollback.get("available"))
            btn_rb.setVisible(show)
            if show:
                btn_rb.setText(
                    "Roll back to VYUK "
                    f"{rollback.get('version', '')}")
        btn_dc = getattr(self, "btn_discard_update", None)
        if btn_dc is not None:
            btn_dc.setVisible(bool(pending))

    def _on_rollback_clicked(self):
        label = getattr(self, "update_label", None)
        try:
            from voice_assistant.core.gui_facade import updater
            res = updater.rollback_to_previous()
        except Exception as exc:  # noqa: BLE001
            res = {"state": "error", "message": str(exc)}
        state = str(res.get("state", "error"))
        if label is None:
            return
        if state == "rollback_pending":
            version = str(res.get("version", "")).strip()
            label.setText(
                f"Rollback to VYUK {version} is ready — restart "
                "VYUK to complete it."
                + (f" {res.get('detail', '')}" if res.get("detail")
                   else ""))
            btn = getattr(self, "btn_rollback", None)
            if btn is not None:
                btn.setEnabled(False)
        elif state == "none":
            label.setText(
                "No previous build is available to roll back to.")
        else:
            label.setText(
                "Couldn't request the rollback"
                + (f" — {str(res.get('message', ''))[:160]}"
                   if res.get("message") else "."))

    def _on_discard_update_clicked(self):
        label = getattr(self, "update_label", None)
        try:
            from voice_assistant.core.gui_facade import updater
            res = updater.discard_staged_update()
        except Exception as exc:  # noqa: BLE001
            res = {"state": "error", "message": str(exc)}
        state = str(res.get("state", "error"))
        if label is None:
            return
        if state == "discarded":
            version = str(res.get("version", "")).strip()
            label.setText(
                f"VYUK {version} download discarded — nothing will "
                "be installed on restart.")
            btn = getattr(self, "btn_updates", None)
            if btn is not None:
                btn.setText("Check for updates")
                btn.setEnabled(True)
            self._update_info = None
        elif state == "none":
            label.setText("No downloaded update to discard.")
        else:
            label.setText(
                "Couldn't discard the downloaded update"
                + (f" — {str(res.get('message', ''))[:160]}"
                   if res.get("message") else "."))
        self._refresh_update_buttons()

    def _on_uninstall_clicked(self):
        """Mac Phase 7 (Group C): Uninstall VYUK… on the About
        card (darwin only; the button itself is only built on
        macOS). PF-24, Mac shape: the dialog ASKS and the
        delete-my-data checkbox defaults to UNCHECKED — data is
        kept unless the user explicitly checks it. On Uninstall
        the .app is moved to the Trash via Finder (never rm -rf
        on the running bundle) by a detached helper after the
        app quits, so this handler quits the application once
        the request is accepted. Never voice-triggered, never
        automatic. Never raises — the About card must stay
        usable when the uninstaller is unhappy."""
        if sys.platform != "darwin":
            return
        label = getattr(self, "update_label", None)
        try:
            from PySide6.QtWidgets import QDialog
            from voice_assistant.core.health import uninstaller_mac
            from voice_assistant.gui.design_system.dialogs import (
                HudDialog)

            dialog = HudDialog(
                self, title="Uninstall VYUK?",
                severity="danger", destructive=True)
            dialog.add_title("Uninstall VYUK?")
            dialog.add_body(
                "This moves VYUK to the Trash. Your data "
                "(history, settings, voices, logs) is kept by "
                "default, so a later reinstall finds it where "
                "you left it.")
            delete_box = QCheckBox(
                "Also delete my VYUK data (history, settings, "
                "voices, logs)")
            delete_box.setChecked(False)
            dialog.content_layout().addWidget(delete_box)
            dialog.add_buttons([
                ("uninstall", "Uninstall", "accept", False, True),
                ("cancel", "Cancel", "reject", True, False),
            ])
            if dialog.exec() != QDialog.Accepted:
                return
            res = uninstaller_mac.request_uninstall(
                delete_data=delete_box.isChecked())
        except Exception as exc:  # noqa: BLE001
            res = {"state": "error", "message": str(exc)}
        state = str(res.get("state", "error"))
        if state == "uninstall_requested":
            # The detached helper waits a couple of seconds for
            # this quit before moving the bundle to the Trash.
            from PySide6.QtWidgets import QApplication
            QApplication.quit()
            return
        if label is not None:
            label.setText(
                "Couldn't uninstall VYUK"
                + (f" — {str(res.get('message', ''))[:160]}"
                   if res.get("message") else "."))

    # ------------------------------------------------- Knows your world
    @staticmethod
    def _google_services():
        """core.google_services, imported lazily and guarded (the same
        pattern as presence/watchers): a build without the module
        simply shows an unavailable line — never a crash."""
        try:
            from voice_assistant.core.gui_facade import google_services
            return google_services
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _google_signin():
        """core.google_signin — the ONE Google consent (commercial
        Phase 1): one browser consent against VYUK's own client,
        saved to both token files. Same lazy/guarded pattern as
        _google_services above."""
        try:
            from voice_assistant.core.gui_facade import google_signin
            return google_signin
        except Exception:  # noqa: BLE001
            return None

    def _google_connected(self) -> bool:
        module = self._google_services()
        if module is None:
            return False
        try:
            return bool(module.is_connected())
        except Exception:  # noqa: BLE001
            return False

    def _build_world_card(self, c_layout):
        """v2.4 'Your world' card — sits directly under the Brain card.
        Google Calendar + Gmail through the user's own OAuth codes;
        the sign-in itself happens in their browser. Since v5.2 she
        can also send mail and add events — each one approved by the
        user in a popup first; deleting stays impossible."""
        # L-31 + L-32 (loophole batch 8): the card body lives in
        # core/privacy_copy.py (WORLD_CARD). "Everything stays on
        # this device" was false the moment the account is
        # connected (calendar and mail live at Google); "approve
        # it in a popup" hid that a spoken yes in a proved
        # session approves too (batch 4).
        from voice_assistant.core.gui_facade import privacy_copy
        world = self._settings_card(
            c_layout, "Your world", privacy_copy.WORLD_CARD)
        self._world_available = self._google_services() is not None
        self.world_status_label = QLabel()
        self.world_status_label.setObjectName("cardHint")
        self.world_status_label.setWordWrap(True)
        world.addWidget(self.world_status_label)
        if not self._world_available:
            self.world_status_label.setText(
                "Google connection isn't available in this build.")
            return
        # Commercial Phase 0 (2026-12-02): the Client ID / Client
        # secret paste boxes and the Cloud Console guide are NOT
        # normal UI any more — no normal user should ever see a
        # "paste your codes from Google Cloud Console" chore. They
        # live behind an Advanced toggle, collapsed by default.
        # The toggle is the only way in: with your own Google
        # Cloud project, mail reading works today (the one-tap
        # sign-in covers calendar, mail reading and sending mail
        # since Phase 14, 14a — in Testing). The Connect button below stays in the
        # normal UI — it runs the one-tap VYUK sign-in
        # (commercial Phase 1), no codes needed. The Advanced
        # box has its own connect for the own-project path.
        self.btn_google_advanced = QPushButton(
            "Advanced: use your own Google Cloud project")
        self.btn_google_advanced.setCheckable(True)
        self.btn_google_advanced.setChecked(False)
        self.btn_google_advanced.setAccessibleName(
            "Advanced Google setup")
        self.btn_google_advanced.clicked.connect(
            self._toggle_google_advanced)
        world.addWidget(self.btn_google_advanced)
        self._world_advanced_box = QWidget()
        self._world_advanced_box.setVisible(False)
        _adv = QVBoxLayout(self._world_advanced_box)
        _adv.setContentsMargins(0, 0, 0, 0)
        _adv.setSpacing(6)
        id_lbl = QLabel("Client ID")
        id_lbl.setObjectName("muted")
        _adv.addWidget(id_lbl)
        self.input_google_client_id = QLineEdit(
            str(getattr(config, "google_client_id", "") or ""))
        self.input_google_client_id.setPlaceholderText("Paste your Client ID…")
        _adv.addWidget(self.input_google_client_id)
        secret_lbl = QLabel("Client secret")
        secret_lbl.setObjectName("muted")
        _adv.addWidget(secret_lbl)
        self.input_google_client_secret = QLineEdit(
            str(getattr(config, "google_client_secret", "") or ""))
        self.input_google_client_secret.setEchoMode(QLineEdit.EchoMode.Password)
        self.input_google_client_secret.setPlaceholderText("Paste your Client secret…")
        _adv.addWidget(self.input_google_client_secret)
        guide = QLabel(
            "Advanced only — your own Google Cloud project "
            "(about 5 minutes): 1) Open Google Cloud Console and "
            "start a project. 2) Turn on Gmail and Calendar. "
            "3) Create a 'Desktop app' sign-in for VYUK. 4) Copy "
            "its two codes into the boxes above. Mail reading "
            "works with the free one-tap sign-in while the app is "
            "in Testing, and through your own project too.")
        guide.setObjectName("cardHint")
        guide.setWordWrap(True)
        _adv.addWidget(guide)
        # Phase 18 §5d (D-KEY-2): the Advanced page says which
        # secrets backend is active — the label is refreshed with
        # the card status, so a migration (envelope file to
        # keyring) shows up here without a restart.
        self.world_backend_label = QLabel("")
        self.world_backend_label.setObjectName("cardHint")
        self.world_backend_label.setWordWrap(True)
        _adv.addWidget(self.world_backend_label)
        self.btn_google_save = QPushButton("Save codes")
        self.btn_google_save.clicked.connect(self._save_google_codes)
        _adv.addWidget(self.btn_google_save)
        # Commercial Phase 1: the own-project connect lives
        # HERE, inside Advanced — it runs the old BYOK flow
        # against the saved codes, with the old scope set
        # (BYOK_SCOPES, mail reading included). It is never
        # the normal Connect button's behaviour.
        self.btn_google_connect_byok = QPushButton(
            "Connect with my own project")
        self.btn_google_connect_byok.clicked.connect(
            self._connect_google_byok)
        _adv.addWidget(self.btn_google_connect_byok)
        world.addWidget(self._world_advanced_box)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self.btn_google_connect = QPushButton("Connect Google")
        self.btn_google_connect.setObjectName("primaryBtn")
        self.btn_google_connect.setMinimumHeight(34)  # v5.54 (DPI rule ⑤)
        self.btn_google_connect.clicked.connect(self._connect_google)
        btn_row.addWidget(self.btn_google_connect, stretch=1)
        # Commercial Phase 1: Reconnect re-runs the consent
        # only — no revoke, no delete first. It is the fix
        # for a sign-in that lost a scope or expired beyond
        # refresh; Disconnect (revoke + delete) is the
        # separate, destructive action.
        self.btn_google_reconnect = QPushButton("Reconnect")
        self.btn_google_reconnect.clicked.connect(self._reconnect_google)
        btn_row.addWidget(self.btn_google_reconnect)
        self.btn_google_disconnect = QPushButton("Disconnect")
        self.btn_google_disconnect.clicked.connect(self._disconnect_google)
        btn_row.addWidget(self.btn_google_disconnect)
        world.addLayout(btn_row)
        self.world_feedback_label = QLabel("")
        self.world_feedback_label.setObjectName("cardHint")
        self.world_feedback_label.setWordWrap(True)
        world.addWidget(self.world_feedback_label)
        self._refresh_world_status()

    def _refresh_world_status(self):
        """World card status line, from core.google_services. Called
        when the card is built, after every action, and each time a
        page is shown (the _show_page refresh pattern)."""
        self._refresh_world_backend()
        label = getattr(self, "world_status_label", None)
        if label is None or not getattr(self, "_world_available", False):
            return
        label.setText(
            "Connected — VYUK can read your calendar and send mail."
            if self._google_connected() else "Not connected")

    def _refresh_world_backend(self):
        """Secrets-backend line for the Advanced box (Phase 18 §5d,
        D-KEY-2): which backend protects the secrets on this
        machine, and where the Google sign-in lives. Plain words —
        "keyring unavailable" is the labelled fallback, never a
        silent one. Never raises: a backend that cannot be read
        leaves the line blank rather than breaking the card."""
        label = getattr(self, "world_backend_label", None)
        if label is None:
            return
        try:
            from voice_assistant.core.gui_facade import (
                google_services_token as _gst, secrets_store as _ss)

            backend = _ss.active_backend_name()
            parts = []
            if backend == "none-plaintext":
                parts.append("Secrets backend: none — your API keys "
                             "and Google token are stored in PLAINTEXT "
                             "on this machine.")
            else:
                parts.append(f"Secrets backend: {backend}.")
            for slot, name in (("Google sign-in", "google_token.json"),
                               ("Gemini sign-in", "gemini_token.json")):
                where = _gst.token_store_location(name)
                if where == "keyring":
                    parts.append(f"{slot}: keyring.")
                elif where == "envelope-file":
                    parts.append(f"{slot}: envelope file (keyring "
                                 "unavailable — the file is the "
                                 "fallback).")
            label.setText(" ".join(parts))
        except Exception:  # noqa: BLE001 — a missing backend module
            pass  # leaves the line as it was; the card still works

    def _save_google_codes(self):
        """Save the BYOK Google codes — non-empty fields only,
        so pasting one code never wipes the other with "".
        Updates the in-memory config too, and says so when a
        persist fails instead of claiming the save landed."""
        client_id = self.input_google_client_id.text().strip()
        secret = self.input_google_client_secret.text().strip()
        if not client_id and not secret:
            self.world_feedback_label.setText(
                "Nothing to save yet — paste the two codes from Google Cloud Console first.")
            return
        failed = []
        if client_id:
            if self._persist_config_setting(
                    "GOOGLE_CLIENT_ID", client_id):
                config.google_client_id = client_id
            else:
                failed.append("Client ID")
        if secret:
            if self._persist_config_setting(
                    "GOOGLE_CLIENT_SECRET", secret):
                config.google_client_secret = secret
            else:
                failed.append("Client secret")
        if failed:
            self.world_feedback_label.setText(
                "Could not save " + " and ".join(failed) +
                " — the change works for this session only.")
        else:
            self.world_feedback_label.setText(
                "Codes saved — press Connect Google when you're ready.")

    def _toggle_google_advanced(self):
        """Commercial Phase 0: the BYOK Client ID / secret boxes
        live behind this toggle, collapsed by default. Showing
        them is a deliberate choice, not the normal path."""
        box = getattr(self, "_world_advanced_box", None)
        btn = getattr(self, "btn_google_advanced", None)
        if box is None or btn is None:
            return
        box.setVisible(bool(btn.isChecked()))

    def _set_world_busy(self, busy: bool):
        for attr in ("btn_google_connect", "btn_google_disconnect",
                     "btn_google_reconnect",
                     "btn_google_connect_byok"):
            btn = getattr(self, attr, None)
            if btn is not None:
                btn.setEnabled(not busy)

    def _connect_google(self):
        """The ONE Google consent (commercial Phase 1):
        core/google_signin.connect_all() — one browser consent
        against VYUK's own client, saved to both token files.
        Before starting, if an account is already connected
        the user is warned: a second sign-in REPLACES the
        first (no multi-account support), and the warning
        names the account it would replace."""
        module = self._google_signin()
        if module is None:
            self.world_feedback_label.setText(
                "Google sign-in is unavailable in this build.")
            return
        try:
            current = module.current_account_email()
        except Exception:  # noqa: BLE001 — no address = no warning
            current = None
        if current:
            # P9: the replace-account warning is an in-theme
            # confirm now, not a stock message box.
            if not HudDialog.confirm(
                    self, "Connect Google",
                    f"VYUK is already connected to Google as {current}.\n\n"
                    "Signing in again will replace that account — the "
                    "calendar and mail sending will move to the new "
                    "account. Continue?"):
                return
        self._set_world_busy(True)
        self.world_feedback_label.setText(
            "Opening your browser — finish the sign-in there, then come back here.")

        def run():
            try:
                result = module.connect_all()
            except Exception as exc:  # noqa: BLE001
                result = f"Couldn't connect: {exc}"
            self.signals.world_status.emit(str(result))

        threading.Thread(target=run, daemon=True).start()

    def _reconnect_google(self):
        """Re-runs the consent only — no revoke, no delete
        first (commercial Phase 1). The fix for a sign-in
        that lost a scope or expired beyond refresh."""
        module = self._google_signin()
        if module is None:
            self.world_feedback_label.setText(
                "Google sign-in is unavailable in this build.")
            return
        self._set_world_busy(True)
        self.world_feedback_label.setText(
            "Opening your browser — approve the sign-in again, "
            "then come back here.")

        def run():
            try:
                result = module.reconnect()
            except Exception as exc:  # noqa: BLE001
                result = f"Couldn't reconnect: {exc}"
            self.signals.world_status.emit(str(result))

        threading.Thread(target=run, daemon=True).start()

    def _connect_google_byok(self):
        """Advanced only: connect with the user's OWN Google
        Cloud project codes (saved above), with the old scope
        set (BYOK_SCOPES — mail reading included). The normal
        Connect button never takes this path."""
        module = self._google_services()
        if module is None:
            self.world_feedback_label.setText(
                "Google services are unavailable in this build.")
            return
        self._set_world_busy(True)
        self.world_feedback_label.setText(
            "Opening your browser — finish the sign-in there, then come back here.")

        def run():
            try:
                result = module.connect(scopes=module.BYOK_SCOPES)
            except Exception as exc:  # noqa: BLE001
                result = f"Couldn't connect: {exc}"
            self.signals.world_status.emit(str(result))

        threading.Thread(target=run, daemon=True).start()

    def _disconnect_google(self):
        # Phase 18 §5d (D-TOK-4): "Disconnect Google" wipes BOTH
        # tokens (Calendar/Mail + Gemini) through the verified
        # delete — a half-disconnect that leaves the Gemini token
        # live is not a disconnect. The per-token disconnects
        # stay where the user picks one (the onboarding sign-in
        # page signs out Gemini only). No fallback to the
        # single-token disconnect: a degraded half-disconnect
        # would be exactly the state this rule forbids.
        signin = self._google_signin()
        if signin is None:
            return
        self._set_world_busy(True)
        self.world_feedback_label.setText("Disconnecting…")

        def run():
            try:
                result = signin.disconnect_all()
                # Phase 18 §5e (D-EXP-1): the disconnect is where
                # an account product would show "sign in to sync"
                # — say the no-account promise here instead, with
                # its limit: the folder is the recovery, and it
                # does not carry the sign-in.
                from voice_assistant.core.gui_facade import privacy_copy
                result = "%s %s" % (result,
                                    privacy_copy.DATA_IS_A_FOLDER)
            except Exception as exc:  # noqa: BLE001
                result = f"Couldn't disconnect: {exc}"
            self.signals.world_status.emit(str(result))

        threading.Thread(target=run, daemon=True).start()

    def _on_world_status(self, message: str):
        """connect()/disconnect() finished (worker thread → signal):
        show what core reported and re-read the connection state."""
        self._set_world_busy(False)
        label = getattr(self, "world_feedback_label", None)
        if label is not None and str(message or "").strip():
            label.setText(str(message))
        self._refresh_world_status()
