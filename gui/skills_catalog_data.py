"""Skills catalogue data — re-export shim (GUI split #2, revised GAPS-23 F-V7).

The group tables (GROUP_ORDER + GROUP_MEMBERS) used to live in this
file, and this file is a Qt module — it defines the ItemDataRole
constants the catalogue widget needs. The Qt import is what forced
every non-GUI reader (core/brain/domain_routers.catalogue_groups(),
the packaging checker, the snapshot generator, the w9/w10 test
helpers) to AST-parse this file instead of importing the tables,
so the catalogue had two sources: the tables, and a re-parse of
the tables.

GAPS-23 (F-V7): the tables live in core/catalogue_groups_data.py
(pure data, no Qt, import-time invariant checks) and this file is
a thin shim that re-exports them alongside the Qt roles. The GUI
reaches the tables ONLY through the facade (GAPS-15 boundary:
a direct `from core.catalogue_groups_data import ...` here would
fail test_gui_boundary test_01) — the facade re-exports the
module, and the names below are the identical objects the
direct import would give. Every other reader imports the core
module directly.
"""

from __future__ import annotations

import re

from PySide6.QtCore import Qt

try:
    from voice_assistant.core.gui_facade import catalogue_groups_data
except ImportError:  # tree without the package shim
    from core.gui_facade import catalogue_groups_data

GROUP_MEMBERS = catalogue_groups_data.GROUP_MEMBERS
GROUP_ORDER = catalogue_groups_data.GROUP_ORDER

# Item-data roles (kept above the roles the app already uses).
ROLE_NAME = Qt.ItemDataRole.UserRole          # raw tool name / "" for headers
ROLE_FRIENDLY = Qt.ItemDataRole.UserRole + 1  # friendly display name
ROLE_SUMMARY = Qt.ItemDataRole.UserRole + 2   # one-line summary
ROLE_KIND = Qt.ItemDataRole.UserRole + 3      # "tool" | "header" | "note"
ROLE_GROUP = Qt.ItemDataRole.UserRole + 4     # group title the row belongs to
ROLE_CHIPS = Qt.ItemDataRole.UserRole + 5     # state chips ("Pinned", ...) or []

__all__ = [
    "GROUP_MEMBERS",
    "GROUP_ORDER",
    "ROLE_NAME",
    "ROLE_FRIENDLY",
    "ROLE_SUMMARY",
    "ROLE_KIND",
    "ROLE_GROUP",
    "ROLE_CHIPS",
    "_NAME_TO_GROUP",
    "_FALLBACK_GROUP",
    "_MAX_SUMMARY",
    "_summarise",
]

# Inverted once at import: raw name -> group title.
_NAME_TO_GROUP: dict[str, str] = {}
for _group, _names in GROUP_MEMBERS.items():
    for _name in _names:
        _NAME_TO_GROUP[_name] = _group

_FALLBACK_GROUP = "More skills"
_MAX_SUMMARY = 95


def _summarise(description: str) -> str:
    """First sentence of a description, capped at 95 chars + ellipsis.

    The ONE summary rule (moved here from the widget in UI Phase 2
    so the detail builder can share it without an import cycle):
    the catalogue rows, the detail drawer and the Galaxy card all
    show this summary for a tool, never a different truncation.
    """
    text = " ".join((description or "").split())
    if not text:
        return ""
    sentence = text
    for match in re.finditer(r"[.!?](?=\s|$)", text):
        # Abbreviations ("e.g.", "i.e.", "Dr.") are not sentence ends.
        before = re.search(r"([A-Za-z]+)$", text[: match.start()])
        if before and (len(before.group(1)) == 1
                       or before.group(1).lower() in
                       {"eg", "ie", "etc", "vs", "dr", "mr", "mrs", "st"}):
            continue
        sentence = text[: match.end()]
        break
    sentence = sentence.rstrip()
    if sentence.endswith("."):
        sentence = sentence[:-1].rstrip()
    if len(sentence) > _MAX_SUMMARY:
        # Hunt fix (c) item 4: cap at a word boundary, never
        # mid-word. The old character cap cut the summary to
        # "creat…", "te…" in the rows (and in the detail drawer
        # and Galaxy card, which share this rule).
        cut = sentence[: _MAX_SUMMARY - 1].rstrip()
        if (len(sentence) > len(cut)
                and sentence[len(cut)] != " "):
            space = cut.rfind(" ")
            if space > 0:
                cut = cut[:space].rstrip()
        sentence = cut + "…"
    return sentence
