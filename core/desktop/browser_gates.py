"""browser_gates concern extracted from core/browser.py (refactor Phase 1 step 4). Behaviour identical; every name here stays importable from core/browser."""

import re

_DANGEROUS_EXTRA = (
    r"|\bpayments?\b|\bbid\b|\btrash\b|\bterminate\b|\brevoke\b|"
    r"\bdisconnect\b|\bunlink\b|\breject\b|go live|"
    r"cash out|sign (the |this )?(document|contract)|"
    r"(reset|change) (your )?password|"
    r"disable (two[- ]factor|2fa|authenticator)|"
    r"clear all|export (all|my data)|link (your )?account|"
    r"\bapproval\b|\bdeletion\b|\bremoval\b|"
    r"\bpagar\b|\beliminar\b|\bcomprar\b|\benviar\b|"
    r"\bpayer\b|\bsupprimer\b|\bacheter\b|"
    r"\bbezahlen\b|\bloschen\b|\bkaufen\b|"
    r"\bpagare\b|\belimina\b|\bexcluir\b|"
    r"\u092d\u0941\u0917\u0924\u093e\u0928|"
    r"\u0939\u091f\u093e\u090f\u0902|"
    r"\u0916\u0930\u0940\u0926\u0947\u0902|"
    r"\u092d\u0947\u091c\u0947\u0902|"
    r"\u652f\u6255\u3046|\u524a\u9664|\u8cfc\u5165|"
    r"\u4ed8\u6b3e|\u5220\u9664|\u8d2d\u4e70"
)


_DANGEROUS_CLICK_RE = re.compile(
    r"\bpay\b|purchase|checkout|check out|place (your )?order|order now|"
    r"\bbuy\b|send money|\bsend\b|donate|delete|remove|erase|"
    r"\bconfirm\b|unsubscribe|complete (your )?(purchase|order|payment)|"
    r"submit (payment|order)|\bupload\b|\battach\b|\bshare\b|\bsave\b|"
    r"\bsubscribe\b|cancel ((my|the|this|an?) )?(account|subscription|order|membership|booking)|"
    r"close (your )?account|\bdeactivate\b|\bagree\b|\baccept\b|\bbook\b|"
    r"\breserve\b|\bpublish\b|\btransfer\b|\bwithdraw\b|sign ?up|log ?in|sign ?in|"
    r"post (an? )?(comment|reply|message|update)|authori[sz]e|"
    r"\ballow\b|\bgrant\b|\binstall\b|\bwipe\b|"
    r"confirm (your )?(order|purchase|payment|booking)|"
    r"\bapprove\b|\bmerge\b|\bdeploy\b|\brenew\b|\bupgrade\b|\bdowngrade\b|place (a |your )?bid|\bbid now\b|start (a |your )?(free )?trial|\bexecute\b",
    re.IGNORECASE,
)
_DANGEROUS_CLICK_RE = re.compile(
    _DANGEROUS_CLICK_RE.pattern + _DANGEROUS_EXTRA, re.IGNORECASE)




_FOLD_MAP = str.maketrans({
    "\u0430": "a", "\u0435": "e", "\u043e": "o", "\u0440": "p",
    "\u0441": "c", "\u0445": "x", "\u0443": "y", "\u0456": "i",
    "\u0458": "j", "\u04bb": "h", "\u043a": "k", "\u043c": "m",
    "\u043d": "h", "\u0442": "t", "\u0432": "b",
    "\u03b1": "a", "\u03b5": "e", "\u03bf": "o", "\u03c1": "p",
    "\u03c4": "t", "\u03bd": "v", "\u03ba": "k", "\u03c7": "x",
    "\u0410": "a", "\u0415": "e", "\u041e": "o", "\u0420": "p",
    "\u0421": "c", "\u0425": "x", "\u0423": "y", "\u0406": "i",
    "\u0408": "j", "\u04ba": "h", "\u041a": "k", "\u041c": "m",
    "\u041d": "h", "\u0422": "t", "\u0412": "b",
    "\u0391": "a", "\u0395": "e", "\u039f": "o", "\u03a1": "p",
    "\u03a4": "t", "\u039d": "v", "\u039a": "k", "\u03a7": "x",
})


def _fold_gate_text(text) -> tuple:
    import unicodedata
    if not isinstance(text, str):
        return ()
    base = unicodedata.normalize("NFKC", text)
    base = "".join(
        ch for ch in unicodedata.normalize("NFKD", base)
        if not unicodedata.combining(ch))
    base = base.translate(_FOLD_MAP)
    joined = re.sub(
        r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff\u00ad]",
        "", base)
    spaced = re.sub(
        r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff\u00ad]",
        " ", base)
    return (joined, spaced)


def _dangerous_text(text, destructive: bool = False) -> bool:
    pattern = _DESTRUCTIVE_SUBMIT_RE if destructive else _DANGEROUS_CLICK_RE
    return any(pattern.search(v) for v in _fold_gate_text(text))


_MATCH_SCAN_CAP = 20     # matches visibility-scanned per click



def _flat_echo(value, cap=120):
    if not isinstance(value, str):
        return ""
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069"
                  r"\ufeff\x00-\x1f\x7f-\x9f]", " ", value)
    return " ".join(text.split())[:cap]


def _dangerous_click_verdict(target: str, identity: str,
                             model_confirmed: bool) -> str | None:
    """Gate a dangerous click. None = proceed; otherwise the refusal.

    When the GUI has registered a human confirmation handler
    (core/confirm_gate.py), the HUMAN decides — the model's
    confirm=true alone is no longer sufficient. With no handler registered (headless runs and tests ONLY — the
    shipped product always runs with the GUI handler present; headless
    is lab/dev only), the model's confirm flag remains the fallback as
    the documented headless-only rule (accepted 2026-11-03 under the
    code-rulings delegation). Note the funnel gate differs: it refuses
    not_confirmed without a handler; the old "exactly as the executor
    gate" comparison is stale post-refactor and is removed.
    """
    try:
        from .. import confirm_gate  # Phase 3 D2a: confirm_gate stays flat in core/
    except Exception:  # noqa: BLE001 — a broken import means no handler
        confirm_gate = None
    if confirm_gate is not None and confirm_gate.has_handler():
        approved = confirm_gate.request_confirmation(
            "browser_click",
            {"target": _flat_echo(target), "element": _flat_echo(identity)},
        )
        if approved is True:
            return None
        return (
            "Refused: that click looks like a payment or destructive "
            "action, and it was not approved in VYUK's confirmation "
            "popup — so I didn't click it."
        )
    if model_confirmed is True:
        return None
    return (
        f"Refused: '{_flat_echo(target)}' looks like a payment or destructive action. "
        "I never click those on a guess — if the user really wants this "
        "exact click, say yes to confirm it in VYUK's window."
    )


_DESTRUCTIVE_SUBMIT_RE = re.compile(
    r"\bpay\b|purchase|checkout|check out|place (your )?order|order now|"
    r"\bbuy\b|send money|donate|delete|remove|erase|destroy|"
    r"unsubscribe|cancel ((my|the|this|an?) )?(account|subscription|order|membership|booking)|"
    r"submit (payment|order)|\bupload\b|\battach\b|\bshare\b|\bsave\b|"
    r"\bsubscribe\b|close (your )?account|\bdeactivate\b|\bagree\b|"
    r"\baccept\b|\bbook\b|\breserve\b|\bpublish\b|\btransfer\b|\bwithdraw\b|"
    r"sign ?up|log ?in|sign ?in|post (an? )?(comment|reply|message|update)|"
    r"authori[sz]e|\ballow\b|\bgrant\b|\binstall\b|\bwipe\b|"
    r"confirm (your )?(order|purchase|payment|booking)|"
    r"\bapprove\b|\bmerge\b|\bdeploy\b|\brenew\b|\bupgrade\b|\bdowngrade\b|place (a |your )?bid|\bbid now\b|start (a |your )?(free )?trial|\bexecute\b|\bsend\b|\bconfirm\b",
    re.IGNORECASE,
)
_DESTRUCTIVE_SUBMIT_RE = re.compile(
    _DESTRUCTIVE_SUBMIT_RE.pattern + _DANGEROUS_EXTRA, re.IGNORECASE)


_SENSITIVE_AUTOCOMPLETE = frozenset({
    "one-time-code", "current-password", "new-password",
    "cc-number", "cc-csc", "cc-exp", "cc-exp-month",
    "cc-exp-year", "cc-name", "cc-type", "cc-given-name",
    "cc-family-name",
})


_SENSITIVE_NAME_RE = re.compile(
    r"(^|[^a-z0-9])(otp\d*|one[-_ ]?time[-_ ]?(code|password|pin)|"
    r"verification[-_ ]?code|security[-_ ]?code|passcode|"
    r"auth[-_ ]?code|authenticator[-_ ]?code|totp|mfa[-_ ]?code|2fa|"
    r"sms[-_ ]?code|recovery[-_ ]?code|backup[-_ ]?code|"
    r"secret[-_ ]?answer|passphrase|private[-_ ]?key|"
    r"seed[-_ ]?phrase|mnemonic|api[-_ ]?key|"
    r"access[-_ ]?token|refresh[-_ ]?token|client[-_ ]?secret|"
    r"password|passwd|pwd|"
    r"cvv2?|cvc2?|card[-_ ]?(number|no|num|expiry|exp)|"
    r"cc[-_ ]?(number|num|csc|name|exp)|expiry[-_ ]?date|"
    r"iban|account[-_ ]?(number|no)|routing[-_ ]?(number|no)|"
    r"sort[-_ ]?code|ifsc|ssn\d*|social[-_ ]?security|"
    r"aadha?ar|pan[-_ ]?(number|no|card)|passport|"
    r"date[-_ ]?of[-_ ]?birth|dob|security[-_ ]?question|"
    r"auth[-_ ]?token|bearer[-_ ]?token|session[-_ ]?token|"
    r"secret[-_ ]?key|recovery[-_ ]?phrase|ssh[-_ ]?key|"
    r"bank[-_ ]?account|swift[-_ ]?code|expiry|exp[-_ ]?date|"
    r"valid[-_ ]?thru|tax[-_ ]?id|national[-_ ]?id|"
    r"mother[-_ ]?maiden|card[-_ ]?holder|"
    r"mpin|pin\d*)([^a-z0-9]|$)",
    re.IGNORECASE,
)


def _sensitive_field_kind(attrs) -> str | None:
    if not isinstance(attrs, dict):
        return None
    field_type = str(attrs.get("type") or "").strip().lower()
    if field_type == "password":
        return "password"
    autocomplete = str(attrs.get("autocomplete") or "").strip().lower()
    for token in autocomplete.split():
        if token in _SENSITIVE_AUTOCOMPLETE:
            return token
    for key in ("name", "id", "aria-label", "placeholder", "title"):
        value = str(attrs.get(key) or "")
        if re.search(r"\b\d[\s-]?digit\b[^.]{0,24}\b(code|pin)\b|"
                     r"\b(code|pin)\b[^.]{0,24}\b\d[\s-]?digit\b",
                     value, re.IGNORECASE):
            return "one-time code, PIN or payment field"
        camel = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
        if value and (_SENSITIVE_NAME_RE.search(value)
                      or _SENSITIVE_NAME_RE.search(camel)):
            return "one-time code, PIN or payment field"
        squashed = re.sub(r"[^a-z0-9]", "", value.lower())
        if any(tok in squashed for tok in (
                "onetimecode", "onetimepassword", "verificationcode",
                "securitycode", "cardnumber", "ccnumber", "otpcode",
                "password", "passwd", "authcode", "totp", "mfacode",
                "recoverycode", "backupcode", "secretanswer",
                "accountnumber", "routingnumber", "socialsecurity",
                "iban", "passphrase", "privatekey", "seedphrase",
                "mnemonic", "apikey", "accesstoken", "refreshtoken",
                "clientsecret", "cardnum", "sortcode", "authenticator",
                "cvvcode", "aadhaar", "passportnumber",
                "dateofbirth", "securityquestion", "authtoken",
                "secretkey", "recoveryphrase", "bankaccount",
                "swiftcode", "expdate", "taxid", "nationalid")):
            return "one-time code, PIN or payment field"
    return None


_SENSITIVE_JS_FN = (
    "const vyukSensitive = (el) => { try { "
    "const type = (el.getAttribute('type') || '').toLowerCase(); "
    "if (type === 'password') return 'password'; "
    "const ac = (el.getAttribute('autocomplete') || '')"
    ".toLowerCase().split(/\\s+/); "
    "const tokens = ['one-time-code', 'current-password', "
    "'new-password', 'cc-number', 'cc-csc', 'cc-exp', "
    "'cc-exp-month', 'cc-exp-year', 'cc-name', 'cc-type', "
    "'cc-given-name', 'cc-family-name']; "
    "for (const t of ac) { if (tokens.indexOf(t) !== -1) return t; } "
    "const hay = [el.getAttribute('name'), el.id, "
    "el.getAttribute('aria-label'), el.getAttribute('placeholder'), "
    "el.getAttribute('title')]"
    ".filter(Boolean).join(' '); "
    "const re = new RegExp('(^|[^a-z0-9])(otp\\d*|one[-_ ]?time"
    "[-_ ]?(code|password|pin)|verification[-_ ]?code|"
    "security[-_ ]?code|passcode|auth[-_ ]?code|"
    "authenticator[-_ ]?code|totp|mfa[-_ ]?code|2fa|"
    "sms[-_ ]?code|recovery[-_ ]?code|backup[-_ ]?code|"
    "secret[-_ ]?answer|passphrase|private[-_ ]?key|"
    "seed[-_ ]?phrase|mnemonic|api[-_ ]?key|"
    "access[-_ ]?token|refresh[-_ ]?token|client[-_ ]?secret|"
    "password|passwd|pwd|cvv2?|cvc2?|"
    "card[-_ ]?(number|no|num|expiry|exp)|"
    "cc[-_ ]?(number|num|csc|name|exp)|expiry[-_ ]?date|"
    "iban|account[-_ ]?(number|no)|routing[-_ ]?(number|no)|"
    "sort[-_ ]?code|ifsc|ssn\\d*|social[-_ ]?security|"
    "aadha?ar|pan[-_ ]?(number|no|card)|passport|"
    "date[-_ ]?of[-_ ]?birth|dob|security[-_ ]?question|"
    "auth[-_ ]?token|bearer[-_ ]?token|session[-_ ]?token|"
    "secret[-_ ]?key|recovery[-_ ]?phrase|ssh[-_ ]?key|"
    "bank[-_ ]?account|swift[-_ ]?code|expiry|exp[-_ ]?date|"
    "valid[-_ ]?thru|tax[-_ ]?id|national[-_ ]?id|"
    "mother[-_ ]?maiden|card[-_ ]?holder|"
    "mpin|pin\\d*)([^a-z0-9]|$)', 'i'); "
    "const camel = hay.replace(/([a-z0-9])([A-Z])/g, '$1 $2'); "
    "if (re.test(hay) || re.test(camel)) "
    "return 'one-time code, PIN or payment field'; "
    "if (/\\b\\d[\\s-]?digit\\b[^.]{0,24}\\b(code|pin)\\b/i.test(hay)) "
    "return 'one-time code, PIN or payment field'; "
    "const squash = hay.toLowerCase().replace(/[^a-z0-9]/g, ''); "
    "const squashed = ['onetimecode', 'onetimepassword', "
    "'verificationcode', 'securitycode', 'cardnumber', "
    "'ccnumber', 'otpcode', 'password', 'passwd', 'authcode', "
    "'totp', 'mfacode', 'recoverycode', 'backupcode', "
    "'secretanswer', 'accountnumber', 'routingnumber', "
    "'socialsecurity', 'iban', 'passphrase', 'privatekey', "
    "'seedphrase', 'mnemonic', 'apikey', 'accesstoken', "
    "'refreshtoken', 'clientsecret', 'cardnum', 'sortcode', "
    "'authenticator', 'cvvcode', 'aadhaar', "
    "'passportnumber', 'dateofbirth', 'securityquestion', "
    "'authtoken', 'secretkey', 'recoveryphrase', 'bankaccount', "
    "'swiftcode', 'expdate', 'taxid', 'nationalid']; "
    "for (const t of squashed) { "
    "if (squash.indexOf(t) !== -1) "
    "return 'one-time code, PIN or payment field'; } "
    "return ''; } catch (e) { return ''; } }; "
)


_FOCUSED_SENSITIVE_JS = (
    "() => { const el = document.activeElement; "
    "if (!el || !el.getAttribute) return ''; "
    + _SENSITIVE_JS_FN
    + "return vyukSensitive(el); }"
)


def _field_sensitivity(loc):
    attrs = {}
    for name in ("type", "autocomplete", "name", "id",
                 "aria-label", "placeholder", "title"):
        try:
            attrs[name] = loc.get_attribute(name)
        except Exception as exc:
            return None, exc
    return _sensitive_field_kind(attrs), None


_ELEMENT_KIND_JS = (
    "/* VYUK-ELEMENT-KIND */ el => { try { "
    "if (!el) return {file: false, submit: false}; "
    "const tag = (el.tagName || '').toUpperCase(); "
    "const type = (el.getAttribute('type') || '').toLowerCase(); "
    "let file = tag === 'INPUT' && type === 'file'; "
    "if (!file && tag === 'LABEL') { "
    "const forId = el.getAttribute('for') || ''; "
    "const target = forId ? document.getElementById(forId) : null; "
    "const wrapped = el.querySelector('input[type=file]'); "
    "file = !!(wrapped || (target && target.tagName === 'INPUT' "
    "&& (target.getAttribute('type') || '').toLowerCase() === 'file')); } "
    "const submit = (tag === 'BUTTON' && (type === 'submit' || type === '')) "
    "|| (tag === 'INPUT' && (type === 'submit' || type === 'button')); "
    "return {file: !!file, submit: !!submit}; } "
    "catch (e) { return {file: false, submit: false}; } }"
)


def _element_kind(loc) -> dict:
    """The resolved element's kind: {file, submit}.

    file = the element IS an input[type=file], or a label for one
    (``for`` pointing at one, or wrapping one) — the attach step
    of an upload (L-29). submit = the element is a submit control
    (a button with no type, which defaults to submit inside a
    form, a button[type=submit], or an input[type=submit|button]).

    A probe failure reads as neither: the probe only ADDS the
    file-input and submit-control shapes — the regex gate and
    the form-intent gate still judge the dangerous shapes, and
    the upload flow's commit step (the send click) is gated by
    the regex regardless, so a failed probe can never let an
    upload complete ungated.
    """
    try:
        kind = loc.evaluate(_ELEMENT_KIND_JS)
    except Exception:  # noqa: BLE001 — a failed probe is neither
        return {"file": False, "submit": False}
    if not isinstance(kind, dict):
        return {"file": False, "submit": False}
    return {"file": kind.get("file") is True,
            "submit": kind.get("submit") is True}


def _file_input_verdict(target: str, identity: str,
                        model_confirmed: bool) -> str | None:
    """Gate a file-input click (L-29: the attach step of an
    upload — the file chooser hands a local file to the page).
    The _dangerous_click_verdict shape with upload wording: the
    HUMAN decides when a handler is present; the model's confirm
    flag is only the no-handler headless fallback.
    None = proceed; otherwise the refusal.
    """
    try:
        from .. import confirm_gate  # Phase 3 D2a: confirm_gate stays flat in core/
    except Exception:  # noqa: BLE001 — a broken import means no handler
        confirm_gate = None
    if confirm_gate is not None and confirm_gate.has_handler():
        approved = confirm_gate.request_confirmation(
            "browser_click",
            {"target": _flat_echo(target), "element": _flat_echo(identity),
             "upload": True},
        )
        if approved is True:
            return None
        return (
            "Refused: that click attaches a file to the page, and it "
            "was not approved in VYUK's confirmation popup — so I "
            "didn't click it."
        )
    if model_confirmed is True:
        return None
    return (
        f"Refused: '{_flat_echo(target)}' attaches a file to the page. I never "
        "attach files on a guess — if the user really wants this "
        "exact click, say yes to confirm it in VYUK's window."
    )


_FORM_INTENT_JS = (
    "el => { " + _SENSITIVE_JS_FN + "try { const form = (el && el.form) ? el.form : "
    "(el ? el.closest('form') : null); "
    "if (!form) return {found: false, has_form: false}; "
    "const btns = Array.from(form.querySelectorAll('button, "
    "input[type=submit], input[type=button], input[type=image]')).map(b => "
    "(b.innerText || b.value || b.alt || b.getAttribute('aria-label') "
    "|| '')).join(' '); "
    "let sensitive = ''; "
    "for (const f of form.querySelectorAll('input')) { "
    "sensitive = vyukSensitive(f); if (sensitive) break; } "
    "return {found: true, has_form: true, sensitive: sensitive, "
    "action: form.getAttribute('action') || '', buttons: btns}; } "
    "catch (e) { return {found: false, has_form: null}; } }"
)


_FOCUSED_FORM_INTENT_JS = (
    "() => { " + _SENSITIVE_JS_FN
    + "try { const el = document.activeElement; "
    "if (!el) return {found: false, has_form: false}; "
    "const form = el.form ? el.form : el.closest('form'); "
    "const elText = (el.getAttribute('aria-label') || ''); "
    "if (!form) return {found: false, has_form: false, "
    "el_text: elText}; "
    "const btns = Array.from(form.querySelectorAll('button, "
    "input[type=submit], input[type=button], input[type=image]')).map(b => "
    "(b.innerText || b.value || b.alt || b.getAttribute('aria-label') "
    "|| '')).join(' '); "
    "let sensitive = ''; "
    "for (const f of form.querySelectorAll('input')) { "
    "sensitive = vyukSensitive(f); if (sensitive) break; } "
    "return {found: true, has_form: true, sensitive: sensitive, "
    "action: form.getAttribute('action') || '', buttons: btns, "
    "el_text: elText}; } "
    "catch (e) { return {found: false, has_form: null}; } }"
)


def _is_submit_key(key: str) -> bool:
    """True when a browser_press key can submit a form: Enter
    itself, or an Enter combo (Ctrl+Enter / Cmd+Enter, the
    chat/compose submit chord). Tab, Escape, arrows and text
    keys are never submit keys and keep their current paths.

    Tier 5 C-L31: Shift+Enter is NOT a submit key — in
    chat/compose boxes it is a newline, and routing it through
    the submit gate (confirm popup) instead of inserting the
    newline was wrong."""
    parts = [p.strip().lower() for p in (key or "").split("+")
             if p.strip()]
    if not parts:
        return False
    if parts[-1] not in ("enter", "return", "numpadenter"):
        return False
    mods = parts[:-1]
    if "shift" in mods and not any(
            m in mods for m in ("control", "ctrl", "meta", "cmd",
                                "command", "alt")):
        return False
    return True


def _dangerous_submit_verdict(tool_name: str, target: str,
                              identity: str,
                              model_confirmed: bool) -> str | None:
    """Gate a dangerous submit — the _dangerous_click_verdict
    shape, with submit wording and the calling tool's name.
    None = proceed; otherwise the refusal. The model's confirm flag alone
    is never approval: with a handler registered the HUMAN decides in
    the popup; the model's confirm flag is only the no-handler fallback
    (headless-only), exactly as for clicks."""
    try:
        from .. import confirm_gate  # Phase 3 D2a: confirm_gate stays flat in core/
    except Exception:  # noqa: BLE001 — a broken import means no handler
        confirm_gate = None
    if confirm_gate is not None and confirm_gate.has_handler():
        approved = confirm_gate.request_confirmation(
            tool_name,
            {"target": _flat_echo(target), "element": _flat_echo(identity)},
        )
        if approved is True:
            return None
        return (
            "Refused: submitting that form looks like a payment or "
            "destructive action, and it was not approved in VYUK's "
            "confirmation popup — so I didn't submit it."
        )
    if model_confirmed is True:
        return None
    return (
        f"Refused: submitting '{_flat_echo(target)}' looks like a payment or "
        "destructive action. I never submit those on a guess — if "
        "the user really wants this exact submit, say yes to "
        "confirm it in VYUK's window."
    )


def _uninspectable_submit_verdict(tool_name: str, target: str,
                                  model_confirmed: bool) -> str | None:
    """Confirm-first for a submit whose form could not be
    inspected (the DECIDED WEB-02 fork: the human decides, so
    benign search submits on unreadable pages keep working).
    None = proceed; otherwise the refusal, which always says
    the form could not be inspected."""
    try:
        from .. import confirm_gate  # Phase 3 D2a: confirm_gate stays flat in core/
    except Exception:  # noqa: BLE001 — a broken import means no handler
        confirm_gate = None
    if confirm_gate is not None and confirm_gate.has_handler():
        approved = confirm_gate.request_confirmation(
            tool_name,
            {"target": _flat_echo(target), "uninspectable": True},
        )
        if approved is True:
            return None
        return (
            "Refused: the form could not be inspected, and the "
            "submit was not approved in VYUK's confirmation popup "
            "— so I didn't submit it."
        )
    if model_confirmed is True:
        return None
    return (
        f"Refused: the form behind '{_flat_echo(target)}' could not be "
        "inspected, so I can't tell whether submitting it is "
        "safe — if the user really wants this exact submit, say "
        "yes to confirm it in VYUK's window."
    )


def _raw_point_verdict(target_desc: str,
                       model_confirmed: bool) -> str | None:
    """Gate a raw-coordinate click (WEB-01): there is no element
    whose identity could be read, so "no DOM element found" is
    never evidence of safety — the click is unclassifiable and
    goes confirm-first, in the same shape as the dangerous-click
    verdict (human popup when a handler is registered, the
    model's confirm flag only as the no-handler fallback (headless-only)).
    None = proceed; otherwise the refusal. Hover never reaches
    here (a hover cannot pay, submit or delete)."""
    try:
        from .. import confirm_gate  # Phase 3 D2a: confirm_gate stays flat in core/
    except Exception:  # noqa: BLE001 — a broken import means no handler
        confirm_gate = None
    if confirm_gate is not None and confirm_gate.has_handler():
        approved = confirm_gate.request_confirmation(
            "browser_click",
            {"target": _flat_echo(target_desc), "uninspectable": True},
        )
        if approved is True:
            return None
        return (
            "Refused: that raw coordinate click could not be "
            "classified — no element could be read at the point — "
            "and it was not approved in VYUK's confirmation popup "
            "— so I didn't click it."
        )
    if model_confirmed is True:
        return None
    return (
        f"Refused: '{_flat_echo(target_desc)}' could not be classified — no "
        "element could be read at that point, so I can't tell "
        "whether it pays, submits or deletes something. I never "
        "click unclassifiable points on a guess — if the user "
        "really wants this exact click, say yes to confirm it "
        "in VYUK's window."
    )


def _classify_submit_intent(page, loc=None, focused: bool = False,
                            submit_requested: bool = False):
    """Classify an Enter submit before it is dispatched.

    Returns (kind, detail, page_signals) with kind one of:
    * "dangerous" — the owning form's submit-button text, form
      action, page URL or page title matches _DANGEROUS_CLICK_RE.
    * "benign" — a form was inspected and matches nothing
      dangerous, or (press only) the focused element owns no
      form, so there is nothing for Enter to submit.
    * "uninspectable" — the probe raised, returned nothing
      usable, or (type only) the field owns no form: an
      explicitly requested submit whose mechanism cannot be
      read is not benign, it is unknown.
    page_signals is "url title" for the destructive-signal
    refuse fork. Never raises: a probe failure IS the
    uninspectable outcome, not an error to propagate.
    """
    try:
        url = page.url or ""
    except Exception:  # noqa: BLE001
        url = ""
    try:
        title = page.title() or ""
    except Exception:  # noqa: BLE001
        title = ""
    page_signals = f"{url} {title}".strip()
    try:
        if focused:
            raw = page.evaluate(_FOCUSED_FORM_INTENT_JS)
        elif loc is not None:
            raw = loc.evaluate(_FORM_INTENT_JS)
        else:
            raw = None
    except Exception:  # noqa: BLE001 — probe failure = uninspectable
        return "uninspectable", "the form probe failed", page_signals
    if not isinstance(raw, dict) or raw.get("found") is not True:
        if isinstance(raw, dict) and raw.get("found") is False \
                and raw.get("has_form") is False \
                and not submit_requested:
            return "benign", "no owning form", page_signals
        return "uninspectable", "the form could not be read", page_signals
    if raw.get("has_form") is not True:
        return "uninspectable", "the form could not be read", page_signals
    for field in ("sensitive", "buttons", "action", "el_text"):
        value = raw.get(field)
        if value is not None and not isinstance(value, str):
            return ("uninspectable", "the form could not be read",
                    page_signals)
    sensitive = raw.get("sensitive")
    if isinstance(sensitive, str) and sensitive.strip():
        return ("dangerous",
                "a form with a %s field" % sensitive.strip()[:60],
                page_signals)
    def _text(value):
        return value if isinstance(value, str) else ""
    haystack = (" ".join([_text(raw.get("buttons")),
                          _text(raw.get("action")),
                          _text(raw.get("el_text")),
                          page_signals]))
    if _dangerous_text(haystack):
        detail = (_text(raw.get("buttons")).strip()
                  or _text(raw.get("action")).strip()
                  or page_signals)
        return "dangerous", detail[:120], page_signals
    return "benign", "inspected form", page_signals


def _submit_gate(page, tool_name: str, target_desc: str,
                 model_confirmed: bool, loc=None,
                 focused: bool = False,
                 submit_requested: bool = False) -> str | None:
    """The WEB-02 gate, shared by browser_type submit and
    browser_press Enter. None = dispatch the Enter; otherwise
    the refusal (and the caller must NOT dispatch).

    DECIDED fork (coordinator decision, owner-vetoable):
    dangerous intent -> confirm-first via the submit verdict;
    uninspectable intent -> confirm-first, EXCEPT uninspectable
    + payment/destructive page signals (_DESTRUCTIVE_SUBMIT_RE
    on URL/title) -> REFUSE outright, no popup, no flag
    override. Benign intent dispatches unchanged.
    """
    kind, detail, page_signals = _classify_submit_intent(
        page, loc=loc, focused=focused,
        submit_requested=submit_requested)
    if kind == "benign":
        return None
    if kind == "dangerous":
        return _dangerous_submit_verdict(
            tool_name, target_desc, detail, model_confirmed)
    if _dangerous_text(page_signals, destructive=True):
        return (
            "Refused: the form could not be inspected AND this "
            f"page carries payment/destructive signals "
            f"({page_signals[:120]}) — submitting blind here could "
            "pay, send or delete something, so I didn't submit it. "
            "Inspect the page first (browser_read) and confirm the "
            "exact submit you want."
        )
    return _uninspectable_submit_verdict(
        tool_name, target_desc, model_confirmed)


def _loc_visible(loc) -> bool:
    """Best-effort visibility probe for one resolved element.

    Playwright's is_visible() answers immediately (no waiting).
    Tier 5 C-L30: a probe FAILURE reads as NOT visible — the old
    code returned True on any exception, so an element whose
    visibility could not be proven was acted on as if seen. A
    locator object with no is_visible method at all (a
    duck-typed test double, not a real locator) still reads as
    visible — that is the legacy double behaviour, not a probe
    failure.
    """
    probe = getattr(loc, "is_visible", None)
    if not callable(probe):
        return True
    try:
        return probe() is True
    except Exception:  # noqa: BLE001 — un-probable: not visible
        return False


def _narrow_visible(base, count: int):
    """Split a locator's matches into (visible locators, scanned,
    stopped_early). The scan is capped at _MATCH_SCAN_CAP matches:
    past that VYUK says it stopped early rather than guessing."""
    visible: list = []
    scanned = 0
    for i in range(min(count, _MATCH_SCAN_CAP)):
        try:
            loc = base.first if i == 0 else base.nth(i)
        except Exception:  # noqa: BLE001 — cannot enumerate further
            break
        scanned += 1
        if _loc_visible(loc):
            visible.append(loc)
    return visible, scanned, count > scanned


_LOGIN_WALL_JS = (
    "() => { const els = document.querySelectorAll("
    "'input[type=\"password\"]'); for (const e of els) { "
    "if (e.offsetParent !== null || e.getClientRects().length) "
    "return true; } return false; }"
)


def _login_wall_result(page) -> str | None:
    """The needs-user-login terminal result when *page* shows
    a login form, else None. Never raises; detection only."""
    try:
        walled = page.evaluate(_LOGIN_WALL_JS) is True
    except Exception:  # noqa: BLE001 — no verdict, no wall claim
        return None
    if not walled:
        return None
    site = ""
    try:
        from urllib.parse import urlparse

        host = (urlparse(page.url or "").hostname or "")
        for prefix in ("www.", "open.", "login.", "accounts.",
                       "auth.", "signin.", "sign-in.", "sso."):
            if host.startswith(prefix):
                host = host[len(prefix):]
                break
        site = host.split(".")[0].capitalize() if host else ""
    except Exception:  # noqa: BLE001
        site = ""
    if not site:
        site = "This site"
    return (f"needs-user-login: {site} needs you to sign in "
            "once in my browser — after that I can drive it.")
