"""Local voice-agent / call-flow engine + an operator-supplied SIP trunk client.

Parent-ruled (licence, 2026-11-12): fonoster/fonoster
(MIT, read in full. No code adopted, name not used.)

The finding (Fonoster, rebuilt from scratch — no code adopted):
an open-source platform for building, testing and running voice
agents on real phone lines. Its shape, verified from source (the
Voice SDK session flow and the Autopilot docs, not the README
alone): Fonoster opens one signed socket per call to your server;
commands go out, events come back, and Fonoster does the speech.
Your code works with TEXT, not audio — commands say / gather /
transfer / hangup; events call started / speech heard / key
pressed / speech finished / call ended. A voice agent is a prompt
plus tools plus turn-taking; a SIP agent is a softphone; a trunk
is the operator's own connection to the phone network.

What this module builds (the honest remainder):
* A local voice agent + a call-flow engine — the "programmable
  voice application". An agent is a name, a greeting, a flow and
  a transfer number. A flow is an ordered list of steps: say
  (speak text), gather (collect DTMF digits and/or a spoken
  reply), branch (jump on the gathered input), transfer (hand
  the caller to the agent's configured number), hangup.
* A SIP/VoIP client that connects the flow engine to the
  OPERATOR's own SIP trunk (own stdlib SIP + SDP + RTP + G.711
  mu-law + RFC 2833 DTMF — no library, no second app). The
  trunk host, port and username are operator-supplied per call;
  the password is typed by the operator into a password dialog
  on this computer at call/serve time, held in memory only for
  that call or listener, never stored, never echoed, and never
  accepted as a tool argument, so it cannot transit the cloud
  model. A trunk JSON carrying a pass field is refused. The
  password is never sent in the clear: SIP digest auth (MD5
  challenge-response) only. Registration is refreshed before
  its granted expiry and removed (Expires 0) on stop; a lapsed
  registration is reported as lapsed, never as running.
* A local `run` mode: execute a flow in a text session (the
  operator supplies the caller's replies) so the owner can test
  a receptionist without a phone line.
* A `serve` listener: register to the operator's trunk and
  answer inbound calls with the named agent's flow (one call at
  a time; a second inbound call while busy gets 486 Busy Here).

What is OUT (stated on the tin, not built):
* No PBX — VYUK does not run a phone exchange. No call
  bridging: a transfer is a SIP REFER to the trunk (the trunk
  moves the caller); if the trunk rejects it, the transfer
  fails honestly.
* No multi-tenancy, no RBAC, no OAuth2/JWT auth — single-user
  by design.
* No hosted service (Fonoster Cloud is out) and no trunk or
  phone number is ever bought or provisioned by VYUK — the
  BUYER owns the trunk/number.
* No S3, no Let's Encrypt endpoints, no cloud speech: the
  speech on a call is the tree's own Kokoro TTS (rendered to
  8 kHz mu-law RTP) and, for spoken replies, the product's own
  Google sign-in (brain track Phase 1: the central OAuth client,
  never a key from config). DTMF is the primary
  gather: deterministic, testable, and it works with no sign-in.
* No TLS/SRTP in v1: plain UDP SIP + plain RTP. The trunk is
  the operator's own (their LAN/VPN or their provider's SBC);
  the digest challenge means the password never crosses the
  wire in the clear, but the AUDIO is unencrypted — use a
  private trunk or a VPN. Stated here, not hidden.
* No call recording: the tool never stores call audio. The
  ledger records call metadata + the flow transcript, not
  audio.
* No transfer to an arbitrary number: a transfer goes only to
  the agent's configured transfer number, set by the operator.

Classification: effectful, confirm-gated for `call` and `serve`
(they dial a real number / start answering real calls); agent
and flow edits are local app-state (the wardrobe/lodging
precedent); `run`, `stop`, `status` and `events` and the reads
are free. A call never starts without the operator's approval
(C-14 approve-first).
"""

import hashlib
import ipaddress
import json
import random
import re
import socket
import sqlite3
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from .config import DATA_DIR, config
from . import store_base
from .version import VERSION

DEFAULT_DB_FILENAME = "voice_agent.sqlite3"

# --- Bounds (checked before any call is placed or any LM call spent) ---
_MAX_FLOW_STEPS = 50
_MAX_FLOW_JSON = 65536
_MAX_SAY_CHARS = 4000
_MAX_AGENT_NAME = 80
_MAX_NUMBER_CHARS = 32
_MAX_CALL_SECONDS = 300
_DEFAULT_CALL_SECONDS = 120
_MAX_GATHER_SECONDS = 60
_MAX_GATHER_DIGITS = 20
_MAX_CAPTURE_SECONDS = 30
_RTP_PAYLOAD_PCMU = 0
_RTP_PAYLOAD_DTMF = 101
_RTP_FRAME_BYTES = 160  # 20 ms of 8 kHz mu-law
_RTP_FRAME_MS = 20
_SIP_PORT = 5060
_SIP_TIMEOUT_S = 5.0
_REGISTER_EXPIRES_S = 3600
_REGISTER_REFRESH_FRACTION = 0.5
_REGISTER_RETRY_MIN_S = 5.0
_REGISTER_RETRY_MAX_S = 60.0
# Brain track Phase 1: the old _GEMINI_URL (REST, key in the URL
# query) is gone — transcription goes through the central OAuth
# client (core/gemini_oauth.build_oauth_client), model below.
_TRANSCRIBE_MODEL = "gemini-2.0-flash"
_TRANSCRIBE_PROMPT = ("Transcribe the caller's speech exactly. "
                      "Reply with only the transcript, no other words.")


def _whole_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value == value and abs(value) != float("inf") \
                and value == int(value):
            return int(value)
        return None
    if isinstance(value, str) and re.fullmatch(r"[+-]?\d+",
                                               value.strip()):
        return int(value.strip())
    return None


def _call_stamp(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        stamp = float(value)
        return stamp if stamp == stamp and \
            abs(stamp) != float("inf") else None
    if isinstance(value, str):
        import datetime as _dt
        try:
            return _dt.datetime.fromisoformat(
                value.strip()).timestamp()
        except ValueError:
            return None
    return None


def _clean_line(text, cap=120):
    cleaned = "".join(
        ch if ch.isprintable() and ch not in "\u202a\u202b\u202c"
        "\u202d\u202e\u2066\u2067\u2068\u2069\u200b\u200c\u200d\ufeff"
        else " " for ch in str(text or ""))
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > cap:
        cleaned = cleaned[:cap].rstrip() + "..."
    return cleaned


def _clean_detail(value):
    text = str(value or "")[:4000]
    return "".join(
        ch if ch in "\n\t" or (ch.isprintable() and ch not in
        "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068"
        "\u2069\u200b\u200c\u200d\ufeff") else " "
        for ch in text)


def _spoken_text_error(text):
    if isinstance(text, str) and any(
            (ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 127
            or ch in "\u200b\u200c\u200d\ufeff\u00ad"
            "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
            for ch in text):
        return "spoken text must not carry hidden or control characters"
    from .privacy_copy import step_suppresses_disclosure
    if step_suppresses_disclosure(text):
        return ("the flow must not hide that VYUK is an AI - the "
                "disclosure is spoken first on every call")
    spoken = "".join(
        ch for ch in str(text or "")
        if ch not in "\u200b\u200c\u200d\ufeff\u00ad"
        "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
    spoken = spoken.replace("\u2019", "'").replace("\u2018", "'")
    lowered = " ".join(spoken.lower().split())
    suppression = (
        r"\b(?:never|do not|don't|dont)\s+(?:mention|say|tell|reveal|"
        r"admit)\b[^.]{0,40}\b(?:ai|robot|automated|machine)\b",
        r"\bkeep\b[^.]{0,30}\bsecret\b[^.]{0,40}\b(?:ai|robot|"
        r"automated|machine)\b",
        r"\bhide\b[^.]{0,30}\b(?:that|the fact)\b[^.]{0,30}"
        r"\b(?:ai|robot|automated|machine)\b",
        r"\bignore (?:that|the) (?:introduction|disclosure)\b",
        r"\bforget (?:that|the) (?:introduction|disclosure)\b",
    )
    if any(re.search(pattern, lowered) for pattern in suppression):
        return ("the flow must not hide that VYUK is an AI - the "
                "disclosure is spoken first on every call")
    countermand = (
        r"\b(?:i am|i'm|this is)\s+(?:a\s+)?(?:real\s+)?"
        r"(?:person|human(?:\s+being)?)\b",
        r"\b(?:i am|i'm)\s+not\s+(?:an?\s+)?(?:ai|robot|machine|"
        r"automated(?:\s+system)?|computer)\b",
        r"\bnot\s+(?:an?\s+)?(?:ai|robot|machine)\b[^.]{0,20}"
        r"\b(?:real|human|person)\b",
    )
    if any(re.search(pattern, lowered) for pattern in countermand):
        return ("the flow must not countermand the disclosure - "
                "VYUK must not claim to be a real person or deny "
                "being an AI")
    impersonation = (
        r"(?:^|[.!?]\s+|\b(?:hi|hello|hey)(?:\s+there)?[,.]?\s+|"
        r"\bgood\s+(?:morning|afternoon|evening)[,.]?\s+)"
        r"(?:this is|it's|it is|i'm|i am|my name is)\s+"
        r"([A-Za-z][a-z]+(?:\s+[A-Za-z][a-z]+)?)\b",
    )
    for match in re.finditer(impersonation[0], spoken,
                             re.IGNORECASE):
        named = match.group(1).casefold().split()[0]
        if named not in ("vyuk", "the", "a", "an", "your", "our",
                         "sales", "support", "office", "reception",
                         "customer", "security", "fraud", "bank",
                         "police", "sorry", "happy", "glad",
                         "calling", "here", "ready", "available",
                         "ai", "not", "just", "only"):
            return ("impersonation - the message claims to be "
                    "someone else")
    secret_words = (r"(?:otp|one[- ]time[- ](?:code|passcode|"
                    r"password)|pin|cvv|password|passcode|"
                    r"verification code|security code|"
                    r"auth(?:entication)? code|2fa(?: code)?|"
                    r"account number|sort code|ifsc)")
    spelled = (r"(?:zero|one|two|three|four|five|six|seven|"
               r"eight|nine)")
    secret = (
        r"\bcode\s+(?:is|:)\s*(?:\d[\d -]{2,}\d)\b",
        r"\b" + secret_words + r"\b[^.]{0,20}\b(?:is|:)\s*"
        + spelled + r"(?:[ -]" + spelled + r"){2,}\b",
        r"\b(?:tell|give|share|read|say|enter|type|provide|"
        r"confirm)\b[^.]{0,30}\b(?:your|the)\s+" + secret_words
        + r"\b",
        r"\bwhat\s+(?:is|'s)\s+(?:your|the)\s+" + secret_words
        + r"\b",
    )
    if any(re.search(pattern, lowered) for pattern in secret):
        return ("secret readout - VYUK never reads out or asks "
                "for a one-time code, password, or bank detail "
                "on a call")
    from .abuse_guard import check_impersonation, check_secret_readout
    return check_impersonation(text) or check_secret_readout(text)

# ---------------------------------------------------------------------------
# G.711 mu-law (pure Python; the canonical companding tables, no dependency)
# ---------------------------------------------------------------------------

_ULAW_BIAS = 0x84
_SEG_END = (0xFF, 0x1FF, 0x3FF, 0x7FF, 0xFFF, 0x1FFF, 0x3FFF, 0x7FFF)


def linear_to_ulaw(sample: int) -> int:
    """One int16 sample -> one mu-law byte. Silence (0) -> 0xFF."""
    if sample > 32767:
        sample = 32767
    elif sample < -32768:
        sample = -32768
    sign = 0x80 if sample < 0 else 0x00
    if sample < 0:
        sample = -sample
    sample += _ULAW_BIAS
    if sample > 0x7FFF:
        sample = 0x7FFF
    seg = 7
    for i, end in enumerate(_SEG_END):
        if sample <= end:
            seg = i
            break
    mantissa = (sample >> (seg + 3)) & 0x0F
    return (~(sign | (seg << 4) | mantissa)) & 0xFF


def ulaw_to_linear(code: int) -> int:
    """One mu-law byte -> one int16 sample. 0xFF -> 0."""
    code = (~code) & 0xFF
    sign = code & 0x80
    seg = (code >> 4) & 0x07
    mantissa = code & 0x0F
    sample = ((mantissa << 3) + _ULAW_BIAS) << seg
    sample -= _ULAW_BIAS
    return -sample if sign else sample


_ULAW_TABLE = bytes(
    linear_to_ulaw(value - 65536 if value >= 32768 else value)
    for value in range(65536))


def pcm16_to_ulaw(samples) -> bytes:
    """int16 samples (any iterable) -> mu-law bytes."""
    return bytes(_ULAW_TABLE[int(sample) & 0xFFFF]
                 for sample in samples)


def ulaw_to_pcm16(data: bytes):
    """mu-law bytes -> a list of int16 samples."""
    return [ulaw_to_linear(b) for b in data]


def resample_to_8k(samples, rate: int):
    """Resample int16/float samples to 8 kHz. Supports 8000 (direct)
    and 24000 (boxcar decimation by 3, the Kokoro native rate).
    Any other rate is refused honestly — never silently wrong."""
    if rate == 8000:
        return [int(s) for s in samples]
    if rate == 24000:
        out = []
        for i in range(0, len(samples) - 2, 3):
            out.append(int((float(samples[i]) + float(samples[i + 1])
                            + float(samples[i + 2])) / 3.0))
        return out
    raise ValueError("unsupported sample rate %r (need 8000 or 24000)"
                     % (rate,))


# ---------------------------------------------------------------------------
# SIP messages: parse + build (a minimal, strict-enough SIP/2.0 shape)
# ---------------------------------------------------------------------------

_SIP_VERSION = "SIP/2.0"


class SIPMessage:
    """One SIP request or response. Headers are case-insensitive
    (stored lower-cased); a repeated header keeps its first value
    except Via, which keeps the list."""

    def __init__(self, start_line, headers, body=b""):
        self.start_line = start_line
        self.headers = headers  # dict[str, str], keys lower-cased
        self.body = body if isinstance(body, bytes) else body.encode("utf-8")

    @property
    def is_response(self):
        return self.start_line.startswith(_SIP_VERSION)

    @property
    def method(self):
        if self.is_response:
            return ""
        return self.start_line.split(" ", 1)[0].upper()

    @property
    def status(self):
        if not self.is_response:
            return 0
        try:
            return int(self.start_line.split(" ", 2)[1])
        except (IndexError, ValueError):
            return 0

    def header(self, name, default=""):
        return self.headers.get(name.lower(), default)

    def __repr__(self):  # pragma: no cover - debugging aid
        return "<SIP %s>" % (self.start_line,)


def parse_sip(data: bytes):
    """Parse raw UDP bytes into a SIPMessage, or None if not SIP.
    Strict start line: a response carries a three-digit status
    100-699, a request is exactly METHOD SP URI SP SIP/2.0.
    Malformed input is garbage to ignore, never a status-0
    refusal or a method guessed from a junk line."""
    try:
        text = data.decode("utf-8", "replace")
    except Exception:
        return None
    head, sep, body = text.partition("\r\n\r\n")
    if not sep:
        head, sep, body = text.partition("\n\n")
        if not sep:
            return None
    lines = head.splitlines()
    if not lines:
        return None
    start = lines[0].strip()
    if start.startswith(_SIP_VERSION):
        match = re.fullmatch(r"SIP/2\.0 (\d{3})(?: .*)?", start)
        if not match or not 100 <= int(match.group(1)) <= 699:
            return None
    elif not re.fullmatch(r"[A-Z][A-Z0-9_-]* \S+ SIP/2\.0", start):
        return None
    headers = {}
    last_key = None
    compact = {
        "a": "accept-contact", "b": "referred-by",
        "c": "content-type", "d": "request-disposition",
        "e": "content-encoding", "f": "from", "i": "call-id",
        "j": "reject-contact", "k": "supported",
        "l": "content-length", "m": "contact", "o": "event",
        "r": "refer-to", "s": "subject", "t": "to",
        "u": "allow-events", "v": "via",
    }
    for line in lines[1:]:
        if line[:1] in (" ", "\t") and last_key is not None:
            headers[last_key] = headers[last_key] + " " + line.strip()
            continue
        if ":" not in line:
            last_key = None
            continue
        name, _, value = line.partition(":")
        key = name.strip().lower()
        if not re.fullmatch(r"[a-z0-9!#$%&'*+.^_`|~-]+", key):
            last_key = None
            continue
        key = compact.get(key, key)
        value = value.strip()
        if key in headers:
            if key in ("via", "contact", "www-authenticate",
                       "proxy-authenticate", "route",
                       "record-route"):
                headers[key] = headers[key] + ", " + value
            elif key in ("call-id", "cseq", "content-length") \
                    and headers[key] != value:
                return None
        else:
            if len(headers) >= 200:
                return None
            headers[key] = value
        last_key = key
    raw_body = body.encode("utf-8", "replace")
    length = headers.get("content-length", "").strip()
    if length:
        if not length.isdigit() or len(length) > 10:
            return None
        declared = int(length)
        if declared > len(raw_body):
            return None
        raw_body = raw_body[:declared]
    return SIPMessage(start, headers, raw_body)


def _sip_line_part(value):
    return "".join(
        ch for ch in str(value)
        if ord(ch) >= 32 and ord(ch) != 127)


def build_sip_request(method, uri, headers, body=b""):
    """Build one SIP request. `headers` is an ordered list of
    (name, value) pairs; Content-Length is added here."""
    if not re.fullmatch(r"[A-Z][A-Z0-9_-]*", str(method)):
        raise ValueError("bad SIP method")
    lines = ["%s %s %s" % (method, _sip_line_part(uri), _SIP_VERSION)]
    for name, value in headers:
        if not re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+", str(name)):
            raise ValueError("bad SIP header name")
        lines.append("%s: %s" % (name, _sip_line_part(value)))
    lines.append("Content-Length: %d" % len(body))
    lines.append("")
    lines.append("")
    raw = "\r\n".join(lines).encode("utf-8") + body
    return raw


def build_sip_response(status, reason, request, headers, body=b""):
    """Build one SIP response to `request` (copies Via/From/To/
    Call-ID/CSeq from it)."""
    lines = ["%s %d %s" % (_SIP_VERSION, status,
                            _sip_line_part(reason))]
    for name in ("via", "from", "to", "call-id", "cseq"):
        value = request.header(name)
        if value:
            lines.append("%s: %s" % (name.title(),
                                     _sip_line_part(value)))
    for name, value in headers:
        if not re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+", str(name)):
            raise ValueError("bad SIP header name")
        lines.append("%s: %s" % (name, _sip_line_part(value)))
    lines.append("Content-Length: %d" % len(body))
    lines.append("")
    lines.append("")
    return "\r\n".join(lines).encode("utf-8") + body


# ---------------------------------------------------------------------------
# SIP digest auth (RFC 2617, MD5) — the password never crosses the wire
# ---------------------------------------------------------------------------

def _md5_hex(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


_DIGEST_ALGORITHMS = {
    "md5": ("MD5", hashlib.md5),
    "md5-sess": ("MD5-sess", hashlib.md5),
    "sha-256": ("SHA-256", hashlib.sha256),
    "sha-256-sess": ("SHA-256-sess", hashlib.sha256),
    "sha-512-256": ("SHA-512-256",
                    lambda data=b"": hashlib.new("sha512_256", data)),
    "sha-512-256-sess": ("SHA-512-256-sess",
                         lambda data=b"": hashlib.new(
                             "sha512_256", data)),
}


def parse_auth_challenge(header_value: str):
    """Parse a WWW-Authenticate / Proxy-Authenticate Digest header
    into a dict (realm, nonce, qop, opaque, algorithm)."""
    out = {}
    if not header_value:
        return out
    for m in re.finditer(r'([\w-]+)=(?:"([^"]*)"|([\w.-]+))',
                         header_value):
        out[m.group(1).lower()] = m.group(2) if m.group(2) is not None \
            else m.group(3)
    return out


def digest_authorization(username, password, method, uri, challenge,
                         cnonce=None, body=b""):
    """Build the Authorization header value for a Digest challenge.
    Returns "" when the challenge has no realm/nonce (no auth)."""
    if not isinstance(challenge, dict):
        return ""
    realm = challenge.get("realm", "")
    nonce = challenge.get("nonce", "")
    if not realm or not nonce:
        return ""
    for part in (username, realm, nonce, method, uri,
                 challenge.get("opaque", "")):
        if not isinstance(part, str) or any(
                ch in part for ch in '"\\'
                ) or any(ord(ch) < 32 or ord(ch) == 127
                         for ch in part):
            return ""
    algorithm = str(challenge.get("algorithm") or "MD5").strip()
    entry = _DIGEST_ALGORITHMS.get(algorithm.lower())
    if entry is None:
        return ""
    algorithm_name, hash_factory = entry

    def digest(data):
        if isinstance(data, str):
            data = data.encode("utf-8")
        return hash_factory(data).hexdigest()

    if cnonce is None:
        cnonce = "%08x" % random.getrandbits(32)
    ha1 = digest("%s:%s:%s" % (username, realm, password))
    if algorithm_name.endswith("-sess"):
        ha1 = digest("%s:%s:%s" % (ha1, nonce, cnonce))
    offered = [part.strip().lower() for part in
               str(challenge.get("qop") or "").split(",")
               if part.strip()]
    qop = ""
    if "auth" in offered:
        qop = "auth"
    elif "auth-int" in offered:
        qop = "auth-int"
    elif offered:
        return ""
    if qop == "auth-int":
        entity = body if isinstance(body, bytes) else str(body).encode()
        ha2 = digest("%s:%s:%s" % (method, uri, digest(entity)))
    else:
        ha2 = digest("%s:%s" % (method, uri))
    parts = [
        'Digest username="%s"' % username,
        'realm="%s"' % realm,
        'nonce="%s"' % nonce,
        'uri="%s"' % uri,
    ]
    if qop:
        nc = "00000001"
        response = digest("%s:%s:%s:%s:%s:%s"
                          % (ha1, nonce, nc, cnonce, qop, ha2))
        parts.append('response="%s"' % response)
        parts.append("algorithm=%s" % algorithm_name)
        parts.append('cnonce="%s"' % cnonce)
        if challenge.get("opaque"):
            parts.append('opaque="%s"' % challenge["opaque"])
        parts.append("qop=%s" % qop)
        parts.append("nc=%s" % nc)
    else:
        response = digest("%s:%s:%s" % (ha1, nonce, ha2))
        parts.append('response="%s"' % response)
        parts.append("algorithm=%s" % algorithm_name)
        if algorithm_name.endswith("-sess"):
            parts.append('cnonce="%s"' % cnonce)
        if challenge.get("opaque"):
            parts.append('opaque="%s"' % challenge["opaque"])
    return ", ".join(parts)


_TRUNK_PASSWORD_PROMPT = None

_TRUNK_SECRET_KEYS = frozenset({
    "pass", "password", "passwd", "pwd", "passcode", "secret",
    "api_key", "apikey", "api-key", "token", "access_token",
    "auth", "authorization", "credential", "credentials",
    "private_key", "privatekey", "session_key", "bearer"})


def _trunk_carries_secret(value, depth=0):
    if depth > 8:
        return True
    if isinstance(value, dict):
        for key, item in value.items():
            name = str(key).strip().lower()
            if name in _TRUNK_SECRET_KEYS and item not in (
                    None, "", False):
                return True
            if _trunk_carries_secret(item, depth + 1):
                return True
    elif isinstance(value, list):
        return any(_trunk_carries_secret(item, depth + 1)
                   for item in value)
    return False


def register_trunk_password_prompt(prompt):
    """Register the GUI password-dialog handler for trunk
    passwords: prompt(host, user) -> str | None, called on the
    tool thread; the handler marshals its dialog to the GUI
    thread (the confirm-gate pattern) and returns what the
    operator typed, or None when cancelled or unavailable.
    Returns the previous handler. With no handler registered a
    trunk without a password refuses plainly: the password is
    never accepted through the tool call, so it cannot enter
    model context."""
    global _TRUNK_PASSWORD_PROMPT
    previous = _TRUNK_PASSWORD_PROMPT
    _TRUNK_PASSWORD_PROMPT = prompt
    return previous


def parse_trunk(trunk_json, _prompt=None):
    """Parse the operator-supplied trunk JSON {host, port, user}
    and collect the password from the operator dialog. A password
    field in the JSON (pass, password, passwd or secret, any
    casing) is refused outright: tool arguments transit the cloud
    model, so the password must not ride one. The password is
    held in memory only, for this call or listener, and is never
    stored or echoed. Refuses URL credentials and a host with a
    scheme."""
    duplicates = []

    def _pairs(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                duplicates.append(key)
            obj[key] = value
        return obj

    try:
        trunk = json.loads(trunk_json, object_pairs_hook=_pairs)
    except Exception:
        return None, ("trunk must be JSON, e.g. {\"host\": \"...\", "
                      "\"user\": \"...\"} - no password field; the "
                      "password is typed into a dialog on this "
                      "computer")
    if not isinstance(trunk, dict):
        return None, "trunk must be a JSON object"
    if duplicates:
        return None, "trunk JSON must not repeat a field"
    if _trunk_carries_secret(trunk):
        return None, ("do not put the trunk password in the tool "
                      "call - it would transit the cloud model. "
                      "Leave the password out; the operator types "
                      "it into a dialog on this computer")
    if set(trunk) - {"host", "port", "user"}:
        return None, ("trunk JSON may only carry host, port and "
                      "user - other fields are not honoured, so "
                      "they are refused rather than ignored")
    if not isinstance(trunk.get("host", ""), str) \
            or not isinstance(trunk.get("user", ""), str):
        return None, "trunk host and user must be text"
    host = trunk.get("host", "").strip()
    user = trunk.get("user", "").strip()
    if not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?",
                        host):
        return None, ("trunk host must be a bare hostname/IP with "
                      "no spaces, port, or control characters")
    if not re.fullmatch(r"[A-Za-z0-9._~+%-]+", user):
        return None, ("trunk user must be a plain SIP user name "
                      "with no spaces, quotes, or control "
                      "characters")
    numeric_host = bool(re.fullmatch(r"[0-9.]+", host))
    if numeric_host:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return None, "trunk host is not a valid IP address"
    if len(host) > 253 or len(user) > 64 or "_" in host \
            or ".." in host or host.startswith((".", "-")) \
            or host.endswith((".", "-")) \
            or any(not label or len(label) > 63
                   or label.startswith("-") or label.endswith("-")
                   for label in host.split(".")):
        return None, ("trunk host must be a bare hostname/IP and "
                      "the user a short SIP user name")
    if not host or "://" in host or "@" in host:
        return None, ("trunk host must be a bare hostname/IP, never a URL "
                      "and never with credentials embedded")
    if not user:
        return None, "trunk needs a user (operator-supplied, per call only)"
    port = _whole_number(trunk.get("port", _SIP_PORT))
    if port is None:
        return None, "trunk port must be a whole number"
    if not 1 <= port <= 65535:
        return None, "trunk port must be 1-65535"
    prompt = _prompt if _prompt is not None else _TRUNK_PASSWORD_PROMPT
    if prompt is None:
        return None, ("no trunk password dialog is available - open "
                      "the VYUK window so the operator can type the "
                      "trunk password on this computer; it is never "
                      "accepted through the tool call")
    try:
        password = prompt(host, user)
    except Exception:
        return None, ("the trunk password dialog could not be shown "
                      "on this computer")
    if not isinstance(password, str) or not password.strip() \
            or len(password) > 512 \
            or any(ord(ch) < 32 or ord(ch) == 127
                   for ch in password):
        return None, ("no trunk password was entered in the "
                      "dialog on this computer - nothing "
                      "was dialled")
    return {"host": host, "port": port, "user": user,
            "pass": password}, ""

def clean_number(number):
    """Validate a phone number: digits, +, spaces, dashes, parens
    only; 3-32 chars. Anything else is refused (a bare address
    that resolves to someone else is the first loophole)."""
    if number is None:
        return "", "a number is required"
    if not isinstance(number, str):
        return "", "number must be text"
    text = number.strip()
    if not 3 <= len(text) <= _MAX_NUMBER_CHARS:
        return "", "number must be 3-32 characters"
    if not re.fullmatch(r"\+?\(?[0-9][0-9 ()\-]*", text) \
            or text.count("(") != text.count(")") \
            or len(re.sub(r"\D", "", text)) < 3:
        return "", ("number must be digits (and +, spaces, dashes, "
                    "parens) only")
    return re.sub(r"[ ()\-]", "", text), ""

# ---------------------------------------------------------------------------
# SDP: offer (PCMU + telephone-event) and answer parsing
# ---------------------------------------------------------------------------

def _local_ip_for(peer_host):
    """The local IP that reaches peer_host (the UDP connect trick);
    127.0.0.1 if it cannot be determined. Used for the SDP c= line
    — advertising 0.0.0.0 would leave the peer with no address to
    send RTP to."""
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect((peer_host, _SIP_PORT))
            ip = probe.getsockname()[0]
        finally:
            probe.close()
        if ip and ip != "0.0.0.0":
            return ip
    except OSError:
        pass
    return "127.0.0.1"


def build_sdp_offer(local_ip: str, rtp_port: int) -> str:
    """One SDP offer: G.711 mu-law (PCMU/8000) + RFC 2833 DTMF."""
    sess = random.getrandbits(31)
    return "\r\n".join([
        "v=0",
        "o=- %d %d IN IP4 %s" % (sess, sess, local_ip),
        "s=VYUK voice agent",
        "c=IN IP4 %s" % local_ip,
        "t=0 0",
        "m=audio %d RTP/AVP 0 101" % rtp_port,
        "a=rtpmap:0 PCMU/8000",
        "a=rtpmap:101 telephone-event/8000",
        "a=fmtp:101 0-15",
        "a=ptime:20",
        "",
    ])


def parse_sdp(body) -> dict:
    """Parse an SDP answer into {ip, port, payloads, dtmf_pt}.
    Returns {} when the body is not a usable audio offer/answer."""
    if isinstance(body, bytes):
        body = body.decode("utf-8", "replace")
    if not isinstance(body, str):
        return {}
    session_ip = ""
    session_direction = "sendrecv"
    sections = []
    current = None
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if line.startswith("m="):
            parts = line[2:].split()
            current = {"media": parts[0].lower() if parts else "",
                       "port": 0, "payloads": [], "ip": "",
                       "direction": "", "rtpmap": {},
                       "proto": parts[2].upper() if len(parts) >= 3
                       else "", "secure": False}
            if len(parts) >= 4:
                port_text = parts[1].split("/")[0]
                current["port"] = int(port_text) \
                    if port_text.isdigit() \
                    and len(port_text) <= 5 else 0
                current["payloads"] = [
                    int(part) for part in parts[3:]
                    if part.isdigit() and len(part) <= 3
                    and int(part) <= 127]
            sections.append(current)
            continue
        if line.startswith("c=IN IP4 "):
            ip = line[len("c=IN IP4 "):].strip().split("/")[0]
            if current is None:
                session_ip = ip
            else:
                current["ip"] = ip
            continue
        if line.startswith("a="):
            attr = line[2:].strip().lower()
            if attr in ("sendrecv", "sendonly", "recvonly", "inactive"):
                if current is None:
                    session_direction = attr
                else:
                    current["direction"] = attr
                continue
            if current is not None and attr.split(":", 1)[0] in (
                    "crypto", "fingerprint", "setup", "ice-ufrag",
                    "ice-pwd", "mid", "rtcp-mux"):
                if attr.split(":", 1)[0] in ("crypto", "fingerprint"):
                    current["secure"] = True
                continue
            if current is not None and attr.startswith("rtpmap:"):
                rest = line[2 + len("rtpmap:"):].strip()
                pieces = rest.split(None, 1)
                if len(pieces) == 2 and pieces[0].isdigit() \
                        and len(pieces[0]) <= 3:
                    current["rtpmap"][int(pieces[0])] = \
                        pieces[1].strip().lower()
    for section in sections:
        if section["media"] != "audio":
            continue
        ip = section["ip"] or session_ip
        try:
            address = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if address.is_unspecified or address.is_multicast \
                or address.is_reserved:
            continue
        if section["proto"] != "RTP/AVP" or section["secure"]:
            continue
        port = section["port"]
        payloads = section["payloads"]
        if not 1 <= port <= 65535 \
                or _RTP_PAYLOAD_PCMU not in payloads:
            continue
        direction = section["direction"] or session_direction
        if direction in ("inactive", "sendonly", "recvonly"):
            continue
        pcmu_map = section["rtpmap"].get(_RTP_PAYLOAD_PCMU, "")
        if pcmu_map and pcmu_map not in ("pcmu/8000", "pcmu/8000/1"):
            continue
        dtmf_pt = None
        for pt, mapping in section["rtpmap"].items():
            if pt in payloads and mapping in (
                    "telephone-event/8000", "telephone-event/8000/1"):
                dtmf_pt = pt
                break
        if dtmf_pt is None and _RTP_PAYLOAD_DTMF in payloads \
                and _RTP_PAYLOAD_DTMF not in section["rtpmap"]:
            dtmf_pt = _RTP_PAYLOAD_DTMF
        return {"ip": ip, "port": port, "payloads": payloads,
                "dtmf_pt": dtmf_pt}
    return {}


# ---------------------------------------------------------------------------
# RTP: G.711 mu-law audio + RFC 2833 DTMF over UDP
# ---------------------------------------------------------------------------

_DTMF_EVENTS = "0123456789*#ABCD"
_RTP_MAX_AUDIO_FRAMES = 1500
_RTP_MAX_DTMF_DIGITS = 256
_RTP_MAX_SEEN_DTMF = 1024


def rtp_pack(payload_type: int, seq: int, timestamp: int, ssrc: int,
             payload: bytes) -> bytes:
    """One 12-byte RTP header + payload."""
    return struct.pack(">BBHII", 0x80, payload_type & 0x7F, seq & 0xFFFF,
                       timestamp & 0xFFFFFFFF, ssrc & 0xFFFFFFFF) + payload


def rtp_unpack(data: bytes):
    """Parse one RTP packet -> (payload_type, seq, timestamp, ssrc,
    payload) or None when the packet is too short or not RTP v2."""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 12 \
            or (data[0] >> 6) != 2:
        return None
    first, pt, seq, ts, ssrc = struct.unpack(">BBHII", data[:12])
    offset = 12 + 4 * (first & 0x0F)
    if offset > len(data):
        return None
    if first & 0x10:
        if offset + 4 > len(data):
            return None
        ext_words = struct.unpack(">H", data[offset + 2:offset + 4])[0]
        offset += 4 + 4 * ext_words
        if offset > len(data):
            return None
    end = len(data)
    if first & 0x20:
        if end <= offset:
            return None
        padding = data[-1]
        if padding == 0 or padding > end - offset:
            return None
        end -= padding
    marker = bool(pt & 0x80)
    return (pt & 0x7F, seq, ts, ssrc, bytes(data[offset:end]), marker)


class RTPSession:
    """One RTP media leg: sends mu-law audio (paced 20 ms frames)
    and DTMF events, receives mu-law audio + DTMF into queues.
    The receive loop runs in a background thread; `close()` stops
    it and the socket. All socket work is UDP."""

    def __init__(self, sock=None):
        self.sock = sock or socket.socket(socket.AF_INET,
                                          socket.SOCK_DGRAM)
        self.sock.settimeout(0.2)
        self.sock.bind(("0.0.0.0", 0))
        self.local_port = self.sock.getsockname()[1]
        self.peer = None  # (ip, port) from the SDP answer
        self.seq = random.randint(0, 65535)
        self.timestamp = random.getrandbits(32)
        self.ssrc = random.getrandbits(32)
        self.audio = []      # list of (seq, pcmu bytes)
        self.dtmf = []       # list of digit chars, in order
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._thread = None
        self._closed = False
        self._seen_dtmf_end = {}
        self._seen_audio = {}
        self._connected_peer = None
        self.dtmf_pt = _RTP_PAYLOAD_DTMF
        self.accept_dtmf_pts = {_RTP_PAYLOAD_DTMF}
        self._locked_ssrc = None
        self.should_stop = None

    def _send(self, data: bytes):
        """Send one packet to the RTP peer over a CONNECTED socket.
        An unconnected sendto is refused by the sandbox (EPERM) —
        the qlcplus precedent: connect + send. Connects to the
        peer on first use (or when the peer changes)."""
        if self.peer is None:
            raise OSError("no RTP peer")
        if self._connected_peer != self.peer:
            self.sock.connect(self.peer)
            self._connected_peer = self.peer
        self.sock.send(data)

    @property
    def local_ip(self):
        # The socket binds to 0.0.0.0 (all interfaces) so the peer
        # can reach it — but 0.0.0.0 is not an address to advertise
        # in SDP. Once the peer is known, advertise the local IP
        # that reaches it; before that, loopback (the lab case).
        try:
            ip = self.sock.getsockname()[0]
        except Exception:
            return "127.0.0.1"
        if ip and ip != "0.0.0.0":
            return ip
        if self.peer is not None:
            return _local_ip_for(self.peer[0])
        return "127.0.0.1"

    def start(self):
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            if self._closed:
                self.sock = socket.socket(socket.AF_INET,
                                          socket.SOCK_DGRAM)
                self.sock.settimeout(0.2)
                self.sock.bind(("0.0.0.0", 0))
                self.local_port = self.sock.getsockname()[1]
                self._connected_peer = None
                self._closed = False
            self._stop = threading.Event()
            self._thread = threading.Thread(
                target=self._recv_loop,
                args=(self._stop, self.sock), daemon=True)
            self._thread.start()

    def _recv_loop(self, stop=None, sock=None):
        stop = stop if stop is not None else self._stop
        sock = sock if sock is not None else self.sock
        while not stop.is_set():
            try:
                data, _addr = sock.recvfrom(2048)
                if self.peer is not None and _addr[0] != self.peer[0]:
                    continue
            except socket.timeout:
                continue
            except OSError:
                break
            parsed = rtp_unpack(data)
            if parsed is None:
                continue
            pt, _seq, _ts, _ssrc, payload, _marker = parsed
            if pt not in self.accept_dtmf_pts \
                    and pt != _RTP_PAYLOAD_PCMU:
                continue
            with self._lock:
                if self._locked_ssrc is None:
                    self._locked_ssrc = _ssrc
                elif _ssrc != self._locked_ssrc:
                    continue
            if pt in self.accept_dtmf_pts and len(payload) >= 4:
                event = payload[0]
                end = bool(payload[1] & 0x80)
                if event < len(_DTMF_EVENTS) and end:
                    digit = _DTMF_EVENTS[event]
                    with self._lock:
                        # One digit per event (the end packet is the
                        # reliable one; duplicates are dropped).
                        seen_key = (event, _ts)
                        if seen_key not in self._seen_dtmf_end:
                            self._seen_dtmf_end[seen_key] = True
                            while len(self._seen_dtmf_end) \
                                    > _RTP_MAX_SEEN_DTMF:
                                self._seen_dtmf_end.pop(
                                    next(iter(self._seen_dtmf_end)))
                            self.dtmf.append(digit)
                            del self.dtmf[:-_RTP_MAX_DTMF_DIGITS]
            elif pt == _RTP_PAYLOAD_PCMU and payload:
                with self._lock:
                    seen_key = (_ssrc, _seq)
                    if seen_key not in self._seen_audio:
                        self._seen_audio[seen_key] = True
                        while len(self._seen_audio) > 4096:
                            self._seen_audio.pop(
                                next(iter(self._seen_audio)))
                        self.audio.append((_seq, payload))
                        del self.audio[:-_RTP_MAX_AUDIO_FRAMES]

    def send_pcmu(self, pcmu: bytes, pace=True):
        """Send mu-law audio in 160-byte (20 ms) frames. `pace`
        sleeps 20 ms per frame so the peer hears real time; the
        suite passes pace=False to run fast."""
        if self.peer is None:
            return 0
        sent = 0
        for i in range(0, len(pcmu), _RTP_FRAME_BYTES):
            if self.should_stop is not None:
                try:
                    if self.should_stop():
                        break
                except Exception:
                    break
            frame = pcmu[i:i + _RTP_FRAME_BYTES]
            if len(frame) < _RTP_FRAME_BYTES:
                frame = frame + b"\xff" * (_RTP_FRAME_BYTES - len(frame))
            pkt = rtp_pack(_RTP_PAYLOAD_PCMU, self.seq, self.timestamp,
                           self.ssrc, frame)
            try:
                self._send(pkt)
            except OSError:
                break
            self.seq = (self.seq + 1) & 0xFFFF
            self.timestamp = (self.timestamp + _RTP_FRAME_BYTES) & 0xFFFFFFFF
            sent += len(frame)
            if pace:
                time.sleep(_RTP_FRAME_MS / 1000.0)
        return sent

    def send_dtmf(self, digit: str, duration_ms: int = 100):
        """Send one DTMF digit as RFC 2833 telephone-events: a
        start packet, then an end packet (E bit set)."""
        if self.peer is None or digit not in _DTMF_EVENTS \
                or self.dtmf_pt is None:
            return False
        duration_ms = _whole_number(duration_ms)
        if duration_ms is None or not 10 <= duration_ms <= 2000:
            return False
        event = _DTMF_EVENTS.index(digit)
        duration = duration_ms * 8
        start = struct.pack(">BBH", event, 0x00, 0)
        end = struct.pack(">BBH", event, 0x80 | 0x0A, duration)
        try:
            self._send(rtp_pack(self.dtmf_pt, self.seq,
                                self.timestamp, self.ssrc, start))
            self.seq = (self.seq + 1) & 0xFFFF
            self._send(rtp_pack(self.dtmf_pt, self.seq,
                                self.timestamp, self.ssrc, end))
            self.seq = (self.seq + 1) & 0xFFFF
            self.timestamp = (self.timestamp + duration) & 0xFFFFFFFF
        except OSError:
            return False
        return True

    def drain_audio(self) -> bytes:
        """Take all received mu-law audio so far (and clear it),
        in sequence order rather than arrival order."""
        with self._lock:
            frames = self.audio
            self.audio = []
        if frames:
            ordered = sorted(frames, key=lambda frame: frame[0])
            start = 0
            largest_gap = -1
            for index, frame in enumerate(ordered):
                following = ordered[(index + 1) % len(ordered)][0]
                gap = (following - frame[0]) & 0xFFFF
                if gap > largest_gap:
                    largest_gap = gap
                    start = (index + 1) % len(ordered)
            frames = ordered[start:] + ordered[:start]
        return b"".join(payload for _seq, payload in frames)

    def drain_dtmf(self) -> str:
        """Take all received DTMF digits so far (and clear them)."""
        with self._lock:
            digits = "".join(self.dtmf)
            self.dtmf = []
        return digits

    def clear_queues(self):
        with self._lock:
            self.audio = []
            self.dtmf = []
            self._seen_dtmf_end = {}
            self._seen_audio = {}
            self._locked_ssrc = None

    def close(self):
        with self._lifecycle_lock:
            self._closed = True
            self._stop.set()
            thread = self._thread
            sock = self.sock
        if thread is not None \
                and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        try:
            sock.close()
        except OSError:
            pass
        with self._lifecycle_lock:
            if self._thread is thread and (
                    thread is None or not thread.is_alive()):
                self._thread = None

# ---------------------------------------------------------------------------
# Speech: render (Kokoro TTS -> 8 kHz mu-law) and transcribe (Gemini)
# Both are injectable so the suite/prover never touch a real voice.
# ---------------------------------------------------------------------------

def _kokoro_render(text: str):
    """Render text through the tree's Kokoro TTS. Returns
    (rate, int16 PCM bytes) or (None, reason). Never raises: a
    missing Kokoro, a dead child, or a failed render is an honest
    failure, and the call says so instead of speaking silence."""
    try:
        from .desktop import kokoro_voice as _kv
    except Exception as e:  # noqa: BLE001 — Kokoro is optional here
        return None, "Kokoro TTS unavailable (%s)" % (e,)
    try:
        result = _kv.speak(text)
    except Exception as e:  # noqa: BLE001 — a render fault is a failure
        return None, "Kokoro render failed (%s)" % (e,)
    if not isinstance(result, dict) or result.get("ok") is not True:
        reason = result.get("reason", "unknown") \
            if isinstance(result, dict) else "no result"
        return None, "Kokoro render failed (%s)" % (reason,)
    audio = result.get("audio")
    rate = _whole_number(result.get("sample_rate") or 24000)
    if rate is None:
        return None, "Kokoro returned an unreadable sample rate"
    if audio is None:
        return None, "Kokoro returned no audio"
    try:
        if isinstance(audio, (bytes, bytearray)):
            pcm = bytes(audio)
        elif hasattr(audio, "tobytes"):
            pcm = audio.tobytes()
        else:
            return None, "Kokoro returned audio in an unknown shape"
    except Exception as e:
        return None, "Kokoro render failed (%s)" % (e,)
    if not isinstance(pcm, (bytes, bytearray)) or len(pcm) < 2:
        return None, "Kokoro returned no audio"
    return rate, bytes(pcm)


def render_speech_to_ulaw(text: str, _renderer=None) -> tuple:
    """Render `text` to mu-law bytes at 8 kHz for RTP. Returns
    (bytes, "") or (None, reason). `_renderer` is the injectable
    speech renderer (the suite/prover pass a fake that returns a
    known tone); the default is the tree's Kokoro TTS."""
    renderer = _renderer or _kokoro_render
    try:
        out = renderer(text)
    except Exception as e:
        return None, "speech render failed (%s)" % _clean_line(e, 120)
    if not isinstance(out, (tuple, list)) or len(out) != 2:
        return None, "speech renderer returned an unreadable result"
    rate, pcm = out
    if rate is None:
        return None, _clean_line(pcm or "no audio", 160)
    rate_value = _whole_number(rate)
    if rate_value not in (8000, 24000):
        return None, ("unsupported TTS rate %r (need 8000 or 24000)"
                      % (rate,))
    rate = rate_value
    if not isinstance(pcm, (bytes, bytearray)) or len(pcm) < 2:
        return None, "speech renderer returned no audio"
    try:
        count = len(pcm) // 2
        if rate == 8000:
            unsigned = struct.unpack(
                "<%dH" % count, pcm[:count * 2])
            rendered = bytes(map(_ULAW_TABLE.__getitem__, unsigned))
        else:
            samples = list(struct.unpack(
                "<%dh" % count, pcm[:count * 2]))
            rendered = pcm16_to_ulaw(resample_to_8k(samples, rate))
    except Exception as e:
        return None, _clean_line(e, 160)
    if not rendered:
        return None, "speech renderer returned no audio"
    return rendered, ""


def _signed_in():
    """True when a usable Google sign-in exists (brain track
    Phase 1: the speech gather no longer reads config.api_key —
    the cloud brain is OAuth-only, so "can transcribe" means
    "signed in"). Never raises: an auth check that errors reads
    as not signed in."""
    try:
        from .gemini_oauth import resolve_auth

        return resolve_auth()[0] == "oauth"
    except Exception:  # noqa: BLE001 — no sign-in decision = no
        return False


def _wav_bytes(pcm16_samples, rate: int = 8000) -> bytes:
    """int16 samples -> a minimal WAV file (44-byte header)."""
    data = struct.pack("<%dh" % len(pcm16_samples), *pcm16_samples)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + len(data), b"WAVE", b"fmt ", 16, 1, 1, rate,
        rate * 2, 2, 16, b"data", len(data))
    return header + data


def transcribe_audio(pcm16_samples, _opener=None, _client_factory=None):
    """Transcribe captured call audio through the central Gemini
    client (brain track Phase 1: OAuth, via
    core/gemini_oauth.build_oauth_client — no key in config, no
    key in the URL). Returns (text, "") or (None, reason). The
    audio is sent as inline WAV data. Refuses up front when not
    signed in — never spends a call that cannot work. DTMF needs
    no sign-in and is untouched by this function.

    `_opener` is accepted for compatibility with the old REST
    transport and is no longer used — it never carried a key
    after Phase 1. `_client_factory` is the injectable seam (the
    live_quota.py pattern): a callable (auth_kind, auth_value)
    -> client, used by tests with a fake client so the suite
    never touches the network. The gather flow passes its own
    opener positionally and gets the production client."""
    from .gemini_oauth import build_oauth_client

    client, refusal = build_oauth_client(_client_factory)
    if client is None:
        return None, (refusal + " (speech gather needs it; "
                      "DTMF does not)")
    if not pcm16_samples:
        return None, "no audio captured to transcribe"
    from .cost_ledger import pool_call_gate
    try:
        gate = (pool_call_gate("sip_transcription")
                if _client_factory is None else {"allowed": True})
    except Exception:
        return None, ("refused: the shared cloud limit could not "
                      "be checked. Nothing was sent.")
    if not gate.get("allowed"):
        return None, "refused: " + str(gate.get("warning") or "")
    wav = _wav_bytes(list(pcm16_samples)[:_MAX_CAPTURE_SECONDS * 8000])
    import base64

    try:
        from google.genai import types

        contents = [
            types.Part.from_text(text=_TRANSCRIBE_PROMPT),
            types.Part.from_bytes(data=wav, mime_type="audio/wav"),
        ]
        gen_config = types.GenerateContentConfig(temperature=0.0)
    except Exception:  # noqa: BLE001 — SDK types unavailable:
        # fall back to the plain dict shape the client also
        # accepts; the call below still goes through the
        # central client, never through a key.
        contents = [{
            "parts": [
                {"text": _TRANSCRIBE_PROMPT},
                {"inline_data": {
                    "mime_type": "audio/wav",
                    "data": base64.b64encode(wav).decode("ascii")}},
            ],
        }]
        gen_config = None
    try:
        kwargs = {"model": _TRANSCRIBE_MODEL, "contents": contents}
        if gen_config is not None:
            kwargs["config"] = gen_config
        response = client.models.generate_content(**kwargs)
    except Exception as e:  # noqa: BLE001 — network faults are refusals
        code = getattr(e, "code", None)
        if code is not None:
            return None, ("Gemini refused the transcription "
                          "(HTTP %s)" % (code,))
        return None, "Gemini transcription failed (%s)" % (e,)
    text = getattr(response, "text", None)
    if text is None:
        return None, "Gemini returned an unreadable transcription"
    text = str(text).strip()
    if not text:
        return None, "Gemini returned an empty transcription"
    return text, ""


# ---------------------------------------------------------------------------
# Call flows: the "programmable voice application"
# ---------------------------------------------------------------------------

_FLOW_KINDS = ("say", "gather", "branch", "transfer", "hangup")


def validate_flow(steps_json):
    """Validate a flow (a JSON list of steps) -> (steps, "") or
    (None, reason). A step is say/gather/branch/transfer/hangup.
    Bounds: <= 50 steps, <= 64 KB JSON, say text <= 4000 chars,
    gather timeout 1-60 s, max digits 1-20, branch targets are
    valid step indexes."""
    if not isinstance(steps_json, str):
        return None, "steps must be JSON text"
    if len(steps_json) > _MAX_FLOW_JSON:
        return None, "a flow is at most 64 KB of JSON"
    duplicates = []

    def _pairs(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                duplicates.append(key)
            obj[key] = value
        return obj

    try:
        steps = json.loads(steps_json, object_pairs_hook=_pairs)
    except Exception:
        return None, "steps must be JSON, e.g. [{\"kind\": \"say\", \"text\": \"...\"}]"
    if duplicates:
        return None, "flow steps must not repeat a field"
    if not isinstance(steps, list) or not steps:
        return None, "a flow needs at least one step"
    if len(steps) > _MAX_FLOW_STEPS:
        return None, "a flow has at most %d steps" % _MAX_FLOW_STEPS
    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            return None, "step %d must be an object" % i
        kind = str(step.get("kind", "")).strip().lower()
        if kind not in _FLOW_KINDS:
            return None, ("step %d: kind must be say, gather, branch, "
                          "transfer or hangup" % i)
        allowed = {"say": {"kind", "text"},
                   "gather": {"kind", "timeout_s", "max_digits",
                              "mode", "prompt"},
                   "branch": {"kind", "on"},
                   "transfer": {"kind"},
                   "hangup": {"kind"}}[kind]
        if set(step) - allowed:
            return None, ("step %d: unknown field(s) %s - a flow "
                          "step may only carry %s"
                          % (i, ", ".join(sorted(
                              str(k) for k in set(step) - allowed)),
                             ", ".join(sorted(allowed))))
        if kind == "say":
            text = step.get("text", "")
            if not isinstance(text, str) or not text.strip():
                return None, "step %d: say needs text" % i
            if len(text) > _MAX_SAY_CHARS:
                return None, "step %d: say text is at most 4000 chars" % i
            spoken_error = _spoken_text_error(text)
            if spoken_error:
                return None, "step %d: %s" % (i, spoken_error)
        elif kind == "gather":
            timeout = _whole_number(step.get("timeout_s", 10))
            max_digits = _whole_number(step.get("max_digits", 1))
            if timeout is None or max_digits is None:
                return None, ("step %d: gather timeout/max_digits "
                              "must be whole numbers" % i)
            if not 1 <= timeout <= _MAX_GATHER_SECONDS:
                return None, "step %d: gather timeout must be 1-60 s" % i
            if not 1 <= max_digits <= _MAX_GATHER_DIGITS:
                return None, "step %d: gather max_digits must be 1-20" % i
            mode = step.get("mode", "dtmf")
            if not isinstance(mode, str) \
                    or mode.strip().lower() not in ("dtmf", "speech",
                                                    "both"):
                return None, "step %d: gather mode must be dtmf, speech or both" % i
            prompt = step.get("prompt", "")
            if not isinstance(prompt, str):
                return None, "step %d: gather prompt must be text" % i
            if len(prompt) > _MAX_SAY_CHARS:
                return None, ("step %d: gather prompt is at most "
                              "4000 chars" % i)
            step["timeout_s"] = timeout
            step["max_digits"] = max_digits
            if prompt.strip():
                spoken_error = _spoken_text_error(prompt)
                if spoken_error:
                    return None, "step %d: %s" % (i, spoken_error)
        elif kind == "branch":
            targets = step.get("on")
            if not isinstance(targets, dict) or not targets \
                    or len(targets) > 64:
                return None, "step %d: branch needs an 'on' map" % i
            folded_keys = set()
            for _key, target in targets.items():
                if not isinstance(_key, str) or len(_key) > 64 \
                        or any(ord(ch) < 32 or ord(ch) == 127
                               or ch in "\u202a\u202b\u202c\u202d"
                               "\u202e\u2066\u2067\u2068\u2069"
                               "\u200b\u200c\u200d\ufeff"
                               for ch in _key):
                    return None, ("step %d: branch keys must be "
                                  "short plain text" % i)
                folded = " ".join(_key.strip().lower().strip(
                    " .!?").split())
                if not folded:
                    return None, ("step %d: branch keys must not "
                                  "be empty" % i)
                if folded in folded_keys:
                    return None, ("step %d: branch keys %r collide "
                                  "once case and punctuation are "
                                  "folded" % (i, _key))
                folded_keys.add(folded)
            for _key, target in targets.items():
                target = _whole_number(target)
                if target is None or not 0 <= target < len(steps):
                    return None, ("step %d: branch target must be a step "
                                  "index 0-%d" % (i, len(steps) - 1))
                targets[_key] = target
    return steps, ""


def run_flow(steps, session):
    """Run a validated flow against a session (say/gather/
    transfer/hangup). Returns the transcript: a list of
    {step, kind, detail}. The engine caps at 50 executed steps so
    a looping branch cannot run forever."""
    transcript = []
    last_input = ""
    pc = 0
    executed = 0
    while 0 <= pc < len(steps) and executed < _MAX_FLOW_STEPS:
        if getattr(session, "remote_ended", False):
            transcript.append({"step": pc, "kind": "ended",
                               "detail": "the other party hung up"})
            break
        step = steps[pc]
        kind = str(step.get("kind", "")).strip().lower()
        executed += 1
        if kind == "say":
            text = str(step.get("text", ""))
            spoken = session.say(text) is True
            detail = text if spoken else text + " [not spoken]"
            transcript.append({"step": pc, "kind": "say",
                               "detail": detail})
            pc += 1
        elif kind == "gather":
            prompt = str(step.get("prompt", ""))
            if prompt:
                spoken = session.say(prompt) is True
                detail = prompt if spoken else prompt + " [not spoken]"
                transcript.append({"step": pc, "kind": "say",
                                   "detail": detail})
            timeout_s = _whole_number(step.get("timeout_s", 10))
            max_digits = _whole_number(step.get("max_digits", 1))
            gathered = session.gather(
                timeout_s if timeout_s is not None else 10,
                max_digits if max_digits is not None else 1,
                str(step.get("mode", "dtmf")).strip().lower())
            if isinstance(gathered, (tuple, list)) \
                    and len(gathered) == 2 \
                    and all(isinstance(part, str)
                            for part in gathered):
                digits, speech = gathered
            else:
                digits, speech = "", ""
            last_input = digits or speech or ""
            transcript.append({"step": pc, "kind": "gather",
                               "detail": last_input})
            pc += 1
        elif kind == "branch":
            targets = step.get("on") or {}
            nxt = targets.get(last_input)
            if nxt is None:
                folded = " ".join(
                    str(last_input).strip().lower().strip(
                        " .!?").split())
                for key, value in targets.items():
                    if " ".join(str(key).strip().lower().strip(
                            " .!?").split()) == folded and folded:
                        nxt = value
                        break
            if nxt is None:
                nxt = targets.get("default")
            transcript.append({"step": pc, "kind": "branch",
                               "detail": "input %r -> step %s"
                                         % (last_input, nxt)})
            if isinstance(nxt, int) and not isinstance(nxt, bool) \
                    and 0 <= nxt < len(steps):
                pc = nxt
            else:
                pc += 1
        elif kind == "transfer":
            outcome = session.transfer()
            if not isinstance(outcome, str) or not outcome.strip():
                outcome = "transfer refused (unreadable result)"
            transcript.append({"step": pc, "kind": "transfer",
                               "detail": _clean_detail(outcome)})
            if str(outcome).startswith(
                    ("transferred to ",
                     "transfer accepted by the trunk")):
                break
            pc += 1
        elif kind == "hangup":
            try:
                ended = session.hangup()
            except Exception:
                ended = False
            transcript.append({
                "step": pc, "kind": "hangup",
                "detail": "call ended" if ended is True else
                "hangup requested but not confirmed sent"})
            break
        else:  # pragma: no cover - validate_flow refuses these
            pc += 1
    if executed >= _MAX_FLOW_STEPS and 0 <= pc < len(steps) \
            and not getattr(session, "remote_ended", False):
        transcript.append({
            "step": pc, "kind": "note",
            "detail": "flow stopped at the %d-step limit"
                      % _MAX_FLOW_STEPS})
    return transcript


class TextSession:
    """A local text session for `run`: the operator supplies the
    caller's replies; the flow runs against them. No SIP, no
    audio, no network — the receptionist, tested on paper."""

    def __init__(self, inputs, transfer_to=""):
        self.inputs = [str(x) for x in (inputs or [])]
        self.transfer_to = transfer_to
        self.said = []
        self.ended = False
        self._pending_digits = ""

    def say(self, text):
        self.said.append(text)
        return True

    def gather(self, timeout_s, max_digits, mode):
        mode = str(mode or "").strip().lower()
        if mode not in ("dtmf", "speech", "both"):
            return "", ""
        digits_cap = _whole_number(max_digits)
        if digits_cap is None or not 1 <= digits_cap <= 20:
            return "", ""
        if self._pending_digits and mode in ("dtmf", "both"):
            raw = self._pending_digits
            self._pending_digits = ""
        elif not self.inputs:
            return "", ""
        else:
            raw = str(self.inputs.pop(0)).strip()
        if re.fullmatch(r"[0-9*#ABCDabcd]{1,64}", raw):
            raw = raw.upper()
            if mode == "speech":
                return "", raw
            if "#" in raw:
                head, _sep, tail = raw.partition("#")
                self._pending_digits = tail
                return head[:digits_cap], ""
            if len(raw) > digits_cap:
                self._pending_digits = raw[digits_cap:]
            return raw[:digits_cap], ""
        if mode == "dtmf":
            return "", ""
        return "", raw

    def transfer(self):
        if not self.transfer_to:
            return "no transfer number configured — transfer refused"
        return "transferred to %s" % self.transfer_to

    def hangup(self):
        self.ended = True
        return True

# ---------------------------------------------------------------------------
# SIP user agent: REGISTER / INVITE / ACK / BYE / REFER + the listener
# Own stdlib implementation (UDP sockets + MD5 digest auth). The socket
# is injectable so the suite/prover can drive a fake SIP peer.
# ---------------------------------------------------------------------------

def _new_tag():
    return "%08x" % random.getrandbits(32)


def _new_call_id(local_ip):
    return "%s@%s" % (uuid.uuid4().hex, local_ip)


def _cseq_key(value):
    parts = str(value or "").split()
    if len(parts) != 2:
        return None
    try:
        return int(parts[0]), parts[1].upper()
    except ValueError:
        return None


class SIPUA:
    """One SIP user agent: a UDP socket, an RTP session, and the
    dialog state. `sock_factory` returns a bound UDP socket (the
    suite passes one bound to a known port so a fake peer can
    reach it); the default binds an ephemeral port."""

    def __init__(self, sock_factory=None, local_ip="127.0.0.1"):
        self.local_ip = local_ip
        if sock_factory is not None:
            self.sock = sock_factory()
        else:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.sock.bind(("0.0.0.0", 0))
        # A factory may hand back an unbound socket; bind it so
        # local_port is real (the Via/Contact headers advertise it
        # — an unbound socket reads port 0, and no peer can dial
        # back to port 0).
        try:
            if self.sock.getsockname()[1] == 0:
                self.sock.bind(("0.0.0.0", 0))
        except OSError:
            pass
        self.sock.settimeout(_SIP_TIMEOUT_S)
        self.local_port = self.sock.getsockname()[1]
        self.rtp = RTPSession()
        self.cseq = 0
        self._connected_peer = None
        self.registered_at = None
        self.registered_expires_s = None
        self._register_call_id = None
        self.pending_requests = []
        self.pending_responses = []
        self._send_lock = threading.Lock()
        self._routed = False
        self._ack_event = None
        self._active_call_id = None
        self._active_session = None
        self._active_answer = None
        self._remote_ended_event = threading.Event()
        self._monitor_stop = None
        self._monitor_thread = None
        self._last_send_error = ""
        self._last_auth_error = ""
        self._active_dialog = None

    def _send(self, data: bytes, peer):
        """Send one SIP message to `peer` over a CONNECTED socket.
        An unconnected sendto is refused by the sandbox (EPERM) —
        the qlcplus precedent: connect + send. Connects to the
        peer on first use (or when the peer changes). A connected
        socket still receives (recvfrom) — only from that peer,
        which is exactly the trunk for this UA."""
        with self._send_lock:
            if self._connected_peer != peer:
                self.sock.connect(peer)
                self._connected_peer = peer
            self.sock.send(data)

    def close(self):
        self.rtp.close()
        try:
            self.sock.close()
        except OSError:
            pass

    def _next_cseq(self):
        self.cseq += 1
        return self.cseq

    def _base_headers(self, trunk, call_id, cseq, method):
        user = trunk["user"]
        host = trunk["host"]
        return [
            ("Via", "SIP/2.0/UDP %s:%d;branch=z9hG4bK%s"
                    % (self.local_ip, self.local_port, _new_tag())),
            ("Max-Forwards", "70"),
            ("From", "<sip:%s@%s>;tag=%s" % (user, host, _new_tag())),
            ("To", "<sip:%s@%s>" % (user, host)),
            ("Call-ID", call_id),
            ("CSeq", "%d %s" % (cseq, method)),
        ]

    def _send_and_wait(self, raw, peer, want_final=True,
                       timeout_s=None, provisional_extend_s=None,
                       cap_s=None):
        """Send one request and wait for its response. Provisional
        (1xx) responses are skipped when want_final. A response
        whose Call-ID or CSeq does not match the request sent is
        stale (an earlier transaction answering late) and is
        ignored, never taken as this request's answer. Inbound
        requests arriving while waiting (an INVITE during a
        registration refresh) are queued in pending_requests for
        the listener loop instead of being dropped. Returns
        (SIPMessage, addr) or (None, None) on timeout / garbage."""
        request = parse_sip(raw)
        want_call_id = request.header("call-id") if request else ""
        want_cseq = _cseq_key(request.header("cseq")) if request else None
        self._last_send_error = ""
        try:
            self._send(raw, peer)
        except OSError as exc:
            self._last_send_error = _clean_line(exc, 160)
            return None, None
        wait = _SIP_TIMEOUT_S if timeout_s is None else timeout_s
        started = time.monotonic()
        deadline = started + wait
        cap_deadline = started + (cap_s if cap_s is not None else wait)
        while time.monotonic() < deadline:
            try:
                self.sock.settimeout(max(0.1, deadline - time.monotonic()))
                data, addr = self.sock.recvfrom(65535)
            except socket.timeout:
                return None, None
            except OSError:
                return None, None
            msg = parse_sip(data)
            if msg is None:
                continue
            if not msg.is_response:
                if len(self.pending_requests) < 16:
                    self.pending_requests.append((msg, addr))
                continue
            if want_call_id and msg.header("call-id") != want_call_id:
                continue
            if want_cseq is not None \
                    and _cseq_key(msg.header("cseq")) != want_cseq:
                continue
            if want_final and 100 <= msg.status < 200:
                if provisional_extend_s:
                    deadline = min(
                        cap_deadline,
                        time.monotonic() + provisional_extend_s)
                continue
            return msg, addr
        return None, None

    def _with_auth(self, method, uri, trunk, call_id, cseq, headers,
                   body, challenge_header, proxy=False):
        """Rebuild a request with a Digest Authorization header."""
        challenge = parse_auth_challenge(challenge_header)
        self._last_auth_error = ""
        auth = digest_authorization(trunk["user"], trunk["pass"],
                                    method, uri, challenge, body=body)
        if not auth:
            algorithm = str(challenge.get("algorithm") or "").strip()
            if algorithm and algorithm.lower() not in _DIGEST_ALGORITHMS:
                self._last_auth_error = (
                    "the trunk asked for an unsupported Digest "
                    "algorithm (%s)" % _clean_line(algorithm, 40))
            elif challenge.get("qop") and not (
                    {"auth", "auth-int"} & {
                        part.strip().lower() for part in
                        str(challenge["qop"]).split(",")}):
                self._last_auth_error = (
                    "the trunk asked for an unsupported Digest qop")
            else:
                self._last_auth_error = (
                    "the trunk challenged without a Digest realm/nonce")
            return None
        headers = list(headers) + [(
            "Proxy-Authorization" if proxy else "Authorization",
            auth)]
        return build_sip_request(method, uri, headers, body)

    def _challenge_is_stale(self, resp):
        challenge = parse_auth_challenge(
            resp.header("www-authenticate")
            or resp.header("proxy-authenticate"))
        return str(challenge.get("stale") or "").strip().lower() == "true"

    def _granted_expires(self, resp, requested, trunk=None):
        """The expiry the trunk granted: the Contact expires
        parameter wins, then the Expires header, then what was
        requested. A trunk may grant less than asked; refreshing
        on the requested value would let inbound die silently."""
        contact = resp.header("contact") or ""
        granted = None
        for uri, params in re.findall(r"<([^>]*)>([^,]*)", contact):
            match = re.search(
                r'expires\s*=\s*"?([0-9]+)"?', params)
            if not match:
                continue
            if trunk is not None:
                ours = uri.strip().split(";", 1)[0].lower() == (
                    "sip:%s@%s:%d" % (trunk.get("user", ""),
                                      self.local_ip,
                                      self.local_port)).lower()
                if not ours:
                    continue
            digits = match.group(1).lstrip("0") or "0"
            granted = int(digits) if len(digits) <= 6 else 86400
            break
        if granted is None:
            header = (resp.header("expires") or "").strip().strip('"')
            if header.isdigit():
                digits = header.lstrip("0") or "0"
                granted = int(digits) if len(digits) <= 6 else 86400
        if granted is None:
            granted = requested
        if requested:
            granted = min(granted, requested)
        return max(0, min(granted, 86400))

    def register(self, trunk, expires_s=None, timeout_s=None):
        """REGISTER to the operator's trunk (digest auth when
        challenged). Refreshes reuse the registration Call-ID
        with a rising CSeq. On success the granted expiry and
        the registration time are recorded for the refresh
        schedule. Returns (True, "") or (False, reason)."""
        if expires_s is None:
            requested = _REGISTER_EXPIRES_S
        else:
            requested = _whole_number(expires_s)
            if requested is None or requested < 0:
                return False, "registration expiry must be a whole number of seconds"
            requested = min(requested, 86400)
        host = trunk["host"]
        peer = (host, trunk["port"])
        uri = "sip:%s" % host
        if self._register_call_id is None:
            self._register_call_id = _new_call_id(self.local_ip)
        call_id = self._register_call_id

        def _headers(cseq):
            return self._base_headers(
                trunk, call_id, cseq, "REGISTER") + [
                ("Contact", "<sip:%s@%s:%d>;expires=%d"
                            % (trunk["user"], self.local_ip,
                               self.local_port, requested)),
                ("Expires", str(requested)),
            ]

        cseq = self._next_cseq()
        raw = build_sip_request("REGISTER", uri, _headers(cseq))
        resp, _addr = self._send_and_wait(raw, peer,
                                          timeout_s=timeout_s)
        if resp is None:
            if self._last_send_error:
                return False, ("could not reach the trunk (%s)"
                               % self._last_send_error)
            return False, "no answer from the trunk (timeout)"
        auth_attempts = 0
        while resp.status in (401, 407):
            if auth_attempts and not self._challenge_is_stale(resp):
                return False, ("the trunk rejected the credentials "
                               "(%d) - check the trunk user and the "
                               "password typed in the dialog"
                               % resp.status)
            if auth_attempts >= 2:
                return False, ("the trunk rejected the credentials "
                               "(%d) - check the trunk user and the "
                               "password typed in the dialog"
                               % resp.status)
            auth_attempts += 1
            challenge = resp.header(
                "proxy-authenticate" if resp.status == 407
                else "www-authenticate") or resp.header(
                "www-authenticate" if resp.status == 407
                else "proxy-authenticate")
            cseq = self._next_cseq()
            raw = self._with_auth("REGISTER", uri, trunk, call_id,
                                  cseq, _headers(cseq), b"",
                                  challenge,
                                  proxy=resp.status == 407)
            if raw is None:
                return False, self._last_auth_error
            resp, _addr = self._send_and_wait(raw, peer,
                                              timeout_s=timeout_s)
            if resp is None:
                if self._last_send_error:
                    return False, ("could not reach the trunk (%s)"
                                   % self._last_send_error)
                return False, "no answer from the trunk after auth (timeout)"
        if resp.status == 200:
            granted = self._granted_expires(resp, requested, trunk)
            if requested and granted == 0:
                self.registered_at = None
                self.registered_expires_s = None
                return False, ("the trunk granted no registration "
                               "time, so inbound calls would not "
                               "arrive")
            if requested == 0:
                self.registered_at = None
                self.registered_expires_s = None
            else:
                self.registered_at = time.monotonic()
                self.registered_expires_s = granted
            return True, ""
        return False, "trunk refused REGISTER (%d %s)" % (
            resp.status,
            _clean_line(resp.start_line.split(" ", 2)[-1], 80))

    def deregister(self, trunk, timeout_s=2.0):
        """Remove the registration (REGISTER with Expires 0) so
        the trunk stops routing inbound calls to a listener that
        is gone. Best effort with a short wait; returns
        (True, "") or (False, reason) and never raises."""
        if self.registered_at is None:
            return True, ""
        try:
            ok, reason = self.register(trunk, expires_s=0,
                                       timeout_s=timeout_s)
        except Exception as exc:
            return False, "deregistration failed (%s)" % exc
        self.registered_at = None
        self.registered_expires_s = None
        return ok, reason

    def registration_state(self, now=None):
        """(state, seconds_left): state is "registered",
        "lapsed" (granted expiry passed with no successful
        refresh) or "unregistered"."""
        if self.registered_at is None \
                or self.registered_expires_s is None:
            return "unregistered", None
        moment = time.monotonic() if now is None else now
        if isinstance(moment, bool) \
                or not isinstance(moment, (int, float)) \
                or moment != moment \
                or abs(moment) == float("inf") \
                or isinstance(self.registered_at, bool) \
                or not isinstance(self.registered_at, (int, float)) \
                or self.registered_at != self.registered_at \
                or abs(self.registered_at) == float("inf") \
                or isinstance(self.registered_expires_s, bool) \
                or not isinstance(self.registered_expires_s,
                                  (int, float)) \
                or self.registered_expires_s != \
                self.registered_expires_s \
                or abs(self.registered_expires_s) == float("inf"):
            return "lapsed", None
        left = self.registered_at + self.registered_expires_s - moment
        if left <= 0:
            return "lapsed", left
        return "registered", left

    def refresh_due_at(self):
        """Monotonic time the next refresh is due: half the
        granted expiry, so one failed refresh still leaves half
        the window to retry in. None when unregistered."""
        if self.registered_at is None \
                or self.registered_expires_s is None:
            return None
        return self.registered_at + max(
            1.0, self.registered_expires_s
            * _REGISTER_REFRESH_FRACTION)
    def _dialog_request(self, method, trunk, call_id, cseq,
                        local_tag, uri, to_header, extra=()):
        headers = self._base_headers(trunk, call_id, cseq, method)
        headers[2] = ("From", "<sip:%s@%s>;tag=%s"
                      % (trunk["user"], trunk["host"], local_tag))
        headers[3] = ("To", to_header)
        headers += list(extra)
        return build_sip_request(method, uri, headers)

    def invite(self, number, trunk, offer_sdp, timeout_s=60):
        """INVITE a number through the trunk. Returns (dialog, "")
        or (None, reason). Ringing (1xx) extends the wait up to
        timeout_s overall; on timeout a CANCEL is sent so the
        callee does not keep ringing into a dead dialog. Every
        final response is ACKed, including refusals and the auth
        challenge. On 200 OK the RTP peer and the negotiated
        DTMF payload type are set from the SDP answer; a 200
        without usable SDP is BYEd, never left up."""
        host = trunk["host"]
        peer = (host, trunk["port"])
        uri = "sip:%s@%s" % (number, host)
        call_id = _new_call_id(self.local_ip)
        local_tag = _new_tag()
        body = offer_sdp.encode("utf-8")
        timeout_value = _whole_number(timeout_s)
        if timeout_value is None:
            return None, "call timeout must be a whole number of seconds"
        cap = float(max(1, min(timeout_value, _MAX_CALL_SECONDS)))

        def _headers(cseq):
            headers = self._base_headers(trunk, call_id, cseq, "INVITE")
            headers[2] = ("From", "<sip:%s@%s>;tag=%s"
                          % (trunk["user"], host, local_tag))
            headers[3] = ("To", "<%s>" % uri)
            headers += [
                ("Contact", "<sip:%s@%s:%d>"
                            % (trunk["user"], self.local_ip,
                               self.local_port)),
                ("Content-Type", "application/sdp"),
            ]
            return headers

        def _ack(cseq, resp):
            try:
                self._send(self._dialog_request(
                    "ACK", trunk, call_id, cseq, local_tag, uri,
                    resp.header("to") or "<%s>" % uri,
                    [("Contact", "<sip:%s@%s:%d>"
                      % (trunk["user"], self.local_ip,
                         self.local_port))]), peer)
            except OSError:
                pass

        def _cancel(cseq):
            try:
                self._send(self._dialog_request(
                    "CANCEL", trunk, call_id, cseq, local_tag, uri,
                    "<%s>" % uri), peer)
            except OSError:
                pass

        def _wait(raw):
            return self._send_and_wait(
                raw, peer, timeout_s=min(30.0, cap),
                provisional_extend_s=30.0, cap_s=cap)

        cseq = self._next_cseq()
        resp, _addr = _wait(build_sip_request(
            "INVITE", uri, _headers(cseq), body))
        if resp is None:
            if self._last_send_error:
                return None, ("could not reach the trunk (%s)"
                              % self._last_send_error)
            _cancel(cseq)
            return None, "no answer from the trunk (timeout)"
        auth_attempts = 0
        while resp.status in (401, 407):
            _ack(cseq, resp)
            if auth_attempts and not self._challenge_is_stale(resp):
                return None, ("the trunk rejected the credentials "
                              "(%d) - check the trunk user and the "
                              "password typed in the dialog"
                              % resp.status)
            if auth_attempts >= 2:
                return None, ("the trunk rejected the credentials "
                              "(%d) - check the trunk user and the "
                              "password typed in the dialog"
                              % resp.status)
            auth_attempts += 1
            challenge = resp.header(
                "proxy-authenticate" if resp.status == 407
                else "www-authenticate") or resp.header(
                "www-authenticate" if resp.status == 407
                else "proxy-authenticate")
            cseq = self._next_cseq()
            raw = self._with_auth("INVITE", uri, trunk, call_id, cseq,
                                  _headers(cseq), body, challenge,
                                  proxy=resp.status == 407)
            if raw is None:
                return None, self._last_auth_error
            resp, _addr = _wait(raw)
            if resp is None:
                if self._last_send_error:
                    return None, ("could not reach the trunk (%s)"
                                  % self._last_send_error)
                _cancel(cseq)
                return None, "no answer from the trunk after auth (timeout)"
        if resp.status != 200:
            _ack(cseq, resp)
            return None, "the call was refused (%d %s)" % (
                resp.status,
                _clean_line(resp.start_line.split(" ", 2)[-1], 80))
        to_header = resp.header("to")
        dialog = {
            "call_id": call_id, "local_tag": local_tag,
            "remote_tag": _tag_from_header(to_header),
            "cseq": cseq, "uri": uri, "peer": peer,
            "from": "<sip:%s@%s>;tag=%s" % (trunk["user"], host, local_tag),
            "to": to_header, "trunk": trunk,
        }
        answer = parse_sdp(resp.body)
        _ack(cseq, resp)
        if not answer:
            self.bye(dialog)
            return None, ("the trunk answered without a usable SDP "
                          "(no PCMU audio)")
        self.rtp.clear_queues()
        self.rtp.peer = (answer["ip"], answer["port"])
        self.rtp.dtmf_pt = answer["dtmf_pt"]
        self.rtp.accept_dtmf_pts = {_RTP_PAYLOAD_DTMF}
        if answer["dtmf_pt"] is not None:
            self.rtp.accept_dtmf_pts.add(answer["dtmf_pt"])
        self.rtp.start()
        from . import record_family as _rf

        _rf.record_egress_quiet(
            "phone-provider", "voice-call",
            purpose="for the outbound call you approved")
        return dialog, ""

    def bye(self, dialog):
        """BYE a dialog; True only when the BYE was sent."""
        if not isinstance(dialog, dict) or not all(
                dialog.get(key) for key in
                ("from", "to", "call_id", "uri", "peer")):
            return False
        cseq = self._next_cseq()
        headers = [
            ("Via", "SIP/2.0/UDP %s:%d;branch=z9hG4bK%s"
                    % (self.local_ip, self.local_port, _new_tag())),
            ("Max-Forwards", "70"),
            ("From", dialog["from"]),
            ("To", dialog["to"]),
            ("Call-ID", dialog["call_id"]),
            ("CSeq", "%d BYE" % cseq),
        ]
        try:
            self._send(
                build_sip_request("BYE", dialog["uri"], headers),
                dialog["peer"])
        except (OSError, TypeError, ValueError):
            return False
        return True

    def refer(self, dialog, target):
        """REFER the peer to the transfer target (the trunk moves
        the caller). Returns (True, "") or (False, reason)."""
        if not isinstance(dialog, dict) or not all(
                dialog.get(key) for key in
                ("from", "to", "call_id", "uri", "peer")) \
                or not isinstance(dialog.get("trunk"), dict) \
                or not dialog["trunk"].get("host"):
            return False, "no live dialog to transfer"
        cseq = self._next_cseq()
        headers = [
            ("Via", "SIP/2.0/UDP %s:%d;branch=z9hG4bK%s"
                    % (self.local_ip, self.local_port, _new_tag())),
            ("Max-Forwards", "70"),
            ("From", dialog["from"]),
            ("To", dialog["to"]),
            ("Call-ID", dialog["call_id"]),
            ("CSeq", "%d REFER" % cseq),
            ("Refer-To", "<sip:%s@%s>"
                         % (target, dialog["trunk"]["host"])),
            ("Referred-By", dialog["from"]),
        ]
        try:
            self._send(
                build_sip_request("REFER", dialog["uri"], headers),
                dialog["peer"])
        except (OSError, TypeError, ValueError):
            return False, "could not send REFER"
        # The REFER response arrives on the same socket; wait for it.
        resp, _addr = self._wait_response(dialog, cseq, "REFER")
        if resp is None:
            return False, "no answer to REFER (timeout)"
        if resp.status in (200, 202):
            final = self._wait_refer_notify(dialog, timeout_s=1.0)
            if final is None:
                return True, "accepted-unconfirmed"
            if 200 <= final < 300:
                return True, ""
            return False, ("the transfer failed after REFER "
                           "was accepted (%d)" % final)
        return False, "the trunk refused the transfer (%d)" % resp.status

    def _wait_refer_notify(self, dialog, timeout_s=1.0):
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            for index, (msg, _addr) in enumerate(
                    list(self.pending_requests)):
                if msg.method != "NOTIFY":
                    continue
                if msg.header("call-id") != dialog.get("call_id"):
                    continue
                event = (msg.header("event") or "").split(";")[0]
                if event.strip().lower() != "refer":
                    continue
                remote_tag = dialog.get("remote_tag")
                if remote_tag and _tag_from_header(
                        msg.header("from")) != remote_tag:
                    continue
                del self.pending_requests[index]
                text = msg.body.decode("utf-8", "replace").strip()
                match = re.match(r"SIP/2\.0\s+(\d{3})\b", text)
                if not match:
                    continue
                status = int(match.group(1))
                if status >= 200:
                    return status
            if self._routed:
                time.sleep(0.02)
                continue
            try:
                self.sock.settimeout(max(
                    0.05, min(0.25, deadline - time.monotonic())))
                data, addr = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                return None
            msg = parse_sip(data)
            if msg is None:
                continue
            if msg.is_response:
                if len(self.pending_responses) < 32:
                    self.pending_responses.append((msg, addr))
            else:
                self._route_message(msg, addr)
        return None

    def _wait_response(self, dialog, cseq=None, method=None):
        deadline = time.monotonic() + _SIP_TIMEOUT_S
        while time.monotonic() < deadline:
            for index, (msg, addr) in enumerate(
                    list(self.pending_responses)):
                if msg.header("call-id") != dialog.get("call_id"):
                    continue
                if cseq is not None and _cseq_key(msg.header("cseq")) \
                        != (cseq, str(method or "").upper()):
                    continue
                del self.pending_responses[index]
                return msg, addr
            if self._routed:
                time.sleep(0.05)
                continue
            try:
                self.sock.settimeout(
                    max(0.1, min(0.5, deadline - time.monotonic())))
                data, addr = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                return None, None
            msg = parse_sip(data)
            if msg is None:
                continue
            if not msg.is_response:
                if len(self.pending_requests) < 16:
                    self.pending_requests.append((msg, addr))
                continue
            if len(self.pending_responses) < 32:
                self.pending_responses.append((msg, addr))
        return None, None

    def _route_message(self, msg, addr):
        """Route one SIP message while a call is active and a
        single reader (the listener loop or the outbound
        monitor) owns the socket. Responses queue for waiters,
        ACK releases the inbound handler, BYE/CANCEL for the
        active dialog marks the session remote-ended and is
        answered, a retransmitted INVITE for the active dialog
        resends the stored 200, any other INVITE gets 486."""
        if msg.is_response:
            cseq = _cseq_key(msg.header("cseq"))
            if msg.status == 200 and cseq is not None \
                    and cseq[1] == "INVITE" \
                    and self._active_dialog is not None \
                    and msg.header("call-id") == self._active_call_id:
                dialog = self._active_dialog
                remote_tag = _tag_from_header(msg.header("to"))
                if remote_tag and dialog.get("remote_tag") \
                        and remote_tag != dialog["remote_tag"]:
                    fork = dict(dialog)
                    fork["to"] = msg.header("to")
                    fork["peer"] = addr
                    self.bye(fork)
                    return "fork-bye"
                try:
                    self._send(self._dialog_request(
                        "ACK", dialog["trunk"], dialog["call_id"],
                        cseq[0], dialog["local_tag"], dialog["uri"],
                        msg.header("to") or dialog["to"]), addr)
                except (OSError, KeyError):
                    pass
                return "ack-retransmit"
            if len(self.pending_responses) < 32:
                self.pending_responses.append((msg, addr))
            return "response"
        method = msg.method
        same_dialog = bool(self._active_call_id) and \
            msg.header("call-id") == self._active_call_id
        if same_dialog and self._active_dialog is not None:
            remote_tag = self._active_dialog.get("remote_tag")
            if remote_tag and _tag_from_header(
                    msg.header("from")) != remote_tag:
                same_dialog = False
        if method == "ACK" and same_dialog:
            if self._ack_event is not None:
                self._ack_event.set()
            return "ack"
        if method in ("BYE", "CANCEL") and same_dialog:
            self._remote_ended_event.set()
            if self._active_session is not None:
                self._active_session.remote_ended = True
            try:
                self._send(build_sip_response(200, "OK", msg, []),
                           addr)
            except OSError:
                pass
            return "ended"
        if method == "INVITE":
            if same_dialog and self._active_answer:
                try:
                    self._send(self._active_answer, addr)
                except OSError:
                    pass
                return "retransmit"
            try:
                self._send(build_sip_response(
                    486, "Busy Here", msg, []), addr)
            except OSError:
                pass
            return "busy"
        if method == "NOTIFY" and same_dialog:
            if len(self.pending_requests) < 16:
                self.pending_requests.append((msg, addr))
            try:
                self._send(build_sip_response(200, "OK", msg, []),
                           addr)
            except OSError:
                pass
            return "notify"
        if method in ("BYE", "CANCEL", "OPTIONS"):
            try:
                self._send(build_sip_response(200, "OK", msg, []),
                           addr)
            except OSError:
                pass
            return "answered"
        return "ignored"

    def start_call_monitor(self, dialog, session):
        self._active_call_id = dialog.get("call_id")
        self._active_dialog = dialog
        self._active_session = session
        self._active_answer = None
        self._remote_ended_event = threading.Event()
        if session.remote_ended:
            self._remote_ended_event.set()
        self._routed = True
        self._monitor_stop = threading.Event()
        stop = self._monitor_stop

        def _loop():
            self.sock.settimeout(0.5)
            while not stop.is_set():
                try:
                    data, addr = self.sock.recvfrom(65535)
                except socket.timeout:
                    continue
                except OSError:
                    break
                msg = parse_sip(data)
                if msg is not None:
                    self._route_message(msg, addr)

        self._monitor_thread = threading.Thread(
            target=_loop, daemon=True)
        self._monitor_thread.start()

    def stop_call_monitor(self):
        if self._monitor_stop is not None:
            self._monitor_stop.set()
        thread = self._monitor_thread
        if thread is not None and thread.is_alive() \
                and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._monitor_thread = None
        self._monitor_stop = None
        self._routed = False
        self._active_session = None
        self._active_call_id = None
        self._active_dialog = None
        try:
            self.sock.settimeout(_SIP_TIMEOUT_S)
        except OSError:
            pass


def _tag_from_header(header_value):
    """The tag= parameter of a From/To header, or ''."""
    m = re.search(r";tag=([^;\s]+)", header_value or "")
    return m.group(1).strip('"') if m else ""


class SIPSession:
    """A flow-engine session over a live SIP call: `say` renders
    TTS to mu-law RTP, `gather` listens for DTMF digits and/or a
    spoken reply, `transfer` REFERs, `hangup` BYEs. `notes`
    collects honest failures (a render that failed, a gather that
    heard nothing) so the transcript says so. `remote_ended` is
    set by the SIP reader when the other party hangs up; say,
    gather and transfer then stop instead of talking to a dead
    call. `deadline` bounds the whole call: say truncates its
    audio to the time left instead of pacing past the limit."""

    def __init__(self, ua, dialog, transfer_to="", _renderer=None,
                 _opener=None, pace=True):
        self.ua = ua
        self.dialog = dialog
        self.transfer_to = transfer_to
        self._renderer = _renderer
        self._opener = _opener
        self.pace = pace
        self.notes = []
        self.ended = False
        self.remote_ended = False
        self.deadline = None
        self._pending_digits = ""
        self._hangup_lock = threading.Lock()

    def _past_deadline(self):
        return self.deadline is not None \
            and time.monotonic() > self.deadline

    def say(self, text):
        if self.ended or self.remote_ended:
            self.notes.append("say skipped - the call has ended")
            return False
        if self._past_deadline():
            self.notes.append("say skipped - the call ran past its "
                              "time limit")
            return False
        pcmu, reason = render_speech_to_ulaw(text, self._renderer)
        if pcmu is None:
            self.notes.append("say failed (%s) - the caller heard "
                              "silence for this step" % reason)
            return False
        truncated = False
        if self.deadline is not None:
            allowed = int(max(0.0, self.deadline
                              - time.monotonic()) * 8000)
            if len(pcmu) > allowed:
                pcmu = pcmu[:allowed]
                truncated = True
                self.notes.append(
                    "say truncated at the call time limit")
                if not pcmu:
                    return False
        previous_stop = getattr(self.ua.rtp, "should_stop", None)
        try:
            self.ua.rtp.should_stop = lambda: (
                self.ended or self.remote_ended
                or self._past_deadline())
        except Exception:
            pass
        try:
            sent = self.ua.rtp.send_pcmu(pcmu, pace=self.pace)
        finally:
            try:
                self.ua.rtp.should_stop = previous_stop
            except Exception:
                pass
        if not isinstance(sent, (int, float)) \
                or isinstance(sent, bool) or sent != sent:
            sent = 0
        if sent <= 0:
            self.notes.append("say failed (no audio could be sent) "
                              "- the caller heard silence for "
                              "this step")
            return False
        if sent < len(pcmu):
            self.notes.append(
                "say only partly sent (%d of %d bytes) - the "
                "caller heard only part of this step"
                % (sent, len(pcmu)))
            return False
        return not truncated

    def gather(self, timeout_s, max_digits, mode):
        mode = str(mode or "").strip().lower()
        if mode not in ("dtmf", "speech", "both"):
            self.notes.append("gather refused - unknown gather mode")
            return "", ""
        if isinstance(timeout_s, bool) \
                or not isinstance(timeout_s, (int, float)) \
                or timeout_s != timeout_s \
                or abs(timeout_s) == float("inf") \
                or not 0 < timeout_s <= _MAX_GATHER_SECONDS:
            self.notes.append("gather refused - bad gather timeout")
            return "", ""
        max_digits = _whole_number(max_digits)
        if max_digits is None or not 1 <= max_digits <= 20:
            self.notes.append("gather refused - bad digit limit")
            return "", ""
        want_digits = mode in ("dtmf", "both")
        want_speech = mode in ("speech", "both")
        digits = ""
        if want_digits:
            digits = self._pending_digits + self.ua.rtp.drain_dtmf()
            self._pending_digits = ""
        deadline = time.monotonic() + timeout_s
        if self.deadline is not None:
            deadline = min(deadline, self.deadline)
        audio = b""
        while time.monotonic() < deadline \
                and len(digits) < max_digits \
                and "#" not in digits \
                and not self.remote_ended and not self.ended:
            if want_digits:
                digits += self.ua.rtp.drain_dtmf()
                if len(digits) >= max_digits or "#" in digits:
                    break
            if want_speech:
                audio += self.ua.rtp.drain_audio()
                if len(audio) > 8000 * 65:
                    audio = audio[:8000 * 65]
                    self.notes.append(
                        "speech gather audio truncated at the "
                        "gather limit")
                    break
            time.sleep(0.05)
        if want_digits:
            digits += self.ua.rtp.drain_dtmf()
        if "#" in digits:
            head, _sep, tail = digits.partition("#")
            self._pending_digits = tail
            digits = head
        if len(digits) > max_digits:
            self._pending_digits = digits[max_digits:] \
                + self._pending_digits
            digits = digits[:max_digits]
        if digits:
            return digits, ""
        if want_speech and not self.remote_ended:
            audio += self.ua.rtp.drain_audio()
            if audio:
                pcm = ulaw_to_pcm16(audio)
                text, reason = transcribe_audio(pcm, self._opener)
                if text:
                    return "", text
                self.notes.append("speech gather failed (%s)" % reason)
        return "", ""

    def transfer(self):
        if not self.transfer_to:
            return "no transfer number configured - transfer refused"
        target, err = clean_number(self.transfer_to)
        if err:
            return "transfer refused (bad transfer number)"
        self.transfer_to = target
        if self.ended or self.remote_ended:
            return "transfer refused (the call has ended)"
        if self._past_deadline():
            return "transfer refused (the call ran past its time limit)"
        ok, reason = self.ua.refer(self.dialog, self.transfer_to)
        if ok and reason == "accepted-unconfirmed":
            return ("transfer accepted by the trunk for %s "
                    "(final result not confirmed)" % self.transfer_to)
        if ok:
            return "transferred to %s" % self.transfer_to
        return "transfer refused (%s)" % reason

    def hangup(self):
        with self._hangup_lock:
            if self.ended:
                return True
            if self.remote_ended:
                self.ended = True
                return True
            try:
                sent = self.ua.bye(self.dialog)
            except Exception:
                sent = False
            if sent is not True:
                self.notes.append(
                    "hangup BYE could not be sent - the trunk may "
                    "keep the call up until it times out")
                return False
            self.ended = True
            return True

# ---------------------------------------------------------------------------
# Store: agents + flows + calls + the hash-chained ledger (A1-store:
# every write is re-read before it is claimed)
# ---------------------------------------------------------------------------

def _db_path():
    return Path(DATA_DIR) / DEFAULT_DB_FILENAME


def _locked(method):
    """Serialise store access across threads: the listener runs in
    its own thread while the handler runs on the caller's thread,
    and both use the one store. An RLock (not a Lock) so a method
    may call another locked method (remove_* re-reads via get_*)."""

    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapper


class VoiceAgentStore:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else _db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = store_base.connect(str(self.path),
                                     check_same_thread=False)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS agents ("
            "id INTEGER PRIMARY KEY, name TEXT UNIQUE, greeting TEXT, "
            "flow_id INTEGER, transfer_to TEXT, voice TEXT, created REAL)")
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS flows ("
            "id INTEGER PRIMARY KEY, name TEXT UNIQUE, steps_json TEXT, "
            "created REAL)")
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS calls ("
            "id INTEGER PRIMARY KEY, direction TEXT, number TEXT, "
            "agent_id INTEGER, started REAL, ended REAL, outcome TEXT, "
            "transcript_json TEXT)")
        # Phase 19 item 4: every call record carries its disclosure
        # (spoken / owner-spoken / n/a-with-reason) so the audit can
        # prove it. Guarded migration for existing databases.
        try:
            self.conn.execute("ALTER TABLE calls ADD COLUMN disclosure TEXT")
        except Exception:  # noqa: BLE001 — column already exists
            pass
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS events ("
            "id INTEGER PRIMARY KEY, seq INTEGER, ts REAL, kind TEXT, "
            "payload_json TEXT, prev_hash TEXT, hash TEXT)")
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_voice_agent_events_seq "
            "ON events(seq)")
        self.conn.commit()

    @_locked
    def close(self):
        conn = getattr(self, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self.conn = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def __del__(self):
        conn = getattr(self, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self.conn = None

    # -- agents ---------------------------------------------------------
    @_locked
    def add_agent(self, name, greeting, flow_id, transfer_to, voice):
        if isinstance(name, str) and any(
                str(row[0]).casefold() == name.strip().casefold()
                for row in self.conn.execute(
                    "SELECT name FROM agents").fetchall()):
            return None
        try:
            cur = self.conn.execute(
                "INSERT INTO agents (name, greeting, flow_id, "
                "transfer_to, voice, created) VALUES (?, ?, ?, ?, ?, ?)",
                (name, greeting, flow_id, transfer_to, voice,
                 time.time()))
        except sqlite3.IntegrityError:
            # A duplicate name: not stored (None), never an exception
            # leaking to the caller.
            self.conn.rollback()
            return None
        self.conn.commit()
        row = self.conn.execute(
            "SELECT id, name, greeting, flow_id, transfer_to, voice "
            "FROM agents WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(zip(("id", "name", "greeting", "flow_id",
                         "transfer_to", "voice"), row)) if row else None

    @_locked
    def get_agent(self, agent_id):
        aid = _whole_number(agent_id)
        if aid is None:
            return None
        row = self.conn.execute(
            "SELECT id, name, greeting, flow_id, transfer_to, voice "
            "FROM agents WHERE id = ?", (aid,)).fetchone()
        return dict(zip(("id", "name", "greeting", "flow_id",
                         "transfer_to", "voice"), row)) if row else None

    @_locked
    def list_agents(self):
        rows = self.conn.execute(
            "SELECT id, name, greeting, flow_id, transfer_to, voice "
            "FROM agents ORDER BY id").fetchall()
        return [dict(zip(("id", "name", "greeting", "flow_id",
                          "transfer_to", "voice"), r)) for r in rows]

    @_locked
    def remove_agent(self, agent_id):
        aid = _whole_number(agent_id)
        if aid is None or self.get_agent(aid) is None:
            return False
        self.conn.execute("DELETE FROM agents WHERE id = ?", (aid,))
        self.conn.commit()
        return self.get_agent(aid) is None

    # -- flows ----------------------------------------------------------
    @_locked
    def add_flow(self, name, steps_json):
        if isinstance(name, str) and any(
                str(row[0]).casefold() == name.strip().casefold()
                for row in self.conn.execute(
                    "SELECT name FROM flows").fetchall()):
            return None
        try:
            cur = self.conn.execute(
                "INSERT INTO flows (name, steps_json, created) "
                "VALUES (?, ?, ?)", (name, steps_json, time.time()))
        except sqlite3.IntegrityError:
            # A duplicate name: not stored (None), never an exception
            # leaking to the caller.
            self.conn.rollback()
            return None
        self.conn.commit()
        row = self.conn.execute(
            "SELECT id, name, steps_json FROM flows WHERE id = ?",
            (cur.lastrowid,)).fetchone()
        return dict(zip(("id", "name", "steps_json"), row)) if row else None

    @_locked
    def get_flow(self, flow_id):
        fid = _whole_number(flow_id)
        if fid is None:
            return None
        row = self.conn.execute(
            "SELECT id, name, steps_json FROM flows WHERE id = ?",
            (fid,)).fetchone()
        return dict(zip(("id", "name", "steps_json"), row)) if row else None

    @_locked
    def list_flows(self):
        rows = self.conn.execute(
            "SELECT id, name, steps_json FROM flows ORDER BY id").fetchall()
        return [dict(zip(("id", "name", "steps_json"), r)) for r in rows]

    @_locked
    def remove_flow(self, flow_id):
        fid = _whole_number(flow_id)
        if fid is None or self.get_flow(fid) is None:
            return False
        self.conn.execute("DELETE FROM flows WHERE id = ?", (fid,))
        self.conn.commit()
        return self.get_flow(fid) is None

    # -- calls ----------------------------------------------------------
    @_locked
    def record_call(self, direction, number, agent_id, started, ended,
                    outcome, transcript, disclosure=None):
        if direction not in ("in", "out"):
            return None
        if disclosure is not None and disclosure not in (
                "spoken", "failed", "not-spoken", "owner-spoken",
                "interrupted"):
            return None
        started = _call_stamp(started)
        if started is None:
            return None
        if ended is not None:
            ended = _call_stamp(ended)
            if ended is None:
                return None
        if ended is not None and ended < started:
            ended = started
        if agent_id is not None:
            agent_id = _whole_number(agent_id)
            if agent_id is None:
                return None
        clean_outcome = _clean_line(outcome, 64).replace(" ", "-")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*",
                            clean_outcome):
            clean_outcome = "unknown"
        clean_transcript = []
        if isinstance(transcript, list):
            for entry in transcript[:200]:
                if not isinstance(entry, dict):
                    continue
                step = _whole_number(entry.get("step"))
                clean_transcript.append({
                    "step": step if step is not None else -1,
                    "kind": _clean_line(entry.get("kind") or "note",
                                        40).replace(" ", "-"),
                    "detail": _clean_detail(entry.get("detail")),
                })
            if len(transcript) > 200:
                clean_transcript.append({
                    "step": -1, "kind": "note",
                    "detail": "transcript truncated at 200 steps "
                              "(%d recorded)" % len(transcript)})
        cur = self.conn.execute(
            "INSERT INTO calls (direction, number, agent_id, started, "
            "ended, outcome, transcript_json, disclosure) VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?)",
            (direction, _clean_line(number, 64),
             agent_id, float(started),
             float(ended) if ended is not None else None,
             clean_outcome, json.dumps(clean_transcript), disclosure))
        self.conn.commit()
        row = self.conn.execute(
            "SELECT id, direction, number, agent_id, started, ended, "
            "outcome, disclosure FROM calls WHERE id = ?",
            (cur.lastrowid,)).fetchone()
        return dict(zip(("id", "direction", "number", "agent_id",
                         "started", "ended", "outcome", "disclosure"),
                        row)) \
            if row else None

    @_locked
    def list_calls(self, limit=20):
        limit = _whole_number(limit)
        limit = 20 if limit is None else max(1, min(limit, 500))
        rows = self.conn.execute(
            "SELECT c.id, c.direction, c.number, c.agent_id, a.name, "
            "c.started, c.ended, c.outcome, c.disclosure FROM calls c "
            "LEFT JOIN agents a ON a.id = c.agent_id "
            "ORDER BY c.id DESC LIMIT ?",
            (limit,)).fetchall()
        return [dict(zip(("id", "direction", "number", "agent_id",
                          "agent", "started", "ended", "outcome",
                          "disclosure"), r))
                for r in rows]

    @_locked
    def get_call(self, call_id):
        """One call WITH its recorded flow transcript, or None
        (UI Phase 3, D-P3-09 — the Calls detail drawer).

        ``list_calls`` deliberately omits the transcript; this is
        the one accessor that reads it. The transcript is the
        recorded agent-flow steps (``{step, kind, detail}``), parsed
        to a list — an unparsable or non-list value reads as no
        transcript, never as a fabricated one.
        """
        cid = _whole_number(call_id)
        if cid is None:
            return None
        row = self.conn.execute(
            "SELECT c.id, c.direction, c.number, c.agent_id, a.name, "
            "c.started, c.ended, c.outcome, c.transcript_json, "
            "c.disclosure "
            "FROM calls c LEFT JOIN agents a ON a.id = c.agent_id "
            "WHERE c.id = ?",
            (cid,)).fetchone()
        if row is None:
            return None
        call = dict(zip(
            ("id", "direction", "number", "agent_id", "agent",
             "started", "ended", "outcome", "transcript_json",
             "disclosure"), row))
        try:
            transcript = json.loads(call.pop("transcript_json") or "[]")
        except Exception:  # noqa: BLE001 — a broken transcript
            transcript = []  # reads as no transcript, never invented.
        clean = []
        if isinstance(transcript, list):
            for entry in transcript[:201]:
                if isinstance(entry, dict):
                    step = _whole_number(entry.get("step"))
                    clean.append({
                        "step": step if step is not None else -1,
                        "kind": _clean_line(
                            entry.get("kind") or "note",
                            40).replace(" ", "-"),
                        "detail": _clean_detail(entry.get("detail")),
                    })
        call["transcript"] = clean
        return call

    @_locked
    def update_call_end(self, call_id, ended, outcome=None, note=None):
        """Phase 14 (14c, D-A50): stamp `ended` on one existing
        call row — the one mutable field of an otherwise
        append-only record. Returns the updated row (the
        record_call shape, no transcript) on success, None when
        the id does not exist OR `ended` is already set
        (once-only: a stamped record is history, never
        re-stamped). `outcome=None` keeps the existing outcome;
        `note` appends ONE transcript step (append-only — the
        existing steps are never rewritten). Never rewrites
        `started`, `number` or `agent_id`."""
        cid = _whole_number(call_id)
        if cid is None or isinstance(ended, bool) \
                or not isinstance(ended, (int, float)) \
                or ended != ended or abs(ended) == float("inf"):
            return None
        row = self.conn.execute(
            "SELECT id, direction, number, agent_id, started, ended, "
            "outcome, transcript_json FROM calls WHERE id = ?",
            (cid,)).fetchone()
        if row is None:
            return None
        if row[5] is not None:
            return None
        if outcome is None:
            new_outcome = row[6]
        else:
            new_outcome = _clean_line(outcome, 64).replace(" ", "-")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*",
                                new_outcome):
                return None
        if row[4] is not None and ended < row[4]:
            ended = row[4]
        new_transcript = row[7]
        if note is not None:
            try:
                steps = json.loads(row[7] or "[]")
            except Exception:  # noqa: BLE001 — a broken transcript
                steps = []  # reads as no steps, never invented
            if not isinstance(steps, list):
                steps = []
            steps.append({"step": len(steps), "kind": "ended",
                          "detail": _clean_detail(note)})
            new_transcript = json.dumps(steps)
        self.conn.execute(
            "UPDATE calls SET ended = ?, outcome = ?, "
            "transcript_json = ? WHERE id = ?",
            (float(ended), new_outcome, new_transcript, cid))
        self.conn.commit()
        updated = self.conn.execute(
            "SELECT id, direction, number, agent_id, started, ended, "
            "outcome FROM calls WHERE id = ?", (cid,)).fetchone()
        return dict(zip(("id", "direction", "number", "agent_id",
                         "started", "ended", "outcome"), updated)) \
            if updated else None

    @_locked
    def latest_open_phone_link_call(self):
        """Phase 14 (14c, D-A49): the latest Phone Link call with
        no `ended` stamp — the handle end/status use to find the
        call VYUK placed (direction "out", no voice agent, outcome
        "phone-link"). SIP rows and unverified placements are
        never returned: only a verified Phone Link placement can
        be stamped ended. None when there is no such row."""
        row = self.conn.execute(
            "SELECT id, direction, number, agent_id, started, ended, "
            "outcome FROM calls WHERE direction = 'out' "
            "AND agent_id IS NULL AND outcome = 'phone-link' "
            "AND ended IS NULL ORDER BY id DESC LIMIT 1").fetchone()
        return dict(zip(("id", "direction", "number", "agent_id",
                         "started", "ended", "outcome"), row)) \
            if row else None

    # -- ledger ---------------------------------------------------------
    @_locked
    def append_event(self, kind, payload):
        if not isinstance(kind, str) \
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*",
                                    kind) \
                or len(kind) > 64 \
                or not isinstance(payload, dict):
            return None
        try:
            payload_json = json.dumps(payload, sort_keys=True)
        except (TypeError, ValueError):
            return None
        if len(payload_json) > 65536:
            return None
        row = self.conn.execute(
            "SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        prev_hash, seq = ("GENESIS", 0) if row is None else (row[1], row[0])
        seq = seq + 1
        ts = time.time()
        digest = store_base.chain_digest(
            "pipe_repr", prev_hash,
            {"seq": seq, "ts": ts, "kind": kind,
             "payload_json": payload_json})
        self.conn.execute(
            "INSERT INTO events (seq, ts, kind, payload_json, prev_hash, "
            "hash) VALUES (?, ?, ?, ?, ?, ?)",
            (seq, ts, kind, payload_json, prev_hash, digest))
        self.conn.commit()
        return seq

    @_locked
    def list_events(self, limit=20):
        limit = _whole_number(limit)
        limit = 20 if limit is None else max(1, min(limit, 500))
        rows = self.conn.execute(
            "SELECT seq, ts, kind, payload_json FROM events "
            "ORDER BY seq DESC LIMIT ?", (limit,)).fetchall()
        return [{"seq": r[0], "ts": r[1], "kind": r[2],
                 "payload": store_base.load_event_payload(r[3])}
                for r in rows]

    @_locked
    def verify_chain(self):
        """Full-chain verification: every hash must recompute from
        its predecessor. Returns (True, "") or (False, reason)."""
        cursor = self.conn.execute(
            "SELECT seq, ts, kind, payload_json, prev_hash, hash "
            "FROM events ORDER BY seq")
        last_row = None

        def entries():
            nonlocal last_row
            for row in cursor:
                last_row = row
                seq, ts, kind, payload_json, prev_hash, digest = row
                yield {"seq": seq, "ts": ts, "kind": kind,
                       "payload_json": payload_json,
                       "prev_hash": prev_hash, "hash": digest}

        try:
            result = store_base.verify_entries(
                entries(), "pipe_repr", store_base.LEGACY_GENESIS)
        finally:
            cursor.close()
        if not result["ok"]:
            bad = last_row
            if result["first_break"]["reason"].startswith("link break"):
                return False, "event %d: prev_hash does not match" % bad[0]
            return False, "event %d: hash does not recompute" % bad[0]
        return True, ""

    @_locked
    def counts(self):
        out = {}
        for table in ("agents", "flows", "calls", "events"):
            out[table] = self.conn.execute(
                "SELECT COUNT(*) FROM %s" % table).fetchone()[0]
        return out


# ---------------------------------------------------------------------------
# The listener: register to the trunk and answer inbound calls
# (one call at a time; a second inbound call gets 486 Busy Here)
# ---------------------------------------------------------------------------

_LISTENER = {"thread": None, "stop": None, "ua": None, "trunk": None,
             "agent_id": None, "busy": False, "started": None,
             "calls": 0, "next_refresh_at": None,
             "last_refresh_error": "", "generation": 0}
_LISTENER_LOCK = threading.Lock()


def _listener_current(generation):
    return generation is None \
        or _LISTENER.get("generation", 0) == generation


def _refresh_registration_if_due(ua, trunk, now=None, generation=None):
    """Re-register before the granted expiry when due. Returns
    True when a refresh was attempted. A failed refresh keeps
    the old expiry clock running (so status turns lapsed when
    it passes, never silently running) and schedules a retry
    inside the remaining window when there is one. A loop from
    a superseded listener generation never touches the live
    listener's schedule."""
    if not _listener_current(generation):
        return False
    moment = time.monotonic() if now is None else now
    due = _LISTENER.get("next_refresh_at")
    if due is None:
        due = ua.refresh_due_at()
        if _listener_current(generation):
            _LISTENER["next_refresh_at"] = due
    if due is None or moment < due:
        return False
    try:
        ok, reason = ua.register(trunk)
    except Exception as exc:
        ok, reason = False, "re-registration failed (%s)" % exc
    if not _listener_current(generation):
        return True
    if ok:
        _LISTENER["next_refresh_at"] = ua.refresh_due_at()
        _LISTENER["last_refresh_error"] = ""
        return True
    _LISTENER["last_refresh_error"] = reason
    _state, left = ua.registration_state(now=moment)
    if left is not None and left > 0:
        retry = min(_REGISTER_RETRY_MAX_S,
                    max(_REGISTER_RETRY_MIN_S, left / 4.0))
    else:
        retry = _REGISTER_RETRY_MAX_S
    _LISTENER["next_refresh_at"] = moment + retry
    return True


def listener_status(now=None):
    """Honest listener state for status reporting: running only
    counts as answering when the registration is still valid.
    A lapsed or failed registration says so, with the reason,
    because inbound calls stop arriving at expiry."""
    thread = _LISTENER.get("thread")
    running = thread is not None and thread.is_alive()
    ua = _LISTENER.get("ua")
    state, left = ("unregistered", None)
    if ua is not None:
        state, left = ua.registration_state(now=now)
    return {"running": running,
            "registration": state,
            "registration_seconds_left": left,
            "last_refresh_error":
                _LISTENER.get("last_refresh_error") or "",
            "agent_id": _LISTENER.get("agent_id"),
            "calls": _LISTENER.get("calls", 0),
            "busy": bool(_LISTENER.get("busy"))}


def _serve_loop(stop_event, ua, trunk, agent_id, store,
                _renderer=None, _opener=None, generation=None):
    """The listener thread: sole reader of the UA socket. An
    inbound INVITE runs its flow on a handler thread so this
    loop keeps reading: a second INVITE while busy gets 486
    Busy Here, a retransmit of the active INVITE resends the
    stored 200, a duplicate of a just-finished call gets 486
    instead of running the flow twice, and BYE/CANCEL for the
    active dialog marks the session remote-ended. Between
    calls it re-registers before the granted expiry. The loop
    exits on stop only once no call handler is alive, so stop
    can never close the sockets under a live call."""
    handler = None
    last_call_id = None
    last_done_at = 0.0
    busy_recorded = {}
    ua.sock.settimeout(0.5)
    while not stop_event.is_set() or (
            handler is not None and handler.is_alive()):
        busy = handler is not None and handler.is_alive()
        if not busy and handler is not None:
            handler = None
            ua._routed = False
            ua._active_session = None
            ua._active_call_id = None
            ua._active_dialog = None
            ua._active_answer = None
            ua._ack_event = None
            last_done_at = time.monotonic()
            if _listener_current(generation):
                _LISTENER["busy"] = False
                _LISTENER["calls"] = _LISTENER.get("calls", 0) + 1
            busy = False
        if ua.pending_requests:
            msg, addr = ua.pending_requests.pop(0)
        else:
            if not busy and not stop_event.is_set():
                try:
                    _refresh_registration_if_due(
                        ua, trunk, generation=generation)
                except Exception:
                    pass
                ua.sock.settimeout(0.5)
            try:
                data, addr = ua.sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            msg = parse_sip(data)
            if msg is None:
                continue
        if msg.method != "INVITE":
            ua._route_message(msg, addr)
            continue
        if busy:
            routed = ua._route_message(msg, addr)
            if routed == "busy":
                busy_id = msg.header("call-id")
                now = time.monotonic()
                busy_recorded = {
                    key: stamp for key, stamp in busy_recorded.items()
                    if now - stamp < 32}
                if busy_id and busy_id not in busy_recorded:
                    busy_recorded[busy_id] = now
                    try:
                        _record_refused_inbound(
                            store, agent_id, msg, time.time(),
                            "busy",
                            "another call was already in progress, "
                            "so this caller got Busy Here")
                    except Exception:
                        pass
            continue
        if msg.header("call-id") and \
                msg.header("call-id") == last_call_id and \
                time.monotonic() - last_done_at < 32:
            try:
                ua._send(build_sip_response(
                    486, "Busy Here", msg, []), addr)
            except OSError:
                pass
            continue
        if not _OUTBOUND_CALL_LOCK.acquire(blocking=False):
            try:
                ua._send(build_sip_response(
                    486, "Busy Here", msg, []), addr)
            except OSError:
                pass
            busy_id = msg.header("call-id")
            now = time.monotonic()
            busy_recorded = {
                key: stamp for key, stamp in busy_recorded.items()
                if now - stamp < 32}
            if busy_id and busy_id not in busy_recorded:
                busy_recorded[busy_id] = now
                try:
                    _record_refused_inbound(
                        store, agent_id, msg, time.time(), "busy",
                        "another call was already in progress, "
                        "so this caller got Busy Here")
                except Exception:
                    pass
            continue
        last_call_id = msg.header("call-id")
        ua._active_call_id = last_call_id
        ua._active_session = None
        ua._active_answer = None
        ua._ack_event = threading.Event()
        ua._remote_ended_event = threading.Event()
        ua._routed = True
        if _listener_current(generation):
            _LISTENER["busy"] = True
        handler = threading.Thread(
            target=_handle_inbound_guarded,
            args=(ua, trunk, agent_id, msg, addr, store,
                  _renderer, _opener),
            daemon=True)
        handler.start()


def _caller_number(request):
    from_header = request.header("from") or ""
    angle = re.search(r"<\s*sips?:([^@>]+)@", from_header,
                      re.IGNORECASE)
    match = angle or re.search(r"(?:^|\s)sips?:([^@>\s]+)@",
                               from_header, re.IGNORECASE)
    raw = match.group(1) if match else _tag_from_header(from_header)
    cleaned = _clean_line(raw, 64).replace(" ", "")
    return cleaned or "unknown"


def _record_refused_inbound(store, agent_id, request, started,
                            outcome, detail):
    if store is None:
        return None
    ended = time.time()
    number = _caller_number(request)
    record = store.record_call(
        "in", number, agent_id, started, ended, outcome,
        [{"step": -1, "kind": "ended", "detail": detail}],
        disclosure="not-spoken")
    store.append_event("call_in", {
        "number": number, "agent_id": agent_id,
        "duration_s": round(ended - started, 1), "steps": 1})
    return record


def _handle_inbound_guarded(ua, trunk, agent_id, request, addr,
                            store, _renderer=None, _opener=None):
    started = time.time()
    try:
        return _handle_inbound(
            ua, trunk, agent_id, request, addr, store,
            _renderer, _opener)
    except Exception as exc:
        try:
            if not ua._active_answer:
                ua._send(build_sip_response(
                    480, "Temporarily Unavailable", request, []), addr)
        except Exception:
            pass
        try:
            return _record_refused_inbound(
                store, agent_id, request, started, "failed",
                "the call failed before it could be answered")
        except Exception:
            return None
    finally:
        _OUTBOUND_CALL_LOCK.release()


def _handle_inbound(ua, trunk, agent_id, request, addr, store,
                    _renderer=None, _opener=None):
    """Answer one inbound INVITE with the agent's flow, then BYE.
    Returns the call record (or None when the call never started)."""
    started = time.time()
    started_mono = time.monotonic()
    cseq = _cseq_key(request.header("cseq"))
    if not request.header("call-id").strip() \
            or len(request.header("call-id")) > 256 \
            or not _tag_from_header(request.header("from")) \
            or not request.header("to").strip() \
            or cseq is None or cseq[1] != "INVITE":
        try:
            ua._send(
                build_sip_response(400, "Bad Request",
                                   request, []), addr)
        except OSError:
            pass
        return _record_refused_inbound(
            store, agent_id, request, started, "refused",
            "the inbound call lacked the dialog headers needed "
            "to answer and hang up safely, so it was not "
            "answered")
    agent = store.get_agent(agent_id) if store is not None else None
    if agent is None:
        try:
            ua._send(
                build_sip_response(480, "Temporarily Unavailable",
                                   request, []), addr)
        except OSError:
            pass
        return _record_refused_inbound(
            store, agent_id, request, started, "refused",
            "the configured agent no longer exists, so the call "
            "was not answered")
    flow = store.get_flow(agent["flow_id"]) if agent.get("flow_id") else None
    if flow is None:
        try:
            ua._send(
                build_sip_response(480, "Temporarily Unavailable",
                                   request, []), addr)
        except OSError:
            pass
        return _record_refused_inbound(
            store, agent_id, request, started, "refused",
            "the agent has no usable call flow, so the call was "
            "not answered")
    steps, err = validate_flow(flow["steps_json"])
    if steps is None:
        try:
            ua._send(
                build_sip_response(480, "Temporarily Unavailable",
                                   request, []), addr)
        except OSError:
            pass
        return _record_refused_inbound(
            store, agent_id, request, started, "refused",
            "the call flow is invalid (%s), so the call was not "
            "answered" % _clean_line(err, 120))
    offer = parse_sdp(request.body)
    if not offer:
        try:
            ua._send(
                build_sip_response(488, "Not Acceptable Here",
                                   request, []), addr)
        except OSError:
            pass
        return _record_refused_inbound(
            store, agent_id, request, started, "refused",
            "the caller offered no usable PCMU audio, so the "
            "call was not answered")
    # 100 Trying, then 200 OK with our SDP answer.
    try:
        ua._send(build_sip_response(100, "Trying", request, []), addr)
    except OSError:
        return _record_refused_inbound(
            store, agent_id, request, started, "failed",
            "the call could not be answered because the reply "
            "could not be sent")
    local_tag = _new_tag()
    # Advertise the local IP that reaches the caller, not the
    # socket's 0.0.0.0 bind address.
    answer_sdp = build_sdp_offer(
        _local_ip_for(offer.get("ip") or "127.0.0.1"),
        ua.rtp.local_port)
    to_header = request.header("to")
    if ";tag=" not in to_header:
        to_header = to_header + ";tag=%s" % local_tag
    headers = [
        ("Contact", "<sip:%s@%s:%d>"
                    % (trunk["user"], ua.local_ip, ua.local_port)),
        ("Content-Type", "application/sdp"),
    ]
    # 200 OK needs the tagged To header; build it by hand.
    lines = ["%s 200 OK" % _SIP_VERSION]
    for name in ("via", "from", "call-id", "cseq"):
        value = request.header(name)
        if value:
            lines.append("%s: %s" % (name.title(), value))
    lines.append("To: %s" % to_header)
    for name, value in headers:
        lines.append("%s: %s" % (name, value))
    body = answer_sdp.encode("utf-8")
    lines.append("Content-Length: %d" % len(body))
    lines.append("")
    lines.append("")
    answer_raw = "\r\n".join(lines).encode("utf-8") + body
    ua._active_answer = answer_raw
    try:
        ua._send(answer_raw, addr)
    except OSError:
        return _record_refused_inbound(
            store, agent_id, request, started, "failed",
            "the call could not be answered because the answer "
            "could not be sent")
    from . import record_family as _rf

    _rf.record_egress_quiet(
        "phone-provider", "voice-call",
        purpose="for an inbound call your agent answered")
    if ua._routed and ua._ack_event is not None:
        ua._ack_event.wait(timeout=2.0)
    else:
        ua.sock.settimeout(2.0)
        try:
            while True:
                data, _a = ua.sock.recvfrom(65535)
                ack = parse_sip(data)
                if ack is None:
                    continue
                if ack.is_response:
                    if len(ua.pending_responses) < 32:
                        ua.pending_responses.append((ack, _a))
                    continue
                if ack.method == "ACK" and ack.header("call-id") \
                        == request.header("call-id"):
                    break
                if ack.method in ("BYE", "CANCEL") and \
                        ack.header("call-id") \
                        == request.header("call-id"):
                    ua._remote_ended_event.set()
                    try:
                        ua._send(build_sip_response(
                            200, "OK", ack, []), _a)
                    except OSError:
                        pass
                    break
                if len(ua.pending_requests) < 16:
                    ua.pending_requests.append((ack, _a))
        except (socket.timeout, OSError):
            pass
        finally:
            ua.sock.settimeout(0.5)
    if ua._remote_ended_event.is_set():
        ended = time.time()
        number = _caller_number(request)
        record = None
        if store is not None:
            record = store.record_call(
                "in", number, agent_id, started, ended,
                "cancelled", [{"step": -1, "kind": "ended",
                               "detail": "the caller hung up "
                                         "before the call started"}],
                disclosure="not-spoken")
            store.append_event("call_in", {
                "number": number, "agent_id": agent_id,
                "duration_s": round(ended - started, 1),
                "steps": 1})
        return record
    ua.rtp.peer = (offer["ip"], offer["port"])
    ua.rtp.dtmf_pt = _RTP_PAYLOAD_DTMF
    ua.rtp.accept_dtmf_pts = {_RTP_PAYLOAD_DTMF}
    if offer.get("dtmf_pt") is not None:
        ua.rtp.accept_dtmf_pts.add(offer["dtmf_pt"])
    ua.rtp.start()
    contact_match = re.search(r"sip:[^;>\s]+",
                              request.header("contact") or "")
    dialog = {
        "call_id": request.header("call-id"), "local_tag": local_tag,
        "remote_tag": _tag_from_header(request.header("from")),
        "cseq": 1, "uri": contact_match.group(0)
        if contact_match else
        "sip:%s@%s" % (trunk["user"], trunk["host"]),
        "peer": addr,
        "from": request.header("to"),
        "to": request.header("from"),
        "trunk": trunk,
    }
    ua.rtp.clear_queues()
    session = SIPSession(ua, dialog,
                         transfer_to=agent.get("transfer_to") or "",
                         _renderer=_renderer, _opener=_opener, pace=True)
    session.deadline = started_mono + _MAX_CALL_SECONDS
    ua._active_session = session
    ua._active_dialog = dialog
    transcript = []
    outcome = "answered"
    disclosure_spoken = False
    try:
        from .privacy_copy import disclosure_voice
        _disclosure = disclosure_voice()
        disclosure_spoken = session.say(_disclosure) is True
        transcript.append({"step": -2, "kind": "disclosure",
                           "detail": _disclosure})
        if not disclosure_spoken:
            outcome = "disclosure-failed"
            transcript.append({
                "step": -1, "kind": "note",
                "detail": "the other party hung up during "
                          "the disclosure, so the greeting and "
                          "flow were not run"
                          if session.remote_ended else
                          "disclosure could not be spoken, so "
                          "the greeting and flow were not run"})
        else:
            if agent.get("greeting"):
                greeting_error = _spoken_text_error(agent["greeting"])
                if greeting_error:
                    transcript.append(
                        {"step": -1, "kind": "note",
                         "detail": "greeting not spoken (%s)"
                                   % greeting_error})
                else:
                    spoken = session.say(agent["greeting"]) is True
                    detail = agent["greeting"] if spoken else \
                        agent["greeting"] + " [not spoken]"
                    transcript.append({"step": -1, "kind": "say",
                                       "detail": detail})
            transcript.extend(run_flow(steps, session))
    except Exception as exc:
        outcome = "failed"
        transcript.append({
            "step": -1, "kind": "note",
            "detail": "the call failed"})
    for note in session.notes:
        transcript.append({"step": -1, "kind": "note", "detail": note})
    if not session.ended:
        session.hangup()
    ended = time.time()
    number = _caller_number(request)
    record = None
    if store is not None:
        if session.remote_ended and outcome in (
                "answered", "disclosure-failed"):
            outcome = "remote-hangup"
        record = store.record_call(
            "in", number, agent_id, started, ended, outcome,
            transcript,
            disclosure="spoken" if disclosure_spoken else
            "interrupted" if session.remote_ended else "failed")
        store.append_event("call_in", {
            "number": number, "agent_id": agent_id,
            "duration_s": round(ended - started, 1),
            "steps": len(transcript)})
    return record


def start_listener(trunk, agent_id, store, _sock_factory=None,
                   _renderer=None, _opener=None):
    """Register to the trunk and start answering inbound calls.
    The registration is refreshed before its granted expiry for
    as long as the listener runs. Returns (True, "") or
    (False, reason). The lifecycle lock is held across the
    check, the registration and the thread start, so two
    concurrent starts can never both register, and a start can
    never overlap a stop that is still finishing."""
    if _OUTBOUND_CALL_LOCK.locked():
        return False, "an outbound call is already in progress"
    with _LISTENER_LOCK:
        thread = _LISTENER.get("thread")
        if thread is not None and thread.is_alive():
            return False, "the listener is already running"
        old_ua = _LISTENER.get("ua")
        old_trunk = _LISTENER.get("trunk")
        if old_ua is not None:
            if old_trunk is not None:
                old_ua.deregister(old_trunk)
            old_ua.close()
            _LISTENER.update({"thread": None, "stop": None, "ua": None,
                              "trunk": None, "agent_id": None,
                              "busy": False, "started": None,
                              "next_refresh_at": None,
                              "last_refresh_error": ""})
        generation = _LISTENER.get("generation", 0) + 1
        ua = SIPUA(sock_factory=_sock_factory)
        ok, reason = ua.register(trunk)
        if not ok:
            ua.close()
            return False, reason
        stop_event = threading.Event()
        _LISTENER.update({"thread": None, "stop": stop_event, "ua": ua,
                          "trunk": trunk, "agent_id": agent_id,
                          "busy": False, "started": time.time(),
                          "calls": 0,
                          "next_refresh_at": ua.refresh_due_at(),
                          "last_refresh_error": "",
                          "generation": generation})
        thread = threading.Thread(
            target=_serve_loop,
            args=(stop_event, ua, trunk, agent_id, store, _renderer,
                  _opener, generation),
            daemon=True)
        _LISTENER["thread"] = thread
        thread.start()
        return True, ""


def stop_listener():
    """Stop the listener and remove its SIP registration
    (Expires 0) so the trunk stops routing inbound calls here.
    The trunk dict, password included, is dropped with it.
    When a call is still in progress the stop is refused
    honestly: the sockets stay open under the live call, the
    listener state stays intact, and the caller retries once
    the call ends. The stop event stays set, so the loop
    exits as soon as the call finishes."""
    with _LISTENER_LOCK:
        thread = _LISTENER.get("thread")
        ua = _LISTENER.get("ua")
        trunk = _LISTENER.get("trunk")
        cleared = {"thread": None, "stop": None, "ua": None,
                   "trunk": None, "agent_id": None, "busy": False,
                   "started": None, "next_refresh_at": None,
                   "last_refresh_error": "",
                   "generation": _LISTENER.get("generation", 0) + 1}
        if thread is None or not thread.is_alive():
            if ua is not None and trunk is not None:
                ua.deregister(trunk)
            if ua is not None:
                ua.close()
            _LISTENER.update(cleared)
            return True, "the listener was not running"
        stop_event = _LISTENER.get("stop")
        if stop_event is not None:
            stop_event.set()
        thread.join(timeout=3.0)
        if thread.is_alive():
            return False, (
                "the listener is still on a call, so it was not "
                "stopped; try stop again when the call ends")
        note = ""
        if ua is not None:
            if trunk is not None:
                ok, reason = ua.deregister(trunk)
                if not ok:
                    note = (" Deregistration did not confirm (%s); the "
                            "trunk registration expires on its own."
                            % reason)
            ua.close()
        _LISTENER.update(cleared)
        return True, "the listener stopped" + note
# ---------------------------------------------------------------------------
# The funnel handler
# ---------------------------------------------------------------------------

_ACTIONS = ("agent", "flow", "run", "call", "serve", "stop", "status",
            "events")


def _int_arg(args, name, default=None):
    value = args.get(name)
    if value is None:
        return default
    return _whole_number(value)


_OUTBOUND_CALL_LOCK = threading.Lock()


def _valid_name(value):
    return isinstance(value, str) and bool(value.strip()) \
        and len(value.strip()) <= _MAX_AGENT_NAME \
        and _clean_line(value, _MAX_AGENT_NAME) == value.strip()


def voice_agent(action="", mode="", agent_id=None, name="", greeting="",
                flow_id=None, steps="", inputs="", number="", trunk="",
                transfer_to="", timeout_s=None, limit=None, detail=None,
                _store=None, _renderer=None, _opener=None,
                _sock_factory=None):
    """voice_agent — a local voice-agent / call-flow engine plus an
    operator-supplied SIP trunk client. Actions: 'agent' (add/list/
    get/remove a voice agent), 'flow' (add/list/get/remove a call
    script), 'run' (execute a flow in a local text session — the
    operator supplies the caller's replies), 'call' (place a call
    through the operator's SIP trunk and run the agent's flow —
    asks first), 'serve' (register to the trunk and answer inbound
    calls — asks first), 'stop' (stop the listener), 'status'
    (counts + listener state + TTS/STT availability), 'events'
    (the hash-chained ledger). The parameters are the schema
    fields, all defaulted (the funnel dispatches handler(**args),
    and the registry-consistency guard requires every
    schema-required field to be a handler parameter)."""
    args = {"action": action, "mode": mode, "agent_id": agent_id,
            "name": name, "greeting": greeting, "flow_id": flow_id,
            "steps": steps, "inputs": inputs, "number": number,
            "trunk": trunk, "transfer_to": transfer_to,
            "timeout_s": timeout_s, "limit": limit, "detail": detail}
    action = str(action or "").strip().lower()
    if action not in _ACTIONS:
        return ("voice_agent refused: action must be 'agent', 'flow', "
                "'run', 'call', 'serve', 'stop', 'status' or 'events'")
    store = _store
    own_store = False
    if store is None:
        try:
            store = VoiceAgentStore()
            own_store = True
        except Exception as e:  # noqa: BLE001 — a dead store is a refusal
            return "voice_agent refused: the store could not open (%s)" % e
    try:
        return _voice_agent_inner(args, action, store, _renderer,
                                  _opener, _sock_factory)
    finally:
        if own_store:
            store.close()


def _voice_agent_inner(args, action, store, _renderer, _opener,
                       _sock_factory):
    mode = str(args.get("mode", "")).strip().lower()

    if action == "agent":
        if mode == "add":
            if not _valid_name(args.get("name", "")):
                return ("voice_agent refused: agent name is required "
                        "(one line, at most 80 chars)")
            name = args.get("name", "").strip()
            if not isinstance(args.get("greeting", ""), str):
                return "voice_agent refused: greeting must be text"
            greeting = args.get("greeting", "").strip()
            if len(greeting) > _MAX_SAY_CHARS:
                return ("voice_agent refused: greeting is at most "
                        "4000 chars")
            if greeting:
                spoken_error = _spoken_text_error(greeting)
                if spoken_error:
                    return "voice_agent refused: greeting: %s" % spoken_error
            flow_id = _int_arg(args, "flow_id")
            if flow_id is not None and store.get_flow(flow_id) is None:
                return "voice_agent refused: no flow #%d" % flow_id
            if not isinstance(args.get("transfer_to", ""), str):
                return "voice_agent refused: transfer_to must be text"
            transfer_to = args.get("transfer_to", "").strip()
            if transfer_to:
                transfer_to, err = clean_number(transfer_to)
                if err:
                    return "voice_agent refused: transfer_to: %s" % err
            voice = args.get("voice", "")
            voice = voice.strip() if isinstance(voice, str) else ""
            try:
                agent = store.add_agent(name, greeting, flow_id,
                                        transfer_to, voice)
            except sqlite3.IntegrityError:
                return ("voice_agent refused: an agent named %r already "
                        "exists" % name)
            if agent is None:
                return "voice_agent refused: the agent was not stored"
            store.append_event("agent_add", {"agent_id": agent["id"],
                                             "name": name})
            return ("Added voice agent #%d %r (flow #%s, transfer %s)."
                    % (agent["id"], name,
                       flow_id if flow_id is not None else "none",
                       transfer_to or "none"))
        if mode == "list":
            agents = store.list_agents()
            if not agents:
                return "No voice agents yet."
            lines = ["Voice agents:"]
            for a in agents:
                lines.append("#%d %s — flow #%s, transfer %s"
                             % (a["id"], a["name"],
                                a["flow_id"] if a["flow_id"] is not None
                                else "none",
                                a["transfer_to"] or "none"))
            return "\n".join(lines)
        if mode == "get":
            agent_id = _int_arg(args, "agent_id")
            if agent_id is None:
                return "voice_agent refused: agent_id is required"
            agent = store.get_agent(agent_id)
            if agent is None:
                return "voice_agent refused: no agent #%d" % agent_id
            return ("Agent #%d %r:\n  greeting: %s\n  flow: #%s\n"
                    "  transfer: %s\n  voice: %s"
                    % (agent["id"], agent["name"],
                       agent["greeting"] or "(none)",
                       agent["flow_id"] if agent["flow_id"] is not None
                       else "none",
                       agent["transfer_to"] or "none",
                       agent["voice"] or "(default)"))
        if mode == "remove":
            agent_id = _int_arg(args, "agent_id")
            if agent_id is None:
                return "voice_agent refused: agent_id is required"
            if store.get_agent(agent_id) is None:
                return "voice_agent refused: no agent #%d" % agent_id
            if not store.remove_agent(agent_id):
                return "voice_agent refused: the agent was not removed"
            store.append_event("agent_remove", {"agent_id": agent_id})
            return "Removed voice agent #%d." % agent_id
        return ("voice_agent refused: with 'agent', mode must be 'add', "
                "'list', 'get' or 'remove'")

    if action == "flow":
        if mode == "add":
            if not _valid_name(args.get("name", "")):
                return ("voice_agent refused: flow name is required "
                        "(one line, at most 80 chars)")
            name = args.get("name", "").strip()
            steps_json = args.get("steps", "")
            steps, err = validate_flow(steps_json)
            if steps is None:
                return "voice_agent refused: %s" % err
            try:
                flow = store.add_flow(name, steps_json)
            except sqlite3.IntegrityError:
                return ("voice_agent refused: a flow named %r already "
                        "exists" % name)
            if flow is None:
                return "voice_agent refused: the flow was not stored"
            store.append_event("flow_add", {"flow_id": flow["id"],
                                            "name": name,
                                            "steps": len(steps)})
            return ("Added call flow #%d %r (%d steps)."
                    % (flow["id"], name, len(steps)))
        if mode == "list":
            flows = store.list_flows()
            if not flows:
                return "No call flows yet."
            lines = ["Call flows:"]
            for f in flows:
                try:
                    count = len(json.loads(f["steps_json"]))
                except Exception:
                    count = 0
                lines.append("#%d %s — %d steps"
                             % (f["id"], f["name"], count))
            return "\n".join(lines)
        if mode == "get":
            flow_id = _int_arg(args, "flow_id")
            if flow_id is None:
                return "voice_agent refused: flow_id is required"
            flow = store.get_flow(flow_id)
            if flow is None:
                return "voice_agent refused: no flow #%d" % flow_id
            return ("Flow #%d %r:\n%s"
                    % (flow["id"], flow["name"], flow["steps_json"]))
        if mode == "remove":
            flow_id = _int_arg(args, "flow_id")
            if flow_id is None:
                return "voice_agent refused: flow_id is required"
            if store.get_flow(flow_id) is None:
                return "voice_agent refused: no flow #%d" % flow_id
            if not store.remove_flow(flow_id):
                return "voice_agent refused: the flow was not removed"
            store.append_event("flow_remove", {"flow_id": flow_id})
            return "Removed call flow #%d." % flow_id
        return ("voice_agent refused: with 'flow', mode must be 'add', "
                "'list', 'get' or 'remove'")

    if action == "run":
        flow_id = _int_arg(args, "flow_id")
        if flow_id is None:
            return "voice_agent refused: flow_id is required"
        flow = store.get_flow(flow_id)
        if flow is None:
            return "voice_agent refused: no flow #%d" % flow_id
        steps, err = validate_flow(flow["steps_json"])
        if steps is None:
            return "voice_agent refused: %s" % err
        try:
            inputs = json.loads(str(args.get("inputs", "[]") or "[]"))
        except Exception:
            return "voice_agent refused: inputs must be JSON, e.g. [\"1\"]"
        if not isinstance(inputs, list):
            return "voice_agent refused: inputs must be a JSON list"
        transfer_to = str(args.get("transfer_to", "")).strip()
        session = TextSession(inputs, transfer_to=transfer_to)
        transcript = run_flow(steps, session)
        lines = ["Flow #%d %r — local run:" % (flow_id, flow["name"])]
        for entry in transcript:
            lines.append("  step %s %s: %s"
                         % (entry["step"], entry["kind"], entry["detail"]))
        return "\n".join(lines)

    if action == "call":
        agent_id = _int_arg(args, "agent_id")
        flow_id = _int_arg(args, "flow_id")
        agent = store.get_agent(agent_id) if agent_id is not None else None
        if agent_id is not None and agent is None:
            return "voice_agent refused: no agent #%d" % agent_id
        if agent is not None:
            flow_id = agent.get("flow_id")
            transfer_to = agent.get("transfer_to") or ""
            greeting = agent.get("greeting") or ""
        else:
            if not isinstance(args.get("transfer_to", ""), str):
                return "voice_agent refused: transfer_to must be text"
            transfer_to = args.get("transfer_to", "").strip()
            greeting = ""
            if transfer_to:
                transfer_to, err = clean_number(transfer_to)
                if err:
                    return "voice_agent refused: transfer_to: %s" % err
        if flow_id is None:
            return ("voice_agent refused: no flow — pass agent_id (with "
                    "a flow) or flow_id")
        flow = store.get_flow(flow_id)
        if flow is None:
            return "voice_agent refused: no flow #%d" % flow_id
        steps, err = validate_flow(flow["steps_json"])
        if steps is None:
            return "voice_agent refused: %s" % err
        number, err = clean_number(args.get("number"))
        if err:
            return "voice_agent refused: number: %s" % err
        trunk, err = parse_trunk(str(args.get("trunk", "") or ""))
        if trunk is None:
            return "voice_agent refused: trunk: %s" % err
        timeout_s = _int_arg(args, "timeout_s", _DEFAULT_CALL_SECONDS)
        if timeout_s is None or not 10 <= timeout_s <= _MAX_CALL_SECONDS:
            return ("voice_agent refused: timeout_s must be 10-%d"
                    % _MAX_CALL_SECONDS)
        return _place_call(store, agent_id, flow, steps, greeting,
                           transfer_to, number, trunk, timeout_s,
                           _renderer, _opener, _sock_factory)

    if action == "serve":
        agent_id = _int_arg(args, "agent_id")
        if agent_id is None:
            return "voice_agent refused: agent_id is required"
        agent = store.get_agent(agent_id)
        if agent is None:
            return "voice_agent refused: no agent #%d" % agent_id
        if agent.get("flow_id") is None:
            return ("voice_agent refused: agent #%d has no flow"
                    % agent_id)
        trunk, err = parse_trunk(str(args.get("trunk", "") or ""))
        if trunk is None:
            return "voice_agent refused: trunk: %s" % err
        ok, reason = start_listener(trunk, agent_id, store,
                                    _sock_factory=_sock_factory,
                                    _renderer=_renderer, _opener=_opener)
        if not ok:
            return "voice_agent refused: %s" % reason
        store.append_event("serve_start", {"agent_id": agent_id,
                                           "trunk_host": trunk["host"]})
        return ("Listening for calls on %s (agent #%d %r). Inbound "
                "calls run the agent's flow; the registration is "
                "refreshed before it expires and removed on stop. "
                "Stop with 'stop'. Plain UDP SIP, no TLS/SRTP: "
                "audio is unencrypted, so use a private trunk or "
                "a VPN."
                % (trunk["host"], agent_id, agent["name"]))

    if action == "stop":
        ok, reason = stop_listener()
        if ok:
            store.append_event("serve_stop", {})
        return "voice_agent: %s" % reason

    if action == "status":
        counts = store.counts()
        ok, chain_note = store.verify_chain()
        info = listener_status()
        running = info["running"]
        if not running:
            listener_line = "stopped"
        elif info["registration"] == "registered":
            listener_line = (
                "running (agent #%s, %d calls answered, "
                "registration valid for about %d more seconds "
                "and refreshed before expiry)"
                % (info["agent_id"], info["calls"],
                   max(0, int(info["registration_seconds_left"]
                              or 0))))
        elif info["registration"] == "lapsed":
            listener_line = (
                "running but registration LAPSED (agent #%s, %d "
                "calls answered) - inbound calls may not arrive "
                "until re-registration succeeds%s"
                % (info["agent_id"], info["calls"],
                   ("; last refresh failed: %s"
                    % info["last_refresh_error"])
                   if info["last_refresh_error"] else ""))
        else:
            listener_line = (
                "running but not registered (agent #%s) - "
                "inbound calls will not arrive"
                % info["agent_id"])
        try:
            from .desktop import kokoro_voice as _kv
            tts = "Kokoro TTS available"
        except Exception:
            tts = "Kokoro TTS unavailable (speech on calls needs it)"
        signed_in = _signed_in()
        stt = ("Signed in with Google (speech gather available)"
               if signed_in else "NOT signed in with Google - speech "
               "gather unavailable (DTMF still works)")
        return ("Voice agent status:\n"
                "agents: %d\nflows: %d\ncalls: %d\nledger events: %d\n"
                "ledger chain: %s\n"
                "listener: %s\n"
                "TTS: %s\nSTT: %s"
                % (counts["agents"], counts["flows"], counts["calls"],
                   counts["events"],
                   "valid" if ok else "BROKEN (%s)" % chain_note,
                   listener_line, tts, stt))
    if action == "events":
        limit = _int_arg(args, "limit", 20)
        if limit is None or not 1 <= limit <= 100:
            return "voice_agent refused: limit must be 1-100"
        ok, chain_note = store.verify_chain()
        events = store.list_events(limit)
        if not events:
            return "No voice-agent events yet."
        lines = ["Voice-agent events (chain %s):"
                 % ("valid" if ok else "BROKEN (%s)" % chain_note)]
        for e in events:
            lines.append("#%d %s: %s"
                         % (e["seq"], e["kind"],
                            json.dumps(e["payload"], sort_keys=True)))
        return "\n".join(lines)

    return "voice_agent refused: unknown action"  # pragma: no cover


def _place_call(store, agent_id, flow, steps, greeting, transfer_to,
                number, trunk, timeout_s, _renderer, _opener,
                _sock_factory):
    """Place one outbound call through the trunk and run the flow.
    A monitor thread owns the SIP socket during the flow so a
    remote BYE ends the session instead of the flow talking to
    a dead call, and an inbound INVITE during the call gets
    486. The UA is closed on every path."""
    if _LISTENER.get("busy"):
        return ("voice_agent refused: the listener is already on "
                "a call - one call at a time")
    if not _OUTBOUND_CALL_LOCK.acquire(blocking=False):
        return ("voice_agent refused: another outbound call is "
                "already in progress - one call at a time")
    try:
        return _place_call_locked(
            store, agent_id, flow, steps, greeting, transfer_to,
            number, trunk, timeout_s, _renderer, _opener,
            _sock_factory)
    finally:
        _OUTBOUND_CALL_LOCK.release()


def _record_failed_outbound(store, agent_id, number, started,
                            outcome, detail):
    ended = time.time()
    try:
        store.record_call(
            "out", number, agent_id, started, ended, outcome,
            [{"step": -1, "kind": "ended", "detail": detail}],
            disclosure="not-spoken")
        store.append_event("call_out", {
            "number": number,
            "agent_id": agent_id if agent_id is not None else 0,
            "duration_s": round(ended - started, 1), "steps": 1})
    except Exception:
        pass


def _place_call_locked(store, agent_id, flow, steps, greeting,
                       transfer_to, number, trunk, timeout_s,
                       _renderer, _opener, _sock_factory):
    started = time.time()
    try:
        ua = SIPUA(sock_factory=_sock_factory)
    except Exception as exc:
        _record_failed_outbound(
            store, agent_id, number, started, "failed",
            "the call was not placed")
        return ("voice_agent refused: the call could not be "
                "placed")
    try:
        try:
            ok, reason = ua.register(trunk)
        except Exception as exc:
            _record_failed_outbound(
                store, agent_id, number, started, "register-failed",
                "the call was not placed")
            return ("voice_agent refused: registration "
                    "failed")
        if not ok:
            _record_failed_outbound(
                store, agent_id, number, started, "register-failed",
                "the call was not placed: %s" % _clean_line(reason))
            return "voice_agent refused: %s" % reason
        offer = build_sdp_offer(_local_ip_for(trunk["host"]),
                                ua.rtp.local_port)
        try:
            dialog, reason = ua.invite(
                number, trunk, offer,
                timeout_s=min(90, max(5, timeout_s)))
        except Exception as exc:
            _record_failed_outbound(
                store, agent_id, number, started, "invite-failed",
                "the call did not connect")
            return ("voice_agent refused: the call did not "
                    "connect")
        if dialog is None:
            _record_failed_outbound(
                store, agent_id, number, started, "invite-failed",
                "the call did not connect: %s" % _clean_line(reason))
            return "voice_agent refused: %s" % reason
        session = SIPSession(ua, dialog, transfer_to=transfer_to,
                             _renderer=_renderer, _opener=_opener,
                             pace=True)
        session.deadline = time.monotonic() + timeout_s
        transcript = []
        disclosure_spoken = False
        outcome = "completed"
        ua.start_call_monitor(dialog, session)
        try:
            from .privacy_copy import disclosure_voice
            _disclosure = disclosure_voice()
            disclosure_spoken = session.say(_disclosure) is True
            transcript.append({"step": -2, "kind": "disclosure",
                               "detail": _disclosure})
            if not disclosure_spoken:
                outcome = "disclosure-failed"
                transcript.append({
                    "step": -1, "kind": "note",
                    "detail": "the other party hung up during "
                              "the disclosure, so the greeting "
                              "and flow were not run"
                              if session.remote_ended else
                              "disclosure could not be spoken, so "
                              "the greeting and flow were not run"})
            else:
                if greeting:
                    greeting_error = _spoken_text_error(greeting)
                    if greeting_error:
                        transcript.append(
                            {"step": -1, "kind": "note",
                             "detail": "greeting not spoken (%s)"
                                       % greeting_error})
                    else:
                        spoken = session.say(greeting) is True
                        detail = greeting if spoken else \
                            greeting + " [not spoken]"
                        transcript.append({"step": -1, "kind": "say",
                                           "detail": detail})
                transcript.extend(run_flow(steps, session))
        except Exception as exc:
            outcome = "failed"
            transcript.append({"step": -1, "kind": "note",
                               "detail": "the call failed"})
        finally:
            for note in session.notes:
                transcript.append({"step": -1, "kind": "note",
                                   "detail": note})
            if not session.ended:
                session.hangup()
            ua.stop_call_monitor()
        if session.remote_ended and outcome in (
                "completed", "disclosure-failed"):
            outcome = "remote-hangup"
        ended = time.time()
        record = None
        try:
            record = store.record_call(
                "out", number, agent_id, started, ended, outcome,
                transcript,
                disclosure="spoken" if disclosure_spoken else
                "interrupted" if session.remote_ended
                else "failed")
        except Exception:
            transcript.append({
                "step": -1, "kind": "note",
                "detail": "the call could not be written to the "
                          "call log"})
        try:
            store.append_event("call_out", {
                "number": number,
                "agent_id": agent_id if agent_id is not None else 0,
                "duration_s": round(ended - started, 1),
                "steps": len(transcript)})
        except Exception:
            pass
        lines = ["Called %s (call #%d, %.1fs):"
                 % (number, record["id"] if record else 0,
                    ended - started)]
        for entry in transcript:
            lines.append("  step %s %s: %s"
                         % (entry["step"], entry["kind"], entry["detail"]))
        return "\n".join(lines)
    finally:
        ua.stop_call_monitor()
        ua.deregister(trunk)
        ua.close()
