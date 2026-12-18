"""The GUI boundary: the single GUI-facing surface of core.

GAPS-15 (2026-11-13, architecture-review flaw #6): the GUI
layer had no boundary — 75 of 165 GUI files imported core
internals directly (54 distinct core modules), and core
reached back into GUI. The rule this module enforces is:

* GUI code imports core ONLY through this module
  (`from voice_assistant.core.gui_facade import ...` or
  `from core.gui_facade import ...` — both spellings are
  the same file under the tree's two import spellings).
* Core code NEVER imports GUI — and never imports this
  module either (core code imports its source modules
  directly; this module is the GUI-facing surface).

The exports are LAZY (PEP 562 `__getattr__`): importing
this module imports nothing from core, so it can never
fail and can never drag Qt (or GUI) in. Each name
resolves relative to this module's own package, so the
`core.*` and `voice_assistant.core.*` spelling families
each keep getting exactly the objects they already had.
Names whose source module needs Qt (or sounddevice)
raise the same ModuleNotFoundError the direct import
would raise today, at the same point — the lazy facade
preserves each GUI file's current behaviour exactly,
including on interpreters without Qt.

Two names are renamed from their source spelling because
the flat export namespace collides: `config_module` is
the core.config MODULE (the name `config` is the
AppConfig instance), and `voice_live_session` is the
GeminiLiveSession singleton from core/voice/live_client
(the name `live_session` is the brain BrainSession
singleton).

This module is stateless: pure re-exports, no behaviour.
The enforcement check lives in prove_gui_boundary.py
and tests/test_gui_boundary.py.
"""

from __future__ import annotations

import importlib


# name -> (relative module, attribute or None).
# attribute None means the name IS the module itself.
_EXPORTS = {
    "AdvisorySpeakerVerifier": (".brain.turn_machine", "AdvisorySpeakerVerifier"),
    "AudioManager": (".voice.audio", "AudioManager"),
    "DATA_DIR": (".config", "DATA_DIR"),
    "DICTATION_BANNER_TEXT": (".brain.turn_machine", "DICTATION_BANNER_TEXT"),
    "DICTATION_ENTER_ANNOUNCEMENT": (".brain.turn_machine", "DICTATION_ENTER_ANNOUNCEMENT"),
    "DICTATION_EXIT_ANNOUNCEMENT": (".brain.turn_machine", "DICTATION_EXIT_ANNOUNCEMENT"),
    "DictationMode": (".brain.turn_machine", "DictationMode"),
    "DirectednessGate": (".brain.turn_machine", "DirectednessGate"),
    "FLUENT_WINDOWS_ACTIONS": (".icon_manifest", "FLUENT_WINDOWS_ACTIONS"),
    "INTERRUPTED_STATES": (".brain.task_ledger", "INTERRUPTED_STATES"),
    "IconRef": (".icon_manifest", "IconRef"),
    "LADDER_LEVELS": (".brain.visual_channel", "LADDER_LEVELS"),
    "LANGUAGES": (".languages", "LANGUAGES"),
    "LessonPanelState": (".brain.visual_channel", "LessonPanelState"),
    "LocalLiveSession": (".voice.local_client", "LocalLiveSession"),
    "ManifestProblem": (".icon_manifest", "ManifestProblem"),
    "MediaDucking": (".brain.turn_machine", "MediaDucking"),
    "MemoryStore": (".memory.memory", "MemoryStore"),
    "ORB_STYLES": (".app_settings", "ORB_STYLES"),
    "PRIMARY_SYSTEM": (".icon_manifest", "PRIMARY_SYSTEM"),
    "PTT_BUTTON_LABEL": (".brain.turn_machine", "PTT_BUTTON_LABEL"),
    "PTT_BUTTON_TOOLTIP": (".brain.turn_machine", "PTT_BUTTON_TOOLTIP"),
    "PushToTalk": (".brain.turn_machine", "PushToTalk"),
    "RoutineScheduler": (".brain.routine_scheduler", "RoutineScheduler"),
    "ScreenWatcher": (".desktop.screen_watch", "ScreenWatcher"),
    "TRANSCRIPTION_PROFILES": (".languages", "TRANSCRIPTION_PROFILES"),
    "TaskLedger": (".brain.task_ledger", "TaskLedger"),
    "TurnCoordinator": (".brain.task_coordinator", "TurnCoordinator"),
    "VERSION": (".version", "VERSION"),
    "VoiceFailoverGate": (".brain.turn_machine", "VoiceFailoverGate"),
    "WatcherEngine": (".watchers", "WatcherEngine"),
    "_KOKORO_VOICE_ROSTER": (".languages", "_KOKORO_VOICE_ROSTER"),
    "_stored_env_file_value": (".config", "_stored_env_file_value"),
    # Wave 2 Track A (Phase 11, 11-7): the BYOK card's
    # presence-only status line reads which backend holds a key.
    "_provider_key_source": (".voice.cloud_text_helpers", "_provider_key_source"),
    "accepts_confirmation": (".brain.turn_machine_input",
                             "accepts_confirmation"),
    "action_journal": (".desktop.action_journal", None),
    "activity_feed": (".activity_feed", None),
    "always_allow": (".always_allow", None),
    "ambient": (".brain.ambient", None),
    "asset_repair": (".health.asset_repair", None),
    "audio": (".voice.audio", None),
    "audio_manager": (".voice.audio", "audio_manager"),
    "audit": (".audit", None),
    "backup": (".backup", None),
    "boot_sequence": (".desktop.boot_sequence", None),
    # Wave 2 Track A (Phase 11, 11-7): the BYOK card reads the
    # live spend meter through here (gui never imports core directly).
    "byok_spend_meter": (".voice.cloud_text_client", "byok_spend_meter"),
    # UI Phase 1 (2026-11-24): the Home vitals strip reads the
    # brain source + wake-word state through here.
    "brain_state": (".brain_state", None),
    "bundled_python_path": (".brain.proof_chains",
                            "bundled_python_path"),
    "browser_enable": (".desktop.browser_enable", None),
    "build_manifest": (".icon_manifest", "build_manifest"),
    "cancel_waking": (".taskwake", "cancel_waking"),
    "capture_guard": (".capture_guard", None),
    "catalogue_groups_data": (".catalogue_groups_data", None),
    "changelog": (".changelog", None),
    "chat_thread": (".chat_thread", None),
    "clipboard_monitor": (".desktop.clipboard_monitor", "clipboard_monitor"),
    "clipboard_notice": (".desktop.clipboard_monitor", "clipboard_notice"),
    "cloud_diag": (".voice.cloud_diag", None),
    "cloud_text_client": (".voice.cloud_text_client", None),
    "coach": (".coach", None),
    # Wave 2 (2026-12-05): the file-intake sites (drag-drop,
    # Send-to, inbox poll) reach file_qa through here — the GUI
    # never imports core directly (the layering rule).
    "collect_send_to_inbox": (".file_qa", "collect_send_to_inbox"),
    "config": (".config", "config"),
    "config_module": (".config", None),
    "config_spec": (".config_spec", None),
    "confirm_gate": (".confirm_gate", None),
    "confirm_gate_scrub": (".confirm_gate_scrub", None),
    "confirmation_shape": (".brain.turn_machine", "confirmation_shape"),
    "cost_ledger": (".cost_ledger", None),
    "current_profile_name": (".funnel.tool_profiles", "current_profile_name"),
    "crash_dialog": (".crash_dialog", None),
    "cursor": (".desktop.cursor", None),
    "daily_count": (".daily_count", None),
    # UI Phase 1 (2026-11-24): the Home degradation banner reads
    # the STT/voice readiness through here.
    "degradation": (".degradation", None),
    "effective_data_dir": (".profiles", "effective_data_dir"),
    "email_draft_store": (".email_draft_store", None),
    "describe_current_files": (".file_qa", "describe_current_files"),
    "developer_telemetry_doctor": (".developer_telemetry_doctor", None),
    "diagnose_downloads": (".voice.local_assets", "diagnose_downloads"),
    # Wave 2 Track A (Phase 11, 11-7): the BYOK card's Remove
    # button deletes a provider key through here.
    "delete_provider_key": (".config", "delete_provider_key"),
    "discover_plugins": (".plugin_loader", "discover_plugins"),
    # Darwin D1: the document-memory bridge (disk index ->
    # KnowledgeStore) for the Memory page's Documents section.
    "document_memory": (".document_memory", None),
    "downloads": (".voice.local_assets", "downloads"),
    "evaluate_spoken_diagnostic_notice": (".brain.turn_machine", "evaluate_spoken_diagnostic_notice"),
    "explicit_confirmation_prompt": (".brain.turn_machine", "explicit_confirmation_prompt"),
    "failsafe": (".failsafe", None),
    "failure_script": (".funnel.failure_script", None),
    # Loophole batch 7 (#6): the feedback/crash reports — the
    # Settings card, the report dialog and the bundle builder
    # reach them through here (gui never imports core directly).
    "feedback_report": (".feedback_report", None),
    "filter_entries": (".command_palette", "filter_entries"),
    "first_open_prompt": (".firstopen_optin", "first_open_prompt"),
    "first_run_asks": (".first_run_asks", None),
    "first_run_feedback": (".first_run_feedback", None),
    "firstopen_surface": (".firstopen_surface", None),
    "format_bytes": (".voice.local_assets", "format_bytes"),
    "gate_custom_accent": (".tokens", "gate_custom_accent"),
    "generate_session_summary": (".memory.session_summary", "generate_session_summary"),
    "gemini_oauth": (".gemini_oauth", None),
    "google_services": (".google_services", None),
    # Commercial Phase 1 (2026-12-03): the one Google consent —
    # core/google_signin.py. Both onboarding pages and the
    # Settings world card call this, never the two old flows.
    "google_signin": (".google_signin", None),
    # UI Phase 1 (2026-11-24): the Home greeting's unread
    # clause needs an exact unread-mail count.
    "unread_count": (".google_services", "unread_count"),
    "google_services_calendar": (".google_services_calendar", None),
    # Wave 2 (2026-12-05): the Services world card reads the
    # key backend + token state through here (layering rule).
    "google_services_token": (".google_services_token", None),
    "google_release": (".google_release", None),
    # UI Phase 5 (2026-11-27): the Devices page and the Home hub
    # Settings card read the hub config through here (gui never
    # imports core directly).
    "home_assistant_config": (".home_assistant_config", None),
    # UI Phase 1 (2026-11-24): the Home weather/news feeds read
    # through here (MET Norway + Google News RSS, keyless).
    "home_feeds": (".home_feeds", None),
    "homeassistant": (".homeassistant", None),
    "hotkey_daemon": (".desktop.hotkeys", "hotkey_daemon"),
    # Commercial Phase 2: install polish (SmartScreen copy,
    # Lite-pack progress text, update-feed manifest builder).
    "install_polish": (".install_polish", None),
    "integration_harness_tools": (".integration_harness_tools", None),
    "is_non_success": (".funnel.tool_result", "is_non_success"),
    "kill_chain": (".funnel.kill_chain", None),
    "last_download_error": (".voice.local_assets", "last_download_error"),
    "learning": (".memory.learning", None),
    "lifecycle": (".lifecycle", None),
    "live_client": (".voice.live_client", None),
    "live_session": (".brain.brain", "live_session"),
    "local_assets": (".voice.local_assets", None),
    # UI Phase 4 (D-P4-06): the Pulse "VYUK herself" Voice row
    # reads the first ready local rung through here (file-only
    # checks, never a download trigger) — gui never imports
    # core.voice directly (the layering rule).
    "local_assets_kokoro": (".voice.local_assets_kokoro", None),
    "local_assets_piperwake": (".voice.local_assets_piperwake", None),
    "loop_action_entries": (".command_palette", "loop_action_entries"),
    # Wave 2 (2026-12-05): the Doctor hero line + the first-run
    # machine measure read the machine profile through here
    # (layering rule: gui never imports core.voice directly).
    "machine_profile_needs_refresh": (".voice.local_assets_model", "machine_profile_needs_refresh"),
    "machine_profile_sentence": (".voice.local_assets_model", "machine_profile_sentence"),
    "measure_machine_profile": (".voice.local_assets_model", "measure_machine_profile"),
    "memory_store": (".memory.memory", "memory_store"),
    "migrate_legacy_briefing_records": (".scheduler", "migrate_legacy_briefing_records"),
    "migrate_orb_style": (".app_settings", "migrate_orb_style"),
    "migrate_theme_name": (".tokens", "migrate_theme_name"),
    "model_manager": (".model_manager", None),
    # UI Phase 1 (2026-11-24): the Home money alerts read through
    # here. Absolute top-level import, NOT the relative alias:
    # money_alerts reads the memory store through a relative
    # import, and under the test harness the aliased
    # voice_assistant.core.memory.memory is stubbed to a _Fake,
    # so the aliased module sees no envelopes. The top-level
    # core.money_alerts resolves its relative store import to
    # the real core.memory.memory (same file, same DB). The
    # module is stateless (every call re-reads the DB), so the
    # dual module identity is harmless. Same for
    # skills_money_budget below (subscription_audit).
    "money_alerts": (".money_alerts", None),
    # 14d: the briefing GUI tick reads presence + warnings through
    # here (gui never imports core directly).
    "morning_briefing": (".morning_briefing", None),
    "music_player": (".music_player", None),
    "normalize_verbosity": (".verbosity", "normalize_verbosity"),
    "note_image_frame": (".injection", "note_image_frame"),
    "on_this_day": (".memory.on_this_day", None),
    # UI Phase 6 (D-P6-12): the OS reduced-motion preference is
    # read by the appearance pass (gui never imports core
    # directly); the module is stdlib-only, so the lazy facade
    # resolves it without dragging Qt in.
    "os_motion": (".os_motion", None),
    # UI Phase 3 (2026-11-25): the Contacts writes classify their
    # result through here (gui never imports core directly).
    "outcome_kind": (".tool_outcome", "outcome_kind"),
    "perf": (".perf", None),
    "permission_grants": (".permission_grants", None),
    # Installer Phase 3, slice C: the runtime just-in-time
    # permission ask — the funnel gate's camera ask reaches the GUI
    # handler through here (the GUI never imports core directly).
    "permission_jit_ask": (".permission_jit_ask", None),
    # Build Phase 8 (Phone Link calling): the typed-chat hook
    # and the Contacts Call button reach the Phone Link engine
    # through here (gui never imports core directly).
    "phone_link": (".phone_link", None),
    "plan_approval": (".plan_approval", None),
    "planner": (".brain.planner", None),
    # UI Phase 1 (2026-11-24): the Memory Projects & Context
    # section reads plans through here.
    "planner_plans": (".brain.planner_plans", None),
    "plain_error_text": (".plain_errors", "plain_error_text"),
    "plain_failure": (".plain_errors", "plain_failure"),
    "platform_permission_probe": (".platform_permission_probe", None),
    # Phase 10e (learning): the Memory page's Learned-workflows
    # card reads the playbook store through here (gui never
    # imports core directly).
    "playbook_store": (".memory.playbook_store", None),
    "plugin_loader": (".plugin_loader", None),
    "portability": (".portability", None),
    "power_policy": (".power_policy", None),
    "presence": (".presence", None),
    "privacy": (".memory.privacy", None),
    # Loophole batch 8 (L-31, L-32): the privacy copy in one
    # place — every user-facing sentence about what leaves this
    # PC, read through here (gui never imports core directly).
    "privacy_copy": (".privacy_copy", None),
    # UI Phase 1 (2026-11-24): the Home/Memory private-mode
    # reads go through here (config.private_mode, fail-closed).
    "private_mode": (".private_mode", None),
    "qsettings_contains": (".config_spec", "qsettings_contains"),
    "qsettings_get": (".config_spec", "qsettings_get"),
    "qsettings_remove": (".config_spec", "qsettings_remove"),
    "qsettings_remove_noted": (".config_spec", "qsettings_remove_noted"),
    "qsettings_set": (".config_spec", "qsettings_set"),
    "qsettings_set_noted": (".config_spec", "qsettings_set_noted"),
    "qsettings_store": (".config_spec", "qsettings_store"),
    "rank_entries": (".command_palette", "rank_entries"),
    "read_machine_profile": (".voice.local_assets_model", "read_machine_profile"),
    "read_memory": (".memory.read_memory", "read_memory"),
    "record_family": (".record_family", None),
    "remove_offline_pack": (".voice.local_assets", "remove_offline_pack"),
    "resilience_gate": (".resilience.resilience_gate", None),
    # UI Phase 1 (2026-11-24): the Home telemetry/power-saver
    # reads go through here (battery_state).
    "resilience_power": (".resilience.resilience_power", None),
    "resolve": (".icon_manifest", "resolve"),
    "resolve_provider": (".provider_identity", "resolve_provider"),
    # Wave 2 Track A (Phase 11, 11-7): the BYOK card + Connect
    # dialog read the provider table through here.
    "TEXT_PROVIDER_TABLE": (".provider_identity", "TEXT_PROVIDER_TABLE"),
    "provider_can_serve": (".config", "provider_can_serve"),
    "provider_identity": (".provider_identity", None),
    "resume_goal": (".brain.planner_rungoal", "resume_goal"),
    # UI Phase 1 (2026-11-24): the Memory Review Inbox reads
    # through here (collect_inbox_rows / mark_reviewed /
    # resolve_conflict take the store as an argument). Absolute
    # top-level import, like money_alerts above: importing the
    # aliased voice_assistant.core.memory package runs its
    # __init__, which imports MemoryStore from the harness-stubbed
    # voice_assistant.core.memory.memory (only memory_store) and
    # raises. The top-level core.memory package is the real one.
    "review_inbox": (".memory.review_inbox", None),
    "routine_templates": (".routine_templates", None),
    "run_routine": (".brain.planner", "run_routine"),
    "save_env_setting": (".config", "save_env_setting"),
    # Wave 2 Track A (Phase 11, 11-7): the BYOK card's Save
    # button stores a provider key (vault-first) through here.
    "save_provider_key": (".config", "save_provider_key"),
    "save_session_summary": (".memory.session_summary", "save_session_summary"),
    "scheduled_agents": (".scheduled_agents", None),
    "sanitize_error_text": (".plain_errors", "sanitize_error_text"),
    "scheduler": (".scheduler", "scheduler"),
    "screen_watch": (".desktop.screen_watch", None),
    "secrets_store": (".secrets_store", None),
    "senses": (".senses", None),
    "senses_log": (".senses_log", None),
    "session_epoch": (".session_epoch", None),
    "service_host": (".service_host", "ServiceHost"),
    "set_current_files": (".file_qa", "set_current_files"),
    "set_frame_sink": (".funnel.tools_handlers", "set_frame_sink"),
    "set_preferred_language": (".languages", "set_preferred_language"),
    "language_persist_failed": (".languages", "language_persist_failed"),
    "apply_language_session": (".languages", "apply_language_session"),
    "wizard_strings": (".wizard_strings", None),
    "set_session_provenance": (".funnel.tools_gate", "set_session_provenance"),
    "session_owner_proven": (".funnel.tools_gate", "session_owner_proven"),
    "session_owner_proof_reason": (".funnel.tools_gate", "session_owner_proof_reason"),
    "session_owner_proof_status": (".funnel.tools_gate", "session_owner_proof_status"),
    "mark_session_owner_proven": (".funnel.tools_gate", "mark_session_owner_proven"),
    "mark_session_owner_unproven": (".funnel.tools_gate", "mark_session_owner_unproven"),
    # Run #29: the chat unlock banner — the refusal sets the
    # flag, the turn completion consumes it.
    "note_owner_read_refused": (".funnel.tools_gate", "note_owner_read_refused"),
    "consume_owner_read_refused": (".funnel.tools_gate", "consume_owner_read_refused"),
    "voice_confirm_allowed": (".funnel.tools_gate", "voice_confirm_allowed"),
    "voice_pin": (".voice_pin", None),
    "set_status_strip_sink": (".status_strip", "set_status_strip_sink"),
    "settings_portability": (".settings_portability", None),
    "settings_search": (".settings_search", None),
    "settings_voice": (".settings_voice", None),
    # Loophole batch 7 (#8 + #18): the per-piece setup-card
    # state — the Home card and the wizard skip handlers reach
    # it through here (gui never imports core directly).
    "setup_pieces": (".setup_pieces", None),
    # Stage 0 features batch 1 (Group D views): the Contacts
    # list view reads the contact store through here (gui never
    # imports core directly).
    "skills_admin_schedules": (".skills_admin_schedules", None),
    # Phase 9b (2026-12-04): the typed-chat game hook reaches
    # the on-screen session driver through here (gui never
    # imports core directly) — same pattern as phone_link.
    "skills_games": (".skills_games", None),
    # UI Phase 2 (2026-11-24): the Capabilities Centre reads
    # the shared goal-search index through here.
    "skill_search": (".skill_search", None),
    # UI Phase 1 (2026-11-24): the Home subscription alerts
    # read through here. Absolute top-level import, like
    # money_alerts above — it reads the same memory store.
    "skills_money_budget": (".skills_money_budget", None),
    # UI Phase 5 (2026-11-27): the Finance page formats money
    # and the Notes page reads the notes store through here
    # (gui never imports core directly). Relative spelling, like
    # most entries: the aliased voice_assistant.core.* identity
    # is the one the harness stubs, so the relative form
    # preserves the GUI's current behaviour exactly (the
    # money_alerts/skills_money_budget absolute spelling exists
    # because the relative form saw no store data there).
    "skills_money_helpers": (".skills_money_helpers", None),
    "skills_notes": (".skills_notes", None),
    "sound_pools_v564": (".sound_pools_v564", None),
    "speak_text": (".skills_plus", "speak_text"),
    "state_bus": (".state_bus", None),
    "storage_report": (".voice.local_assets", "storage_report"),
    "store_base": (".store_base", None),
    "suggestions": (".brain.suggestions", None),
    # UI Phase 3 (2026-11-25): the Inbox reading pane's labelled
    # Summary line reads through here (layering rule: gui reaches
    # core only through the facade).
    "summarise_text": (".summary", "summarise_text"),
    "system_audio_active": (".voice.audio", "system_audio_active"),
    "task_coordinator": (".brain.task_coordinator", None),
    # Phase 10e (learning): the Memory page's Learned-workflows
    # card lists/forgets lessons through here (gui never imports
    # core directly).
    "task_learning": (".brain.task_learning", None),
    "terms": (".terms", None),
    "theme_sync": (".theme_sync", None),
    "tokens": (".tokens", None),
    # UI Phase 2 (2026-11-24): the skill detail builder reads
    # the trigger phrases (TOOL_SYNONYMS) through here — the
    # GUI never imports the funnel directly.
    "toolbox_tokens": (".funnel.toolbox_tokens", None),
    # UI Phase 2 (2026-11-24): the skill detail surface reads
    # the permission class (confirm / read / free) and the
    # owner-only sets through here — the GUI never imports
    # the funnel directly.
    "tool_classification": (".funnel.tool_classification", None),
    "tools_gate": (".funnel.tools_gate", None),
    "tool_labels": (".tool_labels", None),
    "tool_receipts": (".tool_receipts", None),
    "tools": (".funnel.tools_registry", "tools"),
    "undo_completion": (".undo_completion", None),
    "undo_producers_p1": (".undo_producers_p1", None),
    "updater": (".health.updater", None),
    "updater_policy": (".health.updater_policy", None),
    "updater_quiet_check": (".health.updater_quiet_check", None),
    "updater_stage": (".health.updater_stage", None),
    "validate_icon_name": (".icon_manifest", "validate_icon_name"),
    "validate_manifest": (".icon_manifest", "validate_manifest"),
    # Wave 2 Track A (Phase 11, 11-7): the BYOK card's Test
    # key button validates a provider key through here.
    "validate_provider_key": (".voice.cloud_text_client", "validate_provider_key"),
    "vision_manager": (".desktop.vision", "vision_manager"),
    # Stage 0 features batch 1 (Group D views): the Call history
    # view reads the voice-agent call ledger through here (gui
    # never imports core directly).
    "voice_agent": (".voice_agent", None),
    "voice_live_session": (".voice.live_client", "live_session"),
    "voice_text_bridge": (".voice.voice_text_bridge", None),
    "w10_wiring": (".w10_wiring", None),
    # Stage 0 features batch 6 (Group C item 14, calendar-aware
    # quiet): the Settings Voice page reads the fixed quiet
    # window through here (gui never imports core directly).
    "w7_wiring_daily": (".w7_wiring_daily", None),
    # 14d: the briefing GUI tick reads the idle probe through here.
    "w7_wiring_presence": (".w7_wiring_presence", None),
    "w8_wiring": (".w8_wiring", None),
    "w9_wiring": (".w9_wiring", None),
    "w9_wiring_lan": (".w9_wiring_lan", None),
    "wake_word_detector": (".voice.wake_word", "wake_word_detector"),
    "validate_custom_wake_phrase": (
        ".voice.wake_word", "validate_custom_wake_phrase"),
    "watchers": (".watchers", None),
    # Tier 2 Group D (D-01): the browser extension route, exposed
    # here so gui/browser_connect_widget.py reaches it only through
    # the facade (the direct voice_assistant.core.browser / bare
    # core.browser imports were the one fix-home-merge regression
    # in test_01_no_gui_imports_core_directly). Relative spelling,
    # like the other entries: under the voice_assistant.* facade
    # identity this resolves to voice_assistant.core.browser.
    # extension_route (the identity main.py uses), under the core.*
    # facade identity to core.browser.extension_route.
    "extension_route": (".browser.extension_route", None),
}


__all__ = ['AdvisorySpeakerVerifier', 'AudioManager', 'DATA_DIR', 'DICTATION_BANNER_TEXT', 'DICTATION_ENTER_ANNOUNCEMENT', 'DICTATION_EXIT_ANNOUNCEMENT', 'DictationMode', 'DirectednessGate', 'FLUENT_WINDOWS_ACTIONS', 'INTERRUPTED_STATES', 'IconRef', 'LADDER_LEVELS', 'LANGUAGES', 'LessonPanelState', 'LocalLiveSession', 'ManifestProblem', 'MediaDucking', 'MemoryStore', 'ORB_STYLES', 'PRIMARY_SYSTEM', 'PTT_BUTTON_LABEL', 'PTT_BUTTON_TOOLTIP', 'PushToTalk', 'RoutineScheduler', 'ScreenWatcher', 'TRANSCRIPTION_PROFILES', 'TaskLedger', 'TurnCoordinator', 'VERSION', 'VoiceFailoverGate', 'WatcherEngine', '_KOKORO_VOICE_ROSTER', '_stored_env_file_value', 'accepts_confirmation', 'action_journal', 'activity_feed', 'always_allow', 'ambient', 'apply_language_session', 'asset_repair', 'audio', 'audio_manager', 'audit', 'backup', 'boot_sequence', 'brain_state', 'bundled_python_path', 'browser_control_is_connected', 'browser_control_opted_in', 'browser_enable', 'build_manifest', 'cancel_waking', 'capture_guard', 'catalogue_groups_data', 'changelog', 'chat_thread', 'clipboard_monitor', 'clipboard_notice', 'cloud_diag', 'cloud_text_client', 'coach', 'config', 'config_module', 'config_spec', 'confirm_gate', 'consume_owner_read_refused', 'note_owner_read_refused', 'confirm_gate_scrub', 'confirmation_shape', 'cost_ledger', 'current_profile_name', 'crash_dialog', 'cursor', 'daily_count', 'degradation', 'effective_data_dir', 'email_draft_store', 'developer_telemetry_doctor', 'diagnose_downloads', 'discover_plugins', 'document_memory', 'downloads', 'evaluate_spoken_diagnostic_notice', 'explicit_confirmation_prompt', 'extension_route', 'failsafe', 'failure_script', 'feedback_report', 'filter_entries', 'first_open_prompt', 'first_run_asks', 'first_run_feedback', 'firstopen_surface', 'format_bytes', 'gate_custom_accent', 'gemini_oauth', 'generate_session_summary', 'google_services', 'google_services_calendar', 'google_signin', 'home_assistant_config', 'home_feeds', 'homeassistant', 'hotkey_daemon', 'install_polish', 'integration_harness_tools', 'is_non_success', 'kill_chain', 'language_persist_failed', 'last_download_error', 'learning', 'lifecycle', 'live_client', 'live_session', 'load_event_plans', 'local_assets', 'local_assets_kokoro', 'local_assets_piperwake', 'loop_action_entries', 'mark_session_owner_proven', 'mark_session_owner_unproven', 'memory_store', 'migrate_legacy_briefing_records', 'migrate_orb_style', 'migrate_theme_name', 'model_manager', 'money_alerts', 'music_player', 'normalize_verbosity', 'note_image_frame', 'on_this_day', 'os_motion', 'outcome_kind', 'perf', 'permission_grants', 'permission_jit_ask', 'phone_link', 'plain_error_text', 'plan_approval', 'planner', 'planner_plans', 'platform_permission_probe', 'plugin_loader', 'portability', 'power_policy', 'presence', 'privacy', 'privacy_copy', 'private_mode', 'qsettings_contains', 'qsettings_get', 'qsettings_remove', 'qsettings_remove_noted', 'qsettings_set', 'qsettings_set_noted', 'qsettings_store', 'rank_entries', 'read_memory', 'record_family', 'remove_offline_pack', 'resilience_gate', 'resilience_power', 'resolve', 'resolve_provider', 'resume_goal', 'review_inbox', 'routine_templates', 'run_routine', 'save_env_setting', 'save_routine_records', 'save_session_summary', 'scheduled_agents', 'scheduler', 'screen_watch', 'screen_watch_start_phrases', 'senses', 'senses_log', 'session_epoch', 'service_host', 'set_frame_sink', 'set_preferred_language', 'set_session_provenance', 'session_owner_proof_reason', 'session_owner_proof_status', 'session_owner_proven', 'set_status_strip_sink', 'settings_portability', 'settings_search', 'settings_voice', 'setup_pieces', 'skill_search', 'skills_admin_schedules', 'skills_games', 'skills_money_budget', 'skills_money_helpers', 'skills_notes', 'sound_pools_v564', 'speak_text', 'state_bus', 'storage_report', 'store_base', 'suggestions', 'summarise_text', 'system_audio_active', 'task_coordinator', 'terms', 'theme_sync', 'tokens', 'tool_classification', 'tool_labels', 'tool_receipts', 'toolbox_tokens', 'tools', 'tools_gate', 'undo_completion', 'undo_producers_p1', 'unread_count', 'updater', 'updater_policy', 'updater_quiet_check', 'updater_stage', 'validate_icon_name', 'validate_manifest', 'vision_manager', 'voice_agent', 'voice_confirm_allowed', 'voice_live_session', 'voice_pin', 'voice_text_bridge', 'w7_wiring_daily', 'w10_wiring', 'w8_wiring', 'w9_wiring', 'w9_wiring_lan', 'wake_word_detector', 'validate_custom_wake_phrase', 'watchers', 'wizard_strings', 'TEXT_PROVIDER_TABLE', '_provider_key_source', 'byok_spend_meter', 'collect_send_to_inbox', 'delete_provider_key', 'describe_current_files', 'google_services_token', 'google_release', 'machine_profile_needs_refresh', 'machine_profile_sentence', 'measure_machine_profile', 'morning_briefing', 'playbook_store', 'provider_can_serve', 'provider_identity', 'read_machine_profile', 'save_provider_key', 'secrets_store', 'set_current_files', 'task_learning', 'validate_provider_key', 'w7_wiring_presence']


def __getattr__(name):
    """Lazily resolve one exported name from its source module."""
    try:
        rel, attr = _EXPORTS[name]
    except KeyError:
        raise AttributeError(
            f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(rel or __package__, __package__)
    # rel "" means the core package itself; import_module
    # with an empty first argument is invalid, so the
    # empty case imports the package by its own name.
    value = module if attr is None else getattr(module, attr)
    # NO cache: every access re-resolves from the source module.
    # Caching (globals()[name] = value) would snapshot the value
    # at first access — a test that patches the source module's
    # attribute afterwards (e.g. voice_assistant.core.config
    # .DATA_DIR in the voice-drop suites) would be invisible to
    # the facade, while a direct import would see the patch.
    # The facade must be transparent, not a snapshot: a fresh
    # lookup per access is exactly what `from <source> import X`
    # does at the same point.
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__))


# ---------------------------------------------------------------
# Tier 2 Group B public GUI seams (2026-12-03, debug-tier2-fixes-b).
# APPEND-ONLY, one delimited block: gui/ must never touch core
# privates directly, so each function below is the public seam for
# one private core helper it delegates to. Group D also appends
# to this file — keep each group's additions in its own block.
# ---------------------------------------------------------------

def browser_control_opted_in() -> bool:
    """Public seam for the real-Chrome attach opt-in
    (core.desktop.browser_enable._opt_in)."""
    _be = importlib.import_module(".desktop.browser_enable", __package__)
    return bool(_be._opt_in())


def browser_control_is_connected() -> bool:
    """Public seam for the browser-session connection check
    (core.desktop.browser_enable._is_connected)."""
    _be = importlib.import_module(".desktop.browser_enable", __package__)
    return bool(_be._is_connected())


def load_event_plans():
    """Public seam for the plan store loader
    (core.brain.planner._load_plans): returns (plans, damaged)."""
    _planner = importlib.import_module(".brain.planner", __package__)
    return _planner._load_plans()


def save_routine_records(routines) -> bool:
    """Public seam for the routines store write
    (core.brain.planner._save_list + _ROUTINES_PATH): writes the
    routine records back in planner's own atomic, corruption-
    tolerant format. Returns True when the write landed."""
    _planner = importlib.import_module(".brain.planner", __package__)
    return bool(_planner._save_list(_planner._ROUTINES_PATH, routines))


def screen_watch_start_phrases():
    """Public seam for the screen-watch arm phrases
    (core.desktop.screen_watch._START_PHRASES): the utterances
    that sound like asking VYUK to start watching — voice can
    never arm watch mode, so the GUI answers these honestly."""
    _sw = importlib.import_module(".desktop.screen_watch", __package__)
    return tuple(_sw._START_PHRASES)
