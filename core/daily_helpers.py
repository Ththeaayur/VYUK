from __future__ import annotations  # INTENTIONAL (skills split B21): moved code was written under postponed evaluation.
import datetime
import json
import os
import tempfile
import threading

# ===========================================================================
# Shared store plumbing (caller-provided path only)

STORE_LOCK = threading.RLock()
# ===========================================================================

def _load_json(path) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.loads(handle.read())
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 — corrupt/missing store is empty
        return {}


def _save_json_atomic(path, data: dict) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix=os.path.basename(path) + ".", dir=directory)
    os.close(fd)
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, indent=2, ensure_ascii=False))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _parse_time(value: str) -> datetime.time | None:
    try:
        hour, minute = str(value).strip().split(":")[:2]
        return datetime.time(int(hour), int(minute))
    except (ValueError, AttributeError):
        return None


def local_zoneinfo() -> datetime.tzinfo:
    """The machine's local zone as a real IANA tzinfo when one
    can be resolved, else the current fixed offset.

    A fixed-offset snapshot (what datetime.now().astimezone()
    hands back) cannot express DST: wall-time arithmetic in it
    keeps the offset the process started with, so a daily 08:00
    repeat computed across a DST transition lands an hour off
    local time and stays off. Resolution order: the TZ
    environment variable, the /etc/localtime symlink (Linux /
    macOS), Qt's system zone (the frozen app always has Qt;
    QTimeZone reports the IANA id on Windows too), then the
    fixed offset as the honest fallback. Never raises."""
    from zoneinfo import ZoneInfo

    candidates = []
    tz_env = os.environ.get("TZ", "").strip().lstrip(":")
    if tz_env:
        candidates.append(tz_env)
    try:
        link = os.readlink("/etc/localtime")
        marker = "zoneinfo/"
        if marker in link:
            candidates.append(link.split(marker, 1)[1])
    except OSError:
        pass
    for name in candidates:
        try:
            return ZoneInfo(name)
        except Exception:  # noqa: BLE001 — try the next source
            continue
    try:
        from PySide6.QtCore import QTimeZone

        zone_id = bytes(QTimeZone.systemTimeZone().id()).decode(
            "utf-8", "replace").strip()
        if zone_id:
            return ZoneInfo(zone_id)
    except Exception:  # noqa: BLE001 — no Qt / no zone: fall back
        pass
    try:
        tz = datetime.datetime.now().astimezone().tzinfo
    except Exception:  # noqa: BLE001
        tz = None
    return tz if tz is not None else datetime.timezone.utc


