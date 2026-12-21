_GENERIC = (
    "Something went wrong inside VYUK. Try again; if it keeps "
    "happening, restart VYUK."
)


def _facade(name):
    try:
        import voice_assistant.core.gui_facade as facade
    except Exception:
        import core.gui_facade as facade
    return getattr(facade, name)


def plain_error_text(exc, *, next_step=""):
    try:
        return _facade("plain_error_text")(exc, next_step=next_step)
    except Exception:
        return _GENERIC


def plain_failure(action, exc, *, next_step=""):
    try:
        return _facade("plain_failure")(
            action, exc, next_step=next_step)
    except Exception:
        name = " ".join(str(action or "").split()).strip(" .:")
        if name:
            return name[0].upper() + name[1:] + " did not work. " + _GENERIC
        return _GENERIC


def sanitize_error_text(text, *, limit=240):
    try:
        return _facade("sanitize_error_text")(text, limit=limit)
    except Exception:
        return ""


_TECHNICAL = (
    "traceback", "[errno", "[winerror", "object has no attribute",
    "unexpected keyword argument", "nonetype", "not subscriptable",
    "list index out of range", "invalid literal for",
    "modulenotfounderror", "attributeerror", "typeerror:",
    "valueerror:", "keyerror:", "runtimeerror:", "oserror:",
    "execution failed:", "resource_exhausted", "invalid_grant",
    "bidigeneratecontent", "getaddrinfo",
)


_HIDDEN = frozenset(
    "\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e"
    "\u2060\u2066\u2067\u2068\u2069\ufeff")


def clean_display_text(text, *, limit=240, multiline=False):
    if not isinstance(text, str):
        return ""
    kept = "".join(
        ch for ch in text
        if ch not in _HIDDEN
        and (ch in "\n\t" or (ch.isprintable() and ord(ch) >= 32)))
    if multiline:
        cleaned = "\n".join(
            " ".join(line.split()) for line in kept.splitlines())
    else:
        cleaned = " ".join(kept.split())
    if limit and len(cleaned) > limit:
        cleaned = cleaned[:max(0, limit - 1)].rstrip() + "\u2026"
    return cleaned


def clean_count(value, *, cap=999999999):
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, min(value, cap))


def plain_display_text(text):
    original = str(text or "")
    low = original.lower()
    if not any(marker in low for marker in _TECHNICAL):
        return original
    cleaned = sanitize_error_text(original, limit=400)
    return cleaned or _GENERIC
