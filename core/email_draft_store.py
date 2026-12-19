import json
import os
import tempfile
from pathlib import Path

_SLOT_FILES = {
    "compose": "email_compose_draft.json",
    "reply": "email_reply_draft.json",
}
_MAX_BODY_CHARS = 1000000
_MAX_FIELD_CHARS = 2000
_MAX_ATTACHMENTS = 20


def _slot(mode):
    return mode if mode in _SLOT_FILES else "compose"


def _draft_path(path=None, mode="compose"):
    if path is not None:
        return Path(path)
    from .config import DATA_DIR
    from .profiles import profile_store_path

    name = _SLOT_FILES[_slot(mode)]
    return profile_store_path(name, legacy=Path(DATA_DIR) / name)


def _clean(values):
    if not isinstance(values, dict):
        return None
    clean = {}
    for field in ("to", "subject", "body", "reply_key"):
        value = values.get(field)
        if value is None:
            value = ""
        if not isinstance(value, str):
            return None
        clean[field] = value
    if len(clean["body"]) > _MAX_BODY_CHARS:
        return None
    if len(clean["to"]) > _MAX_FIELD_CHARS \
            or len(clean["subject"]) > _MAX_FIELD_CHARS \
            or len(clean["reply_key"]) > _MAX_FIELD_CHARS:
        return None
    attachments = values.get("attachments")
    if attachments is None:
        attachments = []
    if not isinstance(attachments, list) \
            or len(attachments) > _MAX_ATTACHMENTS \
            or any(not isinstance(item, str) or not item.strip()
                   or len(item) > _MAX_FIELD_CHARS
                   for item in attachments):
        return None
    clean["attachments"] = list(dict.fromkeys(attachments))
    mode = values.get("mode")
    if mode is None:
        mode = "compose"
    if mode not in _SLOT_FILES:
        return None
    clean["mode"] = mode
    if mode == "reply" and not clean["reply_key"].strip() \
            and _has_content(clean):
        return None
    if mode == "compose":
        clean["reply_key"] = ""
    for field in ("to", "subject", "reply_key"):
        if any(ord(ch) < 32 or ord(ch) == 127
               for ch in clean[field]):
            return None
    if any(ord(ch) < 32 or ord(ch) == 127
           for item in clean["attachments"] for ch in item):
        return None
    if any((ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 127
           for ch in clean["body"]):
        return None
    return clean


def _has_content(clean):
    return bool(clean["to"].strip() or clean["subject"].strip()
                or clean["body"].strip() or clean["attachments"])


def save_compose_draft(values, path=None):
    clean = _clean(values)
    if clean is None:
        return False
    if not _has_content(clean):
        return clear_compose_draft(path, mode=clean["mode"])
    target = _draft_path(path, mode=clean["mode"])
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=target.name + ".", dir=str(target.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(clean, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, target)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except Exception:
        return False
    return True


def load_compose_draft(path=None, mode="compose"):
    try:
        data = json.loads(
            _draft_path(path, mode=mode).read_text(encoding="utf-8"))
    except Exception:
        return None
    clean = _clean(data)
    if clean is None or not _has_content(clean):
        return None
    if path is None and clean["mode"] != _slot(mode):
        return None
    return clean


def clear_compose_draft(path=None, mode="compose"):
    try:
        _draft_path(path, mode=mode).unlink()
    except FileNotFoundError:
        return True
    except Exception:
        return False
    return True
