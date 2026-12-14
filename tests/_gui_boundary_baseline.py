from __future__ import annotations

from collections import Counter

GUI_CORE_IMPORT_BASELINE = {
    ('gui/hands_free_widget.py', 'core.hands_free'): 1,
    ('gui/mini_orb.py', 'core.mini_orb_context'): 1,
    ('gui/mini_orb.py', 'core.mini_orb_hud'): 4,
    ('gui/mini_orb.py', 'voice_assistant.core.mini_orb_context'): 1,
    ('gui/mini_orb.py', 'voice_assistant.core.mini_orb_hud'): 4,
    ('gui/mini_orb.py', 'voice_assistant.core.mini_orb_pointer'): 1,
    ('gui/onboarding_flow.py', 'voice_assistant.core.voice.local_assets_progress'): 1,
    ('gui/onboarding_pages.py', 'voice_assistant.core.macos_permissions'): 1,
    ('gui/onboarding_pages.py', 'voice_assistant.core.voice'): 1,
    ('gui/pending_recovery.py', 'core.scheduled_agents'): 2,
    ('gui/pf_permissions.py', 'core'): 1,
    ('gui/pf_permissions.py', 'voice_assistant.core'): 1,
    ('gui/window_brain_engine.py', 'core.provider_identity'): 1,
    ('gui/window_brain_local.py', 'voice_assistant.core.voice.local_assets_progress'): 1,
    ('gui/window_brain_services.py', 'voice_assistant.core.health'): 1,
    ('gui/window_chat_stream.py', 'voice_assistant.core.funnel.tool_cancel'): 1,
    ('gui/window_home_hud.py', 'core.config_spec'): 2,
    ('gui/window_home_hud.py', 'core.cost_ledger'): 1,
    ('gui/window_home_hud.py', 'core.version'): 1,
    ('gui/window_home_hud.py', 'core.w10_wiring'): 2,
    ('gui/window_home_hud.py', 'voice_assistant.core'): 4,
    ('gui/window_home_hud.py', 'voice_assistant.core.brain.engine_health'): 1,
    ('gui/window_home_hud.py', 'voice_assistant.core.cost_ledger'): 1,
    ('gui/window_memory_presence.py', 'core.brain.task_ledger'): 1,
    ('gui/window_memory_presence.py', 'core.brain.turn_machine_input'): 2,
    ('gui/window_memory_presence.py', 'core.desktop.screen_watch'): 1,
    ('gui/window_memory_presence.py', 'core.mini_orb_context'): 1,
    ('gui/window_memory_presence.py', 'core.mini_orb_drop'): 1,
    ('gui/window_memory_presence.py', 'core.mini_orb_hud'): 2,
    ('gui/window_memory_presence.py', 'core.mini_orb_nudge'): 3,
    ('gui/window_memory_presence.py', 'core.mini_orb_pointer'): 4,
    ('gui/window_memory_presence.py', 'core.mini_orb_voice'): 1,
    ('gui/window_memory_presence.py', 'core.w7_wiring_daily'): 1,
    ('gui/window_memory_presence.py', 'voice_assistant.core.brain.task_ledger'): 1,
    ('gui/window_memory_presence.py', 'voice_assistant.core.mini_orb_context'): 1,
    ('gui/window_memory_presence.py', 'voice_assistant.core.mini_orb_drop'): 1,
    ('gui/window_memory_presence.py', 'voice_assistant.core.mini_orb_hud'): 2,
    ('gui/window_memory_presence.py', 'voice_assistant.core.mini_orb_nudge'): 3,
    ('gui/window_memory_presence.py', 'voice_assistant.core.mini_orb_pointer'): 4,
    ('gui/window_memory_presence.py', 'voice_assistant.core.mini_orb_voice'): 1,
    ('gui/window_memory_presence.py', 'voice_assistant.core.w7_wiring_daily'): 1,
    ('gui/window_memory_routines.py', 'voice_assistant.core'): 1,
    ('gui/window_session_connection.py', 'core.provider_identity'): 1,
    ('gui/window_session_connection.py', 'voice_assistant.core'): 1,
    ('gui/window_session_status.py', 'core.provider_identity'): 1,
    ('gui/window_session_status.py', 'voice_assistant.core.voice.local_assets_progress'): 1,
    ('gui/window_session_typed.py', 'voice_assistant.core'): 7,
    ('gui/window_session_typed.py', 'voice_assistant.core.failsafe'): 1,
    ('gui/window_session_typed.py', 'voice_assistant.core.funnel.tool_cancel'): 1,
    ('gui/window_settings_advcards.py', 'voice_assistant.core'): 1,
    ('gui/window_shell_assistant.py', 'voice_assistant.core'): 1,
    ('gui/window_shell_onboarding.py', 'voice_assistant.core.setup_voice'): 4,
    ('gui/window_widgets_helpers.py', 'core.platform'): 1,
    ('gui/window_widgets_helpers.py', 'voice_assistant.core.platform'): 1,
}

GUI_CORE_IMPORT_BASELINE_TOTAL = sum(GUI_CORE_IMPORT_BASELINE.values())


def excess_gui_core_imports(pairs):
    return Counter(pairs) - Counter(GUI_CORE_IMPORT_BASELINE)


def excess_layering_violations(violations):
    pairs = []
    excess = []
    for violation in violations:
        marker = ": gui imports core directly ("
        if marker not in violation:
            excess.append(violation)
            continue
        path, rest = violation.split(marker, 1)
        module = rest.split(")", 1)[0]
        pairs.append((path, module))
    for (path, module), count in sorted(excess_gui_core_imports(pairs).items()):
        excess.extend(
            f"{path}: gui imports core directly ({module})"
            for _ in range(count))
    return excess
