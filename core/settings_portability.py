from __future__ import annotations

import json
import math
import os
import re
import tempfile

from .config_spec import QSETTINGS_FIELDS

MAX_IMPORT_BYTES = 2 * 1024 * 1024
MAX_STRING_CHARS = 262144
MAX_LIST_ITEMS = 1000

_KNOWN = {key: (typ, default) for _name, key, typ, default in QSETTINGS_FIELDS}

_RANGES = {
    "appearance/font_scale": (0.5, 3.0),
    "sounds_volume": (0.0, 1.0),
    "voice/briefing_speed": (0.25, 4.0),
    "pulse/refresh_ms": (100, 60000),
}

_ENUM_VALUES = {
    "orb_style": frozenset({"Aura"}),
    "appearance/density": frozenset({"comfortable", "compact"}),
    "density": frozenset({"comfortable", "compact"}),
    "motion/level": frozenset({"full", "subtle", "off"}),
    "audio/input_mode": frozenset({"auto", "manual"}),
    "ears/ptt_mode": frozenset({"hold", "toggle"}),
    "sounds/family": frozenset({"classic", "soft"}),
    "appearance/hud_profile": frozenset(
        {"Cinematic", "Professional", "Minimal"}),
    "skills/view": frozenset({"list", "galaxy"}),
    "memory/dimension": frozenset({"2d", "3d"}),
    "skills/dimension": frozenset({"2d", "3d"}),
    "calendar/view": frozenset({"Month", "Week", "Agenda"}),
}

_STATE_KEYS = frozenset({
    "chat/composer_draft",
    "chat/last_seen_id",
    "chat/last_seen_store_id",
    "learning/seen_ids",
    "learning/reviewed_ids",
    "learning/announced_once",
    "presence/briefing_last_date",
    "changelog/last_seen_version",
    "doctor/last_run",
    "firstrun/selftest_faults",
    "firstrun/setup_card_snoozed_until",
    "geometry",
    "mini_orb/pos",
    "status_strip/pos",
    "audio/input_device",
    "audio/input_device_name",
    "audio/output_device",
    "audio/output_device_name",
    "palette/recent",
    "memory/section",
    "memory/view",
})

_CONSENT_KEYS = frozenset({
    "suggestions/auto_act",
    "suggestions/auto_act_meeting_open",
    "suggestions/auto_act_battery_saver",
    "suggestions/auto_act_download_open",
    "privacy/continuous_display_choice",
    "telemetry/enabled",
    "watchers/clipboard",
    "presence/connect_on_launch",
    "onboarded",
    "first_run/guided_task_done",
    "coach_marks/g_shown",
    "browser/connect_offer_shown",
    "privacy/firstopen_prompt_seen",
    "setup/brain_choice",
    "setup/local_pack_wanted",
    "setup/choice_prompt_seen_v525",
    "firstrun/pieces_declined",
})

_CONSENT_PREFIXES = ("firstrun/stage/", "watchers/")

_SECRET_SEGMENTS = frozenset({
    "key", "apikey", "token", "secret", "password", "passwd",
    "credential", "credentials", "auth", "bearer", "pin", "otp",
    "seed", "private", "session", "cookie", "dsn", "webhook",
    "signature", "cert", "certificate",
})

_SECRET_SUBSTRINGS = (
    "api_key", "apikey", "access_token", "refresh_token",
    "client_secret", "private_key", "password", "credential",
)


def secret_shaped_key(key) -> bool:
    text = str(key).lower()
    if any(marker in text for marker in _SECRET_SUBSTRINGS):
        return True
    segments = [s for s in re.split(r"[^a-z0-9]+", text) if s]
    return any(segment in _SECRET_SEGMENTS for segment in segments)


def _never_travels(key: str) -> bool:
    return (
        key in _STATE_KEYS
        or key in _CONSENT_KEYS
        or key.startswith(_CONSENT_PREFIXES)
    )


def _clean_value(value):
    if isinstance(value, bool) or value is None:
        return True, value
    if isinstance(value, int):
        return True, value
    if isinstance(value, float):
        return (math.isfinite(value), value)
    if isinstance(value, str):
        return (len(value) <= MAX_STRING_CHARS, value)
    if isinstance(value, (list, tuple)):
        if len(value) > MAX_LIST_ITEMS:
            return False, None
        out = []
        for item in value:
            ok, cleaned = _clean_value(item)
            if not ok or isinstance(cleaned, list):
                return False, None
            out.append(cleaned)
        return True, out
    return False, None


def exportable_settings(store) -> tuple[dict, dict]:
    out: dict = {}
    skipped = {"secret": [], "state_or_consent": [], "unknown": [],
               "unexportable": []}
    for key in store.allKeys():
        key = str(key)
        if secret_shaped_key(key):
            skipped["secret"].append(key)
            continue
        if key not in _KNOWN:
            skipped["unknown"].append(key)
            continue
        if _never_travels(key):
            skipped["state_or_consent"].append(key)
            continue
        raw = store.value(key)
        ok, value = _coerce(key, raw)
        if not ok or not _valid_shape(key, value):
            skipped["unexportable"].append(key)
            continue
        out[key] = value
    return out, skipped


def _valid_shape(key: str, value) -> bool:
    allowed = _ENUM_VALUES.get(key)
    if allowed is not None:
        return value in allowed
    if key == "theme":
        if value == "Custom":
            return True
        try:
            from .tokens import theme_names

            return value in theme_names()
        except Exception:
            return isinstance(value, str) and bool(value.strip())
    if key == "presence/briefing_time":
        return isinstance(value, str) and re.fullmatch(
            r"([01]\d|2[0-3]):[0-5]\d", value) is not None
    if key == "appearance/custom_hex":
        return isinstance(value, str) and re.fullmatch(
            r"#[0-9A-Fa-f]{6}", value) is not None
    if key in ("home/city", "theme_pack/name"):
        return isinstance(value, str) and len(value) <= 200 \
            and "\n" not in value and "\r" not in value
    if key == "skills/pinned":
        return isinstance(value, list) and all(
            isinstance(item, str) and len(item) <= 200
            for item in value)
    return True


def _coerce(key: str, value):
    typ, _default = _KNOWN[key]
    if typ is bool:
        if isinstance(value, bool):
            return True, value
        if isinstance(value, int) and value in (0, 1):
            return True, bool(value)
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in ("true", "1", "yes", "on"):
                return True, True
            if lowered in ("false", "0", "no", "off"):
                return True, False
        return False, None
    if typ is int:
        if isinstance(value, bool):
            return False, None
        if isinstance(value, int):
            number = value
        elif isinstance(value, float) and math.isfinite(value) \
                and value == int(value):
            number = int(value)
        elif isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
            text = value.strip()
            if len(text.lstrip("+-")) > 18:
                bounds = _RANGES.get(key)
                if bounds is None:
                    return False, None
                return True, bounds[1] if not text.startswith("-") else bounds[0]
            number = int(text)
        else:
            return False, None
        bounds = _RANGES.get(key)
        if bounds is not None:
            number = max(bounds[0], min(bounds[1], number))
        return True, number
    if typ is float:
        if isinstance(value, bool):
            return False, None
        if isinstance(value, (int, float)):
            try:
                number = float(value)
            except OverflowError:
                bounds = _RANGES.get(key)
                if bounds is None:
                    return False, None
                return True, float(
                    bounds[1] if value > 0 else bounds[0])
        elif isinstance(value, str):
            try:
                number = float(value.strip())
            except ValueError:
                return False, None
        else:
            return False, None
        if not math.isfinite(number):
            return False, None
        bounds = _RANGES.get(key)
        if bounds is not None:
            number = max(bounds[0], min(bounds[1], number))
        return True, number
    if typ is list:
        if not isinstance(value, list) or len(value) > MAX_LIST_ITEMS:
            return False, None
        ok, cleaned = _clean_value(value)
        return ok, cleaned
    if typ is object:
        return False, None
    if isinstance(value, str):
        if len(value) > MAX_STRING_CHARS:
            return False, None
        if any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
            return False, None
        return True, value
    if isinstance(value, bool):
        return True, "true" if value else "false"
    if isinstance(value, (int, float)) and (
            not isinstance(value, float) or math.isfinite(value)):
        return True, str(value)
    return False, None


def _major(version) -> int | None:
    match = re.match(r"\s*v?(\d+)", str(version or ""))
    if not match:
        return None
    digits = match.group(1).lstrip("0") or "0"
    return int(digits) if len(digits) <= 9 else 10 ** 9


def parse_import_payload(raw: bytes, current_version: str) -> dict:
    if len(raw) > MAX_IMPORT_BYTES:
        raise ValueError(
            f"the file is larger than {MAX_IMPORT_BYTES // (1024 * 1024)} MB, "
            "too big for a settings file")
    duplicates_by_object: dict[int, list[str]] = {}

    def _pairs(pairs):
        obj = {}
        found = []
        for name, value in pairs:
            if name in obj:
                found.append(str(name))
            obj[name] = value
        if found:
            duplicates_by_object[id(obj)] = found
        return obj

    def _constant(name):
        raise ValueError(f"the file contains {name}, which is not valid JSON")

    try:
        payload = json.loads(raw.decode("utf-8-sig"),
                             object_pairs_hook=_pairs,
                             parse_constant=_constant)
    except UnicodeDecodeError as exc:
        raise ValueError("the file is not UTF-8 text") from exc
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, ValueError) and "not valid JSON" in str(exc):
            raise
        raise ValueError(
            "the file is not valid JSON settings text") from exc
    if not isinstance(payload, dict):
        raise ValueError("no settings in the file")
    duplicates = list(duplicates_by_object.get(id(payload), []))
    if isinstance(payload.get("settings"), dict):
        duplicates += duplicates_by_object.get(
            id(payload["settings"]), [])
    if duplicates:
        raise ValueError(
            "the file lists the same setting more than once ("
            + ", ".join(sorted(set(duplicates))[:5]) + ")")
    app = payload.get("app")
    if app is not None and str(app).strip().upper() != "VYUK":
        raise ValueError("this settings file is not from VYUK")
    incoming = payload.get("settings")
    if not isinstance(incoming, dict):
        raise ValueError("no settings in the file")
    file_major = _major(payload.get("version"))
    current_major = _major(current_version)
    if file_major is not None and current_major is not None \
            and file_major > current_major:
        raise ValueError(
            f"this settings file came from a newer VYUK "
            f"(version {payload.get('version')}); update VYUK first "
            "so nothing is misread")
    return incoming


def plan_import(incoming: dict) -> tuple[dict, dict]:
    planned: dict = {}
    skipped = {"secret": [], "state_or_consent": [], "unknown": [],
               "invalid": [], "clamped": []}
    for raw_key, value in incoming.items():
        key = str(raw_key)
        if secret_shaped_key(key):
            skipped["secret"].append(key)
            continue
        if key not in _KNOWN:
            skipped["unknown"].append(key)
            continue
        if _never_travels(key):
            skipped["state_or_consent"].append(key)
            continue
        ok, coerced = _coerce(key, value)
        if not ok or not _valid_shape(key, coerced):
            skipped["invalid"].append(key)
            continue
        bounds = _RANGES.get(key)
        if bounds is not None and coerced != value:
            try:
                numeric = float(value)
            except (TypeError, ValueError, OverflowError):
                numeric = None
            if isinstance(value, int) and not isinstance(
                    value, bool) and not bounds[0] <= value <= bounds[1]:
                skipped["clamped"].append(key)
            elif numeric is not None and math.isfinite(numeric) \
                    and not bounds[0] <= numeric <= bounds[1]:
                skipped["clamped"].append(key)
            elif isinstance(value, str) and re.fullmatch(
                    r"[+-]?\d+", value.strip()) and len(
                    value.strip().lstrip("+-")) > 18:
                skipped["clamped"].append(key)
        planned[key] = coerced
    return planned, skipped


def import_changes(store, planned: dict) -> tuple[list, list]:
    stored = set(str(key) for key in store.allKeys())
    changed: list = []
    unchanged: list = []
    for key, value in planned.items():
        if key not in _KNOWN:
            raise ValueError(
                "unknown setting %r cannot be compared" % (key,))
        if key in stored:
            raw_current = store.value(key)
            if isinstance(value, bool) and isinstance(
                    raw_current, int) and not isinstance(
                    raw_current, bool):
                changed.append(key)
                continue
            ok, current = _coerce(key, raw_current)
            if not ok:
                current = raw_current
        else:
            current = _KNOWN[key][1]
        if _same_value(current, value):
            unchanged.append(key)
        else:
            changed.append(key)
    return changed, unchanged


def _same_value(current, value) -> bool:
    if isinstance(current, bool) or isinstance(value, bool):
        return current is value
    if isinstance(current, (int, float)) \
            and isinstance(value, (int, float)):
        return float(current) == float(value)
    return current == value


def apply_import(store, planned: dict) -> None:
    if not isinstance(planned, dict):
        raise ValueError("planned settings must be a mapping")
    for key, value in planned.items():
        if secret_shaped_key(key):
            raise ValueError(
                "secret-shaped setting %r cannot be imported" % (key,))
        if key not in _KNOWN:
            raise ValueError(
                "unknown setting %r cannot be imported" % (key,))
        if _never_travels(key):
            raise ValueError(
                "setting %r must be chosen on this PC and cannot "
                "be imported" % (key,))
        ok, coerced = _coerce(key, value)
        if not ok or coerced != value or not _valid_shape(key, value):
            raise ValueError(
                "setting %r has a value in the wrong shape" % (key,))
    stored = set(str(key) for key in store.allKeys())
    prior: dict = {}
    for key in planned:
        prior[key] = store.value(key) if key in stored else _ABSENT
    try:
        for key, value in planned.items():
            store.setValue(key, value)
        result = store.sync()
        if result is False:
            raise RuntimeError(
                "the settings file could not be saved")
        status_fn = getattr(store, "status", None)
        if callable(status_fn):
            status = status_fn()
            name = getattr(status, "name", None) or str(status)
            if name not in ("0", "Status.NoError", "NoError"):
                raise RuntimeError(
                    "the settings file could not be saved "
                    "(QSettings status %s)" % (name,))
    except Exception:
        for key, old in prior.items():
            try:
                if old is _ABSENT:
                    store.remove(key)
                else:
                    store.setValue(key, old)
            except Exception:
                pass
        try:
            store.sync()
        except Exception:
            pass
        raise


class _Absent:
    pass


_ABSENT = _Absent()


def write_export_file(path: str, payload: dict) -> None:
    text = json.dumps(payload, indent=1, allow_nan=False)
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".vyuk-settings-",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
