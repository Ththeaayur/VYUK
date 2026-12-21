# Refactor Phase 1 step 5: SettingsMixin card-group mixin, moved verbatim from gui/window_settings.py.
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
    QSlider,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)
from voice_assistant.core.gui_facade import config

from .plain_error import clean_display_text
from .style import ACCENT



class SettingsThinkMixin:

    def _build_think_cards(self, _g_connect):
        # Refactor Phase 1 step 5: section moved verbatim from SettingsMixin._build_settings_page.

        # ---- How VYUK thinks: [On this PC] [Cloud] segmented choice.
        # The segmented buttons only drive the engine combo (which now
        # lives in Advanced as the mechanism): setting its index fires
        # the existing currentIndexChanged handler, so env saving and
        # every dependent behaviour stay exactly as they were.
        think = self._settings_card(_g_connect, "How VYUK thinks", "Where VYUK thinks. The choice is used the next time you connect.")
        seg_row = QHBoxLayout()
        seg_row.setSpacing(6)
        self.btn_engine_pc = QPushButton("On this PC · recommended")
        self.btn_engine_pc.setObjectName("chipBtn")
        self.btn_engine_pc.setCheckable(True)
        self.btn_engine_pc.clicked.connect(lambda _=False: self._on_engine_segment_clicked("local"))
        seg_row.addWidget(self.btn_engine_pc, stretch=1)
        self.btn_engine_cloud = QPushButton("Cloud · best voice")
        self.btn_engine_cloud.setObjectName("chipBtn")
        self.btn_engine_cloud.setCheckable(True)
        self.btn_engine_cloud.clicked.connect(lambda _=False: self._on_engine_segment_clicked("gemini"))
        seg_row.addWidget(self.btn_engine_cloud, stretch=1)
        think.addLayout(seg_row)
        # v5.57.1 (item 3): brain truth, display-only. The saved
        # pick (.env BRAIN_ENGINE) beside the effective engine,
        # so a fallback can never again read as "the button
        # lied": when they differ, the line says why, and that
        # the saved pick is unchanged. Refreshed by
        # _sync_think_card and by the FALLBACK status branch.
        self.brain_truth_lbl = QLabel("")
        self.brain_truth_lbl.setObjectName("muted")
        self.brain_truth_lbl.setWordWrap(True)
        think.addWidget(self.brain_truth_lbl)
        # UI P6 (P5 follow-up): the stored-vs-effective lines for
        # the keys and the cloud service moved out of this card
        # into the Advanced "Your own model keys" card, beside
        # the key boxes they describe — presence only, never a
        # key value. The engine truth line above stays here;
        # _refresh_brain_truth refreshes all four by attribute
        # name, so the move changes no handler.
        # v5.25: the full three-option comparison (incl. Both) lives
        # in the choice dialog — the segmented control above only
        # switches the engine, so give it a permanent door here.
        self.btn_brain_choice = QPushButton(
            "Compare all three brain options…")
        self.btn_brain_choice.setObjectName("chipBtn")
        self.btn_brain_choice.clicked.connect(
            lambda _=False: self._run_onboarding(choice_only=True))
        think.addWidget(self.btn_brain_choice)

        # Cloud face of the card: the Google sign-in only.
        # Wave 2 Track A (Phase 11, 11-7): the cloud-provider
        # picker and both key boxes moved out of this card into
        # the Advanced "Your own model keys" card (finding A-01)
        # — normal Settings shows no key box any more. The
        # sign-in stays here: it is the free Gemini brain.
        # Fix-up (11-7): the refactor deleted the cloud-face
        # container with the picker — but the sign-in box still
        # needs a face to live in, and _sync_think_card toggles
        # think_cloud_box by engine. The container now holds
        # only the sign-in box; the picker + key boxes live in
        # the Advanced BYOK card.
        self.think_cloud_box = QWidget()
        cloud_layout = QVBoxLayout(self.think_cloud_box)
        cloud_layout.setContentsMargins(0, 0, 0, 0)
        cloud_layout.setSpacing(8)
        self.think_gemini_box = QWidget()
        gemini_layout = QVBoxLayout(self.think_gemini_box)
        gemini_layout.setContentsMargins(0, 0, 0, 0)
        gemini_layout.setSpacing(8)
        # Round-3 OAuth build: sign in with Google instead of a
        # key — one tap. (Commercial Phase 4: the old "same free
        # tier" wording is gone — Gemini API quotas are per
        # Google Cloud project and VYUK's client is one shared
        # project, so the cloud brain is a shared, limited
        # allowance, not each user's own tier. The on-device
        # brain takes over when it's used up.) The key box below
        # stays as the legacy fallback.
        signin_hint = QLabel("Sign in with Google — one tap. The cloud brain is a shared, limited free allowance, not unlimited — the on-device brain takes over when it's used up. Your sign-in is stored only on this device, never anywhere else.")
        signin_hint.setObjectName("cardHint")
        signin_hint.setWordWrap(True)
        gemini_layout.addWidget(signin_hint)
        self.gemini_signin_status = QLabel("")
        self.gemini_signin_status.setObjectName("cardHint")
        self.gemini_signin_status.setWordWrap(True)
        gemini_layout.addWidget(self.gemini_signin_status)
        signin_btn_row = QHBoxLayout()
        signin_btn_row.setSpacing(6)
        self.btn_gemini_signin = QPushButton("Continue with Google")
        self.btn_gemini_signin.setObjectName("primaryBtn")
        self.btn_gemini_signin.setMinimumHeight(34)  # v5.54 (DPI rule ⑤)
        self.btn_gemini_signin.clicked.connect(self._on_gemini_signin_clicked)
        signin_btn_row.addWidget(self.btn_gemini_signin, stretch=1)
        self.btn_gemini_signout = QPushButton("Sign out")
        self.btn_gemini_signout.setMinimumHeight(34)  # v5.54 (DPI rule ⑤)
        self.btn_gemini_signout.clicked.connect(self._on_gemini_signout_clicked)
        signin_btn_row.addWidget(self.btn_gemini_signout)
        gemini_layout.addLayout(signin_btn_row)
        # P5 (§5.4): the normal card keeps exactly one line of
        # signpost to the Advanced key UI — a link, never a paste
        # box. The key boxes live only in Settings → Advanced →
        # "Your own model keys" (Phase 11). The presence-only
        # truth lines above stay: they are status, not key entry,
        # and the Advanced picker change reports through them.
        signpost_row = QHBoxLayout()
        signpost_row.setSpacing(6)
        signpost_text = QLabel("Using VYUK's free sign-in.")
        signpost_text.setObjectName("cardHint")
        signpost_text.setWordWrap(True)
        signpost_row.addWidget(signpost_text)
        self.btn_byok_signpost = QPushButton(
            "Advanced: use your own key →")
        self.btn_byok_signpost.setAccessibleName(
            "Open Advanced own model keys")
        self.btn_byok_signpost.setStyleSheet(
            "background: transparent; border: none; "
            "text-align: left; padding: 0px; "
            "text-decoration: underline; "
            f"color: {ACCENT};")
        self.btn_byok_signpost.clicked.connect(
            self._open_byok_card)
        signpost_row.addWidget(self.btn_byok_signpost)
        signpost_row.addStretch(1)
        gemini_layout.addLayout(signpost_row)
        self._refresh_gemini_signin_row()
        cloud_layout.addWidget(self.think_gemini_box)

        self._sync_cloud_provider()
        think.addWidget(self.think_cloud_box)

        # On-this-PC face of the card: one plain line + the offline
        # pack row (status, download/pause, remove — moved widgets).
        # The pack controls hide when the Advanced backend is Ollama
        # (the pack belongs to the built-in backend), exactly as the
        # old builtin_group visibility did — see
        # _update_backend_visibility.
        self.think_local_box = QWidget()
        local_layout = QVBoxLayout(self.think_local_box)
        local_layout.setContentsMargins(0, 0, 0, 0)
        local_layout.setSpacing(8)
        local_hint = QLabel("Works fully offline. The on-PC brain downloads itself in the background the first time you connect.")
        local_hint.setObjectName("cardHint")
        local_hint.setWordWrap(True)
        local_layout.addWidget(local_hint)
        self.think_pack_box = QWidget()
        pack_layout = QVBoxLayout(self.think_pack_box)
        pack_layout.setContentsMargins(0, 0, 0, 0)
        pack_layout.setSpacing(8)
        self.pack_storage_label = QLabel("On-PC brain files: —")
        self.pack_storage_label.setObjectName("cardHint")
        self.pack_storage_label.setWordWrap(True)
        pack_layout.addWidget(self.pack_storage_label)
        download_row = QHBoxLayout()
        download_row.setSpacing(6)
        self.btn_setup_local = QPushButton("Download the on-PC brain")
        self.btn_setup_local.clicked.connect(self._setup_local_brain)
        download_row.addWidget(self.btn_setup_local, stretch=1)
        self.btn_pause_download = QPushButton("Pause download")
        self.btn_pause_download.clicked.connect(self._pause_offline_download)
        self.btn_pause_download.setVisible(False)
        download_row.addWidget(self.btn_pause_download)
        pack_layout.addLayout(download_row)
        self.btn_remove_pack = QPushButton("Remove the on-PC brain files")
        self.btn_remove_pack.setObjectName("chipBtn")
        self.btn_remove_pack.clicked.connect(self._remove_offline_pack)
        pack_layout.addWidget(self.btn_remove_pack)
        # v5.17: the last download error, shown where the user
        # actually looks (it used to live only in the doctor's
        # output), plus one-tap network diagnosis.
        self.pack_error_label = QLabel("")
        self.pack_error_label.setObjectName("cardHint")
        self.pack_error_label.setWordWrap(True)
        self.pack_error_label.setVisible(False)
        pack_layout.addWidget(self.pack_error_label)
        diag_row = QHBoxLayout()
        self.btn_diagnose_downloads = QPushButton("Check download problems")
        self.btn_diagnose_downloads.setObjectName("chipBtn")
        self.btn_diagnose_downloads.setToolTip(
            "Check whether this PC can reach the places her brain, "
            "voice and ears download from")
        self.btn_diagnose_downloads.clicked.connect(self._diagnose_downloads)
        diag_row.addWidget(self.btn_diagnose_downloads)
        diag_row.addStretch()
        pack_layout.addLayout(diag_row)
        self.pack_diag_label = QLabel("")
        self.pack_diag_label.setObjectName("cardHint")
        self.pack_diag_label.setWordWrap(True)
        self.pack_diag_label.setVisible(False)
        pack_layout.addWidget(self.pack_diag_label)
        local_layout.addWidget(self.think_pack_box)
        think.addWidget(self.think_local_box)

        self._build_world_card(_g_connect)

    def _open_byok_card(self):
        """P5 (§5.4): the signpost link opens the Advanced key
        card — show_settings_card expands Advanced, scrolls the
        "Your own model keys" card into view, and flashes it.
        Guarded: a bare mixin without the Settings shell just
        does nothing."""
        try:
            show = getattr(self, "show_settings_card", None)
            if callable(show):
                show("Your own model keys")
        except Exception:  # noqa: BLE001 — the link is a nicety
            pass

    def _on_engine_segment_clicked(self, engine: str):
        """v2.9 segmented 'How VYUK thinks' choice. The buttons only
        drive the engine combo (kept in Advanced as the mechanism):
        setting its index fires the pre-existing engine handler, which
        persists BRAIN_ENGINE — one source of truth, no second path."""
        combo = getattr(self, "combo_brain_engine", None)
        if combo is not None:
            idx = combo.findData(engine)
            if idx >= 0 and idx != combo.currentIndex():
                combo.setCurrentIndex(idx)
        self._sync_think_card()

    def _sync_think_card(self):
        """Reflect the engine combo's current value onto the segmented
        buttons and the cloud/local faces of the 'How VYUK thinks'
        card, then refresh the summary header line."""
        combo = getattr(self, "combo_brain_engine", None)
        engine = None
        if combo is not None and combo.currentIndex() >= 0:
            engine = combo.itemData(combo.currentIndex())
        if engine not in ("gemini", "local"):
            engine = self._brain_engine()
        for attr, value in (("btn_engine_pc", "local"),
                            ("btn_engine_cloud", "gemini")):
            btn = getattr(self, attr, None)
            if btn is not None:
                btn.blockSignals(True)
                btn.setChecked(engine == value)
                btn.blockSignals(False)
        cloud_box = getattr(self, "think_cloud_box", None)
        if cloud_box is not None:
            cloud_box.setVisible(engine == "gemini")
        if engine == "gemini":
            self._sync_cloud_provider()
        local_box = getattr(self, "think_local_box", None)
        if local_box is not None:
            local_box.setVisible(engine == "local")
        self._refresh_brain_truth()
        self._refresh_settings_summary()

    def _refresh_brain_truth(self):
        """v5.57.1 (item 3): display-only brain truth for the
        'How VYUK thinks' card. Stored = the .env file's own
        BRAIN_ENGINE line (never os.environ, never the live
        config value — those are the session, not the save).
        Effective = the picked engine, except while a cloud→local
        fallback is active this session, when it is on-device.
        When the two differ the line says why in plain words;
        it never writes anything and never touches persistence
        or fallback logic."""
        lbl = getattr(self, "brain_truth_lbl", None)
        if lbl is None:
            return
        stored_failed = False
        try:
            from voice_assistant.core.gui_facade import (
                _stored_env_file_value as _stored)
            stored = _stored("BRAIN_ENGINE")
        except Exception:  # noqa: BLE001 — truth display degrades
            stored = None
            stored_failed = True
        if stored not in ("gemini", "local"):
            stored = None
        combo = getattr(self, "combo_brain_engine", None)
        picked = None
        if combo is not None and combo.currentIndex() >= 0:
            picked = combo.itemData(combo.currentIndex())
        if picked not in ("gemini", "local"):
            picked = self._brain_engine()
        fallback = getattr(self, "_brain_fallback_active", False) is True
        effective = "local" if (fallback and picked == "gemini") else picked
        names = {"gemini": "Cloud", "local": "On this PC"}
        if stored_failed:
            line = ("Saved brain could not be read — this "
                    f"session is running on {names[effective]}.")
        elif stored is None:
            line = ("Saved brain: not saved yet — this session's "
                    f"pick ({names[effective]}) won't survive a restart.")
        else:
            line = f"Saved brain: {names[stored]}"
            if effective != stored:
                if fallback and stored == "gemini":
                    line += (" · Running on-device right now because "
                             "the cloud connection failed — your saved "
                             "pick is unchanged.")
                else:
                    line += (f" · Running on {names[effective]} this "
                             f"session; saved as {names[stored]}.")
        # Phase 1 (C03): a frozen brain forcing local is a
        # requested-vs-effective gap the old line never named
        # (it only knew about the cloud→local fallback flag).
        # Display-only and guarded — a truth line must never
        # break Settings if the session object is unavailable.
        try:
            from voice_assistant.core.gui_facade import (
                live_session as _live_session)  # Phase 3 B2h: brain hub moved to core/brain/brain.py
            _status = _live_session.provider_status()
        except Exception:  # noqa: BLE001 — truth display degrades
            _status = None
        if isinstance(_status, dict) and _status.get(
                "frozen_override") is True:
            line += (" · Running on-device because the brain is "
                     "frozen — your saved pick is unchanged.")
        lbl.setText(line)
        # Phase 4 (D-P4-33): the stored-vs-effective lines for
        # the keys and the cloud service. Stored = the .env
        # file's own line (never os.environ, never the live
        # config value). Presence only — a key value is never
        # shown. A save that didn't land says so: the input
        # still holds the attempted text but the file doesn't.
        try:
            from voice_assistant.core.gui_facade import (
                _stored_env_file_value as _stored33)
        except Exception:  # noqa: BLE001 — truth display degrades
            _stored33 = None
        self._refresh_key_truth(
            getattr(self, "api_key_truth_lbl", None),
            "GEMINI_API_KEY", "Saved key",
            getattr(self, "input_api_key", None),
            getattr(self, "_api_key_save_attempt", None),
            _stored33)
        self._refresh_key_truth(
            getattr(self, "groq_key_truth_lbl", None),
            "GROQ_API_KEY", "Saved Groq key",
            getattr(self, "input_groq_key", None),
            getattr(self, "_groq_key_save_attempt", None),
            _stored33)
        self._refresh_provider_truth(
            getattr(self, "cloud_provider_truth_lbl", None),
            _stored33)

    @staticmethod
    def _refresh_key_truth(label, env_key, prefix, input_box,
                           attempt, stored_reader):
        """One stored-vs-effective key line. `attempt` is the
        input text at save time; `stored_reader` is the .env
        file reader (None degrades to 'not saved yet')."""
        if label is None:
            return
        stored_failed = False
        try:
            stored = stored_reader(env_key) if stored_reader else None
        except Exception:  # noqa: BLE001 — truth display degrades
            stored = None
            stored_failed = True
        if not isinstance(stored, str) or not clean_display_text(
                stored):
            stored = None
        try:
            current = input_box.text().strip() \
                if input_box is not None else ""
        except Exception:  # noqa: BLE001
            current = ""
        attempt_matches = False
        if attempt:
            if isinstance(attempt, str) and \
                    attempt.startswith("sha256:"):
                import hashlib as _hashlib

                digest = "sha256:" + _hashlib.sha256(
                    current.encode("utf-8")).hexdigest()
                stored_digest = (
                    "sha256:" + _hashlib.sha256(
                        str(stored).encode("utf-8")).hexdigest()
                    if stored else None)
                attempt_matches = bool(
                    current and digest == attempt
                    and stored_digest != attempt)
            else:
                attempt_matches = bool(
                    current == attempt and stored != attempt)
        if stored_failed:
            label.setText(
                f"{prefix}: the saved state could not be read.")
        elif attempt_matches:
            label.setText(
                f"{prefix}: the save didn't land — try saving again.")
        elif current and stored != current:
            if stored:
                label.setText(
                    f"{prefix}: set — the key in the box isn't "
                    f"saved yet.")
            else:
                label.setText(
                    f"{prefix}: not saved yet — the key in the box "
                    f"isn't saved yet.")
        elif stored:
            label.setText(f"{prefix}: set")
        else:
            label.setText(f"{prefix}: not saved yet")

    def _refresh_provider_truth(self, label, stored_reader):
        """One stored-vs-effective cloud-service line."""
        if label is None:
            return
        stored_failed = False
        try:
            stored = stored_reader("CLOUD_PROVIDER") \
                if stored_reader else None
        except Exception:  # noqa: BLE001 — truth display degrades
            stored = None
            stored_failed = True
        # Wave 2 Track A (Phase 11, 11-7): the names come from
        # the provider table now, not a two-provider literal — a
        # BYOK pick used to read as "not saved yet" here.
        try:
            from voice_assistant.core.gui_facade import (
                TEXT_PROVIDER_TABLE as _table)

            names = {"gemini": "Gemini Live"}
            names.update({
                pid: clean_display_text(row.get("display"), limit=60)
                or str(pid)
                for pid, row in _table.items()
                if isinstance(pid, str) and isinstance(row, dict)})
        except Exception:  # noqa: BLE001
            names = {"gemini": "Gemini Live", "groq": "Groq"}
        if not isinstance(stored, str) or stored not in names:
            if stored not in (None, ""):
                stored_failed = True
            stored = None
        try:
            picked = self._cloud_provider()
        except Exception:  # noqa: BLE001
            picked = "gemini"
        if not isinstance(picked, str) or picked not in names:
            picked = "gemini"
        if stored_failed:
            label.setText(
                "Saved service could not be read — running on "
                f"{names[picked]} this session.")
        elif stored is None:
            label.setText(
                "Saved service: not saved yet — running on "
                f"{names[picked]} this session.")
        else:
            line = f"Saved service: {names[stored]}"
            if picked != stored:
                line += f" — running on {names[picked]} this session."
            label.setText(line)
