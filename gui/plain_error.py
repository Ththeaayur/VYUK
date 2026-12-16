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


def plain_display_text(text):
    original = str(text or "")
    low = original.lower()
    if not any(marker in low for marker in _TECHNICAL):
        return original
    cleaned = sanitize_error_text(original, limit=400)
    return cleaned or _GENERIC
