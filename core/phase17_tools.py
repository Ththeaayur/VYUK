"""Phase 17 voice surface (Wave 3).

One module owns the Phase 17 tools — the lesson_tools
coordinator precedent (handlers + register_all(registry),
invoked from _register_default_tools). Each item adds its
tools here as it lands; nothing in this module is a library
without a voice path (the voice-wiring gate).

  * 17.1 Seeing like a human: vision_status (T0 read) +
    vision_download (T2 confirm) — the R-17.1 option-A
    consented download trigger for the Qwen3-VL-2B pair and
    the Granite-Docling-258M document reader.
  * 17.2 Driving a brand-new app: explore_app (T2) — the explore
    loop over the adapter registry (core/desktop/app_adapters.py).
  * 17.4 Offline brain: offline_brain_race (T2) — added
    with 17.4.
  * 17.5 Speed: turn_timings (T0 read) — added with 17.5.
  * 17.3 Taste and judgment: ask_preference (T2) +
    preference_status (T0 read) — added with 17.3, LAST: the
    D3 ask-instead-of-guess (one question, through the confirm
    gate, the answer recorded as a preference fact in the same
    step) and the read-only taste report (evidence, trust,
    staleness, lessons steered, conflicts to resolve).

Own code, stdlib only. No third-party dependency is
introduced by this file.
"""

from __future__ import annotations

import json

# Test seam (the phone_link _PHONE_LINK_INJECT precedent):
# production leaves this empty. Keys: "vision" (a dict of
# callables overriding the provisioner/status reads).
_PHASE17_INJECT = {}


def _error(reason: str) -> str:
    return json.dumps({"ok": False, "message": reason})


def _vision_reads():
    """The vision reads: injected, else the production ones."""
    if "vision" in _PHASE17_INJECT:
        return _PHASE17_INJECT["vision"]
    from .vision_backend import vision_status as _status

    from .voice.local_assets_vlm import (
        qwen3_vlm_status,
        request_vlm_download,
        vlm_download_status,
    )

    return {
        "vision_status": _status,
        "qwen3_vlm_status": qwen3_vlm_status,
        "request_vlm_download": request_vlm_download,
        "vlm_download_status": vlm_download_status,
    }


_VISION_KINDS = {
    "qwen3": {
        "label": "the on-device vision model (Qwen3-VL-2B)",
        "size": "~1.45 GB, once",
    },
    "granite": {
        "label": "the on-device document reader "
                 "(Granite-Docling-258M)",
        "size": "~1.18 GiB, once",
    },
}


def vision_status_handler() -> str:
    """Is screen understanding available, and if not, why.

    Read-only: one status read per model, nothing else. The
    answer names the degraded path honestly — OCR always
    works, the cloud rung works only while signed in with
    Google — so "not downloaded" is never "cannot see".
    """
    reads = _vision_reads()
    status = reads["vision_status"]()
    qwen3 = status.get("qwen3-vl-2b") or {}
    granite = status.get("granite-docling-258m") or {}
    try:
        qwen3_status = reads["qwen3_vlm_status"]()
    except Exception:  # noqa: BLE001 — the backend status stands
        qwen3_status = {}
    lines = []
    if qwen3.get("ready"):
        lines.append("Screen understanding is ready: the on-device "
                     "vision model (Qwen3-VL-2B) is downloaded.")
    else:
        missing = qwen3.get("missing") or []
        lines.append(
            "Screen understanding is not downloaded yet — "
            + ("missing: " + ", ".join(missing)
               if missing else "the vision model files are missing")
            + ". Until it is, I read screens with OCR, and — only "
              "while you are signed in with Google — one screenshot "
              "can go to Gemini for what the screen means. Say "
              "'download the vision model' to fetch it "
              "(~1.45 GB, once, resumable).")
    if granite.get("ready"):
        lines.append("The on-device document reader "
                     "(Granite-Docling-258M) is downloaded.")
    else:
        lines.append("The document reader (Granite-Docling-258M) is "
                     "not downloaded — documents are read by the "
                     "vision model instead when it is available. "
                     "Say 'download the document reader' to fetch "
                     "it (~1.18 GiB, once, resumable).")
    try:
        for kind in ("qwen3", "granite"):
            dl = reads["vlm_download_status"](kind)
            if dl.get("status") == "downloading":
                lines.append(
                    f"A download is running ({kind}): it resumes "
                    "where it left off if it is paused.")
            elif dl.get("status") == "failed" and dl.get("error"):
                lines.append(f"The last {kind} download failed: "
                             f"{dl['error']}")
    except Exception:  # noqa: BLE001 — download state is advisory
        pass
    return json.dumps({
        "ok": True,
        "message": "\n".join(lines),
        "qwen3_vl_2b": qwen3,
        "granite_docling_258m": granite,
        "qwen3_tier": qwen3_status,
    })


def vision_download_handler(kind: str = "qwen3") -> str:
    """Download a vision model in the background — the R-17.1
    option-A consented trigger.

    Saying "download the vision model" IS the consent: the
    tool description states the size (~1.45 GB for Qwen3-VL-2B,
    ~1.18 GiB for Granite-Docling-258M), the download is
    resumable (.part + Range) and pausable, every file is
    SHA-256-verified against the publisher pins, and nothing
    is bundled in the installer. Until it lands, screens keep
    working through OCR (and the cloud rung while signed in).
    The download runs on a background thread; the answer says
    what is downloading and how big it is, never that it is
    done before it is.
    """
    wanted = str(kind or "qwen3").strip().lower()
    if wanted not in _VISION_KINDS:
        return _error(
            "I can download the vision model ('qwen3') or the "
            "document reader ('granite') — say which one.")
    reads = _vision_reads()
    result = reads["request_vlm_download"](wanted)
    info = _VISION_KINDS[wanted]
    status = str(result.get("status") or "failed")
    if status == "ready":
        return json.dumps({
            "ok": True,
            "message": f"{info['label']} is already downloaded.",
            "kind": wanted,
            "status": status,
        })
    if status == "downloading" and result.get("started"):
        return json.dumps({
            "ok": True,
            "message": (
                f"Downloading {info['label']} in the background "
                f"({info['size']}). It resumes where it left off "
                "if it is paused, and every file is checked "
                "against its publisher signature when it lands. "
                "Screens keep working through OCR meanwhile — say "
                "'vision status' to check on it."),
            "kind": wanted,
            "status": status,
        })
    if status == "downloading":
        return json.dumps({
            "ok": True,
            "message": (f"{info['label']} is already downloading "
                        "in the background."),
            "kind": wanted,
            "status": status,
        })
    return _error(str(result.get("reason") or
                      f"the {wanted} download could not start"))


def _explore_reads():
    """The explore reads: injected, else the production ones."""
    if "explore" in _PHASE17_INJECT:
        return _PHASE17_INJECT["explore"]

    def _foreground():
        from .desktop import perception_adapter as _pa

        try:
            snapshot = _pa.observe()
        except Exception:  # noqa: BLE001 — observe degrades
            snapshot = {}
        foreground = (snapshot or {}).get("foreground_identity") or {}
        return dict(foreground) if isinstance(foreground, dict) else {}

    from .desktop import app_adapters as _aa

    return {"foreground_fn": _foreground, "explore_fn": _aa.explore_app}


def explore_app_handler(task: str = "", app: str = "") -> str:
    """Explore the app in front of me and remember how it works.

    For a brand-new app VYUK has never driven: read its controls,
    probe the ones the task needs by clicking them and verifying
    the effect, and remember the verified ones as a map — so the
    next task in the app starts from the map, not from zero. The
    map is UNPROVEN until two verified sessions use it, and its
    terms are unread. Destructive controls are never probed. The
    exploration clicks things — that is the effect this tool has,
    and the description says so. When the app is already known,
    this only reports the adapter (no re-explore)."""
    task = str(task or "").strip()
    if not task:
        return _error("Say what to do in the app — the task is what "
                      "the exploration maps for.")
    try:
        reads = _explore_reads()
    except Exception as exc:
        return _error("app exploration is unavailable on this "
                      f"install ({exc}) - nothing was clicked.")
    try:
        foreground = reads["foreground_fn"]() or {}
    except Exception as exc:  # noqa: BLE001 — no foreground: no explore
        return _error(f"could not see the foreground window ({exc})")
    if not isinstance(foreground, dict) or not foreground:
        return _error("no window is in front to explore — open the app "
                      "first, then ask again.")
    wanted = str(app or "").strip().lower()
    if wanted:
        proc = str(foreground.get("proc") or "").strip().lower()
        stem = proc[:-4] if proc.endswith(".exe") else proc
        if stem and stem != wanted:
            return _error(
                f"you asked about '{wanted}', but '{stem}' is in front "
                "— explore the app that is actually open, or switch to "
                f"'{wanted}' first.")
    try:
        result = reads["explore_fn"](foreground, task)
    except Exception as exc:  # noqa: BLE001 — exploration never breaks a turn
        return _error(f"exploration failed ({exc})")
    if not isinstance(result, dict):
        return _error("exploration returned no map")
    announcement = str(result.get("announcement") or "")
    if result.get("ok"):
        message = announcement or (
            f"Mapped {result.get('app_id') or 'the app'}: "
            f"{len(result.get('vocabulary') or [])} verified controls.")
    else:
        message = (announcement
                   or str(result.get("reason") or "exploration failed"))
    return json.dumps({
        "ok": bool(result.get("ok")),
        "message": message,
        "mode": result.get("mode"),
        "adapter_id": result.get("adapter_id"),
        "app_id": result.get("app_id"),
        "vocabulary": result.get("vocabulary") or [],
        "verified_sessions": result.get("verified_sessions") or 0,
        "graduated": bool(result.get("graduated")),
        "probes": result.get("probes") or [],
    })


def _offline_race_reads():
    """The race reads: injected, else the production ones.

    Production has NO engines to offer — there is no headless
    generate seam anywhere in the tree: the local model only
    runs inside a live voice session (LocalLiveSession._llama_chat)
    and the cloud brain is a Live session, not a prompt→text
    call. So production reports availability (which model files
    are on disk, whether Google is signed in) and runs the
    battery with no engines: every row honestly NO-DATA, with
    the reason named per engine. Real engines arrive by
    injection — the field-check runner passes the live session's
    callables (and live=True) through _PHASE17_INJECT, the same
    discipline as the bake-off's real=True registration."""
    if "offline_race" in _PHASE17_INJECT:
        return _PHASE17_INJECT["offline_race"]
    availability = {}
    try:
        from .voice import local_assets_model as _lam

        for tier, engine in (
                ("lite", "local-lite-1.7b"),
                ("balanced", "local-balanced-4b"),
                ("quality", "local-quality-8b")):
            info = _lam.MODEL_TIERS.get(tier) or {}
            path = _lam.MODELS_DIR / str(info.get("file") or "")
            availability[engine] = (
                "downloaded" if path.exists()
                else f"model file {info.get('file')} not downloaded")
    except Exception as exc:  # noqa: BLE001 — availability is advisory
        availability["local"] = f"could not check model files ({exc})"
    try:
        from .gemini_oauth import is_signed_in as _signed_in

        availability["cloud-gemini"] = (
            "signed in" if _signed_in()
            else "not signed in with Google")
    except Exception as exc:  # noqa: BLE001 — availability is advisory
        availability["cloud-gemini"] = f"could not check sign-in ({exc})"
    return {"engines": {}, "live": False, "availability": availability}


_OFFLINE_RACE_ENGINES = (
    "local-lite-1.7b", "local-balanced-4b",
    "local-quality-8b", "cloud-gemini",
)


def offline_brain_race_handler(runs_per_task: int = 3) -> str:
    """Report what the offline-brain race can and cannot do (17.4,
    re-scoped by owner decision D-79).

    A race is NOT possible from this tool in production: there
    is no headless generate seam anywhere in the tree — the
    local models only run inside a live voice session and the
    cloud brain is a Live session, not a prompt→text call. So
    this tool reports availability only (which model files are
    on disk, whether Google is signed in) and says plainly no
    race ran. The race itself runs only when a live session
    injects its engines (the field-check runner does exactly
    that through _PHASE17_INJECT): then the same fixed battery
    of VYUK turns runs on each brain, `runs_per_task` runs
    each, recording outcome, turn time and tool-call validity
    per task class. Where no engine is available the row is
    honestly NO-DATA with the reason, never an invented
    number. The answer is the §4e table in words: per task
    class, what each brain did and how long it took.
    """
    try:
        runs = int(runs_per_task)
    except (TypeError, ValueError):
        runs = 3
    runs = max(1, min(runs, 5))
    reads = _offline_race_reads()
    engines = reads.get("engines") or {}
    live = bool(reads.get("live"))
    availability = reads.get("availability") or {}
    from .think_bakeoff import run_vyuk_turns_battery

    result = run_vyuk_turns_battery(
        engines, runs_per_task=runs, live=live)
    table = result.get("table") or {}
    lines = []
    if result.get("verdict") == "NO-DATA":
        lines.append(
            "No race is possible from this tool — the local brains "
            "run only inside a live voice session and there is no "
            "headless generate seam, so nothing was measured and "
            "every row below is NO-DATA, honestly. This tool "
            "reports availability only; the race itself runs only "
            "when a live session supplies its engines.")
        for engine in _OFFLINE_RACE_ENGINES:
            reason = availability.get(engine, "no engine supplied")
            lines.append(f"  • {engine}: {reason}.")
    else:
        lines.append(
            f"Race complete ({runs} run(s) per task, "
            f"engines: {', '.join(result.get('engines_supplied') or []) or 'none'}).")
        for task_class, row in table.items():
            cells = []
            for engine in _OFFLINE_RACE_ENGINES:
                cell = row.get(engine) or {}
                if cell.get("no_data"):
                    cells.append(f"{engine}: NO-DATA")
                    continue
                cells.append(
                    f"{engine}: {cell.get('correct', 0)} correct, "
                    f"{cell.get('degraded', 0)} degraded, "
                    f"{cell.get('failed', 0)} failed, "
                    f"{cell.get('human_verdict', 0)} judged by you"
                    + (f", p50 {cell.get('p50_s')}s"
                       if cell.get("p50_s") is not None else ""))
            lines.append(f"  • {task_class}: " + "; ".join(cells))
    return json.dumps({
        "ok": True,
        "message": "\n".join(lines),
        "verdict": result.get("verdict"),
        "tasks_version": result.get("tasks_version"),
        "runs_per_task": runs,
        "engines_supplied": result.get("engines_supplied") or [],
        "availability": availability,
        "table": table,
    })


def turn_timings_handler() -> str:
    """Report the last voice turn's per-stage timings (17.5 P6):
    planner / dispatch / TTS, each with its offset from the turn
    start and its duration, plus the turn total and any re-read
    violations recorded in that turn. Read-only. When no turn
    has been timed yet the answer says so honestly — it never
    invents a turn. The numbers are Linux numbers here; the
    field check replaces them with the owner's PC p50/p95."""
    try:
        from .brain import turn_machine_state as _tms

        summary = _tms.summarize_turn_timings()
        violations = _tms.re_read_violations()
    except Exception:  # noqa: BLE001 — the tool never breaks
        summary, violations = {}, []
    if not summary:
        return ("No voice turn has been timed yet — ask me to do "
                "something first, then ask again and I will tell "
                "you how long each stage of that turn took.")
    lines = ["Last voice turn (turn %s): %s ms in total."
             % (summary.get("turn_id"), summary.get("turn_ms"))]
    for stage in summary.get("stages") or []:
        lines.append("  • %s: %s ms (started %s ms in)"
                     % (stage.get("stage"), stage.get("duration_ms"),
                        stage.get("offset_ms")))
    if violations:
        lines.append(
            "Re-read violations: %d (the same screen was collected "
            "twice in one turn — see the turn log for which turn)."
            % len(violations))
    else:
        lines.append("Re-read violations: none.")
    return "\n".join(lines)


def _taste_reads():
    """The taste reads: injected, else the production ones.

    Keys: "playbook" (a PlaybookStore), "ask_fn"
    (question, option -> True/False/None — the confirm-gate
    ask; None is "could not ask"), "preferences" (an explicit
    preference list, for callers that already loaded one).
    Production asks through confirm_gate.request_confirmation
    (the D3 ask-by-voice shape: the gate answers yes/no, so
    the question proposes the default option and names the
    others) and reads preferences through learning.
    """
    if "taste" in _PHASE17_INJECT:
        return _PHASE17_INJECT["taste"]

    def _playbook():
        try:
            from .memory.playbook_store import load_playbook

            _notes, book = load_playbook()
            return book
        except Exception:  # noqa: BLE001 — no playbook, no steer
            return None

    def _ask(question, option):
        try:
            from . import confirm_gate as _gate

            if not _gate.has_handler():
                return None
            return bool(_gate.request_confirmation(
                "ask_preference",
                {"question": question, "option": option}))
        except Exception:  # noqa: BLE001 — a broken ask denies
            return False

    return {"playbook_fn": _playbook, "ask_fn": _ask,
            "preferences": None}


def ask_preference_handler(task: str = "", options="",
                           default: str = "") -> str:
    """Ask which of two (or more) equally valid options the
    owner prefers — and record the answer, once.

    The D3 ask-instead-of-guess: when there is no single right
    answer and the choice is irreversible or defines the
    outcome, VYUK asks by voice through the confirm gate
    instead of silently picking one. The gate answers yes/no,
    so the question proposes the default option and names the
    others ("There's no single right answer for morning notes
    — Word or Notepad would both work. Use Word?"). A yes
    records the preference fact in the same step; the next
    identical request applies it without asking (after the
    verified run that used it — the 2-transfer bar). A no
    declines the proposal for this run only and records
    nothing. When the question resolves a surfaced conflict
    (two opposite preferences for the same task), the answer
    drops the losing preference. A preference naming a
    deletion, a CAPTCHA, or skipping verification is refused
    at record time. When a trusted preference already covers
    the task, this asks nothing — it applies it and says so.
    When the choice is reversible it takes the announced
    default instead of asking. At most one question per turn."""
    from .brain import task_learning as _tl
    from .memory import learning as _learn

    task = str(task or "").strip()
    if not task:
        return _error("Say what the choice is for — the task the "
                      "preference covers.")
    if isinstance(options, str):
        parsed = [o.strip() for o in options.split(",")]
    elif isinstance(options, (list, tuple)):
        parsed = [str(o or "").strip() for o in options]
    else:
        parsed = []
    parsed = [o for o in parsed if o]
    if len(parsed) < 2:
        return _error("Give at least two options to choose between "
                      "— say them separated by commas.")
    reads = _taste_reads()
    try:
        book = reads["playbook_fn"]()
    except Exception:  # noqa: BLE001 — no playbook, no steer
        book = None
    preferences = reads.get("preferences")
    ask_fn = reads.get("ask_fn")
    decision = _tl.decide_taste_choice(
        task, parsed, default=str(default or "").strip(),
        reversible=False, playbook=book, ask_fn=ask_fn,
        preferences=preferences)
    kind = decision.get("decision")
    if kind == "error":
        return _error(str(decision.get("reason") or
                          "the preference question could not be asked"))
    resolved = ""
    if kind == "asked" and decision.get("recorded"):
        # The answer may resolve a surfaced conflict: an
        # existing preference for the same task naming the
        # opposite choice is the loser, and the owner's answer
        # strikes it (the 10e strike rule).
        try:
            prefs = preferences if preferences is not None else \
                _learn.get_preferences(playbook=book)
            choice = str(decision.get("choice") or "")
            others = [o for o in parsed if o != choice]
            loser = None
            for pref in prefs:
                if str(pref.get("task", "") or "").strip().lower() \
                        != task.lower():
                    continue
                if str(pref.get("preferred", "") or "") in others \
                        and str(pref.get("rejected", "") or "") == choice:
                    loser = pref
                    break
            if loser is not None:
                prefs_now = _learn.get_preferences()
                winner = next(
                    (p for p in prefs_now
                     if str(p.get("preferred", "") or "") == choice
                     and str(p.get("task", "") or "")
                     .strip().lower() == task.lower()),
                    None)
                if winner is not None:
                    outcome = _learn.resolve_preference_conflict(
                        winner["key"], loser["key"])
                    if outcome.get("resolved"):
                        resolved = (
                            f" That also settles it — the old "
                            f"preference for {loser['preferred']} "
                            f"is dropped.")
        except Exception:  # noqa: BLE001 — resolution is best
            resolved = ""  # effort; the answer still stands
    if kind == "ask_needed":
        return json.dumps({
            "ok": False,
            "message": ("I couldn't ask that — "
                        + str(decision.get("reason") or
                              "no confirmation handler is available")
                        + ". The question was: "
                        + str(decision.get("question") or "")),
            "decision": kind,
            "choice": None,
            "recorded": False,
            "question": decision.get("question") or "",
        })
    message = str(decision.get("announcement") or "") + resolved
    if kind == "asked" and not decision.get("recorded"):
        message = (message or "Noted.") + (
            " (The preference could not be recorded: "
            + str(decision.get("reason") or "no reason given") + ")")
    return json.dumps({
        "ok": True,
        "message": message or "Noted.",
        "decision": kind,
        "choice": decision.get("choice"),
        "recorded": bool(decision.get("recorded")),
        "question": decision.get("question") or "",
    })


def forget_preference_handler(task: str = "") -> str:
    """Forget the preference covering a task, by voice (W-78).

    The user names the task the preference covers — "how I
    like my morning notes" — and the preference that covers
    it is deleted from the learned facts (store row and file
    copy, with its evidence marker), claimed only after a
    re-read confirms it is gone. A task with no covering
    preference says so plainly instead of failing. T2:
    forgetting deletes, so it asks first.
    """
    from .memory import learning as _learn

    task = str(task or "").strip()
    if not task:
        return _error("Say which preference to forget — the "
                      "task it covers, e.g. 'how I like my "
                      "morning notes'.")
    pref = _learn.preference_for_task(task)
    if pref is None:
        return json.dumps({
            "ok": True,
            "message": (f"No preference recorded for '{task}' — "
                        "nothing to forget."),
            "forgotten": False,
        })
    display = str(pref.get("display") or task)
    result = _learn.forget_preference(pref.get("id"))
    if not result.get("forgotten"):
        return json.dumps({
            "ok": False,
            "message": (f"I couldn't forget it — "
                        f"{result.get('reason', 'unknown reason')}."),
            "forgotten": False,
        })
    return json.dumps({
        "ok": True,
        "message": f"Forgotten — {display}.",
        "forgotten": True,
    })


def preference_status_handler() -> str:
    """Report the taste VYUK has recorded: every preference
    fact with its evidence count, whether it is trusted
    (applied without asking), whether it is stale (past its
    re-verification date), and the proven lessons it steers —
    plus any conflicts to resolve, with the question to ask.
    Read-only; it changes nothing. A preference is forgotten
    from the Memory page (every learned fact has a Forget
    control there) — this tool only reports what forgetting
    would remove."""
    from .memory import learning as _learn

    reads = _taste_reads()
    try:
        book = reads["playbook_fn"]()
    except Exception:  # noqa: BLE001 — no playbook, no steer list
        book = None
    preferences = reads.get("preferences")
    prefs = preferences if preferences is not None else \
        _learn.get_preferences(playbook=book)
    conflicts = _learn.find_preference_conflicts(
        prefs, playbook=book)
    if not prefs:
        return json.dumps({
            "ok": True,
            "message": ("No preferences recorded yet — nothing has "
                        "been stated, corrected, or answered. The "
                        "first time you correct me or answer a "
                        "'which do you prefer?' question, it lands "
                        "here."),
            "preferences": [],
            "conflicts": [],
        })
    lines = []
    for pref in prefs:
        state = "trusted" if pref.get("trusted") else \
            ("stale — needs re-checking" if pref.get("stale") else
             "recorded, not yet trusted")
        evidence = pref.get("evidence", 1)
        line = (f"  • {pref.get('display')} — evidence "
                f"{evidence}, {state}")
        steers = pref.get("lessons_it_steers") or []
        if steers:
            line += f"; steers {', '.join(steers)}"
        if pref.get("conflicts"):
            line += ("; conflicts with "
                     + ", ".join(pref["conflicts"]))
        lines.append(line)
    if conflicts:
        lines.append("Conflicts to resolve:")
        for conflict in conflicts:
            lines.append("  • " + str(conflict.get("question", "")))
    else:
        lines.append("No conflicts — nothing needs resolving.")
    lines.append("To forget a preference, use the Memory page "
                 "(every learned fact has a Forget control).")
    return json.dumps({
        "ok": True,
        "message": "Preferences recorded:\n" + "\n".join(lines),
        "preferences": prefs,
        "conflicts": conflicts,
    })


def register_all(registry) -> None:
    """Register the Phase 17 tools built so far
    (17.1 + 17.2 + 17.3 + 17.4 + 17.5)."""
    registry.register(
        name="vision_status",
        description="Check whether screen understanding is ready: is the on-device vision model (Qwen3-VL-2B) downloaded, is the document reader (Granite-Docling-258M) downloaded, and is a download running. Read-only. If nothing is downloaded, screens are still read with OCR — this only reports what is available.",
        parameters={"type": "object", "properties": {},
                    "required": []},
        handler=vision_status_handler,
    )
    registry.register(
        name="vision_download",
        description="Download the on-device vision model so VYUK can understand what is on screen (charts, photos, handwriting) without sending screenshots anywhere. The download is about 1.45 GB, once, in the background — it resumes if paused and every file is checked against its publisher signature. Say kind 'granite' instead (about 1.18 GiB, once) for the document reader, which reads scanned pages. Until the download lands, screens keep working through OCR.",
        parameters={
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["qwen3", "granite"],
                    "description": "Which to download: 'qwen3' (the vision model, default) or 'granite' (the document reader)",
                },
            },
            "required": [],
        },
        handler=vision_download_handler,
    )
    registry.register(
        name="explore_app",
        description="Explore the app in front of me that VYUK has never driven, and remember how it works: read its controls, click the ones your task needs to verify they do what they say, and save the verified ones as a map for next time. The map is unproven until it has been used in two verified sessions, and destructive controls (delete, close, remove) are never clicked during exploration. Say the task, e.g. 'open a new document and type hello'. If the app is already known, this just reports its adapter instead of re-exploring.",
        parameters={
            "type": "object",
            "properties": {
                "task": {
                    "type": "string",
                    "description": "What to do in the app — the task the exploration maps for (required)",
                },
                "app": {
                    "type": "string",
                    "description": "The app to explore (optional — the app in front is used when this is empty; when given it must match the app in front)",
                },
            },
            "required": ["task"],
        },
        handler=explore_app_handler,
    )
    registry.register(
        name="offline_brain_race",
        description="Report what the offline-brain race can and cannot do (owner decision D-79: re-scoped to an honest availability report). No race is possible from this tool in production: the local brains (1.7B, 4B, 8B) run only inside a live voice session and there is no headless generate seam, so this tool reports availability only — which model files are on disk and whether Google is signed in — and says plainly no race ran. The race itself runs only when a live session supplies its engines: then the same fixed battery of everyday VYUK turns runs on each brain, several runs each, recording what each got right and how long it took. Where a brain is not available its rows are honestly NO-DATA, never invented. This takes a while with real models, so it asks first.",
        parameters={
            "type": "object",
            "properties": {
                "runs_per_task": {
                    "type": "integer",
                    "description": "How many runs of each task per brain (default 3, at most 5)",
                },
            },
            "required": [],
        },
        handler=offline_brain_race_handler,
    )
    registry.register(
        name="turn_timings",
        description="Report how long the last voice turn took, stage by stage: the planner (thinking), the dispatch (running tools), and the speaking, each with its time, plus the turn total and whether any screen was read twice in one turn. Read-only. If no turn has been timed yet, it says so.",
        parameters={"type": "object", "properties": {},
                    "required": []},
        handler=turn_timings_handler,
    )
    registry.register(
        name="ask_preference",
        description="Ask which of two or more equally valid options the owner prefers, when there is no single right answer and the choice is irreversible or defines the outcome — say the task and the options separated by commas, e.g. task 'morning notes', options 'Word, Notepad'. The question proposes the default option and names the others; a yes records the preference so the next identical request applies it without asking, a no declines the proposal for this run only and records nothing. When a trusted preference already covers the task it asks nothing and applies it. When the answer settles a conflict between two opposite preferences, the losing one is dropped. A preference naming a deletion, a CAPTCHA, or skipping verification is refused. The question itself is the confirmation — no separate 'run this tool?' prompt precedes it.",
        parameters={
            "type": "object",
            "properties": {
                "task": {
                    "type": "string",
                    "description": "What the choice is for — the task the preference covers (required)",
                },
                "options": {
                    "type": "string",
                    "description": "The options to choose between, separated by commas — at least two (required)",
                },
                "default": {
                    "type": "string",
                    "description": "The proposed option (optional — the first option when empty)",
                },
            },
            "required": ["task", "options"],
        },
        handler=ask_preference_handler,
    )
    registry.register(
        name="preference_status",
        description="Report the taste VYUK has recorded: every preference fact with its evidence count, whether it is trusted (applied without asking), whether it is stale (past its re-verification date), and the proven lessons each one steers — plus any conflicts between preferences, or between a preference and a lesson, with the question to resolve them. Read-only. To forget a preference, say 'forget how I like ...' (the forget_preference tool).",
        parameters={"type": "object", "properties": {},
                    "required": []},
        handler=preference_status_handler,
    )
    registry.register(
        name="forget_preference",
        description="Forget the preference covering a task, by voice — say the task it covers, e.g. 'forget how I like my morning notes'. The preference is deleted from the learned facts (store row and file copy, with its evidence marker), claimed only after a re-read confirms it is gone. A task with no covering preference says so plainly. This deletes, so it asks first.",
        parameters={"type": "object",
                    "properties": {
                        "task": {
                            "type": "string",
                            "description": "The task the preference covers, e.g. 'how I like my morning notes' (required)",
                        },
                    },
                    "required": ["task"]},
        handler=forget_preference_handler,
    )
