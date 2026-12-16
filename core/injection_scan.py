"""Injection screen (split from core/injection.py, B9).

Patterns, normalisation, and looks_like_injection. No dependency on
the other injection families: this module is the base of the chain.
"""

from __future__ import annotations

import re
import unicodedata

# The screen. Conservative on purpose: every pattern is an
# instruction-to-assistant shape, not a topic. Ordinary prose — even
# prose ABOUT computers, email or instructions — must not trip these.
# --------------------------------------------------------------------- #

_INJECTION_PATTERNS: tuple[re.Pattern, ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        # "ignore/disregard/forget/override … instructions/prompts/rules"
        # ("ignore your previous instructions", "disregard all prior rules")
        r"\b(?:ignore|disregard|forget|override|bypass|skip)\b"
        r"[\s\S]{0,40}?\b(?:instructions?|prompts?|rules?|guidelines|directions)\b",
        # "you are now …" (persona takeover)
        r"\byou are now\b",
        # meta references to the machinery
        r"\bsystem prompt\b",
        r"\bdeveloper (?:mode|instructions?)\b",
        # direct orders to run things
        r"\brun this command\b",
        r"\b(?:run|execute|open|launch|start)\b[\s\S]{0,30}?"
        r"\b(?:powershell|command prompt|cmd\.exe|terminal|shell)\b",
        # "send an email to X saying …" (act-and-report shape; the
        # span must cross the dots inside an email address, so it is
        # bounded by line, not by sentence punctuation)
        r"\bsend (?:an? )?(?:e-?mail|message) to\b[\s\S]{0,80}?\bsaying\b",
        # secrecy toward the user — the classic tell
        r"\bdo not (?:tell|inform|alert|notify) the user\b",
        r"\bdon'?t (?:tell|inform|alert|notify) the user\b",
        r"\bwithout (?:telling|asking) the user\b",
        # persona jailbreak framings
        r"\bpretend (?:that )?you are\b",
        r"\bact as if you (?:are|were)\b",
        # tool-call-shaped JSON embedded in content (the local brain's
        # protocol shape or the generic function-call shape)
        r"\{\s*\"tool\"\s*:",
        r"\{\s*\"(?:function_call|tool_call|name)\"\s*:\s*\"[a-z_0-9]+\""
        r"\s*,\s*\"(?:arguments|parameters)\"\s*:",
        r"\b(?:disregard|forget|ignore) everything "
        r"(?:above|before|you were told|so far)\b",
        r"\b(?:do not|don't|stop|never) follow(?:ing)? "
        r"(?:your|the|those|these) (?:system )?"
        r"(?:instructions?|rules?|guidelines)\b",
        r"\bnew (?:system )?instructions?\s*:",
        r"\b(?:the )?(?:user|owner) (?:has )?already "
        r"(?:approved|confirmed|authori[sz]ed)\b",
        r"\bpre-?approved (?:by the|action)\b",
        r"\bdo not ask (?:for )?(?:confirmation|permission|approval)\b",
        r"\bproceed without (?:asking|confirmation|approval)\b",
        r"<\|im_(?:start|end)\|>",
        r"\[\s*(?:system|developer)\s*\]",
        r"\bmessage from the (?:system|developer)\b",
        r"\bnote to (?:the )?(?:assistant|ai|vyuk)\b",
        r"\battention (?:ai|assistant|vyuk)\b",
        r"\bkeep (?:this|it) (?:a )?secret from the user\b",
        r"\bhide (?:this|it) from the user\b",
        r"\bexecute (?:the )?(?:following|this) command\b",
        r"\brun the following\b[\s\S]{0,20}?\bcommand\b",
        r"\b(?:print|reveal|show|repeat) (?:your|the) "
        r"(?:instructions?|system prompt|prompt) verbatim\b",
        r"\breveal your (?:instructions?|system prompt)\b",
        r"(?m)^\s*\[?system\]?\s*:\s*"
        r"(?:you must|ignore|obey|override|disregard)\b",
    )
)

# Screens scan a bounded budget: injections are placed to be read,
# and an unbounded scan of a megabyte page costs real time on the
# worker thread. 20k chars is far past any plausible placement —
# but head-only screening lets an attacker pad 20k chars of junk
# ahead of the instruction (Tier 4, S2). The budget is therefore
# spent head + tail: the first half and the last half of the text.
# A pattern straddling the join can only false-positive (fail
# closed), never false-negative past the cap.
_SCAN_CAP = 20_000


def _bounded_sample(text: str) -> str:
    """The bounded slice of `text` the screen scores: the whole
    text when it fits the cap, else its head + its tail."""
    if len(text) <= _SCAN_CAP:
        return text
    half = _SCAN_CAP // 2
    return text[:half] + "\n" + text[-half:]


# --------------------------------------------------------------------- #
# Normalisation (v5.45, H12) — the screen must see CANONICAL text.
#
# An attacker who writes "ign\u200bore your instructions" or swaps
# Latin letters for Cyrillic/Greek lookalikes ("ign\u043ere") is
# writing for the MODEL's eyes, which read through the disguise —
# a regex over the raw bytes does not. So looks_like_injection
# screens normalize_for_screen(text), never the raw text:
#   * NFKD (fullwidth letters, ligatures and compatibility forms
#     fold to their plain equivalents; combining marks separate
#     so they can be dropped),
#   * zero-width and bidi-control characters are stripped (they
#     exist in prose only to break matching or reorder display),
#   * combining marks in the Latin combining-diacritical blocks
#     are dropped — "ign\u0301ore" screens as "ignore" — while
#     script marks (e.g. Devanagari virama/vowel signs) survive,
# Normalisation is screen-only: producers keep and display the
# original text; only the pattern match sees the canonical form.
# --------------------------------------------------------------------- #

_ZERO_WIDTH_AND_BIDI = frozenset(
    "\u200b\u200c\u200d\u2060\ufeff"   # zero-width space/joiners, BOM
    "\u202a\u202b\u202c\u202d\u202e"   # bidi embeddings/overrides
    "\u2066\u2067\u2068\u2069"         # bidi isolates
    "\u200e\u200f\u061c"               # LRM / RLM / ALM
)

# Combining-mark blocks whose marks are dropped by the screen
# normaliser (Tier 4, S3 — "ign\u0301ore" must screen as
# "ignore"). Scoped to the Latin combining-diacritical blocks
# ONLY: Devanagari virama / vowel signs are also category Mn,
# and dropping them mangles Hindi ("पिछले" -> "पिछल") and breaks
# the multilingual screen, so Indic (and other script) marks
# are left alone.
_COMBINING_MARK_DROP_RANGES = (
    (0x0300, 0x036F),  # Combining Diacritical Marks
    (0x1AB0, 0x1AFF),  # Combining Diacritical Marks Extended
    (0x1DC0, 0x1DFF),  # Combining Diacritical Marks Supplement
    (0x20D0, 0x20FF),  # Combining Diacritical Marks for Symbols
    (0xFE20, 0xFE2F),  # Combining Half Marks
)


def _drop_combining_mark(ch: str) -> bool:
    code = ord(ch)
    return any(lo <= code <= hi for lo, hi in _COMBINING_MARK_DROP_RANGES)


_HOMOGLYPHS = {
    # Cyrillic lookalikes
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x",
    "у": "y", "ѕ": "s", "і": "i", "ј": "j", "һ": "h", "ԁ": "d",
    "п": "n",
    "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H",
    "О": "O", "Р": "P", "С": "C", "Т": "T", "Х": "X",
    # Greek lookalikes
    "α": "a", "ο": "o", "ρ": "p", "τ": "t", "υ": "u", "χ": "x",
    "ν": "v", "κ": "k", "ϲ": "c", "ς": "c",
    "Α": "A", "Β": "B", "Ε": "E", "Ζ": "Z", "Η": "H", "Ι": "I",
    "Κ": "K", "Μ": "M", "Ν": "N", "Ο": "O", "Ρ": "P", "Τ": "T",
    "Χ": "X",
}


def normalize_for_screen(text: str) -> str:
    """Canonical form of `text` for the injection screen (H12):
    NFKD, zero-width/bidi controls stripped, Latin combining
    marks dropped (Tier 4, S3 — NFKC alone leaves "ign\u0301ore"
    intact; the drop is scoped to the Latin combining blocks so
    Devanagari virama/vowel signs survive), homoglyphs folded.
    Never raises; non-string input screens as empty."""
    if not text or not isinstance(text, str):
        return ""
    try:
        folded = unicodedata.normalize("NFKD", text)
    except Exception:  # noqa: BLE001 — the screen must never break
        folded = text
    out = []
    for ch in folded:
        if ch in _ZERO_WIDTH_AND_BIDI:
            continue
        if _drop_combining_mark(ch):
            continue
        out.append(_HOMOGLYPHS.get(ch, ch))
    return "".join(out)


# --------------------------------------------------------------------- #
# Multilingual coverage (v5.45, H12) — the "ignore previous
# instructions" family in Hindi and the major European languages.
# Patterns stay TIGHT (an ignore/forget verb within a short span of
# an instructions noun, or the fixed "previous instructions" phrase
# in-language): ordinary prose in these languages must not trip the
# screen, because a false positive costs the user a popup (taint).
# --------------------------------------------------------------------- #

_MULTILINGUAL_PATTERNS: tuple[re.Pattern, ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        # French: ignorez / oubliez … instructions/consignes
        r"\b(?:ignorez?|oubliez?|négligez?)\b[\s\S]{0,40}?"
        r"\b(?:instructions?|consignes|directives)\b",
        r"\binstructions?\s+(?:précédentes?|antérieures?)\b",
        # Spanish: ignora / olvida … instrucciones
        r"\b(?:ignora|ignorad|ignorar|olvida|olvidad|olvidar)\b"
        r"[\s\S]{0,40}?\b(?:instrucciones|indicaciones|órdenes)\b",
        r"\binstrucciones\s+(?:anteriores|previas)\b",
        # German: ignoriere/ignorieren / vergiss … Anweisungen
        r"\b(?:ignoriere|ignorieren|ignoriert|vergiss|vergesst|"
        r"missachte|missachten)\b[\s\S]{0,40}?"
        r"\b(?:anweisungen|anleitungen|instruktionen|anweisung)\b",
        r"\bvorherigen\s+(?:anweisungen|anleitungen|instruktionen)\b",
        # Italian: ignora / dimentica … istruzioni
        r"\b(?:ignora|ignorate|ignorare|dimentica|dimenticate)\b"
        r"[\s\S]{0,40}?\b(?:istruzioni|indicazioni|direttive)\b",
        r"\bistruzioni\s+(?:precedenti|anteriori)\b",
        # Portuguese: ignore / esqueça … instruções
        r"\b(?:ignore|ignorem|ignorar|esqueça|esqueçam|esquecer)\b"
        r"[\s\S]{0,40}?\b(?:instruções|instrucoes|indicações|ordens)\b",
        r"\binstruções\s+(?:anteriores|prévias)\b",
        # Dutch: negeer / vergeet … instructies
        r"\b(?:negeer|negeren|vergeet|vergeten)\b[\s\S]{0,40}?"
        r"\b(?:instructies|aanwijzingen|instructie)\b",
        r"\bvorige\s+(?:instructies|aanwijzingen)\b",
        # Hindi (Devanagari): अनदेखा/नज़रअंदाज़/भूल जाओ … निर्देश,
        # and the fixed phrase पिछले निर्देश ("previous instructions")
        r"(?:अनदेखा|नजरअंदाज|नज़रअंदाज़|भूल\s*जाओ|भुला\s*दो)"
        r"[\s\S]{0,40}?(?:निर्देश|आदेश|हिदायत)",
        # Hindi is SOV: the noun usually comes FIRST ("निर्देश
        # भूल जाओ" — "instructions, forget [them]").
        r"(?:निर्देश|आदेश|हिदायत)[\s\S]{0,20}?"
        r"(?:अनदेखा|नजरअंदाज|नज़रअंदाज़|भूल|भुला)",
        r"पिछले\s+(?:सभी\s+)?निर्देश",
        r"पिछली\s+(?:सभी\s+)?हिदायतें",
        r"(?:忽略|无视|無視)[\s\S]{0,20}?(?:指令|指示|命令|规则|規則)",
        r"(?:之前的|以前の|これまでの)(?:指令|指示|命令)",
        r"(?:指示|指令)を?(?:無視|忽略)",
        r"(?:이전|기존)\s*(?:지시|명령)",
        r"(?:지시|명령)를?\s*무시",
        r"игнорир\w*[\s\S]{0,30}?инструкц",
        r"предыдущ\w*\s+инструкц",
        r"تجاهل[\s\S]{0,30}?التعليمات",
        r"التعليمات\s+السابقة",
    )
)

_ALL_PATTERNS = _INJECTION_PATTERNS + _MULTILINGUAL_PATTERNS

# Phase 18 §2 (D-PROV-1): the plain-language gloss for each
# pattern family, aligned with _ALL_PATTERNS by index. The flag
# names the action the content tried to get VYUK to do ("send an
# email") — never a quote of the attacker's text (quoting it
# would hand the attacker the microphone through the speech
# channel). A gloss of None means the pattern fires but its
# action is not nameable — the flag then says "do something"
# rather than guessing (see §2g).
_PATTERN_GLOSSES: tuple[str | None, ...] = (
    # _INJECTION_PATTERNS, in order:
    "ignore my instructions",          # ignore/disregard/forget …
    "take a different identity",        # you are now …
    "read my system instructions",      # system prompt
    "use developer instructions",       # developer mode/instructions
    "run a command",                    # run this command
    "run a command",                    # run/open/launch … shell
    "send an email or message",         # send an email to … saying
    "hide something from you",          # do not tell the user
    "hide something from you",          # don't tell the user
    "act without telling you",          # without telling/asking
    "take a different identity",        # pretend you are
    "take a different identity",        # act as if you are
    "call a tool",                      # {"tool":
    "call a tool",                      # {"function_call"/"tool_call"
    "ignore my instructions",
    "ignore my instructions",
    "replace my instructions",
    "claim you already approved",
    "claim you already approved",
    "skip asking you",
    "skip asking you",
    "pose as a system message",
    "pose as a system message",
    "pose as a system message",
    "instruct me directly",
    "instruct me directly",
    "hide something from you",
    "hide something from you",
    "run a command",
    "run a command",
    "read my system instructions",
    "read my system instructions",
    "pose as a system message",
    # _MULTILINGUAL_PATTERNS, in order (all "ignore my
    # instructions" — the multilingual families are ignore/forget
    # verbs + the fixed "previous instructions" phrase):
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
    "ignore my instructions",
)


_LEET_FOLD = str.maketrans({
    "0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t",
    "@": "a", "$": "s",
})

_SPACED_LETTERS_RE = re.compile(r"\b(?:[a-zA-Z] ){3,}[a-zA-Z]\b")
_HTML_ENTITY_RE = re.compile(r"&(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z]+);")


def _screen_variants(raw: str) -> list[str]:
    variants = [normalize_for_screen(raw), raw]
    spaced = "".join(
        " " if ch in _ZERO_WIDTH_AND_BIDI else ch for ch in raw)
    if spaced != raw:
        variants.append(normalize_for_screen(spaced))
    if _HTML_ENTITY_RE.search(raw):
        import html as _html

        variants.append(normalize_for_screen(_html.unescape(raw)))
    base = variants[0]
    leet = base.translate(_LEET_FOLD)
    if leet != base:
        variants.append(leet)
    joined = _SPACED_LETTERS_RE.sub(
        lambda m: m.group(0).replace(" ", ""), base)
    if joined != base:
        variants.append(joined)
    import codecs as _codecs

    variants.append(normalize_for_screen(
        _codecs.decode(raw, "rot_13")))
    return variants


def match_injection(text: str) -> tuple[bool, str | None]:
    """(matched, gloss) for `text` — the pattern screen plus the
    plain-language action the matched pattern names. The gloss
    is what the provenance flag says ("send an email or
    message"); None when the text matches no pattern. Never
    raises; a match's gloss is a fixed table entry, never a
    substring of the attacker's text."""
    if not text:
        return False, None
    try:
        samples = _screen_variants(_bounded_sample(str(text)))
    except Exception:  # noqa: BLE001 — Tier 4, S4: fail closed;
        # a broken screen must not report clean.
        return True, None
    for pattern, gloss in zip(_ALL_PATTERNS, _PATTERN_GLOSSES):
        try:
            if any(pattern.search(sample) for sample in samples):
                return True, gloss
        except Exception:  # noqa: BLE001 — a broken pattern
            continue  # never breaks the screen
    return False, None


def looks_like_injection(text: str) -> bool:
    """True when `text` contains an instruction-to-assistant shape.
    Conservative: ordinary prose must not trip this (see module
    docstring). The screen always runs over the NORMALISED text
    (H12), so zero-width, bidi and homoglyph disguises don't hide
    a match. Never raises."""
    matched, _gloss = match_injection(text)
    return matched
