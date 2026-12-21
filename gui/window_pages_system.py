"""MainWindow pages mixin (part): pulse + senses + doctor pages.

Split from gui/window_pages.py (GUI split #8, move only).
Pulse + senses + doctor page + doctor actions.
"""

import threading

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from voice_assistant.core.gui_facade import vision_manager

from .plain_error import plain_error_text
from .design_system.dialogs import HudDialog
from .style import DANGER


class _DoctorTreeWorker(QThread):
    """Install-tree hash / repair off the GUI thread (Tier 2 Group
    B): verify_tree hashes the whole install tree and repair_tree
    does file I/O — both freeze the UI proportional to install
    size on the GUI thread. Only plain values cross on `done`
    (counts + file names), never the core result objects."""

    done = Signal(dict)

    def __init__(self, parent, kind, root, manifest, source=None):
        super().__init__(parent)
        self._kind = kind
        self._root = root
        self._manifest = manifest
        self._source = source

    def run(self):
        try:
            from voice_assistant.core.gui_facade import asset_repair as _rep
            if self._kind == "repair":
                _r = _rep.repair_tree(
                    self._root, self._manifest, self._source)
                self.done.emit({
                    "kind": "repair",
                    "repaired": [str(getattr(f, "file", f))
                                 for f in getattr(_r, "repaired", [])],
                    "unrepairable": [
                        (str(getattr(u, "file", "?")),
                         str(getattr(u, "reason", "?")))
                        for u in getattr(_r, "unrepairable", [])],
                })
                return
            _v = _rep.verify_tree(self._root, self._manifest)
            self.done.emit({
                "kind": "verify",
                "ok": int(getattr(_v, "ok", 0)),
                "checked": int(getattr(_v, "checked", 0)),
                "mismatches": [str(getattr(m, "file", "?"))
                               for m in getattr(_v, "mismatches", [])],
            })
        except Exception as err:  # noqa: BLE001 — lands as an error result
            self.done.emit({"kind": self._kind, "error": err})


class _TypedConfirmDialog(HudDialog):
    """Typed confirmation for the destructive Doctor reset
    (Build 6 §6.6 / §3.8): the user types the action's name
    exactly as the dialog shows it ("Reset"). The confirm button
    stays disabled until the typed word matches — a destructive
    action that looks identical to three safe ones is a trap,
    not a design. Cancel holds the default, so Enter keeps the
    settings."""

    _WORD = "Reset"

    def __init__(self, parent=None):
        super().__init__(parent, title="Reset settings",
                         eyebrow="Destructive action",
                         severity="danger", destructive=True)
        self.add_title("Reset settings",
                       eyebrow="Destructive action")
        self.add_body(
            "Clear VYUK's app settings back to defaults? This "
            "also clears consent choices (auto-act, telemetry, "
            "watching), setup progress, drafts, recent history, "
            "window layout and device picks stored with the "
            "settings. Your memories, milestones and licence "
            "file are kept. Your .env is NOT touched, so keys, "
            "voice, language, brain and calendar-quiet choices "
            "stay as they are. Home city and HUD profile live "
            "with the app settings, so they reset too. VYUK "
            "will re-onboard on next launch; until "
            "you restart, this session keeps running as it "
            "was.\n\n"
            "Type Reset to confirm.")
        self._edit = QLineEdit(self)
        self._edit.setPlaceholderText("Reset")
        self.content_layout().addWidget(self._edit)
        buttons = self.add_buttons([
            ("cancel", "Cancel", "reject", True, False),
            ("reset", "Reset settings", "accept", False, True),
        ])
        self._reset_btn = buttons["reset"]
        self._reset_btn.setEnabled(False)
        self._edit.textChanged.connect(self._on_text_changed)
        self._edit.returnPressed.connect(self._on_return_pressed)

    def _on_text_changed(self, text: str):
        self._reset_btn.setEnabled(text.strip() == self._WORD)

    def _on_return_pressed(self):
        if self._reset_btn.isEnabled():
            self.accept()


class PagesSystemMixin:
    # ------------------------------------------------------- pulse

    def _build_pulse_page(self) -> QWidget:
        # Wiring Build 7: disambiguated label only — this page shows
        # system probes (CPU/memory/disk/network/battery), NOT the
        # entity cards in core/pulse_w5.py. No data path changed.
        page, layout = self._page_shell(
            "System Pulse",
            "Live machine vitals — system probes only, "
            "not news or entity cards", kicker=True)
        self.pulse_page = None
        try:
            from voice_assistant.gui.pulse_page import PulsePage

            # UI Phase 4: the page owns the cadence key (D-P4-08)
            # and the Doctor/last_run read (D-P4-06) through the
            # window's settings store.
            self.pulse_page = PulsePage(settings=self.settings)
            # UI Phase 4 fix round (F-P4-01/F-01, 2026-11-26): the
            # page fills the content width like the other pages.
            # The old 960 cap + centre alignment centred the widget
            # at its ~500 px content size (the cap never bound) —
            # Pulse read as a narrow column at every size. No cap,
            # no centring: the Expanding policy fills the layout
            # and the meter bars stretch with it; the chart below
            # was already full width and stays that way.
            self.pulse_page.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Preferred)
            layout.addWidget(self.pulse_page, stretch=1)
            # UI Phase 4 (D-P4-09): the sampler tick refreshes the
            # overview chart — the tick IS the throttle, so the
            # refresh runs at the live cadence.
            self.pulse_page.on_sampled = self._refresh_pulse_overview
            # UI Phase 4 (D-P4-07): a mapped warning word navigates
            # to Doctor (the mapping table is empty today, so this
            # never fires — the hook exists for a future check).
            self.pulse_page.on_word_doctor = self._open_doctor_from_pulse
            # Conversion Wave 9: the fixed-layout overview panel
            # (pyqtgraph lazy-optional, fallback otherwise) fed
            # from the live activity log. This IS the shipped
            # overview surface — docking stays gated.
            try:
                from .w9_wiring_proof import build_overview_panel
                self._w9_overview_panel = build_overview_panel()
                layout.addWidget(self._w9_overview_panel)
            except Exception:  # noqa: BLE001 — Pulse must still build
                pass
        except Exception as e:  # noqa: BLE001 — the page must still build
            print(f"[VYUK] Pulse page unavailable. {plain_error_text(e)}")
            unavailable = QLabel(
                "System Pulse is unavailable on this machine.")
            unavailable.setObjectName("muted")
            layout.addWidget(unavailable)
        # UI breakpoints slice (2026-10-30): Pulse is the one stack
        # page that could still exceed a short viewport without
        # scrolling — its meter grid reflows by width but has no
        # scroll area, so at one column on a 500 px window the
        # grid would shrink toward slivers (the Doctor defect's
        # mechanism: a tall page with no page-level scroll). Wrap
        # the whole page the way the Doctor page does (outer
        # QScrollArea, widgetResizable, frameless): the grid keeps
        # its natural heights at any window height and the page
        # scrolls instead of shrinking. Stack index, the PulsePage
        # instance, and all widget names are unchanged; only the
        # returned wrapper is new. Pages that already absorb
        # short viewports are NOT wrapped: Activity / Memory /
        # Skills lists shrink their viewports (rows keep height),
        # Settings and Senses already carry outer scroll areas,
        # Doctor is wrapped, Globe is a fluid web view, and the
        # assistant page's transcript scrolls while its stage
        # shrinks to the hero floor — wrapping any of those would
        # nest scrollers for no gain.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(page)
        page.setAutoFillBackground(False)
        # E-F209: the page is built with the house tokens — apply
        # the saved theme now (the load-time _apply_appearance may
        # have run before this page existed).
        try:
            self._apply_theme_to_painted_pages()
        except Exception:  # noqa: BLE001 — Pulse must still build
            pass
        return scroll

    def _refresh_pulse_overview(self, _sample=None) -> None:
        """UI Phase 4 (D-P4-09): the Pulse sampler tick re-reads the
        activity log into the overview panel. Guarded: a refresh
        failure never breaks the tick."""
        panel = getattr(self, "_w9_overview_panel", None)
        if panel is None:
            return
        try:
            from .w9_wiring_proof import refresh_overview_panel
            refresh_overview_panel(panel)
        except Exception:  # noqa: BLE001 — the tick goes on
            pass

    def _open_doctor_from_pulse(self, check_label: str) -> None:
        """UI Phase 4 (D-P4-07): a mapped Pulse warning word opens
        Doctor on that finding. The mapping table is empty today,
        so this never fires — the navigation + highlight hook
        exists for the first check that maps."""
        try:
            self._show_page(7)
        except Exception:  # noqa: BLE001 — navigation is best-effort
            return
        try:
            page = getattr(self, "doctor_page", None)
            highlight = getattr(page, "highlight_finding", None)
            if callable(highlight):
                highlight(check_label)
        except Exception:  # noqa: BLE001 — the page is open either way
            pass

    # ------------------------------------------------------- senses

    def _senses_state(self) -> dict:
        """The Senses page's cheap state poll (v5.20): battery from
        psutil, connection kind from the up interfaces, camera/mic
        users from the watchers' privacy probe. Every leg guarded —
        a missing sensor is a None, never a crash or a claim.
        UI Phase 4 (D-P4-12): each leg carries a probe-ok flag
        (`connection_ok`, `battery_ok`, `privacy_ok`) — a failed
        leg renders "—" + "Couldn't check", never a state word.
        The connection no longer defaults to "offline": a psutil
        failure leaves it None (unknown), not a claim."""
        state = {"ssid": None, "connection": None,
                 "battery_pct": None, "battery_plugged": None,
                 "camera_user": None, "mic_user": None,
                 "connection_ok": False, "battery_ok": False,
                 "privacy_ok": False}
        try:
            import psutil

            batt = psutil.sensors_battery()
            # The read ran: a battery-less desktop reads "no battery"
            # (ok, value absent), not a failed probe.
            state["battery_ok"] = True
            if batt is not None:
                state["battery_pct"] = float(batt.percent)
                state["battery_plugged"] = bool(batt.power_plugged)
            stats = psutil.net_if_stats()
            up = [n for n, st in stats.items()
                  if st.isup and not n.lower().startswith(("lo", "loopback"))]
            if up:
                wifiish = ("wi", "wlan", "wireless")
                state["connection"] = (
                    "wifi" if any(any(w in n.lower() for w in wifiish)
                                  for n in up) else "ethernet")
                state["connection_ok"] = True
            else:
                # The interfaces read fine and none is up: that IS
                # an offline reading, not a failed probe.
                state["connection"] = "offline"
                state["connection_ok"] = True
        except Exception:  # noqa: BLE001 — the flags stay False
            pass
        try:
            from voice_assistant.core.gui_facade import watchers

            active = watchers._probe_privacy()
            # None means the probe did not run (off Windows, or a
            # failure) — only a frozenset (possibly empty: nobody
            # using a device) is a successful read.
            state["privacy_ok"] = active is not None
            if active:
                for entry in active:
                    kind, _, app = str(entry).partition(":")
                    if kind == "webcam":
                        state["camera_user"] = app
                    elif kind == "microphone":
                        state["mic_user"] = app
        except Exception:  # noqa: BLE001 — the flag stays False
            pass
        return state

    def _senses_events(self) -> list:
        """The timeline events, newest first. UI Phase 4 (D-P4-24,
        raise side): in private mode the messages are blanked here
        — the page blanks them again at render time, so a provider
        that returns messages is blanked either way. Never raises."""
        try:
            from voice_assistant.core.gui_facade import senses_log
            from voice_assistant.core.gui_facade import (
                private_mode as _private_mode)
            events = senses_log.read_events(limit=100)
            if bool(_private_mode.private_mode_on()):
                return [{**e, "message": ""} if isinstance(e, dict) else e
                        for e in events]
            return events
        except Exception:  # noqa: BLE001 — empty timeline, never a crash
            return []

    def _senses_timeline_total(self) -> int:
        """The timeline file's line count (UI Phase 4, D-P4-15) —
        the "M" in the page's "N of M shown". Never raises."""
        try:
            from voice_assistant.core.gui_facade import senses_log
            return int(senses_log.timeline_line_count())
        except Exception:  # noqa: BLE001 — the count says 0
            return 0

    def _senses_brightness(self, done_cb) -> None:
        """Room brightness on demand (v5.20): one webcam frame on a
        worker thread; the page routes the callback back to the GUI
        thread. No camera → done_cb(None) → the honest line."""
        def _work():
            result = None
            try:
                from voice_assistant.core.gui_facade import senses
                from voice_assistant.core.gui_facade import vision_manager

                frame = vision_manager.capture_webcam()
                if frame is not None:
                    result = senses.frame_brightness(frame[0])
            except Exception:  # noqa: BLE001
                result = None
            done_cb(result)

        threading.Thread(target=_work, daemon=True).start()

    def _build_senses_page(self) -> QWidget:
        page, layout = self._page_shell(
            "Senses", "What she notices", kicker=True)
        self.senses_page = None
        try:
            from voice_assistant.core.gui_facade import senses, senses_log
            from voice_assistant.gui.senses_page import SensesPage

            providers = {
                "state": self._senses_state,
                "wifi_scan": senses.wifi_scan,
                "quality": senses.network_quality,
                "events": self._senses_events,
                "events_total": self._senses_timeline_total,
                "brightness": self._senses_brightness,
            }
            self.senses_page = SensesPage(
                providers=providers,
                on_open_permissions=self._open_senses_permissions)
            layout.addWidget(self.senses_page, stretch=1)
            # E-F209: the page is built with the house tokens —
            # apply the saved theme now (the load-time
            # _apply_appearance may have run before this page
            # existed).
            try:
                self._apply_theme_to_painted_pages()
            except Exception:  # noqa: BLE001 — Senses must still build
                pass
        except Exception as e:  # noqa: BLE001 — the page must still build
            print(f"[VYUK] Senses page unavailable. {plain_error_text(e)}")
            unavailable = QLabel("Senses is unavailable on this machine.")
            unavailable.setObjectName("muted")
            layout.addWidget(unavailable)
        return page

    def _open_senses_permissions(self):
        """Senses row -> the exact Permissions card (§6.8)."""
        try:
            self.show_settings_card("Permissions")
        except Exception:  # noqa: BLE001 — the tap stands
            pass

    # ------------------------------------------------------- doctor
    def _build_doctor_page(self) -> QWidget:
        """v5.57 (redo): the Doctor page — the status hero, grouped
        findings with next steps, and the full text report one
        disclosure away. See gui/doctor_page.py."""
        page, layout = self._page_shell(
            "Doctor",
            "Her health, at a glance — what passed, what needs a "
            "look, and what to do next.",
            kicker=True)
        from voice_assistant.gui.doctor_page import DoctorPage
        self.doctor_page = DoctorPage(self)
        layout.addWidget(self.doctor_page, stretch=1)
        # v5.65 (Wave 10 — PF-11 / EY-H / MN-1.3 / A8): Distribution
        # & repair — verify the install against the signed
        # manifest, repair from a pristine source, reset settings,
        # check machine health, and read licence + backup status.
        # Repair runs ONLY from here (or the installer), never at
        # startup; nothing here downloads or fabricates bytes.
        try:
            _dcard = QFrame()
            _dcard.setObjectName("card")
            _d_layout = QVBoxLayout(_dcard)
            _d_layout.setContentsMargins(16, 12, 16, 12)
            _d_title = QLabel("Distribution & repair")
            _d_title.setObjectName("sectionTitle")
            _d_layout.addWidget(_d_title)
            _d_hint = QLabel(
                "Install integrity, machine health, licence and "
                "backups — plus real repairs, not just a restart.")
            _d_hint.setObjectName("muted")
            _d_hint.setWordWrap(True)
            _d_layout.addWidget(_d_hint)
            self._w10_doctor_status = QLabel("")
            self._w10_doctor_status.setTextFormat(
                Qt.TextFormat.PlainText)
            self._w10_doctor_status.setWordWrap(True)
            _d_layout.addWidget(self._w10_doctor_status)
            _drow = QHBoxLayout()
            self.btn_w10_verify = QPushButton("Verify install")
            self.btn_w10_verify.clicked.connect(
                self._w10_doctor_verify)
            _drow.addWidget(self.btn_w10_verify)
            self.btn_w10_repair = QPushButton("Repair from pristine…")
            self.btn_w10_repair.clicked.connect(
                self._w10_doctor_repair)
            _drow.addWidget(self.btn_w10_repair)
            self.btn_w10_machine = QPushButton("Machine health")
            self.btn_w10_machine.clicked.connect(
                self._w10_doctor_machine)
            _drow.addWidget(self.btn_w10_machine)
            _d_layout.addLayout(_drow)
            # Build 6 (§6.6 / §3.8): the destructive action is not
            # a fourth equal button — it is red TEXT at the bottom
            # of the card, and the tap opens a typed confirmation.
            # The button object keeps its name (btn_w10_reset) so
            # the reset seam stays one widget.
            self.btn_w10_reset = QPushButton("Reset settings")
            self.btn_w10_reset.setFlat(True)
            self.btn_w10_reset.setStyleSheet(
                "background: transparent; border: none; "
                "text-align: left; padding: 6px 0px; "
                "color: %s;" % DANGER)
            self.btn_w10_reset.clicked.connect(
                self._w10_doctor_reset)
            self.btn_w10_exit_safe = QPushButton("Exit safe mode")
            self.btn_w10_exit_safe.clicked.connect(
                self._w10_doctor_exit_safe_mode)
            _d_layout.addWidget(
                self.btn_w10_exit_safe,
                alignment=Qt.AlignmentFlag.AlignLeft)
            _d_layout.addWidget(
                self.btn_w10_reset,
                alignment=Qt.AlignmentFlag.AlignLeft)
            layout.addWidget(_dcard)
            self._w10_doctor_refresh_status()
        except Exception:  # noqa: BLE001 — Doctor must still build
            pass
        # Doctor UI garble fix (field evidence 2026-10-30, lab
        # repro doctor_repro.py): this page had NO page-level
        # scroll area — only the findings list scrolls — so on
        # any window shorter than the ~1570px content, the VBox
        # compressed every card widget below its minimum, down
        # to 1-6px strips (the owner's screenshot: squashed
        # titles, labels, and buttons). The S5 audit table's
        # "Doctor: outer QScrollArea" line mistook the inner
        # findings_scroll for page-level scrolling. Wrap the
        # whole page the way the reminders page does (outer
        # QScrollArea, widgetResizable, frameless): content
        # keeps its natural heights at any window height and
        # the page scrolls instead of squashing. Stack index,
        # the DoctorPage instance, and all widget names are
        # unchanged; only the returned wrapper is new.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(page)
        # setWidget() flips the content widget's
        # autoFillBackground on; match the findings_inner
        # handling so no opaque fill washes out the
        # translucent cards over the dark page.
        page.setAutoFillBackground(False)
        return scroll

    def _w10_doctor_refresh_status(self):
        """v5.65 (Wave 10): licence + backup + safe-mode one-liner."""
        try:
            from voice_assistant.core.gui_facade import config_module as _cfg_mod
            from voice_assistant.core.gui_facade import w10_wiring as _w10
            _lic = _w10.licence_status(str(_cfg_mod.DATA_DIR))
            if not isinstance(_lic, dict):
                _lic = {}
            _bak = _w10.backup_status(str(_cfg_mod.DATA_DIR))
            if not isinstance(_bak, dict):
                _bak = {}
            _failure = _bak.get("last_failure")
            if not isinstance(_failure, dict):
                _failure = {}

            def _flat(value, cap=200):
                return " ".join(str(value or "").split())[:cap]
            _safe = ("SAFE MODE active - local brain, builtin "
                     "backend, watchers and telemetry off. "
                     "Exit safe mode below, then restart.") \
                if _w10.is_safe_mode_active(
                    data_dir=str(_cfg_mod.DATA_DIR)) is True else ""
            self._w10_doctor_status.setText(
                f"Licence: {_flat(_lic.get('message')) or 'unknown'} "
                f"Backup: {_flat(_bak.get('last_status')) or 'never'}"
                + (f" (last: {_flat(_bak.get('last_bundle'))})"
                   if _bak.get('last_bundle') else "")
                + (f" — {_flat(_failure.get('error'))}"
                   if _bak.get('last_status') == 'failed'
                   and _failure.get('error') else "")
                + (f" {_safe}" if _safe else ""))
        except Exception as exc:  # noqa: BLE001
            try:
                self._w10_doctor_status.setText(
                    "Licence and backup status could not be "
                    f"read. {plain_error_text(exc)}")
            except Exception:  # noqa: BLE001
                pass

    def _w10_doctor_exit_safe_mode(self):
        try:
            from voice_assistant.core.gui_facade import config_module as _cfg_mod
            from voice_assistant.core.gui_facade import w10_wiring as _w10
            result = _w10.exit_safe_mode(
                data_dir=str(_cfg_mod.DATA_DIR))
            _msg = ""
            if isinstance(result, dict):
                _msg = " ".join(
                    str(result.get("message") or "").split())[:300]
            self._w10_doctor_status.setText(
                _msg or "Exit safe mode returned no result — "
                        "safe mode may still be active.")
        except Exception as exc:
            self._w10_doctor_status.setText(
                f"Exit safe mode failed. {plain_error_text(exc)}")

    def _w10_doctor_verify(self):
        """v5.65 (Wave 10 — EY-H): manifest hash-check, reported.

        The whole-tree hash runs on a worker thread (Tier 2 Group
        B); the verdict lands on _on_doctor_verify_result."""
        if getattr(self, "_w10_doctor_busy", False):
            return
        try:
            from voice_assistant.core.gui_facade import config_module as _cfg_mod
            from pathlib import Path as _Path
            _root = str(_Path(str(_cfg_mod.DATA_DIR)).parent)
            _man = str(_Path(_root) / "install_manifest.json")
        except Exception as exc:  # noqa: BLE001
            self._w10_doctor_status.setText(
                f"Install verify failed. {plain_error_text(exc)}")
            return
        self._w10_doctor_busy = True
        self._w10_doctor_status.setText("Verifying install…")
        worker = _DoctorTreeWorker(self, "verify", _root, _man)
        worker.done.connect(self._on_doctor_verify_result)
        self._w10_doctor_worker = worker
        worker.start()

    def _on_doctor_verify_result(self, result):
        """GUI-thread landing for the install verify."""
        self._w10_doctor_busy = False
        if not isinstance(result, dict) or "error" in result:
            _err = (result.get("error")
                    if isinstance(result, dict) else None)
            self._w10_doctor_status.setText(
                "Install verify failed"
                + (f". {plain_error_text(_err)}" if _err
                   else ": no result came back."))
            return
        _mismatches = result.get("mismatches") or []
        if not isinstance(_mismatches, list):
            _mismatches = [str(_mismatches)]
        _mismatches = [" ".join(str(m).split())[:120]
                       for m in _mismatches]

        def _n(value):
            if isinstance(value, bool) or not isinstance(value, int):
                return 0
            return max(0, value)
        _ok = _n(result.get("ok"))
        _checked = _n(result.get("checked"))
        if not _checked:
            self._w10_doctor_status.setText(
                "Install verify inconclusive: the manifest "
                "listed no files to check.")
        elif not _mismatches and _ok >= _checked:
            self._w10_doctor_status.setText(
                f"Install verified: {_ok}/"
                f"{_checked} files match "
                "the signed manifest.")
        else:
            _names = ", ".join(_mismatches[:5])
            self._w10_doctor_status.setText(
                f"Install check: {_ok}/"
                f"{_checked} match; "
                f"{len(_mismatches)} mismatch(es)"
                + (f": {_names}" if _names else "")
                + ("…" if len(_mismatches) > 5 else "")
                + ". Use 'Repair from pristine…' to restore them.")

    def _w10_doctor_repair(self):
        """v5.65 (Wave 10 — EY-H): repair from a caller-supplied
        pristine directory or ZIP; unrepairable files are listed.

        The file I/O runs on a worker thread (Tier 2 Group B);
        the outcome lands on _on_doctor_repair_result."""
        if getattr(self, "_w10_doctor_busy", False):
            return
        try:
            from voice_assistant.core.gui_facade import asset_repair as _rep  # Phase 3 H1: moved to core/health/
            from voice_assistant.core.gui_facade import config_module as _cfg_mod
            from pathlib import Path as _Path
            # P9: the pristine-source pickers are in-theme
            # preambles now — a file (ZIP) first, then a folder.
            _src = HudDialog.pick_file(
                self, "Pristine source (directory or ZIP)",
                "Choose a pristine copy of VYUK — a ZIP file or "
                "a directory — to repair installed files from.",
                "All files (*)")
            if not _src:
                _src = HudDialog.pick_folder(
                    self, "Pristine source directory",
                    "Choose a directory holding a pristine copy "
                    "of VYUK to repair installed files from.")
                if not _src:
                    return
            _root = str(_Path(str(_cfg_mod.DATA_DIR)).parent)
            _man = str(_Path(_root) / "install_manifest.json")
        except Exception as exc:  # noqa: BLE001
            self._w10_doctor_status.setText(
                f"Repair failed. {plain_error_text(exc)}")
            return
        self._w10_doctor_busy = True
        self._w10_doctor_status.setText("Repairing from pristine…")
        worker = _DoctorTreeWorker(self, "repair", _root, _man, _src)
        worker.done.connect(self._on_doctor_repair_result)
        self._w10_doctor_worker = worker
        worker.start()

    def _on_doctor_repair_result(self, result):
        """GUI-thread landing for the install repair."""
        self._w10_doctor_busy = False
        if not isinstance(result, dict) or "error" in result:
            _err = (result.get("error")
                    if isinstance(result, dict) else None)
            self._w10_doctor_status.setText(
                "Repair failed"
                + (f". {plain_error_text(_err)}" if _err
                   else ": no result came back."))
            return
        _repaired = result.get("repaired") or []
        if not isinstance(_repaired, list):
            _repaired = []
        _unrep = result.get("unrepairable") or []
        if not isinstance(_unrep, list):
            _unrep = []
        _pairs = []
        for _entry in _unrep:
            if isinstance(_entry, (list, tuple)) and len(_entry) >= 2:
                _pairs.append((
                    " ".join(str(_entry[0]).split())[:120],
                    " ".join(str(_entry[1]).split())[:120]))
            else:
                _pairs.append((
                    " ".join(str(_entry).split())[:120],
                    "unknown reason"))
        _unrep_text = "; ".join(
            f"{f} ({r})" for f, r in _pairs[:5])
        self._w10_doctor_status.setText(
            f"Repaired {len(_repaired)} file(s); "
            f"{len(_pairs)} unrepairable"
            + (f": {_unrep_text}" if _unrep_text else ".")
            + (f" (+{len(_pairs) - 5} more)"
               if len(_pairs) > 5 else ""))

    def _w10_doctor_machine(self):
        """v5.65 (Wave 10 — A8): machine health — conservative
        thresholds, every warning citing its measurement."""
        try:
            import sys as _sys
            from voice_assistant.core.gui_facade import w10_wiring as _w10
            if _sys.platform == "win32":
                _readers = _w10.windows_machine_readers()
            else:
                _readers = None
            _rep = _w10.machine_report(_readers)
            if not isinstance(_rep, dict):
                _rep = {}
            _warns = _rep.get("warnings", []) or []
            if not isinstance(_warns, list):
                _warns = []
            _warns = [w for w in _warns if isinstance(w, dict)]
            _batt = _rep.get("battery", {})
            if not isinstance(_batt, dict):
                _batt = {}
            _disk = _rep.get("disk", {})
            if not isinstance(_disk, dict):
                _disk = {}
            _gpu_list = _rep.get("gpus", [])
            if not isinstance(_gpu_list, list):
                _gpu_list = []

            def _flat(value, cap=120):
                return " ".join(str(value or "").split())[:cap]
            _gpus = ", ".join(
                f"{_flat(g.get('name')) or '?'} "
                f"({_flat(g.get('driver_version')) or 'unknown driver'})"
                for g in _gpu_list
                if isinstance(g, dict)) or "no GPU data"
            _wear = _batt.get("wear_pct")
            _wear_ok = (isinstance(_wear, (int, float))
                        and not isinstance(_wear, bool)
                        and _wear == _wear
                        and abs(_wear) != float("inf"))
            self._w10_doctor_status.setText(
                f"Machine: battery {_flat(_batt.get('status')) or 'unknown'}"
                + (f" (wear {_wear:.1f}%)" if _wear_ok else "")
                + f"; disk {_flat(_disk.get('status')) or 'unknown'}"
                + f"; GPUs: {_gpus}"
                + (f"; warnings: " + "; ".join(
                    _flat(w.get("message"), 200) for w in _warns)
                   if _warns else "; no warnings."))
        except Exception as exc:  # noqa: BLE001
            self._w10_doctor_status.setText(
                f"Machine health failed. {plain_error_text(exc)}")

    def _w10_doctor_reset(self):
        """v5.65 (Wave 10 — PF-11): reset QSettings to defaults
        with typed confirmation (Build 6 §6.6: the red text opens
        a dialog where the user types the action's name). .env
        (keys) is NOT touched."""
        try:
            dialog = _TypedConfirmDialog(self)
            dialog.finished.connect(dialog.deleteLater)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            self.settings.clear()
            self.settings.sync()
            _status = None
            try:
                _status = self.settings.status()
            except Exception:  # noqa: BLE001
                _status = None
            if _status is not None and str(_status) not in (
                    "0", "Status.NoError", "NoError"):
                raise RuntimeError(
                    "the settings store could not be written, "
                    "so the reset may not survive a restart")
            _left = self.settings.allKeys()
            if _left:
                raise RuntimeError(
                    f"{len(_left)} setting(s) are still stored "
                    "after clearing")
            self._w10_doctor_status.setText(
                "App settings reset to defaults, including "
                "consent choices, drafts, history, layout and "
                "device picks. Restart VYUK to re-onboard; "
                "until then this session keeps running as it "
                "was. Memories, milestones and .env kept, so "
                "keys, voice, language, brain and "
                "calendar-quiet choices stay as they are. "
                "Home city and HUD profile reset with the "
                "app settings.")
        except Exception as exc:  # noqa: BLE001
            try:
                self._w10_doctor_status.setText(
                    f"Reset failed. {plain_error_text(exc)}")
            except Exception:  # noqa: BLE001
                pass
