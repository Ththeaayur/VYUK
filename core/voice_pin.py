"""Voice PIN: the owner-set spoken unlock for a voice session.

The owner sets a 4 to 8 digit PIN in Settings; a voice session
that says it as a whole utterance ("voice PIN 1234") is marked
proven owner for that session only. A new session starts
unproven again. With no PIN stored there is no voice unlock
path at all.

Storage goes through the secrets store at data/voice_pin.bin,
0600, never inside a backup, never echoed or spoken back. The
secrets store's last-resort backend is honestly labelled
"none-plaintext" in the envelope when no backend can protect
the blob; whether that fallback may hold a PIN at all is an
open owner call, not decided here. Current behaviour is
proved and named in the round 18 worker section.

Guessing is bounded on every surface that checks a PIN (voice
unlock, profile switch, enrol, share, revoke, remove): three
wrong attempts lock that PIN for ten minutes, persisted beside
the PIN so a restart does not reset the budget. A spoken PIN
can still be overheard by anyone in the room, so it is weaker
than the on-screen unlock; it is opt-in and session-scoped.
"""

from __future__ import annotations

import hmac
import json
import math
import os
import re
import tempfile
import threading
import time
import unicodedata

PIN_FILENAME = "voice_pin.bin"
ATTEMPTS_FILENAME = "voice_pin_attempts.json"
MIN_PIN_LEN = 4
MAX_PIN_LEN = 8
MAX_FAILED_ATTEMPTS = 3
LOCK_SECONDS = 600
_MAX_PIN_FILE_BYTES = 65536

_DIGIT_RUN = r"\d(?:[ ]?\d){3,7}"
_PIN_PHRASE_SEARCH_RE = re.compile(
    r"\b(?:voice[\s-]*pin|my\s+(?:voice\s+)?pin|unlock\s+voice|pin)"
    r"\s*(?:is\s+)?[:=]?\s*(\d(?:[ ]?\d){3,})",
    re.IGNORECASE)
_PIN_PHRASE_RE = re.compile(
    r"^\s*(?:please\s+)?"
    r"(?:voice\s+pin|unlock\s+voice|my\s+voice\s+pin\s+is)"
    r"\s+(" + _DIGIT_RUN + r")\s*[.!?]*\s*$",
    re.IGNORECASE)

_ATTEMPT_LOCK = threading.Lock()
_ATTEMPT_CACHE: dict = {}


def normalize_pin_digits(text) -> str | None:
    """ASCII digits for a PIN candidate, or None when any
    character is not a decimal digit. Unicode decimal digits
    fold to ASCII; digit lookalikes that no transcript can
    carry (superscripts and kin) refuse."""
    raw = str(text or "").strip().replace(" ", "")
    if not raw or len(raw) > 64:
        return None
    out = []
    for char in raw:
        try:
            out.append(str(unicodedata.decimal(char)))
        except (TypeError, ValueError):
            return None
    return "".join(out)


def _valid_pin_shape(pin) -> str | None:
    digits = normalize_pin_digits(pin)
    if digits is None:
        return None
    if not MIN_PIN_LEN <= len(digits) <= MAX_PIN_LEN:
        return None
    return digits


def parse_voice_pin_phrase(text: str) -> str | None:
    """The PIN digits when the whole utterance is a PIN phrase,
    else None. An embedded phrase inside a longer command or a
    negation never unlocks."""
    if not text:
        return None
    match = _PIN_PHRASE_RE.match(str(text))
    if not match:
        return None
    return _valid_pin_shape(match.group(1))


def redact_voice_pin_phrase(text: str) -> str:
    """The text with any PIN-phrase digits masked, for bubbles,
    history, summaries and logs. Embedded phrases mask too:
    the digits are PIN-shaped wherever they sit."""
    if not text:
        return str(text or "")

    def _mask(match):
        return match.group(0)[:match.start(1) - match.start(0)] + "****"

    return _PIN_PHRASE_SEARCH_RE.sub(_mask, str(text))


def _pin_path(data_dir: str) -> str:
    return os.path.join(data_dir, PIN_FILENAME)


def _attempts_path(data_dir: str) -> str:
    return os.path.join(data_dir, ATTEMPTS_FILENAME)


def _read_pin_file(data_dir: str) -> bytes | None:
    if os.path.islink(_pin_path(data_dir)):
        return b""
    try:
        with open(_pin_path(data_dir), "rb") as fh:
            blob = fh.read(_MAX_PIN_FILE_BYTES + 1)
    except OSError:
        return None
    if len(blob) > _MAX_PIN_FILE_BYTES:
        return b""
    return blob


def get_voice_pin(data_dir: str) -> str | None:
    """The stored voice PIN, or None when none is set or the
    store is corrupt. A stored value that is not a 4 to 8 digit
    PIN reads as corrupt, never as a longer secret."""
    from .secrets_store import unprotect_bytes

    blob = _read_pin_file(data_dir)
    if blob is None:
        return None
    try:
        return _valid_pin_shape(unprotect_bytes(blob).decode("utf-8"))
    except Exception:
        return None


def voice_pin_state(data_dir: str) -> str:
    """'set', 'unset' or 'corrupt': a PIN file that exists but
    cannot be read as a PIN is corrupt, not unset, so recovery
    wording can name replacing it instead of claiming none."""
    if get_voice_pin(data_dir) is not None:
        return "set"
    if os.path.exists(_pin_path(data_dir)):
        return "corrupt"
    return "unset"


def has_voice_pin(data_dir: str) -> bool:
    return get_voice_pin(data_dir) is not None


def _loads_no_duplicates(text):
    def hook(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError("duplicate key")
            out[key] = value
        return out
    return json.loads(text, object_pairs_hook=hook)


def _load_attempts(data_dir: str, now: float) -> dict:
    path = _attempts_path(data_dir)
    try:
        if os.path.islink(path):
            raise OSError("linked attempts")
        with open(path, "rb") as fh:
            raw = fh.read(65537)
        if len(raw) > 65536:
            raise OSError("oversized attempts")
        data = _loads_no_duplicates(raw.decode("utf-8"))
    except FileNotFoundError:
        return {"failed": 0, "locked_until": 0.0}
    except (OSError, ValueError):
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = now
        return {"failed": MAX_FAILED_ATTEMPTS,
                "locked_until": min(mtime + LOCK_SECONDS,
                                    now + LOCK_SECONDS)}
    if not isinstance(data, dict):
        return {"failed": MAX_FAILED_ATTEMPTS,
                "locked_until": now + LOCK_SECONDS}
    failed = data.get("failed")
    if isinstance(failed, bool) or not isinstance(failed, int) \
            or failed < 0:
        failed = MAX_FAILED_ATTEMPTS
    failed = min(failed, MAX_FAILED_ATTEMPTS)
    locked_until = data.get("locked_until")
    try:
        locked_value = float(locked_until)
    except (TypeError, ValueError, OverflowError):
        locked_value = float("nan")
    if isinstance(locked_until, bool) \
            or not isinstance(locked_until, (int, float)) \
            or not math.isfinite(locked_value):
        locked_value = now + LOCK_SECONDS if failed else 0.0
    return {"failed": failed,
            "locked_until": min(locked_value,
                                now + LOCK_SECONDS)}


def _merged_attempts(data_dir: str, now: float) -> dict:
    state = _load_attempts(data_dir, now)
    cached = _ATTEMPT_CACHE.get(os.path.abspath(data_dir))
    if cached:
        state = {
            "failed": max(state["failed"], cached["failed"]),
            "locked_until": max(state["locked_until"],
                                cached["locked_until"]),
        }
    return state


def _save_attempts(data_dir: str, state: dict) -> None:
    _ATTEMPT_CACHE[os.path.abspath(data_dir)] = dict(state)
    path = _attempts_path(data_dir)
    try:
        os.makedirs(data_dir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=data_dir, prefix=".pin-try-")
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, json.dumps(state).encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except (OSError, NameError):
            pass


def _clear_attempts(data_dir: str) -> None:
    _ATTEMPT_CACHE.pop(os.path.abspath(data_dir), None)
    try:
        os.unlink(_attempts_path(data_dir))
    except OSError:
        pass


def _valid_now(now_epoch):
    if now_epoch is None:
        return time.time()
    if isinstance(now_epoch, bool):
        return None
    try:
        value = float(now_epoch)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def pin_lock_seconds_remaining(data_dir: str,
                               now_epoch: float | None = None) -> int:
    """Seconds until PIN checks for this data dir unlock, 0
    when not locked. Never more than the lock window, whatever
    the clock did."""
    now = _valid_now(now_epoch)
    if now is None:
        return LOCK_SECONDS
    with _ATTEMPT_LOCK:
        state = _merged_attempts(data_dir, now)
    remaining = state["locked_until"] - now
    if remaining <= 0:
        return 0
    return int(math.ceil(min(remaining, LOCK_SECONDS)))


def check_voice_pin(data_dir: str, pin: str,
                    now_epoch: float | None = None) -> bool:
    """True only when a PIN is stored, the PIN is not locked,
    and the candidate matches exactly. Three wrong attempts
    lock the PIN for ten minutes on every checking surface;
    the correct PIN is refused while locked. Guesses against
    an unset PIN spend no budget."""
    stored = get_voice_pin(data_dir)
    if stored is None:
        return False
    now = _valid_now(now_epoch)
    if now is None:
        return False
    candidate = _valid_pin_shape(pin)
    if candidate is None:
        return False
    with _ATTEMPT_LOCK:
        state = _merged_attempts(data_dir, now)
        if state["locked_until"] > now:
            return False
        if hmac.compare_digest(candidate, stored):
            if state["failed"] or state["locked_until"]:
                _clear_attempts(data_dir)
            return True
        failed = state["failed"] + 1
        locked_until = (now + LOCK_SECONDS
                        if failed >= MAX_FAILED_ATTEMPTS else 0.0)
        _save_attempts(data_dir, {"failed": failed,
                                  "locked_until": locked_until})
        return False


def _write_pin_file(data_dir: str, blob: bytes) -> str:
    os.makedirs(data_dir, exist_ok=True)
    path = _pin_path(data_dir)
    fd, tmp = tempfile.mkstemp(dir=data_dir, prefix=".voice-pin-")
    try:
        os.fchmod(fd, 0o600)
        view = memoryview(blob)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    try:
        from .secrets_store import tighten_windows_file_acl

        tighten_windows_file_acl(path)
    except Exception:
        pass
    return path


def _delete_pin_file(data_dir: str) -> None:
    path = _pin_path(data_dir)
    envelope = _read_pin_file(data_dir)
    try:
        os.unlink(path)
    except FileNotFoundError:
        envelope = envelope
    except OSError:
        if os.path.exists(path):
            raise
    try:
        from .secrets_store import delete_protected

        delete_protected(
            key_id=f"voice-pin:{os.path.abspath(data_dir)}",
            envelope=envelope)
    except Exception:
        pass
    _clear_attempts(data_dir)


def set_voice_pin(data_dir: str, pin: str) -> str:
    """Store the voice PIN for this data dir through the
    secrets store. 4 to 8 digits; anything else raises
    ValueError in plain words. An empty PIN clears it and
    raises OSError when the file cannot be removed, so a
    failed clear never reads as cleared. Setting or clearing
    resets the guess budget. Returns the path written."""
    from .secrets_store import protect_bytes

    if not str(pin or "").strip():
        _delete_pin_file(data_dir)
        return _pin_path(data_dir)
    digits = _valid_pin_shape(pin)
    if digits is None:
        raise ValueError(
            "A voice PIN is 4 to 8 digits - nothing else.")
    blob = protect_bytes(
        digits.encode("utf-8"),
        key_id=f"voice-pin:{os.path.abspath(data_dir)}")
    path = _write_pin_file(data_dir, blob)
    _clear_attempts(data_dir)
    return path


def resolve_owner_pin_dir(base) -> str:
    """The one directory the owner's PIN lives in: the migrated
    owner profile root when a PIN is stored there, else the
    base data dir. Every owner-PIN surface resolves through
    here so two different PINs can never both be live."""
    owner_root = os.path.join(str(base), "profiles", "owner")
    expected = os.path.join(
        os.path.realpath(str(base)), "profiles", "owner")
    if not os.path.islink(owner_root) \
            and os.path.normcase(os.path.realpath(owner_root)) \
            == os.path.normcase(expected) \
            and has_voice_pin(owner_root):
        return owner_root
    return str(base)


def set_owner_voice_pin(base, pin: str) -> str:
    """Set or clear the owner's PIN, scrubbing the other
    possible location so no stale PIN can resurrect. Refuses a
    PIN equal to the second person's. Returns the path."""
    base = str(base)
    owner_root = os.path.join(base, "profiles", "owner")
    guest_root = os.path.join(base, "profiles", "guest")
    if str(pin or "").strip():
        digits = _valid_pin_shape(pin)
        if digits is None:
            raise ValueError(
                "A voice PIN is 4 to 8 digits - nothing else.")
        guest_pin = (None if os.path.islink(guest_root)
                     else get_voice_pin(guest_root))
        if guest_pin is not None and hmac.compare_digest(
                digits, guest_pin):
            raise ValueError(
                "That PIN is already the second person's PIN - "
                "pick a different one.")
        owner_real = os.path.isdir(owner_root) \
            and not os.path.islink(owner_root)
        target = owner_root if owner_real else base
        other = base if target == owner_root else owner_root
        path = set_voice_pin(target, digits)
        if other == base or owner_real:
            if has_voice_pin(other) or os.path.exists(
                    _pin_path(other)):
                _delete_pin_file(other)
        return path
    _delete_pin_file(base)
    if not os.path.islink(owner_root):
        _delete_pin_file(owner_root)
    return _pin_path(base)
