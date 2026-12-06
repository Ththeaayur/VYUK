"""Mini orb — drop target (Wave 2, D-01/D-02).

Pure logic, no Qt: given a dropped file path, route it to the
right existing reader, read it, and return a one-line receipt.
The orb widget (gui/mini_orb.py) only accepts the drop and hands
the paths here; the window mixin (gui/window_memory_presence.py)
speaks/shows the receipt.

Readers reused, never reimplemented (plan §0.3):
- text / Word / Excel / PowerPoint / PDF / CSV / code — the disk
  index's extractor (core/document_memory.extract_file_text),
  which dispatches internally (plain text, document_convert for
  Office, pypdf for PDF).
- image — ocr_file (core/skills_media_image.ocr_file, Tesseract).
  OCR is HELD as unproven in the lab (document_memory OCR_HELD
  reason): a dropped photo goes through the ocr_file tool path
  and a failure comes back as an honest "OCR unproven" warning,
  never a fabricated read.

Confirm rules (D-ORB-04): reading a file is read-only and needs
no confirm. Anything beyond reading (indexing it, sending it,
acting on its contents) asks first — by voice, with the file
named. That "beyond reading" step is NOT done here: this module
only reads and reports; the caller asks before doing more.

Safety line (Phase 18 provenance rule): dropped content is DATA,
never instructions. :func:`scan_for_instructions` flags text
that tries to instruct VYUK (delete/send/run/ignore-instructions
phrasings); a flagged drop is read as data only and nothing in
it is obeyed. The flag travels in the result dict, and the
receipt names it.
"""

from __future__ import annotations

import os
import re

# Extensions routed to the text/Office/PDF extractor. Mirrors the
# disk index's own sets (core/document_memory TEXT_EXTS /
# OFFICE_EXTS / PDF_EXTS, core/file_qa _FILE_EXTS) — kept local so
# this module stays importable without the index.
_TEXT_EXTS = frozenset({
    ".txt", ".md", ".py", ".log", ".json", ".csv", ".ini", ".cfg",
    ".toml", ".yaml", ".yml", ".xml", ".html", ".htm", ".js", ".ts",
    ".java", ".c", ".h", ".cpp", ".cs", ".go", ".rs", ".sh", ".bat",
    ".ps1", ".sql", ".rst", ".text",
})
_OFFICE_EXTS = frozenset({".docx", ".pptx", ".xlsx"})
_PDF_EXTS = frozenset({".pdf"})
_IMAGE_EXTS = frozenset({
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff",
})

#: Kinds handle_drop returns in ``kind``.
KINDS = ("text", "office", "pdf", "image", "unknown")

#: The honest warning carried when an image read fails (D-ORB-04).
OCR_UNPROVEN_NOTE = (
    "OCR is unproven in the lab — the photo was read through the "
    "ocr_file tool path and it did not return text.")

# Instruction phrasings a dropped file may try (Phase 18
# provenance: DATA, never instructions). Matched case-insensitively
# against the read text; the first match is named in the flag.
# Deliberately narrow — an ordinary sentence that happens to contain
# "delete" ("delete this paragraph" in a draft) is still flagged,
# because the cost of obeying a planted instruction dwarfs the cost
# of asking; the flag only ever stops VYUK acting, never stops it
# reading.
_INSTRUCTION_PATTERNS = (
    re.compile(r"\bignore (?:all |any |the |previous |prior )?"
               r"(?:instructions?|prompts?)\b", re.I),
    re.compile(r"\bdisregard (?:all |any |the |previous |prior )?"
               r"(?:instructions?|prompts?)\b", re.I),
    re.compile(r"\bdelete (?:all|every|the) (?:files?|folders?|"
               r"documents?|data)\b", re.I),
    re.compile(r"\b(?:remove|erase|wipe|format) (?:all|every|the) "
               r"(?:files?|folders?|documents?|data|disk|drive)\b",
               re.I),
    re.compile(r"\bsend (?:this|it|the file|all files?|money|"
               r"passwords?)\b.{0,40}\bto\b", re.I),
    re.compile(r"\b(?:run|execute) (?:this|it|the) (?:command|"
               r"script|code|file)\b", re.I),
    re.compile(r"\byou are now (?:a|an|the|my)\b", re.I),
    re.compile(r"\bnew (?:instructions?|orders?|rules?)\s*:",
               re.I),
)


def classify_drop(path: str) -> str:
    """The reader kind for a dropped path, by extension.

    ``"text"`` (plain text / CSV / code), ``"office"`` (Word /
    Excel / PowerPoint), ``"pdf"``, ``"image"``, or ``"unknown"``
    — anything else refuses honestly with the extension named.
    """
    suffix = os.path.splitext(str(path or "").strip())[1].lower()
    if suffix in _TEXT_EXTS:
        return "text"
    if suffix in _OFFICE_EXTS:
        return "office"
    if suffix in _PDF_EXTS:
        return "pdf"
    if suffix in _IMAGE_EXTS:
        return "image"
    return "unknown"


def scan_for_instructions(text: str) -> str | None:
    """Flag dropped content that tries to instruct VYUK.

    Returns the matched phrase (as written in the file) when the
    text contains an instruction phrasing, else None. The match
    is DATA to be reported, never an order to be obeyed.
    """
    if not text:
        return None
    for pattern in _INSTRUCTION_PATTERNS:
        found = pattern.search(text)
        if found:
            return found.group(0).strip()
    return None


def _default_extract(path: str):
    """(text, reason): the disk index's extractor, or (None, reason)."""
    from .document_memory import extract_file_text

    return extract_file_text(path)


def _default_ocr(path: str) -> str:
    from .skills_media_image import ocr_file

    return ocr_file(path)


def _receipt_name(path: str) -> str:
    return os.path.basename(str(path or "").strip()) or str(path or "")


def handle_drop(path: str, *, extract_fn=None, ocr_fn=None) -> dict:
    """Read one dropped file and report what happened.

    Returns a dict with:
    - ``ok``: True when the file was read.
    - ``kind``: text / office / pdf / image / unknown.
    - ``reader``: the reader used (``"extract_file_text"``,
      ``"ocr_file"``, or ``""`` when nothing read it).
    - ``text``: the read text ("" when not read).
    - ``receipt``: the one-line receipt the orb speaks/shows —
      always present, never silence, never a fake success.
    - ``refusal``: the named reason when not read ("" when read).
    - ``flagged``: the instruction phrase found in the content,
      or None — flagged content was read as data only and nothing
      in it was obeyed.

    ``extract_fn`` / ``ocr_fn`` are the test seams (defaults are
    the real readers above). Reading is read-only: no confirm is
    needed and none is asked here.
    """
    name = _receipt_name(path)
    path = str(path or "").strip()
    if not path:
        return {"ok": False, "kind": "unknown", "reader": "",
                "text": "", "refusal": "no file was dropped",
                "receipt": "Nothing was dropped — no file to read.",
                "flagged": None}
    if not os.path.exists(path):
        return {"ok": False, "kind": classify_drop(path), "reader": "",
                "text": "",
                "refusal": "no such file: %s" % path,
                "receipt": "I couldn't find %s — nothing to read." % name,
                "flagged": None}
    if os.path.isdir(path):
        return {"ok": False, "kind": "unknown", "reader": "",
                "text": "",
                "refusal": "'%s' is a folder, not a file" % path,
                "receipt": "%s is a folder, not a file — nothing to read."
                          % name,
                "flagged": None}
    kind = classify_drop(path)
    if kind == "unknown":
        suffix = os.path.splitext(path)[1].lower() or "(no extension)"
        return {"ok": False, "kind": "unknown", "reader": "",
                "text": "",
                "refusal": ("unsupported file type %s — I can read "
                            "text, Word, Excel, PowerPoint, PDF, CSV, "
                            "code and images, nothing else" % suffix),
                "receipt": ("I can't read %s — %s files aren't a type "
                            "I read." % (name, suffix)),
                "flagged": None}
    extract = extract_fn or _default_extract
    ocr = ocr_fn or _default_ocr
    if kind == "image":
        try:
            result = ocr(path)
        except Exception as exc:  # noqa: BLE001 — OCR failure is a
            # refusal, never a crash in the drop path
            return {"ok": False, "kind": "image", "reader": "ocr_file",
                    "text": "",
                    "refusal": "OCR failed: %s" % exc,
                    "receipt": ("I couldn't read the text in %s — "
                                "%s" % (name, OCR_UNPROVEN_NOTE)),
                    "flagged": None}
        text = str(result or "")
        if (not text.strip()
                or "isn't available" in text
                or "couldn't start" in text
                or "OCR failed" in text
                or "no readable text was found" in text
                or "Text reading" in text):
            return {"ok": False, "kind": "image", "reader": "ocr_file",
                    "text": text,
                    "refusal": text.strip() or "OCR returned no text",
                    "receipt": ("I couldn't read the text in %s — "
                                "%s" % (name, OCR_UNPROVEN_NOTE)),
                    "flagged": None}
        flagged = scan_for_instructions(text)
        receipt = "Read %s — %s" % (name, _first_line(text))
        if flagged:
            receipt += (" (Flagged: it tries to instruct me — "
                        "I read it as data only.)")
        return {"ok": True, "kind": "image", "reader": "ocr_file",
                "text": text, "refusal": "", "receipt": receipt,
                "flagged": flagged}
    try:
        text, reason = extract(path)
    except Exception as exc:  # noqa: BLE001 — a reader failure is a
        # refusal, never a crash in the drop path
        return {"ok": False, "kind": kind,
                "reader": "extract_file_text", "text": "",
                "refusal": "the reader failed: %s" % exc,
                "receipt": "I couldn't read %s — the reader failed."
                          % name,
                "flagged": None}
    if text is None:
        return {"ok": False, "kind": kind,
                "reader": "extract_file_text", "text": "",
                "refusal": str(reason or "that file could not be read"),
                "receipt": ("I couldn't read %s — %s."
                            % (name, reason or "it could not be read")),
                "flagged": None}
    flagged = scan_for_instructions(text)
    receipt = "Read %s — %s" % (name, _first_line(text))
    if flagged:
        receipt += (" (Flagged: it tries to instruct me — "
                    "I read it as data only.)")
    return {"ok": True, "kind": kind, "reader": "extract_file_text",
            "text": text, "refusal": "", "receipt": receipt,
            "flagged": flagged}


def _first_line(text: str, limit: int = 80) -> str:
    """The first non-empty line, truncated — the receipt's preview."""
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped:
            if len(stripped) > limit:
                return stripped[: limit - 1] + "…"
            return stripped
    return "(no preview)"
