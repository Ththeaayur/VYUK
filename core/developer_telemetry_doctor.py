"""DV doctor: dev telemetry posture, REPORTED never edited.

The Developer shelf is the telemetry-worst in the whole programme:
three headline default-ON cases (the repo CLI, the embedded
platform tool, the agent CLI) plus the editor itself. This module
is the read-only side of the posture section:

- VS Code telemetryLevel: read from the user's settings file and
  REPORTED. Never silently changed.
- Repo CLI telemetry state: read from environment + config file.
- Embedded-platform telemetry setting: read back (the proof step
  for the forced-off spawn environment).
- Agent analytics persisted state: read from the analytics file
  (a one-time human "yes" at a prompt would otherwise phone home
  forever, because the opt-in persists).
- Dictation-front-end audit checklist: the outbound-traffic
  capture a pilot must produce before any task runs (the audit
  IS the pilot gate for the young voice front-ends).

CONSTRUCTION GUARANTEE: every function here opens files read-only.
There is no setter, no writer, and no function that takes a
settings path for writing. Doctor REPORTS but never edits another
product's settings — enforced by the absence of any write path,
which the suite proves by AST scan.

All paths are injectable (home dir / config dir parameters) so
tests run against temp dirs, never the real home.
"""

from __future__ import annotations

import json
import os
import re


class DoctorError(ValueError):
    """Raised when a posture read is impossible to state honestly."""


def _read_json_file(path):
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _read_text_file(path):
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return handle.read(1_000_001)
    except OSError:
        return None

def _strip_jsonc(text):
    out = []
    i = 0
    in_string = False
    escaped = False
    while i < len(text):
        ch = text[i]
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == chr(34):
                in_string = False
            i += 1
            continue
        if ch == chr(34):
            in_string = True
            out.append(ch)
            i += 1
        elif ch == "/" and nxt == "/":
            while i < len(text) and text[i] not in "\r\n":
                i += 1
        elif ch == "/" and nxt == "*":
            i += 2
            while i + 1 < len(text) and text[i:i + 2] != "*/":
                i += 1
            i += 2
        else:
            out.append(ch)
            i += 1
    cleaned = "".join(out)
    return re.sub(r",\s*([}\]])", r"\1", cleaned)


def _read_jsonc_file(path):
    text = _read_text_file(path)
    if text is None:
        return None
    try:
        return json.loads(_strip_jsonc(text))
    except ValueError:
        return None


def _env_flag(env, name):
    value = env.get(name) if isinstance(env, dict) else None
    if not isinstance(value, str):
        return None
    return value.strip().lower() or None


def vscode_telemetry_level(settings_path):
    """Report the editor's telemetryLevel. Returns the level string
    (e.g. "all"/"error"/"crash"/"off"), or "unknown" when the file
    or the key is absent. Never writes, never changes."""
    data = _read_jsonc_file(settings_path)
    if not isinstance(data, dict):
        return "unknown"
    level = data.get("telemetry.telemetryLevel")
    if level is None:
        # Vendor default is the permissive level; say so, do not
        # claim the user chose it.
        return "unknown (vendor default is permissive)"
    if isinstance(level, str) and level.strip().lower() in (
            "all", "error", "crash", "off"):
        return level.strip().lower()
    return "unknown (unrecognised telemetryLevel value)"


def gh_telemetry_state(env, config_path=None):
    """Report repo-CLI telemetry posture from env + config file.

    Forced-off in a spawn environment (GH_TELEMETRY=false) is the
    compliant state; anything else is reported as-is, never fixed
    here (the fix is the spawn construction in dv_drive_v577).
    """
    env = env if isinstance(env, dict) else {}
    gh_value = _env_flag(env, "GH_TELEMETRY")
    dnt_value = _env_flag(env, "DO_NOT_TRACK")
    state = {"gh_telemetry_env": gh_value,
             "do_not_track": dnt_value,
             "config_disabled": None}
    text = _read_text_file(config_path)
    if text is not None:
        for line in text.splitlines():
            stripped = line.strip().lower()
            if stripped.startswith("#") or "telemetry" not in stripped:
                continue
            match = re.search(
                r"telemetry\s*[:=]\s*(disabled|enabled|false|true|off|on)\b",
                stripped)
            if match:
                state["config_disabled"] = match.group(1) in (
                    "disabled", "false", "off")
    forced = (gh_value in ("false", "0", "no", "off")
              or dnt_value in ("true", "1", "yes", "on")
              or state["config_disabled"] is True)
    state["forced_off"] = bool(forced)
    return state


def platformio_telemetry_state(env, settings_output=None):
    """Report embedded-platform telemetry from env + settings proof.

    ``settings_output`` is the text of the `settings get` proof step.
    The forced-off spawn environment is the compliant state; a
    default-on that can reset on update is reported, not assumed.
    """
    env = env if isinstance(env, dict) else {}
    forced = _env_flag(
        env, "PLATFORMIO_SETTING_ENABLE_TELEMETRY") in ("no", "false", "0", "off")
    proof = None
    if isinstance(settings_output, str):
        for line in settings_output.splitlines():
            match = re.search(
                r"enable_telemetry\b[^a-z0-9]*(yes|no|true|false|on|off)\b",
                line.strip().lower())
            if match:
                proof = match.group(1) in ("no", "false", "off")
    return {"env_forced_off": bool(forced), "settings_proof_off": proof}


def aider_analytics_state(analytics_path):
    """Report the agent's persisted analytics state.

    The opt-in persists in a file once granted, so a stored "yes"
    is live until the file changes. Returns the file's content
    verdict, or "absent" (no persisted opt-in found).
    """
    data = _read_json_file(analytics_path)
    if data is None:
        return {"persisted": False, "state": "absent"}
    opted = None
    if isinstance(data, dict):
        for key in ("opted_in", "opt_in", "analytics", "enabled"):
            if isinstance(data.get(key), bool):
                opted = data[key]
                break
    elif isinstance(data, bool):
        opted = data
    if opted is True:
        state = "opted in"
    elif opted is False:
        state = "opted out"
    else:
        state = "present, opt-in state unrecognised"
    return {"persisted": True, "state": state}


def cline_telemetry_note():
    """Cline posture note: the vendor blog claim of "always
    opt-in" is stale against the vendor's own terms text (on by
    default). The pilot must capture first-run setting state +
    outbound hosts before any task runs. This function returns
    that capture checklist; it performs no capture itself."""
    return ["pinned build recorded",
            "first-run setting state captured",
            "outbound hosts captured in harness",
            "telemetry off before any task runs"]


def voice_frontend_audit_checklist(tool):
    """Outbound-traffic audit checklist for dictation front-ends.

    For the young voice front-ends the traffic audit IS the pilot
    gate, not a courtesy: self-declared zero telemetry is never
    accepted without captured evidence. Returns the required
    evidence list for the named tool."""
    base = ["outbound hosts captured during a pilot session",
            "no audio/text egress observed (or egress named)",
            "crash/update check endpoints named, if any"]
    if tool == "voxpilot":
        base.append("no standalone FFmpeg bundled (Phase 20 audit "
                    "2026-12-06: probe via the OpenCV wheel's LGPL 2.1 "
                    "FFmpeg, encoding via the user's editor; the av "
                    "wheel's bundled libx264/libx265 DLLs are flagged "
                    "open for the owner, A-4 lawyer reading owed)")
    return base


def posture_report(home_dir, env=None):
    """Aggregate posture report (read-only) for the doctor surface.

    ``home_dir`` is the user's home (injectable for tests). Paths
    that do not exist report "unknown"/"absent" — never an invented
    state, never a silent fix.
    """
    if not isinstance(home_dir, (str, os.PathLike)) or not str(home_dir):
        home_dir = os.path.expanduser("~")
    env = env if isinstance(env, dict) else dict(os.environ)
    vscode_path = os.path.join(
        home_dir, "AppData", "Roaming", "Code", "User", "settings.json")
    aider_path = os.path.join(home_dir, ".aider", "analytics.json")
    return {
        "vscode_telemetryLevel": vscode_telemetry_level(vscode_path),
        "gh": gh_telemetry_state(env),
        "platformio": platformio_telemetry_state(env),
        "aider_analytics": aider_analytics_state(aider_path),
        "cline_capture_checklist": cline_telemetry_note(),
    }
