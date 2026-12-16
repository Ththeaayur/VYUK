import json
import os
import tempfile
from pathlib import Path


def _draft_path(path=None):
    if path is not None:
        return Path(path)
    from .config import DATA_DIR

    return Path(DATA_DIR) / "email_compose_draft.json"


def save_compose_draft(values, path=None):
    target = _draft_path(path)
    clean = {
        "to": str((values or {}).get("to") or ""),
        "subject": str((values or {}).get("subject") or ""),
        "body": str((values or {}).get("body") or ""),
        "attachments": [str(item) for item in
                        (values or {}).get("attachments") or []],
        "mode": str((values or {}).get("mode") or "compose"),
    }
    if not (clean["to"].strip() or clean["subject"].strip()
            or clean["body"].strip() or clean["attachments"]):
        return clear_compose_draft(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=target.name + ".", dir=str(target.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(clean, handle)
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


def load_compose_draft(path=None):
    try:
        data = json.loads(
            _draft_path(path).read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    clean = {
        "to": str(data.get("to") or ""),
        "subject": str(data.get("subject") or ""),
        "body": str(data.get("body") or ""),
        "attachments": [str(item) for item in
                        data.get("attachments") or []
                        if isinstance(item, str)],
        "mode": str(data.get("mode") or "compose"),
    }
    if not (clean["to"].strip() or clean["subject"].strip()
            or clean["body"].strip() or clean["attachments"]):
        return None
    return clean


def clear_compose_draft(path=None):
    try:
        _draft_path(path).unlink()
    except FileNotFoundError:
        return True
    except Exception:
        return False
    return True
