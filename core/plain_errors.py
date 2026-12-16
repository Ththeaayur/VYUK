import json
import re
import socket
import ssl
import urllib.error

_GENERIC = (
    "Something went wrong inside VYUK. Try again; if it keeps "
    "happening, restart VYUK."
)

_ERRNO_LINES = {
    1: "VYUK was not allowed to do that. Check the permission "
       "for that file or app, then try again.",
    2: "That file or folder could not be found. Check the name "
       "or place, then try again.",
    3: "That folder could not be found. Check the name or "
       "place, then try again.",
    4: "That was interrupted before it finished. Try again.",
    5: "That could not be read or written. Check the file or "
       "device, then try again.",
    9: "That file or connection is no longer open. Try again.",
    11: "That is busy right now. Wait a moment, then try again.",
    13: "Permission was denied for that file or folder. Check "
        "its permissions, or close anything using it, then try "
        "again.",
    16: "That is busy right now. Close anything using it, then "
        "try again.",
    17: "That file or folder already exists. Use a different "
        "name, or remove the old one first.",
    20: "That place is not a folder. Pick a folder, then try "
        "again.",
    21: "That is a folder, not a file. Pick a file, then try "
        "again.",
    22: "That value was not accepted. Check it, then try again.",
    24: "VYUK has too many files open right now. Restart VYUK, "
        "then try again.",
    26: "That file is in use. Close anything using it, then try "
        "again.",
    28: "There is no space left on the disk. Free some space, "
        "then try again.",
    30: "That place cannot be written to. Pick a different "
        "place, then try again.",
    32: "The connection closed early. Try again.",
    36: "That file name or place is too long for this PC. Use a "
        "shorter name or a folder closer to the top.",
    39: "That folder is not empty. Empty it first, or pick a "
        "different folder.",
    40: "That shortcut points back on itself. Pick the real "
        "file or folder instead.",
    110: "That took too long and timed out. Check the "
         "connection, then try again.",
    122: "The disk space allowed for this is used up. Free some "
         "space, then try again.",
}

_WINERROR_LINES = {
    5: _ERRNO_LINES[13],
    32: "That file is open in another app. Close it there, "
        "then try again.",
    123: "That file name is not allowed on this PC. Use a "
         "different name, then try again.",
    145: _ERRNO_LINES[39],
    183: _ERRNO_LINES[17],
    206: _ERRNO_LINES[36],
    1223: "That was cancelled, so nothing was changed.",
}

_TECHNICAL_MARKERS = (
    "traceback",
    "object has no attribute",
    "unexpected keyword argument",
    "missing 1 required",
    "missing 2 required",
    "positional argument",
    "nonetype",
    "not subscriptable",
    "not callable",
    "not iterable",
    "list index out of range",
    "tuple index out of range",
    "string index out of range",
    "invalid literal for",
    "invalid port",
    "invalid url",
    "url has an invalid",
    "proxy error",
    "unsupported operand",
    "unhashable type",
    "codec can't",
    "codec cannot",
    "can't decode byte",
    "cannot decode byte",
    "expecting value: line",
    "expecting property name",
    "extra data: line",
    "unterminated string",
    "division by zero",
    "float division",
    "maximum recursion",
    "recursion depth",
    "nameerror",
    "attributeerror",
    "typeerror",
    "valueerror",
    "keyerror",
    "indexerror",
    "runtimeerror",
    "importerror",
    "modulenotfounderror",
    "oserror",
    "permissionerror",
    "filenotfounderror",
    "connectionerror",
    "timeouterror",
    "jsondecodeerror",
    "unicodedecodeerror",
    "sqlite3.",
    "no such table",
    "no such column",
    "database is locked",
    "operationalerror",
    "integrityerror",
    "winerror",
    "errno",
    "stack trace",
    "null pointer",
    "segmentation",
    "bidigeneratecontent",
    "resource_exhausted",
    "invalid_grant",
    "unauthenticated",
    "getaddrinfo",
    "name resolution",
    "dns failed",
    "connection refused",
    "connection reset",
    "broken pipe",
    "certificate verify failed",
    "certificate_verify_failed",
    "ssl handshake",
    "ssl:",
    "tlsv1",
    "wrong version number",
    "eof occurred in violation",
    "tunnel connection failed",
    "proxy authentication required",
    "urlopen error",
    "timed out after",
)

_TYPE_PREFIX = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Warning|"
    r"Interrupt|Exit|Failure|Timeout|Refused|Denied)\s*[:\-]\s*")
_ERRNO_TEXT = re.compile(
    r"\[(?:Errno|WinError)\s*-?\d+\]\s*", re.IGNORECASE)
_HTTP_CODE = re.compile(
    r"\bHTTP(?:/\d(?:\.\d)?)?\s*[1-5]\d\d\b", re.IGNORECASE)
_HEX_ADDRESS = re.compile(r"\b0x[0-9a-fA-F]{6,}\b")
_ABS_PATH = re.compile(
    r"(?:/[A-Za-z0-9_.\-]+){2,}/?"
    r"|[A-Za-z]:\\(?:[^\\/:*?\"<>|\r\n]+\\)*[^\\/:*?\"<>|\r\n]*")
_URL = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)
_CODE_LIKE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+){2,}\b")


def _basename(match):
    path = match.group(0)
    base = path.rstrip("/\\").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return base or path


def _clean_url(match):
    url = match.group(0).rstrip(".,;:)")
    url = url.split("?", 1)[0].split("#", 1)[0]
    scheme, _, rest = url.partition("://")
    if "@" in rest:
        rest = rest.rsplit("@", 1)[1]
    return scheme + "://" + rest


def sanitize_error_text(text, *, limit=240):
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return ""
    low = cleaned.lower()
    if "traceback" in low:
        return ""
    http = _HTTP_CODE.search(cleaned)
    if http and len(cleaned) < 90:
        if " 5" in http.group(0) or "/5" in http.group(0):
            return (
                "The service is having trouble right now. "
                "Try again in a little while.")
        return (
            "The service refused that request. Check the "
            "details, then try again.")
    cleaned = _ERRNO_TEXT.sub("", cleaned)
    cleaned = _TYPE_PREFIX.sub("", cleaned)
    cleaned = _HTTP_CODE.sub("the service", cleaned)
    cleaned = _HEX_ADDRESS.sub("", cleaned)
    urls = []

    def _stash_url(match):
        urls.append(_clean_url(match))
        return "URLPLACEHOLDER" + str(len(urls) - 1)

    cleaned = _URL.sub(_stash_url, cleaned)
    cleaned = _ABS_PATH.sub(_basename, cleaned)
    for index, url in enumerate(urls):
        cleaned = cleaned.replace(
            "URLPLACEHOLDER" + str(index), url)
    cleaned = cleaned.strip(" \t\r\n:;-")
    low = cleaned.lower()
    hits = [low.find(marker) for marker in _TECHNICAL_MARKERS
            if marker in low]
    if hits:
        cut = min(hits)
        prefix = cleaned[:cut].rstrip(" \t:;(-")
        prefix_low = prefix.lower()
        if (len(prefix) >= 12
                and not any(marker in prefix_low
                            for marker in _TECHNICAL_MARKERS)):
            if prefix[-1] not in ".!?":
                prefix += "."
            return (prefix + " Check the details, then try "
                    "again.")[:limit]
        return ""
    if len(_CODE_LIKE.findall(cleaned)) >= 2:
        return ""
    if len(cleaned) > limit:
        cleaned = cleaned[:limit - 3].rstrip() + "..."
    return cleaned


def _sentence(text):
    cleaned = sanitize_error_text(text)
    if not cleaned:
        return ""
    cleaned = cleaned[0].upper() + cleaned[1:]
    if cleaned[-1] not in ".!?":
        cleaned += "."
    return cleaned


def _with_name(line, filename):
    name = str(filename or "").strip()
    if not name:
        return line
    name = _ABS_PATH.sub(_basename, name)
    if len(name) > 80:
        name = name[:37] + "..." + name[-40:]
    if name.lower() in line.lower():
        return line
    first, _, rest = line.partition(". ")
    return first + " (" + name + "). " + rest if rest else line


def _network_plain_line(exc):
    seen = exc
    for _ in range(4):
        if isinstance(seen, urllib.error.HTTPError):
            code = int(getattr(seen, "code", 0) or 0)
            if code == 407:
                return ("The network proxy would not let VYUK "
                        "through without a sign-in. Check the "
                        "proxy settings on this PC, then try again.")
            if code == 429:
                return ("That service asked VYUK to slow down. "
                        "Wait a little while, then try again.")
            if code >= 500:
                return ("The service is having trouble right now. "
                        "Try again in a little while.")
            if code in (401, 403):
                return ("That service refused the request. Check "
                        "the sign-in or permission for it, then "
                        "try again.")
            if code == 404:
                return ("That page or file could not be found. "
                        "Check the address, then try again.")
            return ("The service refused that request. Check the "
                    "details, then try again.")
        if isinstance(seen, urllib.error.URLError):
            reason = getattr(seen, "reason", None)
            if reason is None or reason is seen:
                break
            seen = reason
            continue
        break
    text = str(seen or "").lower()
    if isinstance(seen, ssl.SSLCertVerificationError) or (
            "certificate" in text and (
                "verify" in text or "expired" in text
                or "self-signed" in text or "self signed" in text
                or "hostname mismatch" in text
                or "not valid for" in text)):
        return ("VYUK could not trust that site's security "
                "certificate, so it stopped. Check the PC date "
                "and time and the site address; do not sign in "
                "there until it checks out.")
    if isinstance(seen, ssl.SSLError) or "ssl" in text or (
            "tls" in text and "handshake" in text):
        return ("The secure connection could not be set up. "
                "Check the connection and the PC date and time, "
                "then try again.")
    if isinstance(seen, socket.gaierror) or (
            "getaddrinfo" in text or "name resolution" in text
            or "nodename nor servname" in text):
        return ("VYUK could not find that address. Check the "
                "spelling and the internet connection, then "
                "try again.")
    if "407" in text and "proxy" in text:
        return ("The network proxy would not let VYUK through "
                "without a sign-in. Check the proxy settings "
                "on this PC, then try again.")
    if "tunnel connection failed" in text:
        return ("The network proxy could not open that "
                "connection. Check the proxy settings on this "
                "PC, then try again.")
    if isinstance(seen, ConnectionRefusedError):
        return ("That computer refused the connection. It may "
                "be off or not accepting connections right now; "
                "try again in a little while.")
    if isinstance(seen, (TimeoutError, socket.timeout)) or (
            "timed out" in text):
        return ("That took too long and timed out. Check the "
                "connection, then try again.")
    if isinstance(seen, urllib.error.URLError):
        return ("VYUK could not reach that. Check the "
                "connection, then try again.")
    return None


def plain_error_text(exc, *, next_step=""):
    network_line = None
    if not isinstance(exc, str) and exc is not None:
        try:
            network_line = _network_plain_line(exc)
        except Exception:
            network_line = None
    if network_line:
        line = network_line
    elif isinstance(exc, str):
        line = _sentence(exc) or _GENERIC
    elif isinstance(exc, OSError):
        line = _WINERROR_LINES.get(getattr(exc, "winerror", None))
        if line is None:
            line = _ERRNO_LINES.get(exc.errno)
        if line is None:
            if isinstance(exc, (ConnectionError, TimeoutError)):
                line = (
                    "VYUK could not reach that. Check the "
                    "connection, then try again.")
            else:
                line = _sentence(str(exc)) or _GENERIC
        line = _with_name(line, getattr(exc, "filename", ""))
    elif isinstance(exc, TimeoutError):
        line = (
            "That took too long and timed out. Check the "
            "connection, then try again.")
    elif isinstance(exc, ConnectionError):
        line = (
            "VYUK could not reach that. Check the connection, "
            "then try again.")
    elif isinstance(exc, (ImportError, ModuleNotFoundError)):
        line = (
            "Part of VYUK needed for that is missing from this "
            "install. Reinstall VYUK, then try again.")
    elif isinstance(exc, json.JSONDecodeError):
        line = (
            "That data could not be read, so nothing was "
            "changed. Check the file, then try again.")
    elif isinstance(exc, UnicodeDecodeError):
        line = (
            "That file could not be read as text. Check it is "
            "the right file, then try again.")
    elif isinstance(exc, KeyError):
        line = (
            "A needed detail was missing, so nothing was done. "
            "Check the details, then try again.")
    elif isinstance(exc, MemoryError):
        line = (
            "This PC ran out of memory for that. Close some "
            "apps, then try again.")
    elif isinstance(exc, RecursionError):
        line = (
            "That kept going in circles, so VYUK stopped it. "
            "Try a smaller step.")
    elif isinstance(exc, NotImplementedError):
        line = (
            "That is not available yet. Try a different way, "
            "or ask VYUK what it can do instead.")
    elif exc is None:
        line = _GENERIC
    else:
        line = _sentence(str(exc)) or _GENERIC
    step = _sentence(next_step)
    if step and step.lower() not in line.lower():
        line = line.rstrip() + " " + step
    return line


def plain_failure(action, exc, *, next_step=""):
    name = " ".join(str(action or "").split()).strip(" .:")
    line = plain_error_text(exc, next_step=next_step)
    if not name:
        return line
    return name[0].upper() + name[1:] + " did not work. " + line
