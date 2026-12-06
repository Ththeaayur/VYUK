"""The voice-wiring gate (Wave 3, wiring audit 2026-12-05).

The Phase 15 catch: 113 tests passed, but three of its five items
were libraries with no live/voice path. The wiring audit then
found the same pattern everywhere: 133 capabilities checked, 76
PASS (57%), 44 GAP (33%), 5 UNVERIFIED, 8 doc-only. The registry
census (782) cannot catch any of it -- a library module adds zero
to the census, and the last step (register()) was assumed, never
verified.

This module is the structural fix: a per-capability voice-path
test, re-run on every merge. No phase may merge as "library +
tests green" with no voice path again.

PART A -- registry completeness. For EVERY tool in the merged
registry: (1) a declaration exists (name + description + schema),
(2) the handler resolves to a callable, (3) a dispatch dry-run
through ToolRegistry.execute() reaches the handler. The dry-run
never executes a real side effect: each tool's stored handler is
swapped for a counting fake that returns a canned success, and
the original is restored immediately after (try/finally, per
tool). What the dry-run proves is that the funnel -- permission,
route, validation, confirm, limits, dispatch -- lets the call
reach the handler; what it does NOT prove is that the real
handler works (that is the real-Windows field check, a separate
bar, still owed for everything).

Dry-run conditions, all through existing test seams (no app code
was changed for this gate):
  * confirmations: confirm_gate gets an always-yes handler
    (the production confirm path still runs -- view building,
    tier/destination rules, money guard -- only the human answer
    is stubbed). A T3 tool whose dummy args name no destination
    is refused by the risk ladder before any ask (D-RISK-2), so
    the arg builder adds a destination dummy for T3 tools.
  * receipts: core.tool_receipts.disable() (tests-only seam).
  * audit chain: core.audit.configure() points records.jsonl at
    a temp dir (tests-only seam).
  * permissions: microphone + camera are granted on a TEMPORARY
    grants store (permission_grants.set_path_override, tests-only
    seam). On a fresh checkout those two fail CLOSED ("never
    granted"), which would refuse 11 tools before dispatch --
    an environment state, not a wiring gap. The override is
    cleared in tearDownModule; the real store is never touched.
    Files is deliberately NOT granted: a standing files grant
    would engage the folder-scope stage and refuse dummy paths.
  * safety budget: reset_tool_budget() every 100 dispatches
    (the documented test-harness rule for suites that execute
    tools; 120 calls / 60 s would otherwise trip mid-run).
  * the activity log still appends to data/activity.log
    (gitignored, as in every other suite that executes tools).

PART B -- capability inventory. CAPABILITIES is data in this
file, grouped by phase, seeded from the wiring audit
(~/workspace/VYUK-wiring-audit-2026-12-05.md) and the phase
plans (~/workspace/VYUK-code-gaps/phase11-plan.md ...
phase22-plan.md, ~/workspace/VYUK-build-plan.md Phases 1-8,
~/workspace/VYUK-game-playing-plan.md Phase 9). Each entry has
exactly one state:
  * WIRED -- asserted here: every listed tool is dispatch-proven
    by Part A, and every listed evidence symbol is present in
    the tree (AST check for a def/class/assignment/argument of
    that name -- a static pin on the audit's evidence, weaker
    than dispatch; behaviour-only capabilities have no tool to
    dispatch, so this is the honest check for them).
  * EXEMPT -- with a reason (GUI-only / deferred / owner-decision
    / doc-only) AND a plan/audit reference. No reason, no
    exemption. "doc-only" is the audit's own category: the plans
    themselves say voice proof does not apply.
  * KNOWN-GAP -- an already-merged phase's gap (or, for Phase 15,
    a capability wired on its branch but not yet merged here),
    with a deadline and an owner. The 4 load-bearing gaps
    (Phase 12 reflex entry, 14c calling, 10c resume, 10e
    correction) carry deadline "before Phase 16 merges" and owner
    "Wave 3 load-bearing fix-up". The rest carry deadline
    "triage after Wave 3" and owner "Wave 3 coordinator".
  * UNVERIFIED -- a wiring question the audit could not answer
    from the plans; the exact question is recorded, never
    guessed, never silently exempted.

The gate FAILS on: any entry in state GAP (unclassified -- no
state is a fail); any WIRED entry whose assertions fail; any
KNOWN-GAP past its deadline; any tool in the registry with no
inventory entry; any new capability with no entry. It PASSES on
head 1529704 with the audit's gaps recorded as KNOWN-GAP --
visible in the output, not hidden.

Deadlines, mechanically: "before Phase 16 merges" is enforced by
the Phase-16 trigger test -- the moment any Phase 16 entry flips
to WIRED (Phase 16 work landing), the four load-bearing entries
must already be WIRED. "triage after Wave 3" is a coordinator
milestone with no tree marker; the test records it and the
coordinator owns it. A calendar-date deadline, if one is ever
written, must not be in the past.

Coverage rule: every registered tool must be named by at least
one inventory entry OR be in BASELINE_TOOLS -- the pinned
registry at 1529704 (782 names, generated, see the note above
it). A newly registered tool that is in neither fails the gate
until its capability gets an entry. To regenerate the baseline
after a deliberate census change, run:
    python -c "import sys; sys.path.insert(0,'.'); \
from core.funnel.tools_registry import tools; \
print(sorted(tools._tools))" > /tmp/new_baseline.txt
and paste the names in, sorted, one per line. Do NOT regenerate
it to silence a coverage failure -- the failure is the point.

Flipping entries (the intended workflow): a fix-up that wires a
gap flips its entry from KNOWN-GAP to WIRED (tools and/or
evidence updated to the new voice path); the post-Wave-3 triage
flips the rest to WIRED or EXEMPT. The flip-signal test fails
while a KNOWN-GAP entry's named tools are all dispatch-proven,
so a wired gap cannot sit unflipped. Counts are printed, never
pinned: flipping KNOWN-GAP to WIRED must NOT fail the gate.

Stdlib unittest only. Run via tests/run_tests.py (or
python -m unittest tests.test_voice_wiring_gate).
"""

from __future__ import annotations

import ast
import datetime
import pathlib
import tempfile
import time
import unittest

try:
    from core import audit as _audit_mod
    from core import confirm_gate as _confirm_gate
    from core import permission_grants as _permission_grants
    from core import tool_receipts as _tool_receipts
    from core.funnel import tool_classification as _classification
    from core.funnel.tools_handlers import reset_tool_budget as _reset_budget
    from core.funnel.tools_registry import tools as _TOOLS
except Exception as exc:  # noqa: BLE001
    raise unittest.SkipTest(f"voice-wiring gate: core unavailable: {exc}")

_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# Part A machinery
# ---------------------------------------------------------------------------

#: The counting fake's canned result. It must NOT look like a
#: verified success for any irreversible tool: send_email's undo
#: hook records only a result string starting "Email sent to ",
#: social_send's dict path only engages for action "verify" with
#: outcome "done" -- this payload matches neither, so the dry-run
#: records nothing anywhere.
_FAKE_RESULT = {"status": "success",
                "result": "voice-wiring-gate dry run"}


def _dummy_value(spec: dict) -> object:
    """One dummy value satisfying one schema property."""
    if isinstance(spec, dict):
        enum = spec.get("enum")
        if enum:
            return enum[0]
        kind = spec.get("type")
        if isinstance(kind, list):
            kind = kind[0] if kind else None
        return {"string": "dry-run", "integer": 0, "number": 0.0,
                "boolean": False, "array": [], "object": {}}.get(
                    kind, "dry-run")
    return "dry-run"


def _dummy_args(entry: dict) -> dict:
    """Minimal valid args for one registry entry: required
    properties only, plus a destination dummy for T3 tools.

    The T3 fill exists because request_confirmation refuses a T3
    ask that cannot name its destination (D-RISK-2) before the
    handler is ever invoked -- without it, e.g. social_send
    (action prepare, no recipient) refuses as not_confirmed and
    the dry-run would report a wiring failure for a tool that is
    wired. The fill reuses the production destination keys and
    the production tier/destination functions, so it can only
    add what the real gate would accept as a destination.
    """
    params = entry.get("parameters") or {}
    props = params.get("properties") or {}
    required = params.get("required") or []
    args = {key: _dummy_value(props.get(key) or {})
            for key in required}
    try:
        tier, _reason = _classification.tool_tier(entry["name"], args)
    except Exception:  # noqa: BLE001 -- un-tierable: plain args
        tier = None
    if tier == "T3" and _classification.tier_destination(
            entry["name"], args) is None:
        for key in _classification._TIER_DESTINATION_KEYS:
            spec = props.get(key)
            if isinstance(spec, dict) and spec.get("type") == "string":
                args[key] = "dry-run"
                break
    return args


def _dispatch_dry_run(name: str) -> tuple[bool, dict]:
    """Swap one tool's handler for a counting fake, execute it
    through the funnel, restore the handler. Returns
    (handler_reached, result). Never raises for a funnel refusal
    -- the result carries it; an unexpected exception propagates
    so the test fails loudly on it."""
    entry = _TOOLS._tools[name]
    original = entry["handler"]
    calls: list[int] = []

    def _counting_fake(*_args, **_kwargs):
        calls.append(1)
        return dict(_FAKE_RESULT)

    entry["handler"] = _counting_fake
    try:
        result = _TOOLS.execute(name, _dummy_args(entry))
    finally:
        entry["handler"] = original
    if not isinstance(result, dict):
        return bool(calls), {"status": "not-a-dict",
                             "result": repr(result)[:200]}
    return bool(calls), result


# Filled by setUpModule: name -> (reached, status, kind, message).
_PART_A: dict[str, tuple[bool, str, str, str]] = {}
_PART_A_ELAPSED_S = 0.0
_PART_A_COUNT = 0


def setUpModule():  # noqa: N802 -- unittest module hook
    """Wire the test seams, then run Part A once for the module."""
    global _PART_A_ELAPSED_S, _PART_A_COUNT
    mod = globals()
    mod["_gate_tmp"] = tempfile.TemporaryDirectory()
    tmp = pathlib.Path(mod["_gate_tmp"].name)
    # Audit chain -> temp dir (never touches data/records.jsonl).
    _audit_mod.configure(path=str(tmp / "records.jsonl"))
    # Receipts off (tests-only seam).
    _tool_receipts.disable()
    # Mic + camera granted on a TEMPORARY store (see header).
    _permission_grants.set_path_override(tmp / "permission_grants.json")
    for pid in ("microphone", "camera"):
        _permission_grants.set_permission_state(pid, "granted",
                                                via="settings")
    # Confirmations: always-yes handler; silence decision logging.
    _confirm_gate.register_handler(lambda _name, _summary: True)
    mod["_orig_log_decision"] = _confirm_gate._log_decision
    _confirm_gate._log_decision = lambda *a, **k: None
    _reset_budget()
    started = time.monotonic()
    names = sorted(_TOOLS._tools)
    for index, name in enumerate(names):
        if index and index % 100 == 0:
            _reset_budget()
        reached, result = _dispatch_dry_run(name)
        _PART_A[name] = (
            reached,
            str(result.get("status", "")),
            str(result.get("kind") or ""),
            str(result.get("message", ""))[:200],
        )
    _PART_A_ELAPSED_S = time.monotonic() - started
    _PART_A_COUNT = len(names)
    _reset_budget()


def tearDownModule():  # noqa: N802 -- unittest module hook
    """Restore every seam setUpModule touched."""
    _confirm_gate.clear_handler()
    _confirm_gate._log_decision = globals()["_orig_log_decision"]
    _reset_budget()
    _tool_receipts.reset_default()
    _permission_grants.clear_path_override()
    _audit_mod.reset_configuration()
    globals()["_gate_tmp"].cleanup()


def _ast_defined_names(path: pathlib.Path) -> set[str]:
    """Names defined in one file: defs, classes, assignment
    targets and function argument names (any depth). A static
    pin on the audit's evidence for behaviour-only capabilities
    -- it proves the named symbol exists in the tree, nothing
    about runtime behaviour."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 -- unreadable: no names
        return set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
            for arg in list(node.args.args) + list(
                    node.args.kwonlyargs):
                names.add(arg.arg)
        elif isinstance(node, ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(
                node.ctx, ast.Store):
            names.add(node.id)
    return names


def _evidence_present(spec: str) -> bool:
    """"path:Name" -- the file exists under the repo root and
    defines Name (see _ast_defined_names)."""
    try:
        rel, name = spec.split(":", 1)
    except ValueError:
        return False
    return name in _ast_defined_names(_REPO_ROOT / rel)

# ---------------------------------------------------------------------------
# Part B -- capability inventory
# ---------------------------------------------------------------------------

#: Pinned registry at 1529704 (782 names, sorted) plus the Phase 17
#: tools as they land (vision_status + vision_download, 17.1;
#: explore_app, 17.2; offline_brain_race, 17.4; turn_timings, 17.5
#: — 787 names). Generated from the live
#: registry -- see the module docstring for the regen command. Do
#: NOT regenerate it to silence a coverage failure.
BASELINE_TOOLS = frozenset([
    'access_record_preference', 'access_text_clarity', 'access_voice_first_routine', 'access_window_describe', 'accessconf_describe', 'accessconf_record', 'acronym_finder', 'adapter_action',
    'add_border', 'adjust_image', 'adjust_volume', 'agent_call', 'air_quality_advice', 'ambient_scene', 'anagram_finder', 'antic_cards_report',
    'antic_grant_status', 'antic_suggest_cards', 'app_crash_digest', 'app_settings', 'app_volume', 'ascii_art', 'ask_about_file', 'ask_preference', 'ask_screen',
    'asset_inventory', 'audio_fade', 'audio_localise', 'audio_speed_change', 'audio_to_midi', 'audio_to_midi_status', 'audio_trim', 'backup_files',
    'backup_status', 'base64_codec', 'base_convert', 'batch_rename', 'batch_watermark', 'battery_drain_detective', 'battery_health', 'battery_info',
    'bill_calendar', 'billing', 'binaural_tone', 'birthday_radar', 'bluetooth_devices', 'bmi_calculator', 'bookings', 'borrow_log',
    'breathing_guide', 'browser_bookmarks', 'browser_click', 'browser_console', 'browser_control', 'browser_history', 'browser_network', 'browser_performance',
    'browser_press', 'browser_read', 'browser_select', 'browser_type', 'budget_envelope', 'business', 'cancel_calendar_event', 'capture_route',
    'capture_window', 'case_convert', 'check_money_alerts', 'check_port', 'check_url_blocked', 'chord_notes', 'citation_format', 'clean_temp_files',
    'clear_clipboard', 'click_and_drag_path', 'click_anywhere', 'click_by_mark', 'click_element', 'click_text', 'clipboard_files', 'close_application',
    'coffee_ratio', 'coin_decision', 'color_convert', 'color_from_image', 'comms_check_recipient', 'comms_draft_message', 'comms_record_draft', 'comms_send_readiness',
    'companion_pairing', 'companion_status', 'compare_files', 'compass_bearing', 'compliment_engine', 'compose_song', 'compound_growth', 'compound_interest',
    'compress_image', 'connect_wifi', 'contact_card', 'context_menu_action', 'continuous_choice_status', 'continuous_delete_data', 'continuous_first_open', 'continuous_record_choice',
    'convert_image', 'cooking_time_per_weight', 'copy_file_to_clipboard', 'countdown', 'create_art', 'create_calendar_event', 'create_plan', 'create_restore_point',
    'create_shortcut', 'creative_mark_image', 'creative_rights_add', 'creative_rights_check', 'creative_subtitle_edit', 'creative_subtitle_export', 'creative_timeline', 'cron_explain',
    'crop_image', 'csv_column_stats', 'csv_preview', 'csv_query', 'curl_cffi_read', 'cursor_control', 'custom_wake_model_status', 'date_calculator',
    'day_review', 'daylight_hours', 'deadline_radar', 'deals', 'decision_log', 'deep_research', 'define_workflow', 'delete_plan',
    'delete_routine', 'delete_snippet', 'delete_window_layout', 'describe_camera_view', 'desktop_control', 'dev_codebase_qa', 'diagnostics_preview', 'dice_roller_plus',
    'discord_presence', 'discount_stack', 'disk_health', 'disk_index_status', 'disk_speed_test', 'disk_write_hogs', 'display_control', 'display_details',
    'distance_between', 'dns_flush', 'dns_lookup', 'document_vault', 'domain_lookup', 'dough_hydration', 'download_email_attachment', 'download_eta',
    'download_file', 'drag_drop_action', 'drag_file_onto', 'drag_mouse', 'drive_info', 'duotone_image', 'duplicate_photo_finder', 'ebook_library',
    'egg_timer_math', 'eject_drive', 'embed_knowledge', 'emergency_card', 'empty_recycle_bin', 'enable_custom_wake_model', 'ent_shelf_list', 'env_backup',
    'env_var', 'epoch_convert', 'erp', 'event_budget', 'event_guest', 'event_milestone', 'event_plan', 'event_schedule',
    'event_tickets', 'event_vendor', 'expense_log', 'expiry_radar', 'explore_app', 'extension_approve', 'extension_audit', 'extension_disable', 'extension_enable',
    'extension_register', 'extension_revoke', 'extension_status', 'extract_article', 'extract_from_text', 'eye_rest_timer', 'eyes_fusion', 'fast_startup_control',
    'feel_orb_map', 'feel_report', 'feel_validate', 'filament', 'file_age_report', 'file_control', 'file_dialog_action', 'file_hash',
    'filler_word_count', 'filter_image', 'filter_list_status', 'fin_plan_record', 'finance_playbook_add', 'finance_playbook_curate', 'finance_playbook_delete', 'finance_playbook_list',
    'finance_playbook_vote', 'find_duplicates', 'find_files', 'find_free_slots', 'find_process_on_port', 'firewall_control', 'firstrun_describe', 'firstrun_record',
    'flashcard_add', 'flashcard_answer', 'flashcard_review', 'flashcard_stats', 'focus_score', 'focus_session', 'focus_timer_report', 'focus_window_by_text',
    'folder_diff', 'folder_outline', 'folder_size', 'folder_size_map', 'folder_watch_cook', 'forget_documents', 'forget_wifi', 'forgiving_select',
    'fortune_cookie', 'fractal_art', 'fuel_cost_split', 'fund_returns', 'game_macro_describe', 'game_media_note', 'game_record_gaming', 'game_server',
    'game_session_describe', 'garden_watering', 'generate_beat', 'generate_melody', 'generate_palette', 'generate_password', 'generate_uuid', 'get_active_window',
    'get_activity_log', 'get_crypto_price', 'get_current_time_date', 'get_email_triage', 'get_morning_briefing', 'get_pixel_color', 'get_plan', 'get_stock_quote',
    'get_system_info', 'get_todays_schedule', 'get_unread_email', 'get_upcoming_events', 'get_weather', 'get_window_controls', 'gift_log', 'glitch_image',
    'goal_tracker', 'gpu_info', 'grad_describe', 'grad_record', 'gradient_css', 'gratitude_log', 'grocery_list', 'habit_checkin',
    'habit_summary', 'habit_track', 'haiku', 'hangman', 'hardware_info', 'hardware_inventory', 'hardware_plan', 'hardware_record_plan',
    'hardware_safety', 'hash_text', 'health', 'hibernate_setting', 'hold_key', 'home_inventory', 'hosts_view', 'hotkey_cheatsheet',
    'hourly_rate_convert', 'http_headers', 'image_compare', 'image_contact_sheet', 'image_info', 'improvement_propose', 'improvement_report', 'inbox_zero_assist',
    'index_files', 'init_backup_repo', 'input_attempt', 'installer_validate', 'interval_name', 'invoice', 'iot_device_state', 'iot_local_device',
    'iot_network_check', 'iot_record_device', 'ip_camera', 'ip_geolocate', 'ip_renew', 'ip_subnet_calc', 'journal_action', 'journal_prompt',
    'journey_time', 'json_diff', 'json_format', 'json_query', 'kaleidoscope_image', 'keep_awake', 'knowledge_embedding_status', 'knowledge_search',
    'largest_files', 'launch_application', 'layover_time', 'learnlast_report', 'learnlast_spec', 'lifeadmin', 'link_health_check', 'link_unshorten',
    'list_app_updates', 'list_audio_devices', 'list_backup_snapshots', 'list_connections', 'list_custom_wake_models', 'list_documents', 'list_drivers', 'list_fonts',
    'list_installed_apps', 'list_local_devices', 'list_network_shares', 'list_plans', 'list_printers', 'list_proactivity_scores', 'list_restore_points', 'list_routines',
    'list_services', 'list_snippets', 'list_startup_programs', 'list_users', 'list_window_layouts', 'list_workflows', 'listen_for_sound', 'loan_calculator',
    'loan_payment', 'lock_screen', 'lodging', 'log_glass', 'lorem_text', 'mad_libs', 'maintenance_due', 'make_collage',
    'make_sprite_sheet', 'make_wallpaper', 'mcp_registry', 'meal_rotation', 'media_chat', 'media_control', 'meeting_cost', 'meeting_prep_card',
    'meeting_status', 'menu_action', 'merge_pdfs', 'metronome', 'metronome_bpm', 'mic_check', 'mic_control', 'miss_capability_map',
    'miss_compound', 'miss_to_playbook_steps', 'mission_build_brief', 'mission_build_plan', 'mission_evidence_board', 'mission_journal_append', 'mission_journal_entry', 'mission_run_job',
    'mnemonic_maker', 'modifier_drag', 'monitor_action', 'monitor_control', 'mood_log', 'mood_trend', 'moon_phase', 'morse_translate',
    'mouse_control', 'mouse_settings', 'move_window_to_monitor', 'multiverse_compile', 'multiverse_compile_report', 'multiverse_plan', 'music_trivia', 'mutual_fund_nav',
    'my_data', 'name_generator', 'nato_spell', 'net_network_descriptor', 'net_network_status', 'net_readonly_check', 'net_record_network', 'network_adapters',
    'network_control', 'network_quality', 'note_frequency', 'notes', 'notify_user', 'number_guess', 'occluded_capture', 'ocr_file',
    'ocr_screen', 'offline_brain_race', 'ollama_delete', 'ollama_pull', 'ollama_status', 'open_path', 'open_settings_page', 'open_url', 'optimise',
    'organise_photos', 'oven_temp_convert', 'overdue_promises', 'packing_list', 'page_change_summary', 'page_watch', 'page_word_search', 'palette_image',
    'pantry_check', 'passive_voice_check', 'password_strength', 'paste_snippet', 'paste_text', 'path_audit', 'pdf_extract_images', 'pdf_info',
    'pdf_merge_bookmarks', 'pdf_split_by_text', 'peripheral_roll_call', 'personal_skills', 'pet_feeding_log', 'phase5_interface_describe', 'phase5_report', 'photo_face_blur',
    'pilot_bench', 'pilot_build_steps', 'pilot_dev_workflow', 'pilot_record_pilot', 'pilot_review_note', 'pilot_revision_plan', 'pilot_study_session', 'ping_host',
    'pixelate_image', 'plant_care_log', 'plat_tools_record', 'play_game', 'play_music', 'pomodoro', 'port_roundtrip', 'portfolio_tracker',
    'power_control', 'power_plans', 'power_requests', 'practice_log', 'preference_status', 'presence_report', 'press_hotkey', 'preview_photo_organisation', 'price_per_unit',
    'price_watch', 'print_file', 'privacy_usage', 'proactivity_bench_results', 'process_control', 'prompt_tune', 'public_ip', 'qr_decode_image',
    'quick_math', 'quiz_me', 'quote_of_morning', 'quote_vault', 'rain_from_forecast', 'random_choice', 'read_clipboard', 'read_file',
    'read_page_aloud', 'read_pdf_text', 'read_selection_aloud', 'reading_level', 'reading_list', 'reading_time', 'recall_day', 'recall_memories',
    'recent_files', 'recipe_scale', 'record_audio', 'regex_test', 'registry_read', 'release_checklist', 'release_checklist_report', 'release_describe',
    'release_key', 'release_record', 'remember_person', 'remember_promise', 'remember_today', 'remember_user_fact', 'rent_split', 'replace_in_file',
    'replay_programme', 'reschedule_calendar_event', 'research', 'resize_image', 'restore_backup', 'restore_point_before_changes', 'restore_window_layout', 'rhythm_subdivide',
    'riddle_time', 'rock_paper_scissors', 'roll_dice', 'roman_convert', 'room_brightness', 'room_noise_level', 'rotate_image', 'rotate_pdf',
    'rss_digest', 'run_anticipation_routine', 'run_command', 'run_plan', 'run_proactivity_bench', 'run_routine', 'run_workflow', 'safe_eject_all',
    'sandbox_list', 'sandbox_run', 'save_email_draft', 'save_routine', 'save_snippet', 'save_window_layout', 'saved_wifi_networks', 'savings_goal',
    'scale_notes', 'scan_wifi_networks', 'scheduled_agents', 'score_intervention', 'screen_break_plan', 'screen_brightness_auto', 'screen_diff', 'screen_look',
    'screen_time_today', 'screenshot_region', 'screenshot_to_text_note', 'scroll_until_found', 'search_documents', 'search_email', 'search_file_contents', 'search_indexed_files',
    'security_scan', 'security_status', 'semantic_search_knowledge', 'semver_compare', 'send_email', 'sense_trends', 'sentence_stats', 'service_control',
    'service_schedule', 'session_identity', 'set_brightness', 'set_default_printer', 'set_discord_client_id', 'set_focus_assist', 'set_microphone_mute', 'set_process_priority',
    'set_refresh_rate', 'set_reminder', 'set_resolution', 'set_screen_rotation', 'set_screen_timeout', 'set_startup_program', 'set_volume_level', 'set_wallpaper',
    'shopping_list', 'shred_file', 'signature_block', 'silence_trim', 'sim_predict_plan', 'sim_predict_report', 'site_permissions_review', 'sleep_states',
    'slug_maker', 'sniff_file', 'sniff_link', 'sniff_text', 'snooze_email', 'social_balances', 'social_debt_add', 'social_debt_settle',
    'social_entry_delete', 'social_gift_add', 'social_nudge_check', 'social_nudge_pause', 'social_nudge_snooze', 'social_occasion_add', 'social_occasion_upcoming', 'social_promise_add',
    'social_promise_complete', 'social_promise_list', 'social_send', 'social_stay_in_touch', 'solar_yield', 'song_length_beats', 'speak_text', 'speaker_check',
    'speed_distance_time', 'speed_test', 'spelling_bee', 'spice_substitute', 'split_bill', 'split_pdf', 'ssl_cert_info', 'stage_lighting',
    'stand_up_nudge', 'stargazing_score', 'start_companion', 'start_meeting', 'startup_impact', 'startup_time_report', 'status_strip', 'step_goal_math',
    'stop_companion', 'stop_meeting', 'stopwatch', 'story_chain', 'story_dice', 'story_outline', 'strip_image_metadata', 'study_exam_prep',
    'study_export_deck', 'study_plan', 'study_practice', 'study_progress', 'study_review', 'study_session', 'subscription_audit', 'summarise_text',
    'sunrise_sunset', 'sync_folder', 'sync_folders_two_way', 'sync_updates', 'system_event_log', 'system_surface_action', 'tab_census', 'tail_file',
    'take_screenshot', 'task_scheduler_control', 'teach_list_sequences', 'teach_record_sequence', 'teach_replay_sequence', 'technical_analysis', 'tempo_terms', 'text_diff',
    'text_stats', 'tic_tac_toe', 'tile_windows', 'time_sync_status', 'time_tracker', 'timeline_recap', 'timezone_convert', 'timezone_meeting_planner',
    'tip_and_tax', 'toggle_dark_mode', 'top_processes', 'trace_route', 'train_custom_wake_word', 'transcribe_audio', 'translations', 'travel_door_to_door',
    'travel_loadout', 'travel_recipe', 'travel_record', 'travel_scene', 'travel_scoreboard', 'travel_sonify', 'travel_spatial', 'travel_transport',
    'travel_trip', 'trip_countdown', 'trivia_quiz', 'trust_describe', 'trust_record', 'tuning_cents', 'turn_timings', 'two_way_sync_status', 'type_clipboard',
    'type_text', 'typing_test', 'uia_click_control', 'uia_find_control', 'uia_read_tree', 'uia_type_text', 'undo_cannot_list', 'undo_last_change',
    'undo_status', 'uninstall_app', 'unit_convert', 'unsubscribe_finder', 'update_plan_step', 'update_restart_planner', 'url_encode_decode', 'use_toolbox',
    'uuid_generate', 'uv_advice', 'vcard_export', 'vcard_import', 'vehicle_routes', 'virtual_desktop', 'vision_download', 'vision_status', 'vocab_word', 'voice_agent',
    'voice_memos', 'voice_note', 'vpn_control', 'wake_on_lan', 'walk_time', 'wallpaper_apply', 'wallpaper_revert', 'wallpaper_state',
    'wardrobe', 'warehouse_stock', 'warranty_log', 'watch_gestures', 'watcher_status', 'watchlist', 'water_break', 'water_intake_math',
    'watermark_image', 'wayback_lookup', 'web_search', 'webcam_snapshot', 'website_status', 'well_break_plan', 'well_day_summary', 'well_record_plan',
    'well_reminder', 'well_winddown', 'whats_pending', 'wifi_dead_spot_map', 'wifi_info', 'window_always_on_top', 'window_control', 'window_opacity',
    'window_pin_toggle_all', 'window_place', 'window_snap', 'windows_update_status', 'winget_install', 'winget_upgrade_all', 'wishlist', 'word_frequency',
    'word_game', 'word_of_the_day', 'workflow_build_plan', 'workflow_distil', 'workflow_runs', 'workflow_to_playbook_steps', 'world_clock', 'wormhole_offer',
    'wormhole_receive', 'wormhole_status', 'write_clipboard', 'write_file', 'writing_prompt', 'zip_control',
])

def _e(cap_id, phase, cap, state, tools=(), evidence=(), reason="",
       ref="", deadline="", owner="", question=""):
    """One inventory entry. States: WIRED / EXEMPT / KNOWN-GAP /
    UNVERIFIED (see the module docstring). `tools` are registry
    tool names the voice path runs through; `evidence` are
    "path:Name" static pins for behaviour-only capabilities."""
    return {"id": cap_id, "phase": phase, "cap": cap, "state": state,
            "tools": list(tools), "evidence": list(evidence),
            "reason": reason, "ref": ref, "deadline": deadline,
            "owner": owner, "question": question}


#: The audit's shorthand, used in refs below: AUDIT =
#: ~/workspace/VYUK-wiring-audit-2026-12-05.md (tree 1529704).
#: "audit gap N" = the consolidated gap list in AUDIT section (b).
CAPABILITIES = [
    # -- Phases 1-9 (build phases + game playing) --
    _e("p1-ask-screen", "1", "Ask about screen by voice", "WIRED",
       tools=["ask_screen"], ref="AUDIT (a) P1"),
    _e("p2-ask-files", "2", "Ask about indexed files by voice",
       "WIRED", tools=["ask_about_file"], ref="AUDIT (a) P2"),
    _e("p3-voice-registration", "3",
       "Voice registration of ask tools", "WIRED",
       tools=["ask_screen", "ask_about_file"], ref="AUDIT (a) P3"),
    _e("p4-meeting-qa", "4", "Mid-meeting Q&A by voice", "KNOWN-GAP",
       ref="AUDIT gap 1: core/meeting_live.py + core/meeting.py:412 "
           "(ask_live); only caller is typed hook "
           "gui/window_session_typed.py:449-463; zero hits in "
           "core/funnel/", deadline="triage after Wave 3",
       owner="Wave 3 coordinator"),
    _e("p4-meeting-actions", "4", "Live action items by voice",
       "KNOWN-GAP",
       ref="AUDIT gap 2: same library; voice sees counts only via "
           "meeting_status (core/meeting.py:1146), no content",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("p5-notes-ingest", "5", "Notes-folder ingest by voice",
       "KNOWN-GAP",
       ref="AUDIT gap 3: core/study_wiring.py:195,278,213; zero "
           "production callers", deadline="triage after Wave 3",
       owner="Wave 3 coordinator"),
    _e("p5-study-qa", "5",
       "Grounded study Q&A/quiz/flashcards by voice", "KNOWN-GAP",
       ref="AUDIT gap 4: core/study_wiring.py:428,483,560,652,898; "
           "only caller typed hook :497-508; existing study tools "
           "don't call study_wiring",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("p6-live-demo-capture", "6", "Live-demo capture by voice",
       "KNOWN-GAP",
       ref="AUDIT gap 5: core/teach_observer.py:420,968; only entry "
           "typed hook :884-904; teach_record_sequence explicitly "
           "disclaims it", deadline="triage after Wave 3",
       owner="Wave 3 coordinator"),
    _e("p6-replay-routine", "6", "Replay a taught routine by voice",
       "WIRED", tools=["teach_replay_sequence"],
       ref="AUDIT (a) P6"),
    _e("p7-enter-hands-free", "7", "Enter hands-free mode by voice",
       "KNOWN-GAP",
       ref="AUDIT gap 6: deliberately refused in code -- enter_mode "
           "requires source==\"gui-switch\" (core/hands_free.py:299-"
           "308); triage decides wire vs owner-decision",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("p7-in-mode-loop", "7", "In-mode voice loop", "KNOWN-GAP",
       ref="AUDIT gap 7: handle_spoken_turn "
           "(core/hands_free.py:596) has zero production callers",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("p8-phone-link-call", "8", "Phone Link call by voice",
       "KNOWN-GAP",
       ref="AUDIT gap 8: core/phone_link.py; only callers typed "
           "hook (:651) + Contacts button; no *phone_link* "
           "registered anywhere in core/funnel/. Distinct from "
           "14c (same library, earlier phase)",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("p8-phone-link-end-status", "8",
       "End call / call status by voice", "KNOWN-GAP",
       ref="AUDIT gap 9: same library; typed hook only (:564) + "
           "core/morning_briefing.py:587",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("p8-contacts-call-button", "8",
       "Contacts Call button (voice entry)", "KNOWN-GAP",
       ref="AUDIT gap 10: button exists "
           "(gui/window_pages_views.py:3902), no voice entry; plan "
           "did not designate it GUI-only",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("p9a-pixel-grid", "9a", "Pixel-grid reading by voice "
       "(via play_game)", "WIRED", tools=["play_game"],
       ref="AUDIT (a) P9a: library core/screen_qa.py, reached via "
           "registered play_game observe step -- no standalone tool, "
           "by plan design (section 4g)"),
    _e("p9a-window-move", "9a", "Window move/resize by voice",
       "WIRED", tools=["window_control"], ref="AUDIT (a) P9a"),
    _e("p9a-uipi-preflight", "9a", "UIPI pre-flight "
       "(via play_game)", "WIRED", tools=["play_game"],
       ref="AUDIT (a) P9a: helper core/desktop/control_system.py, "
           "called by play_game pre-flight; no standalone tool, by "
           "design"),
    _e("p9a-drag", "9a", "Drag by voice", "WIRED",
       tools=["drag_mouse"], ref="AUDIT (a) P9a"),
    _e("p9b-play-game", "9b", "play_game (start/stop/status)",
       "WIRED", tools=["play_game"], ref="AUDIT (a) P9b"),
    _e("p9b-live-chain", "9b", "live_chain() composition "
       "(via play_game)", "WIRED", tools=["play_game"],
       ref="AUDIT (a) P9b: core/brain/teach.py, invoked by the "
           "play_game session driver; not a tool, by design"),
    _e("p9b-stop-word", "9b", "Voice stop word / game status",
       "WIRED", tools=["play_game"],
       ref="AUDIT (a) P9b: via play_game actions stop/status"),
    _e("proof1-minesweeper", "9", "Proof 1 Minesweeper by voice",
       "WIRED", tools=["play_game"],
       ref="AUDIT (a) Proof 1: via play_game, profile "
           "minesweeper-classic"),
    _e("proof2-build-app", "9", "Proof 2 Build-an-app fix loop by "
       "voice", "WIRED", tools=["write_file", "run_command"],
       ref="AUDIT (a) Proof 2: via existing tools, by design"),
    _e("proof3-blender", "9", "Proof 3 Blender script-and-verify "
       "by voice", "WIRED", tools=["write_file", "run_command"],
       ref="AUDIT (a) Proof 3: same generic pair"),
    _e("proof4-2048", "9", "Proof 4 2048 by voice", "WIRED",
       tools=["play_game"],
       ref="AUDIT (a) Proof 4: via play_game, profile 2048-browser"),
    _e("proof5-solitaire", "9", "Proof 5 Solitaire by voice",
       "KNOWN-GAP",
       ref="AUDIT gap 11: play_game + profile solitaire-klondike "
           "exist, but production reader refuses "
           "(_default_solitaire_read, core/skills_games.py:1312-"
           "1331, 'there is no Solitaire card reader on this "
           "machine...'); session cannot start on the real app",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("proof6-run-my-day", "9", "Proof 6 \"Run my day\" by voice",
       "KNOWN-GAP",
       ref="AUDIT gap 12: no run_day tool and no production "
           "function -- run_day exists only in "
           "tests/test_day_in_the_life_proof.py; legs individually "
           "pass, no single entry",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    # -- Phase 10 (10a-10g) --
    _e("10a-ask-screen-uia", "10a", "Ask screen, UIA-first, OCR "
       "skipped", "WIRED", tools=["ask_screen"],
       ref="AUDIT (a) 10a"),
    _e("10a-describe-screen", "10a", "\"What's / describe my "
       "screen\"", "WIRED", tools=["ask_screen"],
       ref="AUDIT (a) 10a: same Q&A tools; no dedicated "
           "describe_screen tool, plan's proof uses the screen-Q&A "
           "path"),
    _e("10a-scroll-until-found", "10a", "Scroll-until-found, "
       "diff-first", "WIRED", tools=["scroll_until_found"],
       ref="AUDIT (a) 10a"),
    _e("10a-verify-after-click", "10a", "Verify-after-click reads "
       "predicted rect", "WIRED", tools=["click_anywhere"],
       ref="AUDIT (a) 10a"),
    _e("10a-game-turn-fast-read", "10a", "Game-turn fast read "
       "(<=1,000 ms/move)", "WIRED", tools=["play_game"],
       ref="AUDIT (a) 10a: 10a speeds the reads underneath"),
    _e("10b-remember-recall", "10b", "Remember/recall facts "
       "honestly (F1)", "WIRED",
       tools=["remember_user_fact", "recall_memories"],
       ref="AUDIT (a) 10b"),
    _e("10b-claims-honest", "10b", "Grocery/budget/warehouse claims "
       "honest", "WIRED", tools=["sync_folder", "warehouse_stock"],
       ref="AUDIT (a) 10b: registered tools; fixes in-handler"),
    _e("10b-generate-password", "10b", "Generate password, "
       "clipboard verified (F2)", "WIRED",
       tools=["generate_password"], ref="AUDIT (a) 10b"),
    _e("10b-mic-unmute-gated", "10b", "Mic unmute confirm-gated "
       "(F7)", "WIRED", tools=["mic_control"], ref="AUDIT (a) 10b"),
    _e("10b-screenshot-guard", "10b", "Screenshot capture-guard "
       "(F8)", "WIRED", tools=["take_screenshot"],
       ref="AUDIT (a) 10b: guard in-handler"),
    _e("10c-resume", "10c", "Resume interrupted task by voice",
       "WIRED", tools=["resume_task", "resume_goal",
                       "list_interrupted"],
       ref="AUDIT gap 13, wired by the Wave 3 load-bearing fix-up "
           "(2026-12-05): core/resume_tools.py registers the three "
           "tools on the existing ledger machinery "
           "(core/brain/task_ledger.py list_interrupted / "
           "list_interrupted_goals / rebuild_task / rebuild_goal; "
           "TurnCoordinator.resume_ledger_task; "
           "planner_rungoal.resume_goal with the T-5 prefix and a "
           "resolve-only picker over the re-gated steps). "
           "Voice-path tests in tests/test_load_bearing_wiring.py.",
       deadline="before Phase 16 merges",
       owner="Wave 3 load-bearing fix-up"),
    _e("10d-input-attempt", "10d", "Unified input ladder "
       "(input_attempt)", "WIRED", tools=["input_attempt"],
       ref="AUDIT (a) 10d"),
    _e("10d-hold-key", "10d", "Key-hold (\"hold W to walk\")",
       "WIRED", tools=["hold_key", "release_key"],
       ref="AUDIT (a) 10d"),
    _e("10d-modifier-drag", "10d", "Modifier + drag", "WIRED",
       tools=["modifier_drag", "drag_mouse"], ref="AUDIT (a) 10d"),
    _e("10d-rung-memory", "10d", "Per-app rung memory (internal to "
       "ladder)", "WIRED",
       evidence=["core/desktop/input_ladder.py:RungMemory"],
       ref="AUDIT (a) 10d: internal to ladder, no separate tool "
           "promised"),
    _e("10e-teach-routine", "10e", "Teach a routine by voice",
       "WIRED", tools=["teach_record_sequence"],
       ref="AUDIT (a) 10e"),
    _e("10e-replay-routine", "10e", "Replay a routine by voice",
       "WIRED",
       tools=["teach_replay_sequence", "run_routine",
              "list_routines"],
       ref="AUDIT (a) 10e"),
    _e("10e-reworded-recall", "10e", "Reworded/paraphrase recall "
       "(\"Do my morning notes\")", "WIRED",
       evidence=["core/brain/planner_rungoal.py:matched_tier"],
       ref="AUDIT (a) 10e: inside the live goal path, not a "
           "separate tool (recall tiers, voice announcement)"),
    _e("10e-correction", "10e", "Mid-task correction captured + "
       "remembered", "WIRED",
       evidence=["core/brain/task_coordinator_tail.py:"
                 "check_mid_task_correction"],
       ref="AUDIT gap 14, wired by the Wave 3 load-bearing fix-up "
           "(2026-12-05): check_mid_task_correction in "
           "core/brain/task_coordinator_tail.py calls "
           "task_correction.handle_mid_task_utterance against the "
           "coordinator's live task (new live_task() accessor) and "
           "re-plans the remaining steps by verbatim substitution "
           "(persisted to the ledger at once); it is wired into "
           "handle_typed_turn and into the three mic-loop brain "
           "turns (cloud_text_turn, local_client_mic, "
           "lite_client_session) via the live-coordinator holder "
           "run_task notes/clears. Voice-path tests in "
           "tests/test_load_bearing_wiring.py.",
       deadline="before Phase 16 merges",
       owner="Wave 3 load-bearing fix-up"),
    _e("10e-inspect-lessons", "10e", "Inspect learned workflows by "
       "voice", "WIRED", tools=["list_lessons"],
       ref="AUDIT gap 15, wired by the Wave 3 load-bearing fix-up "
           "(2026-12-05): core/lesson_tools.py registers "
           "list_lessons (T0, read) on PlaybookStore.list_lessons. "
           "Voice-path tests in tests/test_load_bearing_wiring.py.",
       deadline="before Phase 16 merges",
       owner="Wave 3 load-bearing fix-up"),
    _e("10e-forget-lesson", "10e", "Forget a lesson by voice",
       "WIRED", tools=["forget_lesson"],
       ref="AUDIT gap 16, wired by the Wave 3 load-bearing fix-up "
           "(2026-12-05): core/lesson_tools.py registers "
           "forget_lesson (T2, confirm-gated) on "
           "PlaybookStore.forget_lesson. Voice-path tests in "
           "tests/test_load_bearing_wiring.py.",
       deadline="before Phase 16 merges",
       owner="Wave 3 load-bearing fix-up"),
    _e("10e-semantic-search", "10e", "Semantic search + embedder "
       "provisioning by voice", "WIRED",
       tools=["semantic_search_knowledge", "search_documents",
              "embed_knowledge", "knowledge_embedding_status"],
       ref="AUDIT (a) 10e"),
    _e("10f-game-proof", "10f", "Game proof playtest by voice",
       "WIRED", tools=["play_game"],
       ref="AUDIT (a) 10f: driver runs turns through live_chain()"),
    _e("10f-non-game-chains", "10f", "Fusion / video / DAW / "
       "migration proof chains voice-invokable", "UNVERIFIED",
       ref="AUDIT (a) 10f",
       question="No play_game-style entry exists for any of the "
                "four chains; the chains are test-only "
                "(tests/test_proof10f_*.py driving live_chain()). "
                "Component tools are all registered, so a spoken "
                "request could in principle reach them via the "
                "general goal planner -- but no proof chain has "
                "ever been driven that way. Is the general planner "
                "the intended voice path, or does each chain need "
                "a production entry?"),
    _e("10g-speed", "10g", "Faster turn / screen-read / startup "
       "(infrastructure)", "WIRED",
       evidence=["core/funnel/tools_registry_core.py:register_lazy"],
       ref="AUDIT (a) 10g: fixes in the app, not a new voice "
           "surface (commit 3568eca); applies to already-"
           "registered tools"),
    # -- Phase 11 (BYOK) --
    _e("11-switch-provider", "11", "Switch provider by voice with "
       "confirm", "WIRED", tools=["app_settings"],
       ref="AUDIT (a) Phase 11: handler routes live-voice set "
           "through settings_voice.route_voice_settings_request; "
           "cloud_provider branch in core/settings_voice.py. "
           "Caveat (not a fail): the app_settings description's "
           "enumerated setting list still names only theme/orb/"
           "voices/language/toggles -- cloud_provider is absent "
           "from the description text"),
    _e("11-fallback", "11", "Fallback to Gemini/local on missing/"
       "invalid/quota-out key", "WIRED",
       evidence=["core/config.py:provider_can_serve"],
       ref="AUDIT (a) Phase 11: dispatch-level behaviour "
           "(provider_can_serve, single key resolver, fallback "
           "matrix in the cloud session path)"),
    _e("11-spend-meter", "11", "Spend-cap hard stop + usage meter "
       "queryable by voice", "UNVERIFIED",
       ref="AUDIT (a) Phase 11",
       question="Cap is enforced internally (_record_spend_cap, "
                "core/voice/cloud_text_helpers.py:437), but no "
                "registered tool reports provider spend or the cap, "
                "and no cap setting is in the app_settings "
                "allowlist. Does the plan promise a voice meter / "
                "cap query, or is enforcement-only the intended "
                "scope?"),
    _e("11-key-entry", "11", "Key entry / key self-test by voice",
       "EXEMPT", reason="GUI-only",
       ref="phase11-plan.md section 6b/6c: 'No key is ever asked "
           "for by voice'; key test is a one-tap Advanced-card "
           "button"),
    # -- Phase 12 (real-time gap) --
    _e("12-reflex-entry", "12", "Reflex loop reacts in ms -- "
       "\"Play Dino\", loop arms, jumps, stop word halts it",
       "WIRED", tools=["reflex_game"],
       ref="AUDIT gap 17, wired by the Wave 3 load-bearing fix-up "
           "(2026-12-05): core/skills_games.py reflex_game (start / "
           "stop / status) — slow observe derives the ROI + trigger "
           "strip from the live screen, ReflexSession.start() runs "
           "the guard + pre-flight + capture warm-up, the engine "
           "runs on a worker thread, the stop word halts it within "
           "one iteration. Rule sets from core/desktop/reflex_loop.py "
           "factories (dino_rule_set / clicker_rule_set); no "
           "per-game module. Voice path proved by "
           "tests/test_load_bearing_wiring.py.",
       deadline="before Phase 16 merges",
       owner="Wave 3 load-bearing fix-up"),
    # -- Phase 22 (real-time mastery, Wave 3, 2026-12-06) --
    _e("22-mastery", "22", "Real-time mastery: practise an opponent "
       "(watch-only, moveset table), review a round and rewrite "
       "the reflex rules between rounds, read the attempt ledger "
       "and the distribution report, show/forget moveset tables",
       "WIRED", tools=["mastery_practice", "mastery_review",
                       "mastery_ledger", "mastery_report",
                       "mastery_table"],
       ref="Phase 22 (2026-12-06): core/phase22_tools.py — the "
           "moveset table is a record type in the playbook store, "
           "the attempt ledger is the live_latency recorder "
           "extension, the review cycle is a live_chain turn, "
           "the distribution report is a summary() extension. "
           "Voice path proved by tests/test_phase22_mastery.py "
           "and tests/test_phase22_proof.py.",
       deadline="before Wave 3 closes",
       owner="Wave 3 Phase 22 builder"),
    _e("12-reflex-timing-report", "12", "Per-iteration latency "
       "ring p50/p95 + run report by voice", "WIRED",
       tools=["mastery_report"],
       ref="AUDIT gap 18: closed by Phase 22 (2026-12-06) — "
           "mastery_report surfaces the timing ring (p50/p95/p99 "
           "+ worst + count-over per stage and reaction) and the "
           "fit table; mastery_ledger surfaces the per-tell "
           "attempt ledger. core/phase22_tools.py.",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    # -- Phase 13 (four proofs; plan promises no new tools) --
    _e("13-p1-research", "13", "P1 Deep research + write-up "
       "(citation ledger)", "KNOWN-GAP",
       ref="AUDIT gap 19: step tools ARE registered, but the "
           "proof's glue -- citation ledger (new_research_ledger, "
           "add_source, add_claim, validate_ledger in "
           "core/brain/proof_chains.py) -- has no production "
           "caller; only importer is tests/test_phase13_proofs.py. "
           "No live_chain profile exists in production; the plan "
           "requires [Sn] markers generated from the ledger, never "
           "hand-typed by the brain -- the brain has no voice path "
           "to that ledger",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("13-p2-spreadsheet", "13", "P2 Real spreadsheet work "
       "(workbook write + verify)", "KNOWN-GAP",
       ref="AUDIT gap 20: csv_preview/csv_query/csv_column_stats "
           "registered, but no tool can write a workbook: "
           "write_workbook/verify_workbook/expected_values exist "
           "only in core/brain/proof_chains.py, called only by its "
           "tests. write_file writes text only. Plan section 2d "
           "says 'no registry tool for spreadsheets is needed' "
           "because 'the builder calls it directly' -- no builder "
           "exists in production",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("13-p3-bugfix", "13", "P3 Fix a real bug (reproduce-first / "
       "minimality / neighbour gates)", "KNOWN-GAP",
       ref="AUDIT gap 21: step tools registered, but the proof's "
           "gates -- reproduce-first (parse_test_failure), "
           "minimality (check_minimal_diff), neighbour-suite "
           "(compare_failure_sets) in core/brain/proof_chains.py "
           "-- have no production caller and no live_chain "
           "profile. The brain could improvise the steps, but "
           "nothing enforces the proof's gates by voice",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("13-p4-booking", "13", "P4 Booking/shopping through payment "
       "(confirmation trail + chain money gates)", "KNOWN-GAP",
       ref="AUDIT gap 22: step tools registered, but the "
           "confirmation trail (new_booking_trail, record_confirm, "
           "amounts_agree, render_booking_trail) and chain-level "
           "money gates exist only in core/brain/proof_chains.py, "
           "called only by its tests. No purchase tool exists by "
           "design (plan section 4a; payment step is the user's "
           "hands) -- that is NOT the gap; the gap is the trail + "
           "gates having no voice entry",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    # -- Phase 14 (everyday essentials) --
    _e("14a-email-read", "14a", "Email read", "WIRED",
       tools=["get_unread_email", "search_email",
              "get_email_triage", "snooze_email",
              "download_email_attachment"],
       ref="AUDIT (a) 14a"),
    _e("14a-email-reply", "14a", "Reply by voice (+ draft)",
       "WIRED", tools=["send_email", "save_email_draft"],
       ref="AUDIT (a) 14a"),
    _e("14a-casa-routed", "14a", "CASA route-D question",
       "UNVERIFIED", ref="AUDIT (a) 14a",
       question="Plan requires the route-D question asked in "
                "writing, answer recorded verbatim or marked "
                "still-owed with ticket/assessor named. Recorded "
                "only as owed (TOOLS_LOOPHOLES_AUDIT.md:353). Has "
                "the question been asked, and if so where is the "
                "ticket / assessor / answer recorded?"),
    _e("14b-whatsapp-send", "14b", "Real WhatsApp sending", "WIRED",
       tools=["social_send"], ref="AUDIT (a) 14b"),
    _e("14c-call-person", "14c", "Calling a real person "
       "(\"Call mum\")", "WIRED", tools=["phone_link_call"],
       ref="AUDIT gap 23, wired by the Wave 3 load-bearing "
           "fix-up (2026-12-05): phone_link_call registered in "
           "core/phone_link.py:register_all (T3, confirm-gated "
           "every time) over place_phone_link_call; live voice "
           "matcher try_live_phone_link_turn (same module) runs "
           "in the three mic-loop brain turns "
           "(core/voice/cloud_text_turn.py, "
           "core/voice/local_client_mic.py, "
           "core/voice/lite_client_session.py) after "
           "resolve_referent and before the backend — bare "
           "\"call mum\" matches only inside a voice turn "
           "(matches_phone_link_call voice=True), typed \"call "
           "mum\" still falls through to the model (SIP "
           "ambiguity preserved). Voice-path proof: "
           "tests/test_load_bearing_wiring.py "
           "TestPhoneLinkCallVoicePath.",
       deadline="before Phase 16 merges",
       owner="Wave 3 load-bearing fix-up"),
    _e("14d1-briefing", "14d", "On-demand briefing", "WIRED",
       tools=["get_morning_briefing"],
       ref="AUDIT (a) 14d-1: DAILY_JOB_SURFACES = (gmail, calendar, "
           "files, browser)"),
    _e("14d2-meeting-warnings", "14d", "Meeting warnings", "WIRED",
       evidence=["core/morning_briefing.py:check_meeting_warnings",
                 "gui/window_memory_routines.py:"
                 "_check_meeting_warnings"],
       ref="AUDIT (a) 14d-2: live QTimer (60 s beat) -> "
           "_check_meeting_warnings -> check_meeting_warnings"),
    _e("14d3-proactive-fire", "14d", "Proactive morning fire "
       "(speak at 07:30 when present)", "UNVERIFIED",
       ref="AUDIT (a) 14d-3",
       question="fire_morning_briefing "
                "(core/morning_briefing.py:654 -- claim-then-speak, "
                "spam ceiling, quiet hours, store-when-absent) has "
                "no production caller. The briefing DOES fire live, "
                "but through a different path: minute timer -> "
                "_check_briefing -> _play_briefing -> "
                "scheduled_agents.run_digest, which has no "
                "quiet-hours check and no spam-ceiling check. Is "
                "the live digest path the intended fire path (and "
                "its guarantees therefore owed there), or must "
                "fire_morning_briefing be wired in? Open question "
                "D-A66 (presence gate needs idle-probe True) also "
                "stands."),
    _e("14e-continuous", "14e", "Continuous conversation "
       "(barge-in, no wake word per turn)", "WIRED",
       evidence=["core/brain/turn_machine_state.py:machine_for",
                 "core/brain/turn_machine_state.py:gate_for"],
       ref="AUDIT (a) 14e: turn machine wired into the live mic "
           "loop, not as a tool (correct shape). Caveats (not "
           "wiring gaps): barge-in veto never fires at the default "
           "machine base (D-A57); compaction dormant while the gate "
           "is off (D-A59). Field check still owed"),
    _e("14f-undo", "14f", "Undo (\"Undo that\")", "KNOWN-GAP",
       ref="AUDIT gap 24: tools ARE registered "
           "(undo_last_change/undo_status/undo_cannot_list) and the "
           "funnel undo hook IS live in dispatch -- but the shared "
           "undo store is configured only on first Doctor-page "
           "visit (sole production caller of configure_undo is "
           "gui/doctor_page.py:663). A voice-only session that "
           "never opens Doctor has no store; the hook's own comment "
           "concedes 'a missing undo store means the send proceeds "
           "unrecorded, as today', and undo_status then answers "
           "'no undo store configured'. The gap is the store "
           "wiring, not the tools -- so no tools are listed here "
           "(listing them would trip the flip-signal test while "
           "the gap stands); the fix-up wires the store at startup "
           "and flips this entry to WIRED with the three tools.",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    # -- Phase 15 (audited on branch wave3-phase15-five, snapshot
    #    fa420b1; merged into build-code-gaps via the Phase 15
    #    fix-up head 473ee9f -- 15.1/15.2/15.3/15.4-find flipped to
    #    WIRED below; 15.5 boot wired but its voice entry is
    #    owner-parked (see that entry); tier2-captions and
    #    delete-photo-index still KNOWN-GAP) --
    _e("15.1-away-jobs", "15.1", "Create away job by voice, run, "
       "report spoken + saved", "WIRED", tools=["scheduled_agents"],
       ref="AUDIT (a) 15.1 + Phase 15 fix-up head 473ee9f: "
           "create_away_job/away_report are actions on the "
           "existing scheduled_agents tool; voice-path tests in "
           "tests/test_phase15_away.py. Caveat carried: "
           "away_resume_gate has no production caller -- only "
           "tests and a comment; not consulted inside _run_away_job"),
    _e("15.1-missed-job", "15.1", "Job scheduled 03:00, PC off, "
       "next start reports missed + run-late-or-skip", "UNVERIFIED",
       ref="AUDIT (a) 15.1 Proof D (branch snapshot)",
       question="Missed jobs surface via scheduled_agents action "
                "status reading the missed log, and "
                "away_report_speech has a 'missed' branch, but "
                "away_missed_report has no production caller, and "
                "the spoken status wording (reason plus a "
                "run-late-or-skip offer) was not verified. Applies "
                "once the Phase 15 merge lands; on 1529704 the "
                "away-job surface itself is not yet merged."),
    _e("15.2-fix-pc", "15.2", "\"WiFi isn't working\" / crashing "
       "app / disk full / admin-only human step / came-back "
       "diagnose-only", "WIRED", tools=["fix_pc"],
       ref="AUDIT (a) 15.2 + Phase 15 fix-up head 473ee9f: tool "
           "fix_pc (core/pc_fixer.py) registered, confirm-gated; "
           "voice-path tests in tests/test_phase15_pcfixer.py."),
    _e("15.3-summaries", "15.3", "Meeting-recording / YouTube "
       "summaries by voice (incl. honest no-captions refusal, "
       "offline extractive path)", "WIRED",
       tools=["summarise_meeting_recording",
              "summarise_youtube_video"],
       ref="AUDIT (a) 15.3 + Phase 15 fix-up head 473ee9f: both "
           "tools registered; voice-path tests in "
           "tests/test_phase15_summary.py."),
    _e("15.4-find", "15.4", "Find photo / invoice by voice "
       "(\"photo from dad's birthday\", \"invoice from last March\")",
       "WIRED", tools=["ask_about_file", "index_photos"],
       ref="AUDIT (a) 15.4 + Phase 15 fix-up head 473ee9f: "
           "photo-evidence legs landed in core/file_qa.py; "
           "index_photos registered as a funnel tool (audit-2 "
           "finding fixed -- a voice way to build the index now "
           "exists, not just search a pre-built one). Voice-path "
           "tests in tests/test_phase15_find.py (incl. "
           "TestVoiceIndexPhotos)."),
    _e("15.4-tier2-captions", "15.4", "Tier 2: find photo by "
       "caption word (\"cake\")", "KNOWN-GAP",
       ref="AUDIT gap 38: by design sequenced with Phase 17. "
           "photo_captions table reserved EMPTY; no captioner, no "
           "image embedder, no cloud call built here. Triage "
           "decides WIRED (Phase 17) vs EXEMPT.",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("15.4-delete-photo-index", "15.4", "Delete photo index "
       "whole on voice confirm", "KNOWN-GAP",
       ref="AUDIT gap 39: forget_photos exists as library "
           "(core/file_qa.py:663 on the branch) but has zero "
           "callers outside file_qa.py and no funnel tool. "
           "forget_documents (the registered tool) touches only "
           "the text/document store, not the photo rows. No tool "
           "name is invented here; the fix-up names the voice "
           "entry.",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("15.5-second-person", "15.5", "Second person in the house "
       "(enrol, separation, switch discipline, sharing, removal)",
       "KNOWN-GAP",
       ref="AUDIT gaps 40-44 + Phase 15 fix-up head 473ee9f: boot "
           "wiring landed (main.py calls "
           "profiles.apply_active_profile(); grep test for bare "
           "DATA_DIR/DB_PATH on the live path passes), but there "
           "is still NO voice entry -- no register_all, no funnel "
           "tool for enrol/switch; a second profile is reachable "
           "only by hand-editing active.json. Voice entry is "
           "owner-parked with the other wiring gaps (decision "
           "2026-12-05 19:41 IST).",
       deadline="parked until all building done, one pass",
       owner="Wave 3 coordinator"),
    # -- Phase 18 (trust & safety) --
    _e("18-1-privacy-ledger", "18§1", "Privacy ledger (\"What left "
       "my machine?\")", "WIRED", tools=["get_activity_log"],
       ref="AUDIT (a) 18 section 1"),
    _e("18-2-provenance", "18§2", "Provenance rule (observed "
       "content is DATA)", "WIRED",
       evidence=["core/speech_guard.py:guard_spoken_text"],
       ref="AUDIT (a) 18 section 2: behaviour on the live path "
           "(guard_spoken_text in live speech paths, planner "
           "screen, voice-confirm gate). No tool promised; the "
           "turn itself is the path"),
    _e("18-3-risk-ladder", "18§3", "Risk ladder", "WIRED",
       evidence=["core/funnel/tool_classification.py:classify_call"],
       ref="AUDIT (a) 18 section 3: behaviour in the funnel (tier "
           "table + confirm summaries scaling with tier + hearing "
           "flag in the live turn path). Every voice tool call "
           "passes through it"),
    _e("18-4a-cap-enforce", "18§4a", "Spend-cap enforcement (hard "
       "stop)", "WIRED",
       evidence=["core/voice/cloud_text_helpers.py:"
                 "_cost_preflight_or_raise"],
       ref="AUDIT (a) 18 section 4a: cap preflight runs on every "
           "billable cloud turn; cap refusal records a spend-cap "
           "chain entry"),
    _e("18-4a-set-cap", "18§4a", "Set cap by voice (\"Set my OpenAI "
       "cap to ten dollars\")", "KNOWN-GAP",
       ref="AUDIT gap 25: no voice route. Cap fields are config "
           "only (<provider>_monthly_cap_usd, "
           "core/config_spec.py:259-279, Settings -> Advanced GUI "
           "only). settings_voice.py has no cap key; Phase 18 "
           "build record lists it as still owed",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("18-4a-meter", "18§4a", "Meter read-back by voice",
       "KNOWN-GAP",
       ref="AUDIT gap 26: no voice route. Meter is GUI-only "
           "(gui/window_cost.py:68, gui/window_today.py:310)",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("18-4b-smart-routing", "18§4b", "Smart routing (cheap vs "
       "strong, choice shown)", "KNOWN-GAP",
       ref="AUDIT gap 27: route_choice "
           "(core/voice/cloud_text_helpers.py:826) and "
           "routing_difficulty "
           "(core/brain/task_coordinator_classify.py) have no "
           "production callers -- only definitions, tests, and a "
           "comment claiming the parameterized session appends the "
           "line. The build record's claim that \"the session's "
           "model selection calls route_choice()\" does not hold "
           "in this tree",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("18-4c-key-hygiene", "18§4c", "Key hygiene (one path, "
       "keyring only, endpoint allowlist)", "WIRED",
       evidence=["core/google_services_token.py:"
                 "_token_keyring_username"],
       ref="AUDIT (a) 18 section 4c: behaviour in the live request "
           "path (keyring-first token store, key-endpoint "
           "allowlist)"),
    _e("18-4c-key-test", "18§4c", "Key test by voice (\"Test my "
       "OpenAI key\")", "KNOWN-GAP",
       ref="AUDIT gap 28: test_provider_key "
           "(core/voice/cloud_text_helpers.py) called only from "
           "GUI (gui/window_brain_cloud.py:529, "
           "gui/window_settings_advbrain.py:534). No voice route; "
           "build record lists it as owed",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("18-4c-key-delete", "18§4c/§4d", "Key delete by voice "
       "(\"Delete my OpenAI key\")", "KNOWN-GAP",
       ref="AUDIT gap 29: delete_api_key (core/config.py) has no "
           "callers at all in core/ or gui/ (not even GUI). Build "
           "record: delete voice tool needs owner approval as a "
           "census change (+1, T3)",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("18-4d-deletion", "18§4d+§5d", "Verified deletion / token "
       "hygiene (mechanism)", "WIRED",
       evidence=["core/audit.py:scan_logs_for_secrets"],
       ref="AUDIT (a) 18 section 4d/5d: verified five-step delete "
           "(core/google_services_token.py, core/gemini_oauth.py), "
           "keyring store + migration, self-scan, Doctor "
           "token-store lines. GUI Disconnect button calls "
           "google_signin.disconnect_all()"),
    _e("18-4d-disconnect", "18§4d/§5d", "Voice \"Disconnect Google\"",
       "KNOWN-GAP",
       ref="AUDIT gap 30: no voice route -- build record states it "
           "explicitly: \"No voice 'Disconnect Google' tool "
           "exists... the voice route is OWED, not invented here\". "
           "Plan section 10e promises it as a voice proof",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("18-4e-provider-errors", "18§4e", "Provider errors "
       "(plain-language + self-test verdict spoken)", "WIRED",
       evidence=["core/voice/cloud_text_helpers.py:"
                 "translate_provider_error"],
       ref="AUDIT (a) 18 section 4e: translate_provider_error "
           "called in the live turn path. The spoken verdict is "
           "the self-test's sentence; the test trigger by voice "
           "is the GAP row 18-4c-key-test above"),
    _e("18-4f-privacy-screen", "18§4f", "Provider-privacy screen "
       "(\"compare the providers\")", "KNOWN-GAP",
       ref="AUDIT gap 31: provider_privacy_rows "
           "(core/privacy_copy.py) has no callers in core/ or "
           "gui/. Rows exist; no Settings screen renders them and "
           "no voice read exists. Build record confirms the "
           "rendering is still owed",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("18-5a-checklist", "18§5a", "Verification as a finite "
       "checklist", "EXEMPT", reason="doc-only",
       ref="AUDIT (a) 18 section 5a: docs/google-verification/"
           "console-checklist.md exists (project vyuk-515320); "
           "COMMERCIAL_PHASE0.md carries the verification record"),
    _e("18-5b-oauth-fallback", "18§5b", "Single OAuth client SPOF "
       "(tiered fallback)", "WIRED",
       evidence=["core/brain/brain_session_core.py:"
                 "quota_fallback_message"],
       ref="AUDIT (a) 18 section 5b: behaviour in the live "
           "session (tiered fallback, mid-session quota fallback)"),
    _e("18-5c-quota-protocol", "18§5c", "Quota attribution "
       "protocol", "EXEMPT", reason="doc-only",
       ref="AUDIT (a) 18 section 5c: design-only per plan (\"do not "
           "run it\"); protocol recorded in COMMERCIAL_PHASE0.md "
           "(commit eec8a5a)"),
    _e("18-5e-no-account-recovery", "18§5e", "No-account recovery "
       "(\"your data is a folder\")", "WIRED", tools=["my_data"],
       ref="AUDIT (a) 18 section 5e: export/import actions, T2 "
           "confirm-gated"),
    _e("18-6a-installer-onboarding", "18§6a", "Slim installer + "
       "4-step onboarding + guided first task", "EXEMPT",
       reason="doc-only",
       ref="AUDIT (a) 18 section 6a: GUI/product flow by the "
           "plan's own design. Verified present: FIRST_RUN_STAGES "
           "is 4 stages (gui/firstrun_g.py:178); guided first task "
           "sends via _send_home_command. Slim installer rebuild "
           "itself was owner-deferred"),
    _e("18-6b-diagnostics", "18§6b", "Diagnostics (\"Send "
       "diagnostics\") + update safety", "WIRED",
       tools=["diagnostics_preview"],
       ref="AUDIT (a) 18 section 6b: 'Send diagnostics' button "
           "live on Doctor page; diagnostics_preview is a "
           "redacted-first preview (no send in the tool by "
           "design). Rollback mechanism pre-existed"),
    _e("18-6b-crash-dialog", "18§6b", "I1 crash dialog (\"VYUK "
       "crashed last time...\")", "KNOWN-GAP",
       ref="AUDIT gap 32: no dialog exists anywhere. Build record: "
           "\"assessed, NOT wired (recorded as owed)\" -- needs an "
           "owner decision on whether a startup dialog appears at "
           "all. Triage decides WIRED vs EXEMPT/owner-decision",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("18-6c-measure-machine", "18§6c", "Measure the machine, fit "
       "the app", "EXEMPT", reason="doc-only",
       ref="AUDIT (a) 18 section 6c: GUI display by plan design. "
           "Verified present: machine profile measured at "
           "onboarding (gui/onboarding.py:479) and shown in the "
           "Doctor hero"),
    # -- Phase 19 (survival / docs / file flow) --
    _e("19-1-bus-factor", "19-1", "Maintainer bottleneck (bus "
       "factor)", "EXEMPT", reason="doc-only",
       ref="AUDIT (a) 19-1: CONTRIBUTING.md, SURVIVABILITY.md, "
           "docs/CODE_HEALTH.md, ARCHITECTURE.md -- all exist at "
           "plan-named paths, committed in e331b8d. Plan section "
           "1e: voice proof does not apply"),
    _e("19-2-variety-matrix", "19-2", "Real-world variety matrix",
       "EXEMPT", reason="doc-only",
       ref="AUDIT (a) 19-2: docs/FIELD_CHECK_MATRIX.md exists at "
           "the plan-named path, committed in e331b8d"),
    _e("19-3-voice-setup", "19-3", "Voice-first setup (no-mouse "
       "onboarding)", "KNOWN-GAP",
       ref="AUDIT gap 33: core/setup_voice.py (spoken_form, "
           "parse_setup_answer, next_stage, resume_stage) has zero "
           "production callers -- no import from "
           "gui/onboarding_flow.py, gui/onboarding.py, "
           "gui/firstrun_g.py, or anywhere in core/ or gui/. Stage "
           "machine exists, but the spoken-form layer that would "
           "drive it by voice is library + tests only",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("19-4-disclosure", "19-4", "AI disclosure (every call/"
       "message)", "WIRED",
       evidence=["core/privacy_copy.py:AI_DISCLOSURE_VOICE_FMT"],
       ref="AUDIT (a) 19-4: behaviour enforced at the live seams "
           "(SIP agent say-point, message prepare/verify, Phone "
           "Link confirm dialog + log field). One constant. "
           "Caveat: the Phone Link proof rides 14c's voice path, "
           "itself KNOWN-GAP"),
    _e("19-5-guardrails", "19-5", "Abuse guardrails", "WIRED",
       evidence=["core/abuse_guard.py:check_outbound",
                 "core/abuse_guard.py:check_impersonation"],
       ref="AUDIT (a) 19-5: behaviour in the live send/call paths; "
           "counters restart-surviving"),
    _e("19-6-coach", "19-6", "Discoverability coach (\"What can I "
       "say?\")", "KNOWN-GAP",
       ref="AUDIT gap 34: core/coach.py (suggest, "
           "speak_suggestions, answer_how_do_i, follow_on, 30 "
           "curated tasks) has zero production callers and no "
           "funnel tool. Plan section 6c D1 requires \"What can I "
           "say?\" / \"How do I...?\" as first-class voice commands "
           "-- no voice route exists",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("19-7-feedback-voice", "19-7", "Feedback loop -- voice "
       "entry (\"Report a problem\" / \"That was wrong\" / \"I have "
       "an idea\")", "KNOWN-GAP",
       ref="AUDIT gap 35: no voice route. feedback_report.py "
           "called only from GUI (gui/window_trust.py:539, "
           "gui/doctor_page.py:1996). \"That was wrong\" classifies "
           "as a mid-task correction (core/brain/task_correction."
           "py:80) -- which itself has no caller (see 10e "
           "correction)",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("19-7-feedback-docs", "19-7", "Feedback loop -- owner-side "
       "intake docs", "EXEMPT", reason="doc-only",
       ref="AUDIT (a) 19-7: docs/FEEDBACK_TRIAGE.md + .github/"
           "ISSUE_TEMPLATE/feedback.md exist at plan-named paths, "
           "committed in e331b8d"),
    _e("19-8-legal", "19-8", "Legal (DPDP + GDPR, liability, "
       "policy vs reality)", "EXEMPT", reason="doc-only",
       ref="AUDIT (a) 19-8: docs/LEGAL_GAPS.md exists at the "
           "plan-named path, committed in e331b8d. Plan section "
           "8e: voice proof does not apply"),
    _e("19-9-rollout", "19-9", "Staged rollout + pull-back",
       "WIRED",
       evidence=["core/health/updater_policy.py:rollout_eligible"],
       ref="AUDIT (a) 19-9: behaviour in the live update path "
           "(eligibility enforced in core/health/updater_check.py:"
           "88-113 via updater_policy -- cohorts, rollout_pct, "
           "revoked_versions, install-id hash); feed contract in "
           "docs/update-feed/README.md"),
    _e("19-9-early-optin", "19-9", "Early opt-in by voice (\"Join "
       "the early updates\")", "KNOWN-GAP",
       ref="AUDIT gap 36: set_cohort_opt_in "
           "(core/health/updater_policy.py:72) has zero callers in "
           "core/ or gui/ -- not even a GUI switch. No funnel tool",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("19-10-privacy-flip", "19-10", "Privacy flip (denylist -> "
       "allowlist)", "WIRED",
       evidence=["core/capture_guard.py:purpose_allows"],
       ref="AUDIT (a) 19-10: behaviour in the guard every capture "
           "passes through (two-ring guard in core/capture_guard.py)"),
    _e("19-11-intake", "19-11", "File intake (drag-drop / Send-to "
       "/ phone upload + spoken acknowledgement)", "WIRED",
       evidence=["gui/window_shell_frame.py:_accept_handed_files"],
       ref="AUDIT (a) 19-11: live GUI/companion paths (gesture by "
           "the plan's own design, section 11h)"),
    _e("19-11-handed-files-voice", "19-11", "Voice use of handed "
       "files (\"Summarise this\" / \"forget that file\")",
       "KNOWN-GAP",
       ref="AUDIT gap 37: the current-file context is never "
           "consulted by the voice question path. ask_about_file "
           "-> answer_file_question -> collect_file_evidence with "
           "default roots = indexed folders only "
           "(core/file_qa.py:343). No production caller passes "
           "current_files() as roots; no brain/session code reads "
           "current_files(). A dropped file is acknowledged but "
           "'summarise this' answers from the index, not the "
           "dropped file. clear_current_files has no voice caller",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("19-11-image-held", "19-11", "Image HELD refusal "
       "(pre-Phase 17)", "WIRED",
       evidence=["core/file_qa.py:describe_current_files"],
       ref="AUDIT (a) 19-11: behaviour as the plan specifies for "
           "pre-Phase 17 (honest HELD refusal for images). OCR "
           "deliberately not built here (Phase 17's job)"),
    # -- Phases 16, 17, 20, 21, 22 (queued, not built) --
    #    EXEMPT/deferred: nothing here exists in the tree yet, so
    #    there is nothing to wire-check. When a phase's build
    #    lands, its entries flip to WIRED (or stay EXEMPT on an
    #    owner decision) and its new tools must be named in the
    #    entry, or the coverage test fails the merge.
    _e("16a-smart-home", "16a", "Smart home control", "WIRED",
       tools=["home_list", "home_state", "home_control"],
       ref="Phase 16 (16a) BUILT on branch wave3-phase16-six: the "
           "dormant hub client woken through the HM-1 gate with "
           "three funnel tools (core/homeassistant.py); home_control "
           "is T2, bound to home_devices, verified by read-back. "
           "R-16-1 default: lights/switches only, climate refuses "
           "honestly (no set_temperature in the gate); locks/doors/"
           "cameras refuse as out of scope. Voice-path tests in "
           "tests/test_phase16_smart_home.py (real client, canned "
           "transport — the real gate runs). Flipped to WIRED at the Phase 16 merge (2026-12-05): the four load-bearing gaps are WIRED on this tree, so test_phase16_trigger passes."),
    _e("16b-watching", "16b", "Watching and alerting", "WIRED",
       tools=["watch"],
       ref="Phase 16 (16b) BUILT on branch wave3-phase16-six: "
           "watch store data/watches.json; one alert per episode, "
           "re-arm on clear or after one quiet hour for a file/page "
           "that keeps changing; quiet hours 22:00-08:00 held for "
           "the morning digest; web kinds on the slow 15-minute "
           "poll, at most one check per tick; reply watches ledgered "
           "on creation + firing; WhatsApp reply watches register "
           "as waiting_on_phase14 and evaluate nothing. Voice-path "
           "tests in tests/test_phase16_watches.py (29 tests: file "
           "episode, price episode, page change, reply email, "
           "quiet-hours hold + digest, mute, cannot-evaluate, "
           "web stagger, engine hook). Flipped to WIRED at the Phase 16 merge (2026-12-05): the four load-bearing gaps are WIRED on this tree, so test_phase16_trigger passes."),
    _e("16c-perfect-memory", "16c", "Perfect memory of digital "
       "life", "WIRED",
       tools=["ask_timeline", "forget_timeline_day",
              "timeline_recording"],
       ref="Phase 16 (16c) BUILT on branch wave3-phase16-six: "
           "timeline store data/timeline.jsonl (90-day retention, "
           "daily compaction) + app-session recorder (foreground "
           "tick stream, app NAME only, 20-min idle boundary, "
           "60 s floor) in core/senses_log.py; meeting stops "
           "write title + duration only; by-date query merges "
           "timeline rows + senses log + disk index by mtime "
           "(search_files_by_mtime in core/disk_index.py, the "
           "shared Phase 15 seam) + ledger. R-16-3 default: "
           "opt-in, recorder does not start until the owner says "
           "yes (asked once, remembered); until then the query "
           "ships over watcher events + meetings + ledger only "
           "and says what it cannot see. Never keystrokes, "
           "window titles, clipboard, or file contents; "
           "local-only; opt-in change ledgered in the audit "
           "chain. Voice-path tests in "
           "tests/test_phase16_timeline.py (24 tests). Flipped to WIRED at the Phase 16 merge (2026-12-05): the four load-bearing gaps are WIRED on this tree, so test_phase16_trigger passes."),
    _e("16d-live-translation", "16d", "Live translation in "
       "meetings", "WIRED",
       tools=["translate_meeting"],
       ref="Phase 16 (16d) BUILT on branch wave3-phase16-six: "
           "15 s chunks in translation mode (60 s default "
           "untouched), per-segment translated field on "
           "LiveTranscript, live translate call site via "
           "audio_localise._translate_segments (Gemini), spoken "
           "translation opt-in and system-audio track only, "
           "stop-time re-translate fills gaps only, bilingual "
           "transcript file. Voice-path tests in "
           "tests/test_phase16_translation.py (live loop with fake "
           "transcribe/translate/speak, Q&A recency + bilingual "
           "lines, offline honesty, stop-time fill). Flipped to WIRED at the Phase 16 merge (2026-12-05): the four load-bearing gaps are WIRED on this tree, so test_phase16_trigger passes."),
    _e("16e-pc-phone-one", "16e", "PC and phone as one", "WIRED",
       tools=["find_my_phone", "ring_my_phone",
              "phone_notifications", "notify_my_phone"],
       ref="Phase 16 (16e) BUILT on branch wave3-phase16-six: "
           "companion tokens carry last_seen (core/companion.py, "
           "refreshed on every authenticated request) + POST "
           "/api/notify and the banner on the phone page (rides "
           "the /api/status poll, expires after 5 min, tap to "
           "dismiss); Phone Link driver gains open_notifications "
           "/ read_notifications (core/phone_link.py, UIA tree "
           "parse — card pass + line-run fallback, best-effort, "
           "field check corrects the names) + a 60 s watcher "
           "poll that surfaces sender + app only, never the body. "
           "R-16-7: the owner's number is asked once and "
           "remembered as a fact; ring confirms every time (one "
           "confirm — the funnel's T2 gate, passed through). "
           "R-16-4: bodies withheld until an explicit read. No "
           "GPS/live location anywhere; the Find My handoff "
           "(Google, or Apple when the paired phone's name says "
           "iPhone) opens in the real browser on a second turn. "
           "R-16-DEP-4 inherited: the Phase 8 GUI call path is "
           "still UNVERIFIED on real Windows (14c still "
           "KNOWN-GAP) — every function refuses honestly when "
           "the driver cannot prove the state. Voice-path tests "
           "in tests/test_phase16_phone.py (30 tests). Flipped to WIRED at the Phase 16 merge (2026-12-05): the four load-bearing gaps are WIRED on this tree, so test_phase16_trigger passes."),
    _e("16f-backups", "16f", "Backups and protection", "WIRED",
       tools=["backup_run_status", "backup_loss_check",
              "restore_deleted_file"],
       ref="Phase 16 (16f) BUILT on branch wave3-phase16-six: "
           "coverage list (playbooks/routines/timeline/watches/"
           "index/senses/schedule) in core/backup.py, voice status "
           "+ loss check, Recycle Bin restore; voice restore is "
           "the existing my_data import (no duplicate tool). "
           "Voice-path tests in tests/test_phase16_backups.py. "
           "Flipped to WIRED at the Phase 16 merge (2026-12-05): the four load-bearing gaps are WIRED on this tree, so test_phase16_trigger passes."),
    _e("17.1-seeing", "17.1", "Seeing like a human (charts/"
       "diagrams/photos/handwriting -- meaning, not just text)",
       "WIRED", tools=["vision_status", "vision_download"],
       ref="Phase 17.1 BUILT on branch wave3-phase17-mastery: describe seam + grounding, cloud rung, Qwen3/Granite provisioner (R-17.1 option A). Flipped to WIRED at the Phase 17.3 merge (2026-12-05): both tools registered in core/phase17_tools.py::register_all, dispatch-proven by the gate."),
    _e("17.2-new-app", "17.2", "Driving a brand-new app never "
       "seen", "WIRED", tools=["explore_app"],
       ref="Phase 17.2 BUILT on branch wave3-phase17-mastery: explore + map, vision fallback for custom-drawn UIs, map remembered via 10e playbook. Flipped to WIRED at the Phase 17.3 merge (2026-12-05): explore_app registered in core/phase17_tools.py::register_all, dispatch-proven by the gate."),
    _e("17.3-taste", "17.3", "Taste and judgment", "WIRED",
       tools=["ask_preference", "preference_status"],
       ref="Phase 17.3 BUILT on branch wave3-phase17-taste: D1-D5 taste loop on the 10e correction hook; ask_preference (T2) + preference_status (T0) registered in core/phase17_tools.py::register_all, dispatch-proven by the gate. Flipped to WIRED at the Phase 17.3 merge (2026-12-05). Known wart B-17-8 (double prompt: executor confirm + handler question) recorded in the build record, fix owed in the post-build pass."),
    _e("17.4-offline-brain", "17.4", "Offline brain as strong as "
       "cloud", "WIRED", tools=["offline_brain_race"],
       ref="Phase 17.4 BUILT on branch wave3-phase17-mastery: M1 race battery + offline_brain_race tool, honest-numbers table. Flipped to WIRED at the Phase 17.3 merge (2026-12-05): offline_brain_race registered in core/phase17_tools.py::register_all, dispatch-proven by the gate."),
    _e("17.5-speed-human", "17.5", "Speed against a skilled human",
       "WIRED", tools=["turn_timings"],
       ref="Phase 17.5 BUILT on branch wave3-phase17-mastery: parallel reads, layout cache, shortcut-first, re-read enforcement, prefetch, turn timings. Flipped to WIRED at the Phase 17.3 merge (2026-12-05): turn_timings registered in core/phase17_tools.py::register_all, dispatch-proven by the gate; shortcut-first/prefetch/parallel/cache are behaviours of existing voice paths (click_anywhere, pick_desktop, goal loop)."),
    _e("20-ffmpeg-audit", "20", "FFmpeg provenance audit (gating "
       "unlock)", "EXEMPT", reason="doc-only",
       ref="phase20-audit.md (~/workspace/VYUK-code-gaps): A-1–A-12 "
           "answered with sources; ruling DRIVE-ONLY throughout "
           "(A-4 lawyer reading not obtained); av wheel flagged to "
           "the owner (libx264/libx265 DLLs bundled)"),
    _e("20-video", "20", "Video cut/trim/merge/captions/export",
       "WIRED", tools=["video_probe", "video_silence_cut",
                       "video_cut_timeline", "video_captions"],
       ref="Phase 20 BUILT on branch wave3-phase20-editing: OTIO + "
           "Resolve drive path, transcript-gap silence cut, "
           "SRT/VTT sidecars (core/creative_subtitle_edit.py + "
           "core/phase20_tools.py::register_all), dispatch-proven "
           "by the gate."),
    _e("20-photo", "20", "Photo crop/resize/rotate/filter/enhance/"
       "retouch", "WIRED", tools=["enhance_photo", "red_eye_fix",
                                  "remove_object", "crop_to_subject",
                                  "straighten_photo"],
       ref="Phase 20 BUILT on branch wave3-phase20-editing: Pillow "
           "ops + EXIF carry + HEIC/RAW refusal + VLM-judged "
           "enhance/crop/straighten (core/skills_photo_edit.py, "
           "core/skills_photo_helpers.py, core/phase20_tools.py::"
           "register_all), dispatch-proven by the gate."),
    _e("20-youtube", "20", "YouTube upload + Studio edits",
       "WIRED", tools=["youtube_upload_status",
                       "upload_youtube_video"],
       ref="Phase 20 BUILT on branch wave3-phase20-editing: "
           "confirm-gated resumable upload with read-back verify + "
           "quota ledger + Studio drive plan (core/youtube_upload.py "
           "+ core/phase20_tools.py::register_all), dispatch-proven "
           "by the gate."),
    _e("21-printing", "21", "Printing and scanning", "WIRED",
       tools=["print_this", "printer_status", "scan_page"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: "
           "print-this referent, printer status with plain-language "
           "nudges, Scan-app chain with OCR read-back "
           "(core/phase21_tools.py::register_all), dispatch-proven "
           "by the gate."),
    _e("21-2fa", "21", "2FA codes (chain-breaker)", "WIRED",
       tools=["read_signin_code"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: per-time "
           "approval, never stored/logged/spoken, via the Phase 16 "
           "Notifications seam (core/phone_link.py "
           "extract_signin_code + core/phase21_tools.py::"
           "register_all), dispatch-proven by the gate."),
    _e("21-collab", "21", "Live collaboration", "WIRED",
       tools=["share_screen", "stop_sharing", "present_file",
              "next_slide", "open_shared_doc", "meeting_question"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: share / "
           "stop / present / next-slide / shared-doc / live-Q&A "
           "over the meeting anchors (core/phase21_tools.py::"
           "register_all), dispatch-proven by the gate."),
    _e("21-capture", "21", "Quick capture (\"note this down\")",
       "WIRED", tools=["notes"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: notes "
           "search action + foreground context "
           "(core/skills_notes.py + core/skills_productivity_logs.py), "
           "dispatch-proven by the gate."),
    _e("21-timers", "21", "Timers, alarms, people reminders",
       "WIRED",
       tools=["set_timer", "list_timers", "snooze_alarm",
              "dismiss_alarm", "cancel_timer"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: one voice "
           "surface over the scheduler + AlarmStore, incl. call "
           "triggers (core/scheduler.py + core/phase21_tools.py::"
           "register_all), dispatch-proven by the gate."),
    _e("21-focus", "21", "Focus mode", "WIRED",
       tools=["start_focus", "end_focus", "set_distractions",
              "focus_status"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: rung 1 "
           "soft focus only — close/minimise + quiet hours + timer "
           "(core/phase21_tools.py::register_all), dispatch-proven "
           "by the gate."),
    _e("21-terminal", "21", "Terminal / developer workflows",
       "WIRED", tools=["dev_workflow"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: four "
           "named workflows, no arbitrary command "
           "(core/phase21_tools.py::register_all), dispatch-proven "
           "by the gate."),
    _e("21-pc2pc", "21", "PC-to-PC remote control", "WIRED",
       tools=["connect_other_pc", "remote_control",
              "disconnect_other_pc"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: LAN-only "
           "PIN-paired companion client (core/companion_client.py + "
           "core/phase21_tools.py::register_all), dispatch-proven "
           "by the gate."),
    _e("21-eyes", "21", "Continuous blind-user eyes mode", "WIRED",
       tools=["eyes_on", "eyes_off", "eyes_status",
              "eyes_set_verbosity", "eyes_pause", "eyes_kinds"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: "
           "change-driven loop on the 10a diff, editable "
           "meaningful-change list, three verbosity levels "
           "(core/eyes.py + core/phase21_tools.py::register_all), "
           "dispatch-proven by the gate."),
    _e("21-legacy", "21", "Digital legacy", "WIRED",
       tools=["legacy_record", "legacy_status"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: six "
           "questions, no defaults, encrypted with the stored "
           "backup passphrase, test-mode trigger only "
           "(core/phase21_tools.py::register_all), dispatch-proven "
           "by the gate."),
    _e("22-realtime-mastery", "22", "Real-time mastery (general; "
       "Sekiro is the test case, not the scope)", "EXEMPT",
       reason="deferred",
       ref="phase22-plan.md: queued after Phase 21, not built"),
]


# ---------------------------------------------------------------------------
# The gate itself
# ---------------------------------------------------------------------------

#: The only states an entry may carry. "GAP" is deliberately
#: absent: an unclassified entry is a failure, not a state.
_STATES = ("WIRED", "EXEMPT", "KNOWN-GAP", "UNVERIFIED")
_EXEMPT_REASONS = ("GUI-only", "deferred", "owner-decision",
                   "doc-only")
_KNOWN_DEADLINES = ("before Phase 16 merges",
                    "triage after Wave 3",
                    "parked until all building done, one pass")
_LOAD_BEARING_IDS = ("12-reflex-entry", "14c-call-person",
                     "10c-resume", "10e-correction")


class PartARegistryTests(unittest.TestCase):
    """Part A: every registered tool is declared, callable, and
    dispatch-reachable. Runs on the Part A results computed once
    in setUpModule (one funnel pass over the whole registry)."""

    def test_declarations_match_registry(self):
        decls = _TOOLS.get_declarations()
        decl_names = [d["name"] for d in decls]
        self.assertEqual(len(decl_names), len(set(decl_names)),
                         "duplicate declarations: %s" % sorted(
                             n for n in set(decl_names)
                             if decl_names.count(n) > 1))
        self.assertEqual(set(decl_names), set(_TOOLS._tools),
                         "declared != registered")
        for decl in decls:
            with self.subTest(tool=decl["name"]):
                self.assertIsInstance(decl.get("description"), str)
                self.assertTrue(decl["description"].strip(),
                                "empty description")
                self.assertIsInstance(decl.get("parameters"), dict)

    def test_every_handler_callable(self):
        bad = [n for n, e in _TOOLS._tools.items()
               if not callable(e.get("handler"))]
        self.assertEqual(bad, [], "non-callable handlers: %s" % bad)

    def test_every_tool_dispatch_reaches_handler(self):
        self.assertEqual(_PART_A_COUNT, len(_TOOLS._tools),
                         "Part A did not cover the whole registry")
        failed = {n: v for n, v in _PART_A.items()
                  if not v[0] or v[1] != "success"}
        self.assertEqual(failed, {},
                         "tools whose dispatch dry-run did not reach "
                         "the handler with a success result: %s"
                         % failed)

    def test_gate_stays_fast(self):
        # MEASURED on this Linux box: ~3 s of dispatch for 783
        # tools (+ ~5 s import, outside this timer). The bound is
        # a guard against future slowness, not a performance bar.
        self.assertLess(_PART_A_ELAPSED_S, 120.0,
                        "Part A dispatch took %.1fs for %d tools"
                        % (_PART_A_ELAPSED_S, _PART_A_COUNT))


class InventoryShapeTests(unittest.TestCase):
    """Part B shape: every entry is well-formed, exactly one
    state, and the load-bearing four carry their deadline."""

    def test_ids_unique_and_states_valid(self):
        ids = [e["id"] for e in CAPABILITIES]
        self.assertEqual(len(ids), len(set(ids)),
                         "duplicate entry ids")
        for entry in CAPABILITIES:
            with self.subTest(entry=entry["id"]):
                self.assertIn(entry["state"], _STATES,
                              "unclassified state (no state is a "
                              "fail -- use WIRED / EXEMPT / "
                              "KNOWN-GAP / UNVERIFIED)")
                self.assertNotEqual(entry["state"], "GAP")
                self.assertTrue(entry["cap"].strip())
                self.assertTrue(entry["ref"].strip(),
                                "every entry needs a plan/audit "
                                "reference")

    def test_state_fields(self):
        for entry in CAPABILITIES:
            with self.subTest(entry=entry["id"]):
                state = entry["state"]
                if state == "WIRED":
                    self.assertTrue(entry["tools"] or entry["evidence"],
                                    "WIRED needs tools or evidence")
                elif state == "EXEMPT":
                    self.assertIn(entry["reason"], _EXEMPT_REASONS,
                                  "EXEMPT needs a reason")
                    self.assertTrue(entry["ref"].strip(),
                                    "EXEMPT needs a plan/audit ref")
                elif state == "KNOWN-GAP":
                    self.assertIn(entry["deadline"], _KNOWN_DEADLINES,
                                  "KNOWN-GAP needs a recognised "
                                  "deadline")
                    self.assertTrue(entry["owner"].strip(),
                                    "KNOWN-GAP needs an owner")
                elif state == "UNVERIFIED":
                    self.assertTrue(entry["question"].strip(),
                                    "UNVERIFIED needs the exact "
                                    "question")

    def test_load_bearing_four_wired(self):
        # The four load-bearing gaps, wired one by one by the
        # Wave 3 load-bearing fix-up (2026-12-05). Each entry
        # flips to WIRED in the commit that wires it; the
        # deadline + owner stay as the provenance of the order
        # that wired it. Wired so far: 12-reflex-entry,
        # 14c-call-person, 10c-resume, 10e-correction.
        expected = {
            "12-reflex-entry": "WIRED",
            "14c-call-person": "WIRED",
            "10c-resume": "WIRED",
            "10e-correction": "WIRED",
        }
        by_id = {e["id"]: e for e in CAPABILITIES}
        for cap_id, want in expected.items():
            with self.subTest(entry=cap_id):
                entry = by_id.get(cap_id)
                self.assertIsNotNone(entry, "load-bearing entry "
                                            "missing from inventory")
                self.assertEqual(entry["state"], want)
                self.assertEqual(entry["deadline"],
                                 "before Phase 16 merges")
                self.assertEqual(entry["owner"],
                                 "Wave 3 load-bearing fix-up")

    def test_calendar_deadlines_never_past(self):
        # Milestone deadlines ("before Phase 16 merges", "triage
        # after Wave 3") have no tree marker for "passed" and are
        # enforced by test_phase16_trigger below / owned by the
        # coordinator. A calendar-date deadline, if one is ever
        # written, must not be in the past.
        today = datetime.date.today()
        for entry in CAPABILITIES:
            if entry["state"] != "KNOWN-GAP":
                continue
            try:
                due = datetime.date.fromisoformat(entry["deadline"])
            except ValueError:
                continue
            self.assertGreaterEqual(
                due, today,
                "KNOWN-GAP %s is past its deadline %s"
                % (entry["id"], entry["deadline"]))

    def test_phase16_trigger(self):
        # The "before Phase 16 merges" deadline, enforced
        # mechanically: the moment any Phase 16 entry flips to
        # WIRED (Phase 16 work landing), the four load-bearing
        # entries must already be WIRED.
        by_id = {e["id"]: e for e in CAPABILITIES}
        phase16_landing = any(
            e["phase"].startswith("16") and e["state"] == "WIRED"
            for e in CAPABILITIES)
        if not phase16_landing:
            return
        still_gaps = [cap_id for cap_id in _LOAD_BEARING_IDS
                      if by_id[cap_id]["state"] != "WIRED"]
        self.assertEqual(
            still_gaps, [],
            "Phase 16 work is landing while load-bearing gaps are "
            "still open: %s -- wire them first (deadline: before "
            "Phase 16 merges)" % still_gaps)


class WiredEntryTests(unittest.TestCase):
    """Every WIRED entry's voice path holds: its tools are
    dispatch-proven by Part A, its evidence symbols exist."""

    def test_wired_tools_dispatch_proven(self):
        for entry in CAPABILITIES:
            if entry["state"] != "WIRED":
                continue
            for name in entry["tools"]:
                with self.subTest(entry=entry["id"], tool=name):
                    self.assertIn(name, _TOOLS._tools,
                                  "WIRED entry names unregistered "
                                  "tool %r" % name)
                    reached, status, kind, message = _PART_A[name]
                    self.assertTrue(
                        reached and status == "success",
                        "WIRED tool %r did not dispatch-prove "
                        "(reached=%s status=%s kind=%s message=%s)"
                        % (name, reached, status, kind, message))

    def test_wired_evidence_present(self):
        for entry in CAPABILITIES:
            if entry["state"] != "WIRED":
                continue
            for spec in entry["evidence"]:
                with self.subTest(entry=entry["id"], evidence=spec):
                    self.assertTrue(
                        _evidence_present(spec),
                        "WIRED evidence missing: %r (file or symbol "
                        "not in the tree)" % spec)


class CoverageTests(unittest.TestCase):
    """No tool without an inventory entry; no new capability
    without an entry; a wired gap cannot sit unflipped."""

    def test_every_registered_tool_has_inventory_entry(self):
        named = {name for e in CAPABILITIES for name in e["tools"]}
        uncovered = sorted(set(_TOOLS._tools) - named
                           - set(BASELINE_TOOLS))
        self.assertEqual(
            uncovered, [],
            "registered tools with no inventory entry and not in "
            "the 1529704 baseline -- add a capability entry for "
            "each (or flip an existing entry): %s" % uncovered)

    def test_wired_and_exempt_tools_exist(self):
        for entry in CAPABILITIES:
            if entry["state"] not in ("WIRED", "EXEMPT"):
                continue
            for name in entry["tools"]:
                with self.subTest(entry=entry["id"], tool=name):
                    self.assertIn(
                        name, _TOOLS._tools,
                        "%s entry names unregistered tool %r"
                        % (entry["state"], name))

    def test_known_gap_flip_signal(self):
        # A KNOWN-GAP whose named tools are ALL dispatch-proven is
        # wired now: flip it to WIRED instead of leaving the gap
        # listed. (Entries with no tools listed -- e.g. 12-reflex
        # -- have nothing to check here; the fix-up flips them by
        # hand. Entries like 14f-undo and 15.4-find deliberately
        # list no tools because their gap is not the tool, which
        # is why this signal cannot false-fire on them.)
        for entry in CAPABILITIES:
            if entry["state"] != "KNOWN-GAP" or not entry["tools"]:
                continue
            with self.subTest(entry=entry["id"]):
                proven = [n for n in entry["tools"]
                          if n in _PART_A
                          and _PART_A[n][0]
                          and _PART_A[n][1] == "success"]
                if len(proven) == len(entry["tools"]):
                    self.fail(
                        "KNOWN-GAP %r is wired now (all named tools "
                        "dispatch-proven: %s) -- flip it to WIRED"
                        % (entry["id"], entry["tools"]))


class InventorySummaryTests(unittest.TestCase):
    """Visibility, not a pin: counts are printed, never asserted,
    so flipping KNOWN-GAP to WIRED can never fail the gate."""

    def test_print_inventory_summary(self):
        counts: dict[str, int] = {}
        for entry in CAPABILITIES:
            counts[entry["state"]] = counts.get(entry["state"], 0) + 1
        print("\n[voice-wiring-gate] registry=%d dispatch-proven=%d "
              "dispatch=%.1fs entries=%d "
              "WIRED=%d EXEMPT=%d KNOWN-GAP=%d UNVERIFIED=%d"
              % (_PART_A_COUNT,
                 sum(1 for v in _PART_A.values()
                     if v[0] and v[1] == "success"),
                 _PART_A_ELAPSED_S, len(CAPABILITIES),
                 counts.get("WIRED", 0), counts.get("EXEMPT", 0),
                 counts.get("KNOWN-GAP", 0),
                 counts.get("UNVERIFIED", 0)))
        for entry in CAPABILITIES:
            if entry["state"] == "KNOWN-GAP":
                print("[voice-wiring-gate] KNOWN-GAP %s [%s] %s "
                      "(deadline: %s; owner: %s)"
                      % (entry["id"], entry["phase"], entry["cap"],
                         entry["deadline"], entry["owner"]))
        for entry in CAPABILITIES:
            if entry["state"] == "UNVERIFIED":
                print("[voice-wiring-gate] UNVERIFIED %s [%s] %s: %s"
                      % (entry["id"], entry["phase"], entry["cap"],
                         entry["question"]))


if __name__ == "__main__":
    unittest.main()
