# Part of the skill_gate split (Phase B batch B3): grants family, moved verbatim from core/skill_gate.py.
import re  # INTENTIONAL (skill_gate split B3): stdlib import travelling with the moved code.
from .skill_gate_helpers import SCOPES, SIGNATURE_TIER_SCOPES, _CREDENTIAL_ENV, _SCOPE_SENTENCES  # INTENTIONAL (skill_gate split B3): cross-part name from the helpers module.

_UNSAFE_TARGET = re.compile(
    "[\u0000-\u001f\u007f-\u009f\u200e\u200f"
    "\u202a-\u202e\u2066-\u2069\ufeff]")

def parse_grant(grant):
    """Parse one ``scope:target`` grant. Returns (scope, target)
    or (None, reason) for a malformed or unknown scope."""
    if not isinstance(grant, str) or ":" not in grant:
        return None, f"malformed grant (expected scope:target): {grant!r}"
    scope, target = grant.split(":", 1)
    scope, target = scope.strip(), target.strip()
    if scope not in SCOPES or not target:
        return None, f"unknown scope or empty target: {grant!r}"
    if len(target) > 500 or _UNSAFE_TARGET.search(target):
        return None, ("grant target is too long or carries "
                      "control or text-direction characters: "
                      f"{grant!r}")
    return (scope, target), ""


def _is_signature_tier(scope, target):
    """Signature-tier grants (SK4-02): ``run:`` always, plus
    credential-adjacent ``env:`` (a setting whose name looks like
    a token, secret, password, key, or credential)."""
    if scope in SIGNATURE_TIER_SCOPES:
        return True
    return scope == "env" and bool(_CREDENTIAL_ENV.search(target))


def evaluate_grants(requested, denied=(), signed_by_vyuk=False):
    """Deny-by-default grant evaluation. ``requested`` is the
    skill's grant list, ``denied`` an explicit deny list:
    DENY OVERRIDES ALLOW -- a grant on both lists is refused,
    never granted. Signature-tier grants requested by an
    unsigned skill are REFUSED, not silently downgraded.
    Returns {"granted": [...], "refused": [{"grant", "reason"}]}."""
    if isinstance(requested, str):
        requested = [requested]
    elif not isinstance(requested, (list, tuple, set, frozenset)):
        requested = [requested] if requested is not None else []
    if isinstance(denied, str):
        denied = [denied]
    elif not isinstance(denied, (list, tuple, set, frozenset)):
        denied = [denied] if denied is not None else []
    denied_norm = set()
    granted, refused = [], []
    for grant in denied or ():
        parsed, reason = parse_grant(grant)
        if parsed is not None:
            denied_norm.add(f"{parsed[0]}:{parsed[1]}".casefold())
        else:
            # Tier 7 (M17): a malformed DENY is never silently
            # dropped — a deny the author intended is recorded
            # as refused, so the verdict shows it instead of
            # quietly not enforcing it.
            refused.append({
                "grant": str(grant),
                "reason": ("malformed denied grant (%s): the deny "
                           "could not be parsed, so it is recorded "
                           "as refused rather than silently "
                           "dropped" % reason)})
    for grant in requested or ():
        parsed, reason = parse_grant(grant)
        if parsed is None:
            refused.append({"grant": str(grant), "reason": reason})
            continue
        scope, target = parsed
        norm = f"{scope}:{target}"
        if norm.casefold() in denied_norm:
            refused.append({"grant": norm,
                            "reason": "explicitly denied: deny "
                            "overrides allow"})
        elif _is_signature_tier(scope, target) \
                and signed_by_vyuk is not True:
            refused.append({"grant": norm,
                            "reason": "signature-tier grant: only "
                            "grantable to a VYUK-signed skill; "
                            "this skill is unsigned, so the grant "
                            "is refused, not downgraded"})
        elif norm.casefold() not in {
                g.casefold() for g in granted}:
            granted.append(norm)
    return {"granted": granted, "refused": refused}


# ---------------------------------------------------------------------------
# Skill card (SK4-03) -- derived from the scan, never author text
# ---------------------------------------------------------------------------

def _sentence_for(scope, target):
    template = _SCOPE_SENTENCES.get(scope)
    if template is None:
        return f"Can use {target}"
    return template.format(target=target)


def build_skill_card(scan, declared_grants=None):
    """A human-readable summary DERIVED FROM THE SCAN. Declared
    vs derived mismatches are labelled as such; permissions are
    plain-language sentences, never raw scopes. Returns a dict
    with a ``text`` rendering plus structured fields."""
    if not isinstance(scan, dict):
        scan = {}
    raw_declared = declared_grants if declared_grants is not None \
        else scan.get("declared_capabilities", [])
    if isinstance(raw_declared, str):
        raw_declared = [raw_declared]
    elif not isinstance(raw_declared, (list, tuple, set, frozenset)):
        raw_declared = []
    declared = sorted({g for g in raw_declared
                       if isinstance(g, str)})
    raw_derived = scan.get("derived_capabilities", [])
    derived_scopes = {s for s in raw_derived
                      if isinstance(s, str)} \
        if isinstance(raw_derived, (list, tuple, set, frozenset)) \
        else set()
    declared_scopes = set()
    for grant in declared:
        parsed, _ = parse_grant(grant)
        if parsed is not None:
            declared_scopes.add(parsed[0])
    declared_not_derived = sorted(declared_scopes - derived_scopes)
    derived_not_declared = sorted(derived_scopes - declared_scopes)
    sentences = [_sentence_for(*parse_grant(g)[0]) for g in declared
                 if parse_grant(g)[0] is not None]
    # Derived-but-undeclared capabilities are still disclosed, as
    # scan findings -- never hidden because the author omitted them.
    for scope in sorted(derived_not_declared):
        sentences.append(
            f"Found in the scan but not declared by the author: "
            f"{_sentence_for(scope, 'this skill')}")
    skill_class = scan.get("class")
    if not isinstance(skill_class, int) \
            or isinstance(skill_class, bool) \
            or skill_class not in (0, 1, 2):
        skill_class = None
    lines = [f"Skill class: {skill_class} "
             f"({'declarative only' if skill_class == 0 else 'carries code or fetches it at runtime' if skill_class in (1, 2) else 'unknown, not verified'})",
             "This skill is default-admissible, not trusted, and "
             "not exempt from safety checks."]
    lines.extend(f"- {sentence}" for sentence in sentences)
    if declared_not_derived:
        lines.append("Declared by the author but NOT found in the "
                     f"scan: {', '.join(declared_not_derived)} "
                     f"(declared-vs-derived mismatch).")
    if derived_not_declared:
        lines.append("Found in the scan but NOT declared by the "
                     "author (declared-vs-derived mismatch).")
    findings = scan.get("findings")
    if isinstance(findings, list) and findings:
        blocked = [f for f in findings
                   if isinstance(f, dict)
                   and f.get("disposition") == "blocked"]
        lines.append(f"Scan findings: {len(scan['findings'])} "
                     f"({len(blocked)} blocking).")
    return {"text": "\n".join(lines),
            "sentences": sentences,
            "declared_not_derived": declared_not_derived,
            "derived_not_declared": derived_not_declared,
            "skill_class": skill_class}
