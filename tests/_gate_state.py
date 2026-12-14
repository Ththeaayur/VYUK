from __future__ import annotations

import contextlib

from core import injection
from core.config import config as app_config
from core.funnel import tools_gate
from core import hearing as hearing_module


@contextlib.contextmanager
def user_started_session():
    previous_provenance = tools_gate.session_provenance()
    previous_proven = tools_gate.session_owner_proven()
    previous_reason = tools_gate.session_owner_proof_reason()
    previous_lock = getattr(app_config, "session_provenance_lock", False)
    injection.clear_taint(force=True)
    app_config.session_provenance_lock = True
    tools_gate.set_session_provenance("user")
    token = hearing_module._HEARING.set(
        hearing_module.HEARING_NOT_A_VOICE_TURN)
    try:
        yield
    finally:
        hearing_module._HEARING.reset(token)
        injection.clear_taint(force=True)
        app_config.session_provenance_lock = previous_lock
        tools_gate.set_session_provenance(previous_provenance)
        if previous_proven:
            tools_gate.mark_session_owner_proven(previous_reason or "screen")
        else:
            tools_gate.mark_session_owner_unproven()


@contextlib.contextmanager
def unproven_session():
    previous_provenance = tools_gate.session_provenance()
    previous_proven = tools_gate.session_owner_proven()
    previous_reason = tools_gate.session_owner_proof_reason()
    previous_lock = getattr(app_config, "session_provenance_lock", False)
    injection.clear_taint(force=True)
    app_config.session_provenance_lock = True
    tools_gate.set_session_provenance("unknown")
    token = hearing_module._HEARING.set(
        hearing_module.HEARING_NOT_A_VOICE_TURN)
    try:
        yield
    finally:
        hearing_module._HEARING.reset(token)
        injection.clear_taint(force=True)
        app_config.session_provenance_lock = previous_lock
        tools_gate.set_session_provenance(previous_provenance)
        if previous_proven:
            tools_gate.mark_session_owner_proven(previous_reason or "screen")
        else:
            tools_gate.mark_session_owner_unproven()
