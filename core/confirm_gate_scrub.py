"""Scrub/summarize family of the confirm gate (split B18).

Pure functions only: sensitive-key masking, secret detection, and the
masked args summary. No module state lives here.
"""

import math
import re

# The canonical text scrubber (loophole batch 3, L-33): the
# secret-shaped-text patterns live in distribution_hardening
# and are re-exported here so the confirm gate, the receipts
# store and the clipboard handler all share ONE scrubber —
# never a second, divergent copy. _sanitize_value (same module)
# is the recursive dict/list form of the same scrub.
from .distribution_hardening import _dict_names_credential  # noqa: F401
from .distribution_hardening import _scrub_text  # noqa: F401
from .distribution_hardening import _sanitize_value


# Exact sensitive key NAMES (v5.45, H22b): a value under a key that
# IS one of these is masked whatever it looks like. This replaces
# the old substring test ("pin" in "spinning", "auth" in "author"
# masked innocent values): matching is on the whole normalised key
# (lowercased, non-alphanumerics stripped), never a substring.
_SENSITIVE_KEYS = frozenset({
    "password", "passwd", "pwd", "token", "accesstoken",
    "refreshtoken", "secret", "apikey", "credential",
    "credentials", "auth", "otp", "pin", "passcode",
    "privatekey", "sessiontoken",
    # Wave 3b (W-30–W-34): the exact-key rule normalises the key
    # before this lookup ("owner_pin" -> "ownerpin"), so a
    # compound PIN key evaded the set and printed in clear in
    # the confirm summary and the audit log — the normalised
    # compound forms belong here too.
    "ownerpin", "pinconfirm", "confirmpin", "newpin", "guestpin",
    "passphrase", "cookie", "authorization", "clientsecret",
})

# Decision-critical keys (v5.45, H22a): for file/app operations the
# human is deciding on the path / target / command / URL — those
# values are shown IN FULL, never clipped at 60 chars. The total
# budget is kept sane by clipping NON-critical fields harder
# (_NONCRITICAL_CLIP) and dropping them when the budget runs out.
# F-F201: the set is the registry's path/URL-valued arg keys, not
# just the v5.45 hand list — output_path alone is used by 36 tools
# (every *_record / *_report tool), and the *_path / *_dir /
# *_folder / *_url keys would otherwise mask (via the entropy
# branch) or clip at 30 chars the moment a dated filename lands
# in them. Derived from tools.get_declarations() on the live
# registry; the non-path lookalikes (direction, file_type, hourly,
# target_price, target_norm1000, source_lang, …) are deliberately
# NOT in the set — their values are labels, numbers or coordinates,
# not paths.
FULL_FIDELITY_KEYS = frozenset({
    "path", "filepath", "file", "filename", "file_name",
    "target", "destination", "dest", "source", "folder",
    "directory", "dir", "command", "url", "app", "app_name",
    "application", "link", "address", "to", "recipient",
    "output_path", "input_path", "image_path", "audio_path",
    "save_path", "target_path", "repo_path", "store_path",
    "ledger_path", "list_file", "output_dir", "output_folder",
    "save_dir", "working_dir", "working_directory",
    "workspace_dir", "data_dir", "profile_dir", "sandbox_dir",
    "art_dir", "wav_dir", "files_root", "folder_a", "folder_b",
    "path_a", "path_b", "cancel_url", "licence_url",
    "snapshot_url", "success_url", "paths", "folders", "urls",
    "from", "cc", "subject", "body", "attachments",
    "thread_id", "in_reply_to",
})

_NONCRITICAL_CLIP = 30

_KNOWN_SECRET_PREFIXES = (
    "sk-", "sk-proj-", "sk_live_", "sk_test_", "rk_live_",
    "rk_test_", "whsec_", "ghp_", "gho_", "ghu_", "ghs_", "ghr_",
    "github_pat_", "glpat-", "AIza", "xoxb-", "xoxp-", "xoxs-",
    "xoxa-", "xoxr-", "AKIA", "ASIA", "npm_", "hf_", "dop_v1_",
    "SG.", "-----BEGIN",
    "eyJ",  # base64 JSON — a JWT's header segment
)

_B64_RUN = re.compile(r"[A-Za-z0-9+/=_-]{32,}")
_HEX_RUN = re.compile(r"\b[0-9a-fA-F]{32,}\b")
_URL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_WIN_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")


def _looks_like_path(text: str) -> bool:
    """True when a VALUE is plainly a filesystem path or URL
    (F-F201): an absolute/relative path or a URL. A random token
    essentially never starts with a separator and carries more
    of them, so this shape does not launder secrets — and it is
    consulted ONLY by the entropy branch below: the known-prefix,
    hex-run and base64-run branches above still fire first, so a
    32+ char pure base64/hex token (which never contains a path
    separator pattern like this) still masks. A lone leading slash
    is not enough ("/abc…" could be a token fragment): a path
    carries at least one more separator, or a drive/UNC/URL shape."""
    t = (text or "").strip()
    if not t:
        return False
    if _URL_SCHEME.match(t):
        return True
    if _WIN_DRIVE.match(t):
        return True
    if t.startswith("\\\\"):
        return True
    if t.startswith(("/", "~/", "./", "../")):
        return t.count("/") >= 2
    return False


def _looks_like_secret(text: str) -> bool:
    """True when a VALUE's shape says secret (H22b), wherever the
    value appears: a known key prefix, a long base64/hex run, or a
    single high-entropy whitespace-free token. Ordinary prose and
    short values never match. F-F201 correction: the entropy branch
    used to fire on ordinary dated/versioned filenames (a path's
    mixed case + digits + separators read as high entropy), so
    paths are exempt from that branch — see _looks_like_path.
    The old docstring claim ("paths never match") was false for
    exactly those filenames."""
    t = (text or "").strip()
    if not t:
        return False
    if t.startswith(_KNOWN_SECRET_PREFIXES):
        return True
    if len(t) < 20:
        return False
    if _HEX_RUN.search(t) and len(t) >= 32 and " " not in t:
        return True
    if " " not in t and len(t) >= 32 and _B64_RUN.fullmatch(t):
        has_mix = (any(c.islower() for c in t)
                   and any(c.isupper() for c in t)
                   and any(c.isdigit() for c in t))
        if has_mix:
            return True
    if " " not in t and 20 <= len(t) <= 512:
        # F-F201: a value that is plainly a path or URL is not a
        # secret token, whatever its entropy reads as.
        if _looks_like_path(t):
            return False
        # Shannon entropy over the token: random keys sit > ~4.2
        # bits/char; English words and repeated padding sit below.
        # charset >= 2 (was 3): a long lowercase+digit token
        # (base32-style) has charset 2 and used to evade this
        # branch entirely — too few character classes, but still
        # a random-looking token. Paths are exempt above, so
        # ordinary filenames still do not mask.
        if len(set(t)) < 19:
            return False
        freq: dict[str, int] = {}
        classes = 0
        for ch in t:
            freq[ch] = freq.get(ch, 0) + 1
            if ch.islower():
                classes |= 1
            elif ch.isupper():
                classes |= 2
            elif ch.isdigit():
                classes |= 4
            elif not ch.isalnum():
                classes |= 8
        n = len(t)
        entropy = -sum((c / n) * math.log2(c / n) for c in freq.values())
        charset = bin(classes).count("1")
        if entropy >= 4.2 and charset >= 2:
            return True
    return False





# ---------------------------------------------------------------------------
# Args summary (masked — safe to show on screen and to log)
# ---------------------------------------------------------------------------


_ANSI_CSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[@-Z\\-_]")
_DISPLAY_STRIP = dict.fromkeys(
    [0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0xFEFF, 0x061C]
    + list(range(0x202A, 0x202F)) + list(range(0x2066, 0x206A)))


def clean_display_text(text) -> str:
    out = _ANSI_CSI.sub("", str(text))
    out = out.translate(_DISPLAY_STRIP)
    return "".join(
        ch if (ch >= " " and ch != "\x7f") else " " for ch in out)


def _mask_nested(value):
    """A nested value with every string leaf masked.

    A dict/list under a generic (non-decision-critical) key is
    opaque: a short string inside it ("hunter2") is shaped
    exactly like an innocent label ("hello"), so no shape rule
    can tell a nested secret from a nested label — and
    _sanitize_value alone leaves it in clear (verified in
    process: it masks only sensitive key names and secret
    shapes). The fail-closed rendering therefore masks every
    string leaf and keeps only the structure (keys, numbers,
    bools, None), so the human still sees WHAT was passed
    without ever seeing a nested secret. Decision-critical
    keys never reach this function: they render through
    _scrub_text instead (F-F201).
    """
    if isinstance(value, dict):
        return {key: _mask_nested(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_mask_nested(item) for item in value]
    if isinstance(value, str):
        return "•••"
    return value


def _is_sensitive(key: str) -> bool:
    """Exact-key sensitivity (H22b): the normalised key must BE a
    sensitive name — substrings no longer mask ("spinning" carries
    "pin" and "author" carries "auth"; both are innocent)."""
    normalised = re.sub(r"[^a-z0-9]", "", str(key).lower())
    if normalised in _SENSITIVE_KEYS:
        return True
    return normalised.endswith((
        "token", "secret", "password", "passphrase", "apikey",
        "credential", "credentials"))


def summarize_args(args: dict | None, limit: int = 300,
                   verbatim_keys=frozenset()) -> str:
    """One-line, masked summary of tool args for display and logging.

    v5.45 (H22) presentation rules, F-F201 precedence:
    * Masking is by VALUE SHAPE + exact sensitive key names
      (_looks_like_secret / _is_sensitive) — EXCEPT that the
      decision-critical keys below outrank the secret shape: a
      value under an exact sensitive key name still masks first
      (a value under key "token" IS a secret, whatever it looks
      like — the audit module's precedence, applied here), but a
      decision-critical value is shown in full even when its
      shape reads secret-like (a dated path's entropy used to
      mask it, so the human approved file writes blind).
    * Decision-critical keys (FULL_FIDELITY_KEYS — paths, targets,
      commands, URLs, app names) and caller-named `verbatim_keys`
      are shown IN FULL, first, exempt from clipping (the v5.3 H1
      run_command precedent, generalised): a clipped path is an
      unreadable decision.
    * Non-critical fields are clipped harder (_NONCRITICAL_CLIP)
      and dropped once the `limit` budget is spent, so the total
      stays sane without ever eating the critical fields. When
      critical fields alone exceed `limit`, they still win — the
      summary is then longer than `limit`, deliberately."""
    if not args:
        return "(no arguments)"
    # Loophole batch 3 (L-33): a call whose args NAME a credential
    # — {"key": "my_password", "value": "hunter2"} — carries the
    # secret in a sibling value under a generic key, which neither
    # the sensitive-key rule nor the value-shape rule can see.
    # When the args name a credential, every non-decision-critical
    # value is masked (it is the credential itself or adjacent to
    # it). Decision-critical values are still shown — the human is
    # deciding on them — but scrubbed, so a credential shape
    # inside a command or URL ("curl -u alice:pass …") masks
    # while the rest of the command stays readable.
    names_cred = _dict_names_credential(args) \
        if isinstance(args, dict) else False
    critical_parts = []
    normal_parts = []
    for key in sorted(args, key=str):
        value = args[key]
        if isinstance(value, (dict, list, tuple)):
            # Nested values are sanitised recursively FIRST: a
            # secret under a generic key inside a nested dict/list
            # ("cfg={'v': 'hunter2'}") used to be repr()'d in
            # clear onto the popup and into activity.log. Only
            # the sanitised structure is ever rendered, never
            # the raw one; _sanitize_value masks sensitive key
            # names at every nesting level and scrubs secret
            # shapes out of nested strings.
            text = repr(_sanitize_value(value))
        else:
            text = value if isinstance(value, str) else repr(value)
        if _is_sensitive(key):
            # Exact sensitive key name: masked whatever it looks
            # like — this outranks the decision-critical display.
            normal_parts.append(f"{key}=•••")
            continue
        if key in verbatim_keys or str(key).lower() in FULL_FIDELITY_KEYS:
            # F-F201: decision-critical wins over the secret shape.
            # A dated/versioned path, target, command or URL is
            # shown in full even when its entropy reads secret-like.
            # L-33: the credential SHAPES inside it still mask.
            critical_parts.append(f"{key}={_scrub_text(text)}")
            continue
        if names_cred or _looks_like_secret(text):
            normal_parts.append(f"{key}=•••")
            continue
        if isinstance(value, (dict, list, tuple)):
            # Opaque nested structure under a generic key: its
            # string leaves are masked wholesale (see
            # _mask_nested) — _sanitize_value above already
            # handled the sensitive-key / secret-shape leaves,
            # but a short string under a generic nested key is
            # indistinguishable from an innocent label, so the
            # leaves cannot be shown at all.
            text = repr(_mask_nested(value))
        if len(text) > _NONCRITICAL_CLIP:
            text = text[: _NONCRITICAL_CLIP - 3] + "..."
        normal_parts.append(f"{key}={text}")
    head = ", ".join(critical_parts)
    if not normal_parts:
        return clean_display_text(head) if head else "(no arguments)"
    budget = limit - (len(head) + 2 if head else 0)
    kept = []
    used = 0
    for part in normal_parts:
        extra = len(part) + (2 if kept else 0)
        if kept and used + extra > budget:
            continue
        if not kept and len(part) > max(budget, _NONCRITICAL_CLIP + 8):
            part = part[: max(budget, 8) - 3] + "..." if budget >= 8 else part
        kept.append(part)
        used += extra
    summary = ", ".join(kept)
    if head:
        return clean_display_text(
            f"{head}, {summary}" if summary else head)
    return clean_display_text(summary)
