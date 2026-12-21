"""MainWindow brain mixin — local setup, packs, download diagnosis/banner, provision, remove, Ollama (GUI split #4).

Part of the composed BrainMixin in gui/window_brain.py;
methods moved verbatim from there.
"""

from .accessibility import announce
from .plain_error import plain_display_text, plain_error_text
import threading
import time
from PySide6.QtCore import (
    QTimer,
)
from voice_assistant.core.gui_facade import config
from voice_assistant.core.gui_facade import qsettings_contains, qsettings_get, qsettings_set, qsettings_set_noted


class BrainLocalMixin:

    def _setup_local_brain(self, record_consent=True):
        # "Download her on-PC brain" — runs through the shared
        # DownloadManager in core.voice.local_assets, so a paused or interrupted
        # download resumes from its .part files instead of starting over.
        # Progress lines stream into the Brain status label; the manager's
        # done callback lands in _on_local_setup_completed via the signal.
        try:
            from voice_assistant.core.gui_facade import downloads
        except Exception as exc:  # noqa: BLE001
            self._set_brain_status(f"ERROR: on-PC brain unavailable. {plain_error_text(exc)}")
            return False
        # Session-design Fix C: pressing this button IS the consent
        # — record it before starting, so the brain gate in
        # ensure_local_assets lets the explicit download through.
        # The doctor's "Download her on-PC brain" repair funnels
        # here too, so it is covered by the same line.
        if record_consent is True:
            try:
                from voice_assistant.core.voice.local_assets_progress import (
                    record_brain_consent)
                record_brain_consent(True)
            except Exception:  # noqa: BLE001 — the download still starts; consent re-asks at worst
                pass
        self._pack_last_line = ""

        def progress(line):
            self._pack_last_line = str(line)
            self.signals.brain_setup_progress.emit(str(line))

        def done(*_args):
            lines = _args[0] if _args and isinstance(_args[0], list) \
                else []
            texts = [str(line) for line in lines]
            if not texts:
                texts = [str(getattr(self, "_pack_last_line", ""))]
            blockers = [
                line for line in texts
                if line.startswith("ERROR:")
                or line.startswith("NEEDS-BRAIN-CONSENT:")
                or "download skipped" in line.lower()
                or "download not offered" in line.lower()
                or "download paused" in line.lower()]
            if blockers:
                final = blockers[0]
                if final.startswith("NEEDS-BRAIN-CONSENT:"):
                    final = ("Her on-PC brain still needs your "
                             "download choice.")
            elif texts and all(
                    "ready" in line.lower() or "skipped" in line.lower()
                    or not line.strip() for line in texts):
                final = ("Offline pack ready — model and voice are "
                         "on this PC.")
            else:
                final = texts[-1] if texts else (
                    "Offline pack setup finished.")
            self.signals.brain_setup_completed.emit(final)

        try:
            started = downloads.start(progress, done)
        except Exception as exc:  # noqa: BLE001
            self._set_brain_status(f"ERROR: download failed to start. {plain_error_text(exc)}")
            return False
        if started is not True:
            self._set_brain_status("A download is already running.")
            return False
        self._set_pack_downloading(True)
        self._set_brain_status("Downloading her on-PC brain…")
        return True

    def _set_pack_downloading(self, running: bool):
        if hasattr(self, "btn_setup_local"):
            self.btn_setup_local.setEnabled(not running)
        if hasattr(self, "btn_pause_download"):
            self.btn_pause_download.setVisible(running)

    def _pause_offline_download(self):
        try:
            from voice_assistant.core.gui_facade import downloads

            cancelled = downloads.cancel()
        except Exception:  # noqa: BLE001
            cancelled = False
        if cancelled is True:
            self._set_brain_status("Pausing — the download will resume where it left off.")
        else:
            self._set_brain_status("No download is running.")

    def _on_local_setup_completed(self, text: str):
        self._set_pack_downloading(False)
        self._set_brain_status(text)
        self._refresh_pack_storage()

    def _refresh_pack_storage(self):
        # "Offline pack on this PC: X (+ Y partial — resumes automatically)".
        # Reads data/models + data/voices sizes via core.voice.local_assets; any
        # failure just leaves the neutral placeholder.
        if not hasattr(self, "pack_storage_label"):
            return
        try:
            from voice_assistant.core.gui_facade import format_bytes, storage_report

            report = storage_report() or {}
            total = int(report.get("total_bytes", 0) or 0)
            partial = int(report.get("partial_bytes", 0) or 0)
            if total <= 0 and partial <= 0:
                text = "Her on-PC brain files: not downloaded"
            else:
                text = (f"Her on-PC brain files: {format_bytes(total)}"
                        if total > 0 else "Her on-PC brain files: not downloaded yet")
                if partial > 0:
                    text += f" (+ {format_bytes(partial)} partial — resumes automatically)"
        except Exception:  # noqa: BLE001
            text = "Her on-PC brain files: —"
        self.pack_storage_label.setText(text)
        # v5.17: surface the persisted download error right here —
        # the first place a stuck download should explain itself.
        if hasattr(self, "pack_error_label"):
            try:
                from voice_assistant.core.gui_facade import last_download_error
                err = last_download_error()
            except Exception:  # noqa: BLE001
                err = None
            if err:
                self.pack_error_label.setText(
                    "Last download problem. "
                    + plain_display_text(err))
                self.pack_error_label.setVisible(True)
            else:
                self.pack_error_label.setVisible(False)
        # The Settings summary header quotes the same pack state.
        self._refresh_settings_summary()

    def _diagnose_downloads(self):
        """v5.17: run local_assets.diagnose_downloads() off the UI
        thread (its probes can take seconds) and print the plain
        lines under the pack controls."""
        if not hasattr(self, "pack_diag_label"):
            return
        self.pack_diag_label.setText("Checking the download services…")
        self.pack_diag_label.setVisible(True)
        _btn = getattr(self, "btn_diagnose_downloads", None)
        if _btn is not None:
            _btn.setEnabled(False)

        def _work():
            try:
                from voice_assistant.core.gui_facade import diagnose_downloads
                lines = diagnose_downloads()
            except Exception as exc:  # noqa: BLE001
                lines = ["The check itself couldn't run — please try again in a moment."]  # v5.51 (X-1): no raw exception text on a user surface
            self.signals.diagnosis_ready.emit(lines)

        threading.Thread(target=_work, daemon=True).start()

    def _show_diagnosis(self, lines):
        if hasattr(self, "pack_diag_label"):
            self.pack_diag_label.setText("\n".join(lines))
            self.pack_diag_label.setVisible(True)
        if hasattr(self, "btn_diagnose_downloads"):
            self.btn_diagnose_downloads.setEnabled(True)

    # ------------------------------------------------------------ setup banner (v3.2)
    def _start_banner_timer(self):
        timer = getattr(self, "_banner_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setInterval(1000)
            timer.timeout.connect(self._refresh_setup_banner)
            self._banner_timer = timer
        if not timer.isActive():
            timer.start()

    def _stop_banner_timer(self):
        timer = getattr(self, "_banner_timer", None)
        if timer is not None:
            timer.stop()

    def _refresh_setup_banner(self):
        """Repaints the setup banner from pack_progress().

        Visible only while engine == local and the pack is
        incomplete; on completion it shows "VYUK is fully set up ✓"
        for ~4 s and then hides for good (until a tier change makes
        the pack incomplete again). Refreshed by the downloads signal
        path (the same emissions the Brain card consumes), by the
        engine switch, and by a 1 s timer that runs only while the
        banner is on screen.
        """
        banner = getattr(self, "setup_banner", None)
        if banner is None:
            return
        # Home shows exactly one setup surface — "Finish setting up".
        # The banner is a second one (the download), so it stays off
        # while Home is the visible page; the download status lives in
        # the "Finish setting up" card instead. Home is stack 0 with
        # chat mode off (Chat is stack 0 with chat mode on). The banner
        # still shows on Chat, Settings and every other page.
        try:
            _pages = getattr(self, "pages", None)
            _on_home = (
                _pages is not None
                and _pages.currentIndex() == 0
                and not getattr(self, "_chat_mode", False))
        except Exception:  # noqa: BLE001 — unreadable: show it
            _on_home = False
        if _on_home:
            banner.setVisible(False)
            self._stop_banner_timer()
            return
        try:
            if self._brain_engine() != "local":
                banner.setVisible(False)
                self._stop_banner_timer()
                return
            from voice_assistant.core.gui_facade import local_assets

            progress = local_assets.pack_progress()
        except Exception:  # noqa: BLE001 — the banner must never break the window
            return
        _banner_label = getattr(self, "setup_banner_label", None)
        _banner_bar = getattr(self, "setup_banner_bar", None)
        _banner_btn = getattr(self, "btn_setup_banner", None)
        if _banner_label is None or _banner_bar is None \
                or _banner_btn is None:
            return
        if progress.get("complete"):
            if getattr(self, "_banner_was_incomplete", False):
                self._banner_was_incomplete = False
                announce("VYUK is fully set up", widget=self)
                self._banner_done_until = time.monotonic() + 4.0
                _earcons = getattr(self, "earcons", None)
                if _earcons is not None:
                    try:
                        _earcons.ready()
                    except Exception:  # noqa: BLE001 — cue is best-effort
                        pass
            if time.monotonic() < getattr(self, "_banner_done_until", 0.0):
                _banner_label.setText("VYUK is fully set up ✓")
                _banner_bar.setRange(0, 100)
                _banner_bar.setValue(100)
                _banner_btn.setVisible(False)
                banner.setVisible(True)
                self._start_banner_timer()
            else:
                banner.setVisible(False)
                self._stop_banner_timer()
            return
        self._banner_was_incomplete = True
        self._banner_done_until = 0.0
        _banner_btn.setVisible(True)
        stage_names = {
            "ears": "her ears (speech recognition)",
            "voice": "her voice",
            "brain": "her brain",
        }
        by_stage = {s.get("stage"): s for s in progress.get("stages", [])}
        current = progress.get("current_stage") or "brain"
        info = by_stage.get(current) or {}
        what = stage_names.get(current, "her brain")
        # UI rethink Build 1: on FAILURE the banner stays as an
        # error line with Retry — it never auto-dismisses while
        # failed, and the failure is named in words instead of
        # hiding behind the downloading text. The top-level state
        # covers a failed stage that is not the current one; the
        # current stage's error covers the stage being downloaded.
        # The button's handler already retries when nothing is
        # running; only its label changes here.
        failed = (progress.get("state") in ("failed", "error")
                  or bool(info.get("error")))
        if failed:
            _banner_label.setText(
                f"Couldn't download {what} — check your connection "
                "and try again")
            bar_pct = info.get("pct")
            if bar_pct is None:
                bar_pct = progress.get("overall_pct")
            _banner_bar.setRange(0, 100)
            _banner_bar.setValue(
                max(0, min(100, int(bar_pct))) if bar_pct is not None
                else 0)
            _banner_btn.setText("Retry")
            banner.setVisible(True)
            self._start_banner_timer()
            return
        paused = (progress.get("state") == "paused"
                  or info.get("state") == "paused")
        if paused:
            text = f"Setup paused — {what} still to download"
        else:
            text = f"Setting VYUK up — downloading {what}"
        total = info.get("total_bytes")
        if total:
            from voice_assistant.core.gui_facade import format_bytes

            done = int(info.get("done_bytes") or 0)
            text += f" · {format_bytes(done)} of {format_bytes(int(total))}"
            if info.get("pct") is not None:
                text += f" ({int(info['pct'])}%)"
        # Commercial Phase 2: overall bytes too — the current stage
        # is one piece; the user is waiting on the whole pack.
        # Guarded: the banner must never break the window.
        try:
            from voice_assistant.core.gui_facade import format_bytes as _fb

            overall_total = progress.get("overall_total_bytes")
            if overall_total:
                overall_done = int(progress.get("overall_done_bytes") or 0)
                overall_pct = progress.get("overall_pct")
                text += (f" · {_fb(overall_done)} of "
                         f"{_fb(int(overall_total))} overall")
                if overall_pct is not None:
                    text += f" ({int(overall_pct)}%)"
        except Exception:  # noqa: BLE001 — overall bytes are a nicety
            pass
        _banner_label.setText(text)
        bar_pct = info.get("pct")
        if bar_pct is None:
            bar_pct = progress.get("overall_pct")
        if bar_pct is None:
            _banner_bar.setRange(0, 0)  # indeterminate — honestly unknown
        else:
            _banner_bar.setRange(0, 100)
            _banner_bar.setValue(max(0, min(100, int(bar_pct))))
        try:
            running = local_assets.downloads.is_running()
        except Exception:  # noqa: BLE001
            running = False
        _banner_btn.setText("Pause" if running else "Resume")
        banner.setVisible(True)
        self._start_banner_timer()

    def _on_setup_banner_button(self):
        """The banner's Pause/Resume/Retry — wired to the real
        DownloadManager through the same handlers the Brain card
        uses. On failure the button reads Retry and the same
        not-running path re-starts the download."""
        try:
            from voice_assistant.core.gui_facade import downloads

            running = downloads.is_running()
        except Exception:  # noqa: BLE001
            running = False
        if running:
            self._pause_offline_download()
        else:
            self._setup_local_brain()
        self._refresh_setup_banner()

    def _local_pack_wanted(self) -> bool:
        """Has the user ever chosen a brain that includes the
        on-device pack? (v5.23) The first-run choice records it
        (onboarding: setup/local_pack_wanted); flipping the engine
        to Local in Settings records it too. Until any choice
        exists, NOTHING downloads — auto-downloading at first run
        before the user picked a brain was the owner's explicit
        "very wrong". Installs onboarded before the choice existed
        migrate once: they onboarded under the old regime with the
        local engine, so the pack counts as wanted. A settings
        hiccup reads as "not wanted" (fail-closed, the compliant
        side); the manual Download button always works."""
        try:
            s = self.settings
            if qsettings_contains("setup/local_pack_wanted", settings=s):
                return bool(qsettings_get("setup/local_pack_wanted", settings=s))
            if bool(qsettings_get("onboarded", settings=s)):
                wanted = self._brain_engine() == "local"
                qsettings_set("setup/local_pack_wanted", wanted, settings=s)
                return wanted
            return False
        except Exception:  # noqa: BLE001
            return False

    def _maybe_auto_provision(self):
        """Launch-time provisioning (v3.2): when the local brain is
        selected and the pack hasn't landed, start the download
        unprompted — through the Brain card's own start path — so a
        first-run user never meets a half-installed VYUK at their
        first Connect. A download the user paused (its run state is
        still "paused") is respected, never overridden; the banner
        offers Resume instead. v5.23: gated on the user having
        CHOSEN a local-including brain (see _local_pack_wanted) —
        before any choice, this is a no-op."""
        try:
            if not self._local_pack_wanted():
                return
            from voice_assistant.core.gui_facade import local_assets

            if (local_assets.brain_ready() and local_assets.voice_ready()
                    and local_assets.whisper_ready()):
                return
            if local_assets.downloads.is_running():
                return
            if local_assets.pack_progress().get("state") == "paused":
                return
            # v3.3: a failed download backs off for 10 minutes instead
            # of being silently retried at every launch / engine flip.
            if not local_assets.auto_start_allowed():
                return
            from voice_assistant.core.gui_facade import power_policy

            if power_policy.detect_metered() is True:
                return
        except Exception:  # noqa: BLE001 — provisioning is best-effort
            return
        self._setup_local_brain(record_consent=False)

    def _remove_offline_pack(self):
        # Two-click guard: the first click arms the button, the second one
        # (within this settings visit) actually frees the space.
        if getattr(self, "_pack_remove_armed", False) is not True:
            self._pack_remove_armed = True
            if hasattr(self, "btn_remove_pack"):
                self.btn_remove_pack.setText("Click again to remove them and free the space")
            QTimer.singleShot(8000, self._disarm_remove_pack)
            return
        self._pack_remove_armed = False
        if hasattr(self, "btn_remove_pack"):
            self.btn_remove_pack.setText("Remove her on-PC brain files")
        try:
            from voice_assistant.core.gui_facade import remove_offline_pack

            result = remove_offline_pack()
        except Exception as exc:  # noqa: BLE001
            result = f"ERROR: could not remove her on-PC brain files. {plain_error_text(exc)}"
        self._set_brain_status(str(result))
        self._refresh_pack_storage()
        # v5.23: an explicit removal is also a choice — don't let
        # auto-provisioning re-download what the user just freed.
        # (Picking Local again in the brain card re-arms it.)
        # Round-3 item 14: a write that never persists re-downloads
        # the freed pack at the next launch. Noted on failure,
        # never swallowed.
        qsettings_set_noted("setup/local_pack_wanted", False, settings=self.settings)

    def _disarm_remove_pack(self):
        if getattr(self, "_pack_remove_armed", False) is not True:
            return
        self._pack_remove_armed = False
        if hasattr(self, "btn_remove_pack"):
            try:
                self.btn_remove_pack.setText("Remove her on-PC brain files")
            except RuntimeError:
                pass

    def _save_ollama_model(self):
        model = self.input_ollama_model.text().strip()
        if not model:
            self._note_settings_feedback("Enter an Ollama model first.")
            return
        config.ollama_model = model
        self._persist_config_setting("OLLAMA_MODEL", model)
        # UI settings slice: read at Ollama session creation
        # (core/voice/local_client.py), so the save applies at the
        # next Ollama connect — and it had no feedback.
        self._note_settings_feedback(
            f"Ollama model {model} — used next time you connect.")
