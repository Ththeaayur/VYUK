"""Mini orb — context-aware quick actions (Wave 4, C-01–C-03).

Pure logic, no Qt: what the foreground app is, which menu rows it
earns, and what those rows do. The orb only reports the foreground
and fires the chosen row; the window decides and speaks.

Foreground (C-01): read at menu-open time from the real foreground
probe — ``capture_guard.foreground_info()`` (process, title) — never
cached from an earlier app. ``foreground_fn`` is the test seam (a
callable returning (process, title), or a dict with those keys);
production leaves it None and the real probe runs. VYUK's own
windows read as ``unknown`` — the orb never offers itself actions.

Kinds (C-02, decision D-ORB-08 — Chrome, Word, game, in that
order):
- ``chrome`` — Chrome in front: "Summarise this page"
  (``summarise_text`` over the page text from
  ``core/desktop/browser_read`` — ``_active_page`` + ``_page_text``,
  capped at ``PAGE_TEXT_CAP`` = 6,000 chars before summarising).
- ``word`` / ``document`` — Word, or any document app (Excel,
  PowerPoint, Notepad, WordPad, Acrobat, LibreOffice): "Save"
  (Ctrl+S through the ``press_hotkey`` tool's seam, into the
  focused app — the app's own save, including its Save As dialog
  for a never-saved file) and "Read aloud" (``speak_text``, 1,000
  chars per call). The document text comes from the SAVED file on
  disk, resolved from the window title by Phase 21's
  ``resolve_foreground_document`` (Documents / Desktop /
  Downloads) and read by the drop path's own extractor
  (``document_memory.extract_file_text``) — the same readers the
  drop path uses. There is no verified seam to read an open,
  unsaved Word document's live text (no Word COM automation, no
  UIA document-text read — UIA only reads a control's Value /
  window text), so read-aloud says plainly that it reads the
  saved copy, and an unsaved change is not in it. Ambiguous (the
  name in more than one place) or unresolvable titles ask instead
  of guessing.
- ``game`` — a game in front: the reflex row. The reflex seam IS
  verified — but only for Dino and the moving-target clicker
  (U-1): ``skills_games.reflex_is_running`` (status),
  ``start_reflex_run`` / ``stop_reflex_run`` (the toggle), the
  ``reflex_game`` tool's start / stop / status. A live run offers
  "Stop reflex"; Dino / clicker in front with no run offers
  "Start reflex". Any other game (Sekiro, Minesweeper, …) has no
  reflex loop, so its row is read-only status — "Reflex: not
  available for <game>" — and the toggle waits; never a toggle on
  an assumed seam.
- ``unknown`` — anything else: no context rows at all. The menu
  is the generic one (Talk / Stop / Open / Hide), never a guessed
  action.

Menu shape (C-03): context rows first, then "Stop" (only while a
chain is running — the caller passes ``chain_running``), then
"Talk", then the standing Open / Connect-Disconnect / Hide rows
the orb already has. The orb owns the order; the window owns the
effects.

Every action returns a dict with ``ok`` and ``message`` — the
message is what the orb speaks and flashes, always present, never
silence, never a fake success. Providers are injectable; the
production defaults are reached through lazy imports so this
module imports cleanly headless.
"""

from __future__ import annotations

import os
import re

# Chrome page text is capped before summarising (plan §0.3):
# the summariser gets at most this many characters of the page.
PAGE_TEXT_CAP = 6000
# speak_text reads at most this many characters per call.
SPEAK_CAP = 1000

_CHROME_PROCESSES = {"chrome", "chrome.exe", "google chrome",
                     "google chrome.exe"}
_WORD_PROCESSES = {"winword", "winword.exe"}
_DOCUMENT_PROCESSES = {
    "excel", "excel.exe", "powerpnt", "powerpnt.exe",
    "notepad", "notepad.exe", "wordpad", "wordpad.exe",
    "acrord32", "acrord32.exe", "acrobat", "acrobat.exe",
    "soffice", "soffice.exe", "soffice.bin",
}
# Games with a reflex loop (U-1, verified): Dino and the
# moving-target clicker only. Any other foreground game is
# read-only status, never a toggle.
_REFLEX_GAMES = {"dino": "Dino", "clicker": "the moving-target clicker"}
# Foreground games WITHOUT a reflex loop, by process stem, so the
# row can name the game instead of guessing at it. Anything not
# listed here and not a reflex game is still a game row when its
# process looks like a game — the display name is then the process
# stem, never an invented title.
_GAME_PROCESSES = {
    "sekiro": "Sekiro",
    "eldenring": "Elden Ring",
    "minesweeper": "Minesweeper",
    "solitaire": "Solitaire",
    "minecraft": "Minecraft",
    "cs2": "Counter-Strike 2",
    "valorant": "Valorant",
}
_DOC_EXTS = ("docx", "doc", "pdf", "xlsx", "xls", "pptx", "ppt",
             "txt", "md", "odt", "rtf", "csv")
_DOC_RE = re.compile(
    r"([\w][\w\-. ]*\.(?:" + "|".join(_DOC_EXTS) + r"))\b",
    re.IGNORECASE)


def _proc_stem(process) -> str:
    """The process basename, lowercased, without directories."""
    name = str(process or "").strip().lower().replace("\\", "/")
    name = name.rsplit("/", 1)[-1]
    return name


def _default_foreground():
    """(process, title) for the foreground window via the
    capture guard's foreground probe — the same probe the
    watchers use. (None, None) when unknown; never raises."""
    try:
        from .capture_guard import foreground_info as _info
    except Exception:  # noqa: BLE001 — dual-import trap
        try:
            from core.capture_guard import foreground_info as _info
        except Exception:  # noqa: BLE001 — no probe here
            return None, None
    try:
        return _info()
    except Exception:  # noqa: BLE001 — a broken probe is unknown
        return None, None


def _split_foreground(raw):
    """(process, title) out of whatever a foreground provider
    returned: a (process, title) tuple, a dict with those keys, or
    a bare title string (process unknown)."""
    if raw is None:
        return None, None
    if isinstance(raw, dict):
        return (raw.get("process") or raw.get("process_name"),
                raw.get("title"))
    if isinstance(raw, str):
        return None, raw
    try:
        proc, title = raw
        return proc, title
    except (TypeError, ValueError):
        return None, str(raw)


def detect_foreground(foreground_fn=None) -> dict:
    """Classify the foreground app, read RIGHT NOW (C-01).

    Returns ``{"kind", "process", "title", "game", "app"}``:
    kind is chrome | word | document | game | unknown; ``game``
    is the reflex-game id ("dino" | "clicker") or the display
    name of a non-reflex game ("" when not a game); ``app`` is
    the display name for word/document rows ("" otherwise).
    Never raises — an unreadable foreground is ``unknown``.
    """
    try:
        if foreground_fn is not None:
            raw = foreground_fn()
        else:
            raw = _default_foreground()
        process, title = _split_foreground(raw)
    except Exception:  # noqa: BLE001 — unreadable is unknown
        process, title = None, None
    proc = _proc_stem(process)
    stem = proc[:-4] if proc.endswith(".exe") else proc
    title = str(title or "").strip()
    low_title = title.lower()
    result = {"kind": "unknown", "process": process, "title": title,
              "game": "", "app": ""}
    if not proc and not title:
        return result
    # VYUK's own windows never earn context actions: the orb
    # must not offer to summarise or save itself.
    if "vyuk" in low_title or stem == "vyuk":
        return result
    # Dino runs inside Chrome — a Dino tab is a game, not a page
    # to summarise. The tab title names it (word "Dino", not a
    # substring — "Dinosaurs found" is still a page); Chrome stays
    # Chrome for every other page.
    if (re.search(r"\bdino\b", low_title) is not None
            and (proc in _CHROME_PROCESSES
                 or title.endswith(" - Google Chrome")
                 or title.endswith(" - Chrome"))):
        result.update(kind="game", game="dino", app="Dino")
        return result
    if proc in _CHROME_PROCESSES or title.endswith(" - Google Chrome"):
        result.update(kind="chrome", app="Chrome")
        return result
    if proc in _WORD_PROCESSES or title.endswith(" - Word"):
        result.update(kind="word", app="Word")
        return result
    if proc in _DOCUMENT_PROCESSES:
        display = {"excel": "Excel", "excel.exe": "Excel",
                   "powerpnt": "PowerPoint", "powerpnt.exe": "PowerPoint",
                   "notepad": "Notepad", "notepad.exe": "Notepad",
                   "wordpad": "WordPad", "wordpad.exe": "WordPad",
                   "acrord32": "Acrobat", "acrord32.exe": "Acrobat",
                   "acrobat": "Acrobat", "acrobat.exe": "Acrobat",
                   "soffice": "LibreOffice", "soffice.exe": "LibreOffice",
                   "soffice.bin": "LibreOffice"}.get(proc, proc)
        result.update(kind="document", app=display)
        return result
    if stem in _GAME_PROCESSES:
        result.update(kind="game", game=_GAME_PROCESSES[stem],
                      app=_GAME_PROCESSES[stem])
        return result
    if stem in _REFLEX_GAMES:
        result.update(kind="game", game=stem,
                      app=_REFLEX_GAMES[stem])
        return result
    # A document filename in the title, in front of a process that
    # is not a browser, is a document app we do not know by name —
    # Save / Read aloud still apply; the app name stays blank
    # rather than guessed.
    if _DOC_RE.search(title) and proc not in _CHROME_PROCESSES:
        result.update(kind="document")
        return result
    return result


# ---------------------------------------------------------------------------
# Menu rows
# ---------------------------------------------------------------------------

def reflex_state(*, state_fn=None) -> dict:
    """{"running": bool, "game": str | None} for the reflex loop
    (U-1 seam: skills_games.reflex_is_running). Never raises —
    an unreadable loop reads as not running."""
    fn = state_fn
    if fn is None:
        try:
            from .skills_games import reflex_is_running as fn
        except Exception:  # noqa: BLE001 — dual-import trap
            try:
                from core.skills_games import (
                    reflex_is_running as fn)
            except Exception:  # noqa: BLE001 — no loop here
                return {"running": False, "game": None}
    try:
        running, game = fn()
    except Exception:  # noqa: BLE001 — unreadable is not running
        return {"running": False, "game": None}
    return {"running": bool(running),
            "game": (str(game) if game else None)}


def build_context_rows(foreground, *, chain_running=False,
                       reflex=None) -> list[dict]:
    """The context rows for a foreground dict from
    :func:`detect_foreground`, in menu order (C-02/C-03).

    Each row is ``{"id", "label", "enabled"}`` — ``enabled``
    False is a read-only status row, never a dead button that
    pretends to act. ``reflex`` is a ``reflex_state()`` dict
    (read live when None). The Stop / Talk / Open / Connect /
    Hide rows are NOT here — the orb adds them around these.
    """
    fg = foreground if isinstance(foreground, dict) else {}
    kind = str(fg.get("kind") or "unknown")
    rows: list[dict] = []
    if kind == "chrome":
        rows.append({"id": "summarise-page",
                     "label": "Summarise this page",
                     "enabled": True})
    elif kind in ("word", "document"):
        rows.append({"id": "save-document", "label": "Save",
                     "enabled": True})
        rows.append({"id": "read-aloud", "label": "Read aloud",
                     "enabled": True})
    elif kind == "game":
        state = reflex if isinstance(reflex, dict) else reflex_state()
        game = str(fg.get("game") or "")
        if state.get("running"):
            running_game = state.get("game") or game or "the game"
            display = _REFLEX_GAMES.get(str(running_game).lower(),
                                        running_game)
            rows.append({"id": "reflex-stop",
                         "label": "Stop reflex — %s" % display,
                         "enabled": True})
        elif game.lower() in _REFLEX_GAMES:
            rows.append({"id": "reflex-start",
                         "label": "Start reflex — %s"
                                 % _REFLEX_GAMES[game.lower()],
                         "enabled": True})
        else:
            rows.append({"id": "reflex-status",
                         "label": "Reflex: not available for %s"
                                  % (game or "this game"),
                         "enabled": False})
    return rows


def build_menu(foreground_fn=None, *, chain_running=False,
               reflex=None, foreground=None) -> dict:
    """The whole context-aware menu model, read at open time
    (C-01/C-03): detect the foreground NOW, build its rows, and
    return ``{"foreground", "rows"}`` where rows is the full
    ordered row list — context rows, then "stop" (only while a
    chain runs), then "talk", then the standing rows. The orb
    renders these; the window acts on their ids. Unknown app →
    no context rows, never a guessed action. ``foreground`` is a
    ``detect_foreground()`` dict to reuse instead of probing
    again (the orb detects once and renders from the same read)."""
    fg = (foreground if isinstance(foreground, dict)
          else detect_foreground(foreground_fn))
    rows = build_context_rows(fg, chain_running=bool(chain_running),
                              reflex=reflex)
    if chain_running:
        rows.append({"id": "stop-chain", "label": "Stop",
                     "enabled": True})
    rows.append({"id": "talk", "label": "Talk to VYUK",
                 "enabled": True})
    rows.append({"id": "open", "label": "Open VYUK", "enabled": True})
    rows.append({"id": "connect", "label": "Connect/Disconnect",
                 "enabled": True})
    rows.append({"id": "hide", "label": "Hide mini orb",
                 "enabled": True})
    return {"foreground": fg, "rows": rows}


# ---------------------------------------------------------------------------
# Actions — what the rows do. Each returns {"ok", "message"}.
# ---------------------------------------------------------------------------

def _default_page_text():
    """(text, reason): the active Chrome tab's text via the
    browser read path, or (None, reason) when there is no page
    to read. Never raises."""
    try:
        from .desktop.browser_read import _active_page, _page_text
    except Exception:  # noqa: BLE001 — dual-import trap
        try:
            from core.desktop.browser_read import (
                _active_page, _page_text)
        except Exception as exc:  # noqa: BLE001 — no browser here
            return None, "the browser reader is unavailable (%s)" % exc
    try:
        page = _active_page()
    except Exception as exc:  # noqa: BLE001 — no page, no text
        return None, "couldn't reach the browser tab (%s)" % exc
    if page is None:
        return None, "no browser tab is open"
    try:
        text = _page_text(page)
    except Exception as exc:  # noqa: BLE001 — unreadable page
        return None, "couldn't read the page (%s)" % exc
    return str(text or ""), ""


def summarise_page(*, page_text_fn=None, summarise_fn=None) -> dict:
    """Summarise this page (C-02, Chrome): read the active tab,
    cap at ``PAGE_TEXT_CAP`` chars, summarise. The summary is
    extractive — its sentences ARE page sentences — so it cannot
    invent a fact the page never stated. Returns {"ok",
    "message", "summary", "chars_read", "capped"}; the message
    is what the orb speaks/flashes."""
    if page_text_fn is not None:
        try:
            text, reason = page_text_fn()
        except Exception as exc:  # noqa: BLE001 — provider failed
            return {"ok": False, "summary": "",
                    "message": "I couldn't read the page — %s." % exc,
                    "chars_read": 0, "capped": False}
    else:
        text, reason = _default_page_text()
    if text is None:
        return {"ok": False, "summary": "",
                "message": "I couldn't summarise the page — %s."
                           % (reason or "no readable text"),
                "chars_read": 0, "capped": False}
    full = len(text)
    capped = full > PAGE_TEXT_CAP
    text = text[:PAGE_TEXT_CAP] if capped else text
    if not text.strip():
        return {"ok": False, "summary": "",
                "message": "The page has no readable text to summarise.",
                "chars_read": 0, "capped": False}
    fn = summarise_fn
    if fn is None:
        try:
            from .summary import summarise_text as fn
        except Exception:  # noqa: BLE001 — dual-import trap
            try:
                from core.summary import summarise_text as fn
            except Exception as exc:  # noqa: BLE001 — no summariser
                return {"ok": False, "summary": "",
                        "message": ("I couldn't summarise the page — "
                                    "the summariser is unavailable (%s)."
                                    % exc),
                        "chars_read": full, "capped": capped}
    try:
        result = fn(text)
    except Exception as exc:  # noqa: BLE001 — summariser failed
        return {"ok": False, "summary": "",
                "message": "Summarising failed — %s." % exc,
                "chars_read": full, "capped": capped}
    summary = ""
    if isinstance(result, dict):
        summary = str(result.get("summary") or "")
    else:
        summary = str(result or "")
    if not summary.strip():
        return {"ok": False, "summary": "",
                "message": ("The page has text, but nothing in it "
                            "summarised — it may be too short."),
                "chars_read": full, "capped": capped}
    cap_note = (" (from the first %s of %s characters)"
                % (f"{PAGE_TEXT_CAP:,}", f"{full:,}")) if capped else ""
    return {"ok": True, "summary": summary,
            "message": "Summary%s: %s" % (cap_note, summary),
            "chars_read": full, "capped": capped}


def save_document(*, hotkey_fn=None) -> dict:
    """Save (C-02, Word / document apps): Ctrl+S into the focused
    app through the press_hotkey seam. The app's own save runs —
    a never-saved file opens its Save As dialog, which is Word's
    answer, not a failure. Returns {"ok", "message"}."""
    fn = hotkey_fn
    if fn is None:
        try:
            from .desktop.control import press_hotkey as fn
        except Exception:  # noqa: BLE001 — dual-import trap
            try:
                from core.desktop.control import press_hotkey as fn
            except Exception as exc:  # noqa: BLE001 — no input hub
                return {"ok": False,
                        "message": ("I couldn't save — the keyboard "
                                    "seam is unavailable (%s)." % exc)}
    try:
        outcome = fn("ctrl+s")
    except Exception as exc:  # noqa: BLE001 — the keypress failed
        return {"ok": False,
                "message": "Saving failed — %s." % exc}
    text = str(outcome or "").strip()
    if text and ("fail" in text.lower() or "error" in text.lower()
                 or "not available" in text.lower()
                 or "couldn't" in text.lower()):
        return {"ok": False, "message": "Saving failed — %s." % text}
    return {"ok": True,
            "message": "Saved — Ctrl+S sent to the document."}


def _default_resolve(title: str) -> dict:
    """Phase 21's foreground-document resolution for a window
    title, or {"kind": "unknown"} when it cannot load."""
    try:
        from .phase21_tools import (
            resolve_foreground_document as _resolve)
    except Exception:  # noqa: BLE001 — dual-import trap
        try:
            from core.phase21_tools import (
                resolve_foreground_document as _resolve)
        except Exception:  # noqa: BLE001 — no resolver here
            return {"kind": "unknown", "title": title}
    try:
        return _resolve(title)
    except Exception:  # noqa: BLE001 — resolution failed
        return {"kind": "unknown", "title": title}


def _default_extract(path: str):
    """(text, reason) for a file, via the drop path's reader."""
    try:
        from .document_memory import extract_file_text as _extract
    except Exception:  # noqa: BLE001 — dual-import trap
        try:
            from core.document_memory import (
                extract_file_text as _extract)
        except Exception as exc:  # noqa: BLE001 — no reader here
            return None, "the file reader is unavailable (%s)" % exc
    try:
        return _extract(path)
    except Exception as exc:  # noqa: BLE001 — reader failed
        return None, "the reader failed (%s)" % exc


def _default_speak(text: str):
    """Speak text aloud via the speak_text tool; returns its
    result as a string."""
    try:
        from .skills_plus import speak_text as _speak
    except Exception:  # noqa: BLE001 — dual-import trap
        try:
            from core.skills_plus import speak_text as _speak
        except Exception as exc:  # noqa: BLE001 — no voice here
            return ("Reading aloud isn't available — %s" % exc)
    try:
        return str(_speak(text))
    except Exception as exc:  # noqa: BLE001 — speaking failed
        return "Reading aloud failed — %s" % exc


def read_document_aloud(foreground, *, resolve_fn=None,
                         extract_fn=None, speak_fn=None) -> dict:
    """Read aloud (C-02, Word / document apps): resolve "this
    document" from the foreground title, read the SAVED file,
    speak the first ``SPEAK_CAP`` chars in the system voice.

    Honest limits, stated in the message: it reads the saved
    copy — unsaved edits are not in it — and only the first
    1,000 characters per call. Ambiguous or unresolvable titles
    ask instead of guessing. Returns {"ok", "message"}."""
    fg = foreground if isinstance(foreground, dict) else {}
    title = str(fg.get("title") or "")
    if resolve_fn is not None:
        try:
            resolved = resolve_fn(title)
        except Exception as exc:  # noqa: BLE001 — resolver failed
            return {"ok": False,
                    "message": ("I couldn't tell what document this "
                                "is — %s." % exc)}
    else:
        resolved = _default_resolve(title)
    kind = str((resolved or {}).get("kind") or "unknown")
    if kind == "ambiguous":
        names = "\n".join("• " + c
                          for c in (resolved.get("candidates") or []))
        return {"ok": False,
                "message": ("I found '%s' in more than one place — "
                            "which one?\n%s"
                            % (resolved.get("filename") or title, names))}
    if kind == "none":
        return {"ok": False,
                "message": ("The window says '%s', but I couldn't "
                            "find a file with that name in Documents, "
                            "Desktop or Downloads — save it first, or "
                            "give me the file."
                            % (resolved.get("filename") or title))}
    if kind != "file":
        return {"ok": False,
                "message": ("I can't tell what document this is — "
                            "the foreground window is '%s'. Open the "
                            "document first." % (title or "unknown"))}
    path = str(resolved.get("path") or "")
    name = os.path.basename(path) or path
    if extract_fn is not None:
        try:
            text, reason = extract_fn(path)
        except Exception as exc:  # noqa: BLE001 — reader failed
            return {"ok": False,
                    "message": "I couldn't read %s — %s."
                               % (name, exc)}
    else:
        text, reason = _default_extract(path)
    if text is None:
        return {"ok": False,
                "message": "I couldn't read %s — %s."
                           % (name, reason or "it could not be read")}
    text = str(text or "")
    if not text.strip():
        return {"ok": False,
                "message": "%s has no readable text." % name}
    truncated = len(text) > SPEAK_CAP
    spoken = text[:SPEAK_CAP] if truncated else text
    if speak_fn is not None:
        try:
            outcome = str(speak_fn(spoken))
        except Exception as exc:  # noqa: BLE001 — speaking failed
            return {"ok": False,
                    "message": "Reading aloud failed — %s." % exc}
    else:
        outcome = str(_default_speak(spoken))
    saved_note = "Reading the saved copy of %s" % name
    if truncated:
        saved_note += (" (only the first %s characters — ask again "
                       "for the rest)" % f"{SPEAK_CAP:,}")
    return {"ok": True,
            "message": "%s. %s" % (saved_note, outcome)}


def reflex_start(game: str, *, start_fn=None) -> dict:
    """Start the reflex loop for a reflex game (U-1 seam:
    skills_games.start_reflex_run). The menu click IS the
    confirmation — the user chose it explicitly, like the
    pointer's "Look here" row — so no second ask. Only Dino /
    the clicker have a loop; anything else refuses by name."""
    game = str(game or "").strip().lower()
    if game not in _REFLEX_GAMES:
        return {"ok": False,
                "message": ("There's no reflex loop for '%s' — Dino "
                            "and the moving-target clicker are the "
                            "only games with one." % (game or "that"))}
    fn = start_fn
    if fn is None:
        try:
            from .skills_games import start_reflex_run as fn
        except Exception:  # noqa: BLE001 — dual-import trap
            try:
                from core.skills_games import (
                    start_reflex_run as fn)
            except Exception as exc:  # noqa: BLE001 — no loop here
                return {"ok": False,
                        "message": ("I can't start the reflex loop — "
                                    "the engine is unavailable (%s)."
                                    % exc)}
    try:
        return {"ok": True, "message": str(fn(game))}
    except Exception as exc:  # noqa: BLE001 — start failed
        return {"ok": False,
                "message": "Starting the reflex loop failed — %s." % exc}


def reflex_stop(*, stop_fn=None) -> dict:
    """Stop the running reflex loop (U-1 seam:
    skills_games.stop_reflex_run). Stopping is always free — no
    confirm. Returns {"ok", "message"}."""
    fn = stop_fn
    if fn is None:
        try:
            from .skills_games import stop_reflex_run as fn
        except Exception:  # noqa: BLE001 — dual-import trap
            try:
                from core.skills_games import (
                    stop_reflex_run as fn)
            except Exception as exc:  # noqa: BLE001 — no loop here
                return {"ok": False,
                        "message": ("I can't stop the reflex loop — "
                                    "the engine is unavailable (%s)."
                                    % exc)}
    try:
        return {"ok": True, "message": str(fn())}
    except Exception as exc:  # noqa: BLE001 — stop failed
        return {"ok": False,
                "message": "Stopping the reflex loop failed — %s." % exc}
