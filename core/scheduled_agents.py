"""GAPS-8 (BLOCKS #7, 2026-11-13): scheduled agents — the agent layer
over the existing APScheduler engine, plus the morning digest.

THE GAP (proved first, on the backup — gap_scheduled_agents.py):
core/desktop/job_scheduler.py is a real APScheduler wrapper
(1,393 lines: cron/interval/one-shot, per-job timezone, per-job
misfire grace, coalesce, naive-time refusal, SQLite job store) with
ZERO production callers — the only production touch is the
boot_sequence health beat calling engine_status() (read-only), so no
persisted job can ever fire. There is no OperatorManifest /
OperativeAgent and no morning digest anywhere in the tree.

WHAT THIS MODULE ADDS (own stdlib code — nothing adopted):
* OperatorManifest — a plain-data manifest that declares, per
  scheduled job, exactly what it may do (which funnel tools, which
  data it may read, which side effects it may perform). The manifest
  is ENFORCED, not advisory: a job that tries a funnel tool outside
  its manifest is refused, the run stops, and the refusal is
  recorded — OpenJarvis's OperatorManifest declares
  required_capabilities but NEVER enforces them; this one does.
* OperativeAgent — runs a scheduled job through the funnel, under
  its manifest, with the run recorded in the hash-chained ledger.
  A job with no manifest cannot run (fail-closed). The agent never
  injects confirm=True and never bypasses the funnel's own confirm
  gate — a gated tool the funnel refuses is a refused step, recorded
  honestly, and the run stops.
* The morning digest — the first scheduled agent: collect the last
  24h (activity log + upcoming calendar) -> short LLM summary
  (<=200 words, self-evaluated, regenerated once if weak) -> speak
  it via the funnel's read-aloud tool (speak_text, SAPI) -> store
  the digest. Default schedule 7am in the user's timezone
  (Asia/Kolkata — NOT OpenJarvis's America/Los_Angeles default).
  Asia/Kolkata is the canonical IANA name for the user's timezone
  (IST); Asia/Calcutta is the same zone's old name, but it is not
  in this system's tzdata, so the canonical name is used — it
  resolves on both interpreters.
  The digest job is created ONLY by the user's explicit setup
  (scheduled_agents setup_digest, confirm-gated) — never
  auto-enabled at install.
* The tool `scheduled_agents` (list / status / setup_digest /
  cancel / run_now / digest / save_routine / run_routine /
  create_away_job / away_report) — the user-facing surface.
* RET-2 (2026-11-15): named saved routines — two new actions on
  this tool, save_routine (confirm-gated) and run_routine (free
  dispatch). A save confirms the routine's SHAPE (name, schedule,
  the full step list with args, redacted) — never a blanket
  pre-approval of future runs. A run re-validates every step
  against the live registry, builds a transient manifest whose
  allowed_tools is exactly the routine's steps, runs it through
  run_job (the OperativeAgent path — every gated step still asks
  at run time), reports per-step outcomes, and deletes the
  manifest. Args are frozen literals at save; a step whose tool
  vanished since save refuses the whole run before anything runs.
* Phase 15 fix-up (15.1, 2026-12-05): two more actions on this
  tool, create_away_job (confirm-gated) and away_report (free
  read). create_away_job is the voice path for "work while I'm
  away": it creates the ledger task + manifest together via
  create_away_job, with no pre-approvals (a gated/irreversible
  step without one pauses with needs_you instead of running).
  The creation confirmation shows the FULL step list, like a
  save. away_report reads back the saved completion report —
  the latest one, or one job's — as the speech generated FROM
  the saved record, so the spoken report and the file agree.

GATING (stated plainly):
* setup_digest / cancel / run_now / save_routine / create_away_job are
  confirm-gated (they create, remove, immediately run, save, or
  schedule-unattended a persisted job/routine). The args-aware branch in
  core/funnel/tools_gate.py gates only those five actions;
  list / status / digest / away_report / missed are free reads, and run_routine is free
  dispatch — the run itself asks nothing, but every gated STEP
  still asks at run time through the funnel.
* A digest run speaks under the manifest the user approved at
  setup — no per-run popup (a popup at 7am with no one there would
  fail closed and the digest would never speak). The setup
  confirmation IS the approval, recorded in the manifest.
* The digest itself takes no effectful action beyond reading and
  speaking: it reads the activity log + upcoming calendar, speaks
  the summary, stores the digest record. Any effectful step it ever
  wanted would need its own manifest entry and confirm gate.
* The engine starts lazily on the first schedule (job_scheduler's
  own rule) and via ensure_engine_running(), the app-startup hook:
  call it once at startup so persisted jobs fire after a restart.
  GAPS-26 (S-V1/S-V2): that call is now wired into the GUI boot
  path (_start_background_services in gui/window_services_trust.py),
  so a persisted job fires after a restart — before this, the
  engine never started at boot and a persisted job could only
  fire if something scheduled anew.
* GAPS-26 (S-V6): the tool's list/status are the ONE listing for
  all three schedulers — agent jobs (job_id), ProactiveScheduler
  reminders (label) and scheduled routines (name), each entry
  tagged with its source and address — and status reports misfires
  in detail (missed_jobs from the engine's persisted missed log
  plus missed_reminders from get_missed_events, which had no
  production consumer before this), not just a count.

BOUNDARIES (stated, not smoothed over):
* The engine is NOT rebuilt — job_scheduler.py is used as-is
  (per-job timezone, misfire grace, coalescing, DST, SQLite store).
* The manifest enforces funnel-tool calls at runtime. Direct reads
  (activity log, calendar) are declared in allowed_data and the
  digest module reads exactly those two sources — enforcement there
  is declarative + code-reviewed, stated here, not pretended as
  runtime-enforced.
* The digest speaks via speak_text (SAPI) because that is the
  funnel tool that actually plays audio with a verified Outcome.
  Kokoro renders audio but does not play it; the digest's speak
  step is the playing step, so it uses the tool that plays.
* No real scheduled run has ever fired on the user's Windows
  machine — the lab proves the layer; the field leg is owed.
"""

import datetime
import json
import os
import re
import tempfile
import time
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

from . import audit_chain as _ledger
from . import store_base
from .plain_errors import plain_error_text

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

HANDLER_NAME = "operative_agent"
DIGEST_JOB_ID = "morning_digest"
DIGEST_JOB_NAME = "Morning digest"
DIGEST_TIMEZONE = "Asia/Kolkata"

# Wave 4f (W-40): the folder-watch poll job — hourly, speaks
# new arrivals in the watched folders. The voice tool arms a
# folder (FolderWatchService) and ensures this job; the job
# drains the service and speaks only when something arrived.
FOLDER_WATCH_JOB_ID = "folder_watch_poll"
FOLDER_WATCH_JOB_NAME = "Folder watch poll"
FOLDER_WATCH_TIMEZONE = DIGEST_TIMEZONE
DIGEST_HOUR = 7
DIGEST_MINUTE = 0
DIGEST_MISFIRE_GRACE_SECONDS = 3600  # 1h: a 7am digest missed by more is reported, not run late
DIGEST_WORD_CAP = 200
DIGEST_REGEN_WORD_CAP = 150
DIGEST_MIN_COVERAGE = 0.5
DIGEST_WINDOW_HOURS = 24
DIGEST_CALENDAR_LIMIT = 20
DIGEST_ACTIVITY_KEEP = 20

_MANIFESTS_FILE_NAME = "scheduled_agents_manifests.json"
_DIGESTS_FILE_NAME = "digests.jsonl"
_ACTIVITY_FILE_NAME = "activity.log"

# The scheduler store root: config.DATA_DIR on a frozen build
# (~/Library/Application Support/VYUK/data on macOS), the tree
# data/ dir in dev. The name stays _DATA_DIR — tests monkeypatch
# it directly (tests/test_phase14_briefing.py).
try:
    from .config import DATA_DIR as _DATA_DIR
except Exception:  # noqa: BLE001 — config import must not break the scheduler
    _DATA_DIR = Path(__file__).resolve().parent.parent / "data"

# The manifest vocabularies. A manifest may only name data sources and
# side effects from these sets — an unknown entry is refused at
# creation, so a manifest can never silently claim a power it does
# not have. allowed_tools is checked against the live registry
# instead (a tool that does not exist cannot be allowed).
_KNOWN_DATA_SOURCES = frozenset({
    "activity_log",       # data/activity.log, last 24h
    "calendar_upcoming",  # google_services.next_events, next 24h
    "digest_store",       # data/digests.jsonl (read the last digest)
    "job_store",          # the scheduler's own job list (list/status)
    "reminders",          # RET-1: the scheduler's reminders (nudge counts only)
    "routines",           # RET-1: data/routines.json (nudge counts only)
    "email",              # Phase 14 (14d): 14a triage, counts + needs-reply senders only
    "away_report_store",  # Phase 15 (15.1): the away-job report files
    "folder_watch",       # Wave 4f (W-40): the folder-watch service's armed folders + settled arrivals (drain only)
})
_KNOWN_SIDE_EFFECTS = frozenset({
    "speak_digest",  # speak the digest text aloud (speak_text)
    "store_digest",  # append the digest record to digests.jsonl
    "run_tool",      # run a funnel tool (steps jobs only)
    "speak_nudge",   # RET-1: speak the daily nudge aloud (speak_text)
    "store_nudge",   # RET-1: record the nudge outcome in daily_count.json
    "store_away_report",  # Phase 15 (15.1): write the away-job report file
    "speak_folder_watch",  # Wave 4f (W-40): speak new folder arrivals aloud (speak_text)
    "store_folder_watch",  # Wave 4f (W-40): record the poll outcome in the run ledger
})

_ACTIONS = ("list", "status", "setup_digest", "cancel", "run_now",
            "digest", "save_routine", "run_routine",
            "create_away_job", "away_report", "missed", "nudge")
_GATED_ACTIONS = frozenset({"setup_digest", "cancel", "run_now"})

# Words too common to prove a summary mentioned an item (same
# stopword discipline as the focus-day file scan).
_TITLE_STOPWORDS = frozenset({
    "meeting", "call", "sync", "weekly", "daily", "standup",
    "review", "discussion", "session", "intro", "introduction",
    "with", "about", "from", "team", "project", "update",
})

_TOOL_DESCRIPTION = (
    "Scheduled agents: manage VYUK's scheduled jobs and the morning "
    "digest. list/status/digest/away_report/missed are reads. setup_digest creates the "
    "morning-digest job (7am, Asia/Kolkata) — confirm-gated, and only "
    "on your explicit setup, never auto-enabled. cancel removes a "
    "scheduled job; run_now runs one immediately under its manifest. "
    "save_routine saves a named routine (ordered tool calls, frozen "
    "args, optional schedule) — confirm-gated, and the confirmation "
    "shows the full step list; run_routine re-runs one by name "
    "through the same manifest path, each gated step still asking "
    "at run time. create_away_job starts a job that works while you "
    "are away (ledger task + manifest, created together) — "
    "confirm-gated, and the confirmation shows the full step list; "
    "a gated step without a pre-approval pauses instead of running. "
    "away_report reads back a finished away job's report — the "
    "latest one, or one job's — as the speech from the saved record. "
    "missed reads the engine's persisted missed log and speaks each "
    "missed job as its own missed-job report (built by "
    "away_missed_report and saved into the away-reports store, so "
    "the startup offer and away_report can read it back) — 'What "
    "did I miss?' is answered with the reports, never raw rows. "
    "nudge enrols the daily nudge ('remind me to stretch every "
    "day') — confirm-gated, at the stored time or 7am; when "
    "already enrolled it reports the enrolment instead of "
    "re-enrolling. "
    "Every job runs under an OperatorManifest that declares exactly "
    "what it may do; a job that tries anything outside its manifest "
    "is refused, not run."
)


# ---------------------------------------------------------------------------
# Store paths (overridable seams — tests assign these, like
# social_send.state_path; production uses data/ under the tree root)
# ---------------------------------------------------------------------------

def manifests_path():
    """Path of the manifests store (job_id -> manifest dict)."""
    return _DATA_DIR / _MANIFESTS_FILE_NAME


def digests_path():
    """Path of the digests store (one JSON object per line)."""
    return _DATA_DIR / _DIGESTS_FILE_NAME


def activity_path():
    """Path of the activity log the digest reads."""
    return _DATA_DIR / _ACTIVITY_FILE_NAME


# ---------------------------------------------------------------------------
# OperatorManifest
# ---------------------------------------------------------------------------

def validate_manifest(manifest, known_tools=None):
    """Validate a manifest dict. Returns (ok, reason).

    known_tools is the set of registered tool names; when None it is
    built from the live registry (lazy import — the registry builds
    every tool, so callers that already have it pass it in).
    """
    if not isinstance(manifest, dict):
        return False, "manifest must be a dict"
    job_id = manifest.get("job_id")
    if not isinstance(job_id, str) or not job_id.strip():
        return False, "manifest job_id must be a non-empty string"
    name = manifest.get("name")
    if not isinstance(name, str) or not name.strip():
        return False, "manifest name must be a non-empty string"
    allowed_tools = manifest.get("allowed_tools")
    if not isinstance(allowed_tools, list) or not all(
            isinstance(t, str) for t in allowed_tools):
        return False, "manifest allowed_tools must be a list of strings"
    if known_tools is None:
        try:
            from .funnel.tools_registry import tools as _tools
            known_tools = {d["name"] for d in _tools.get_declarations()}
        except Exception as exc:  # noqa: BLE001 — no registry, no trust
            return False, "cannot verify allowed_tools: registry unavailable (%s)" % exc
    unknown = [t for t in allowed_tools if t not in known_tools]
    if unknown:
        return False, "manifest allows unregistered tools: %s" % ", ".join(sorted(unknown))
    allowed_data = manifest.get("allowed_data")
    if not isinstance(allowed_data, list) or not all(
            isinstance(d, str) for d in allowed_data):
        return False, "manifest allowed_data must be a list of strings"
    unknown_data = [d for d in allowed_data if d not in _KNOWN_DATA_SOURCES]
    if unknown_data:
        return False, "manifest allows unknown data sources: %s" % ", ".join(sorted(unknown_data))
    side_effects = manifest.get("side_effects")
    if not isinstance(side_effects, list) or not all(
            isinstance(s, str) for s in side_effects):
        return False, "manifest side_effects must be a list of strings"
    unknown_fx = [s for s in side_effects if s not in _KNOWN_SIDE_EFFECTS]
    if unknown_fx:
        return False, "manifest allows unknown side effects: %s" % ", ".join(sorted(unknown_fx))
    if not isinstance(manifest.get("confirm_required", False), bool):
        return False, "manifest confirm_required must be a bool"
    payload = manifest.get("payload")
    if payload is not None:
        if not isinstance(payload, dict):
            return False, "manifest payload must be a dict"
        kind = payload.get("kind")
        if kind not in ("digest", "steps", "daily_nudge", "away"):
            return False, ("manifest payload kind must be 'digest', "
                           "'steps', 'daily_nudge' or 'away'")
        if kind == "away":
            # Phase 15 (15.1) D1: an away job is a ledger task + a
            # manifest, created together. The manifest must name
            # the ledger task it belongs to, or it is not an away
            # job — a manifest without a ledger task is refused.
            if not isinstance(payload.get("ledger_task_id"), str) or not payload.get("ledger_task_id", "").strip():
                return False, ("manifest payload for an away job must "
                               "name its ledger_task_id")
            max_dur = payload.get("max_duration_s")
            if not isinstance(max_dur, (int, float)) or isinstance(max_dur, bool) or max_dur <= 0:
                return False, ("manifest payload for an away job must "
                               "carry a positive max_duration_s")
            pre = payload.get("pre_approved")
            if not isinstance(pre, list) or not all(isinstance(i, int) and i >= 0 for i in pre):
                return False, ("manifest payload for an away job must "
                               "carry pre_approved as a list of step indexes")
            targets = payload.get("targets")
            if targets is not None and (not isinstance(targets, list) or not all(isinstance(t, str) for t in targets)):
                return False, ("manifest payload targets must be a list "
                               "of strings")
            queued = payload.get("queued_after")
            if queued is not None and (not isinstance(queued, str) or not queued.strip()):
                return False, ("manifest payload queued_after must be a "
                               "job id string")
        if kind in ("steps", "away"):
            steps = payload.get("steps")
            if not isinstance(steps, list) or not steps:
                return False, "manifest payload steps must be a non-empty list"
            for step in steps:
                if not isinstance(step, dict) or not isinstance(
                        step.get("tool"), str):
                    return False, "manifest payload step must be a dict with a tool name"
                if not isinstance(step.get("args", {}), dict):
                    return False, "manifest payload step args must be a dict"
                if step["tool"] not in allowed_tools:
                    return False, ("manifest payload step tool %r is not in "
                                   "allowed_tools" % step["tool"])
    return True, ""


def create_manifest(job_id, name, allowed_tools, allowed_data,
                    side_effects, confirm_required=True, payload=None):
    """Build a manifest dict (validated by the caller on store).
    `payload` is the exact payload the job fires with (the scheduler
    job carries the same dict) — it is what run_now replays, so a
    job's run can be reproduced without reaching into the
    scheduler's pickled job state."""
    manifest = {
        "job_id": job_id,
        "name": name,
        "allowed_tools": list(allowed_tools),
        "allowed_data": list(allowed_data),
        "side_effects": list(side_effects),
        "confirm_required": bool(confirm_required),
        "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "created_by": "scheduled_agents",
    }
    if payload is not None:
        manifest["payload"] = payload
    return manifest


def digest_manifest():
    """The morning digest's manifest: it may read the activity log,
    the upcoming calendar, the stored digest, and the email triage
    (14d — counts + needs-reply senders only), speak the digest,
    and store the digest record — and call exactly one funnel tool
    (speak_text). Anything else is outside it and is refused."""
    return create_manifest(
        DIGEST_JOB_ID, DIGEST_JOB_NAME,
        allowed_tools=["speak_text"],
        allowed_data=["activity_log", "calendar_upcoming", "digest_store",
                      "email"],
        side_effects=["speak_digest", "store_digest"],
        confirm_required=True,
        payload={"job_id": DIGEST_JOB_ID, "kind": "digest"},
    )


def folder_watch_manifest():
    """The folder-watch poll's manifest (Wave 4f, W-40): it may
    drain the folder-watch service (the armed folders + settled
    arrivals, nothing else), speak new arrivals, and record the
    poll outcome — and call exactly one funnel tool (speak_text).
    Anything else is outside it and is refused."""
    return create_manifest(
        FOLDER_WATCH_JOB_ID, FOLDER_WATCH_JOB_NAME,
        allowed_tools=["speak_text"],
        allowed_data=["folder_watch"],
        side_effects=["speak_folder_watch", "store_folder_watch"],
        confirm_required=True,
        payload={"job_id": FOLDER_WATCH_JOB_ID, "kind": "folder_watch"},
    )


def ensure_folder_watch_job(timezone=FOLDER_WATCH_TIMEZONE):
    """Schedule the hourly folder-watch poll (mirror of
    ensure_nudge_job). Refuses when no folders are armed — a
    poll job with nothing to watch is not scheduled — or when
    the job already exists. Starts the engine so the job fires
    after a restart."""
    from .desktop import folder_watch as _fw
    from .desktop import job_scheduler as _engine

    service = _fw.get_folder_watch_service()
    if not service.list_watched():
        return {"ok": False,
                "reason": "no folders are being watched — watch a "
                          "folder first"}
    existing, listed = _find_job(_engine, FOLDER_WATCH_JOB_ID)
    if isinstance(listed, dict) and not listed.get("ok"):
        return {"ok": False,
                "reason": "could not check existing jobs: %s"
                          % _plain_job_reason(listed)}
    if existing is not None:
        return {"ok": False,
                "reason": ("folder-watch poll is already set up (next "
                           "fire %s) — cancel it first"
                           % existing.get("next_fire"))}
    manifest = folder_watch_manifest()
    ok, reason = store_manifest(manifest)
    if not ok:
        return {"ok": False,
                "reason": "could not store manifest: %s" % reason}
    payload = {"job_id": FOLDER_WATCH_JOB_ID, "kind": "folder_watch"}
    scheduled = _engine.schedule_cron(
        job_id=FOLDER_WATCH_JOB_ID, handler=HANDLER_NAME,
        timezone=timezone, payload=payload,
        misfire_grace_time=DIGEST_MISFIRE_GRACE_SECONDS,
        name=FOLDER_WATCH_JOB_NAME, minute=0)
    if not isinstance(scheduled, dict) or not scheduled.get("ok"):
        delete_manifest(FOLDER_WATCH_JOB_ID)  # roll back: no orphan manifest
        return {"ok": False,
                "reason": "could not schedule the folder-watch poll: %s"
                          % _plain_job_reason(scheduled)}
    started = ensure_engine_running()
    result = {"ok": True, "job_id": FOLDER_WATCH_JOB_ID,
              "timezone": timezone, "next_fire": scheduled.get("next_fire"),
              "engine_running": started.get("running", False)}
    if not started.get("ok"):
        result["note"] = ("folder-watch poll is persisted, but the engine "
                          "could not start (%s) — it will fire when the "
                          "engine starts" % _plain_job_reason(started))
    return result


def cancel_folder_watch_job():
    """Cancel the folder-watch poll job and delete its manifest."""
    from .desktop import job_scheduler as _engine

    cancelled = _engine.cancel(FOLDER_WATCH_JOB_ID)
    if not isinstance(cancelled, dict) or not cancelled.get("ok"):
        return {"ok": False,
                "reason": "could not cancel job %r: %s"
                          % (FOLDER_WATCH_JOB_ID, _plain_job_reason(cancelled))}
    ok, reason = delete_manifest(FOLDER_WATCH_JOB_ID)
    result = {"ok": True, "job_id": FOLDER_WATCH_JOB_ID,
              "was_next": cancelled.get("next_run_time")}
    if not ok:
        result["manifest_note"] = "manifest not removed: %s" % reason
    return result


def load_manifests():
    """(manifests dict, error-or-None). A missing store is empty, not
    an error. A corrupt store is an error — and a corrupt store means
    no manifest can be trusted, so callers treat it as 'no manifest'
    (fail-closed) and surface the error."""
    path = Path(manifests_path())
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, None
    except OSError as exc:
        return {}, "manifests store unreadable: %s" % exc
    try:
        data = json.loads(raw)
    except (ValueError, TypeError) as exc:
        return {}, "manifests store corrupt (not JSON): %s" % exc
    if not isinstance(data, dict):
        return {}, "manifests store corrupt (not an object)"
    return data, None


def _save_manifests(manifests):
    """Write the manifests store atomically and re-read it to prove
    the write (A1-store). Returns (ok, reason)."""
    path = Path(manifests_path())
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(manifests, indent=1, sort_keys=True),
                       encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        return False, "manifests store unwritable: %s" % exc
    back, err = load_manifests()
    if err is not None or back != manifests:
        return False, "manifests store write not verified on re-read"
    return True, ""


def store_manifest(manifest, known_tools=None):
    """Validate and store one manifest. Returns (ok, reason)."""
    ok, reason = validate_manifest(manifest, known_tools=known_tools)
    if not ok:
        return False, reason
    manifests, err = load_manifests()
    if err is not None:
        return False, err
    manifests[manifest["job_id"]] = manifest
    return _save_manifests(manifests)


def get_manifest(job_id):
    """(manifest-or-None, error-or-None)."""
    manifests, err = load_manifests()
    if err is not None:
        return None, err
    return manifests.get(job_id), None


def delete_manifest(job_id):
    """Remove one manifest. Returns (ok, reason)."""
    manifests, err = load_manifests()
    if err is not None:
        return False, err
    if job_id not in manifests:
        return False, "no manifest for job %r" % job_id
    del manifests[job_id]
    return _save_manifests(manifests)


# ---------------------------------------------------------------------------
# Summariser provider seam
# ---------------------------------------------------------------------------

_SUMMARISER_PROVIDER = None


def set_summariser_provider(fn):
    """Register a zero-arg callable returning a prompt->text
    summariser (or None). The app registers the active brain's
    make_summariser() here; tests register a fake. No provider
    means no LLM — the digest falls back to the extractive list
    and says so."""
    global _SUMMARISER_PROVIDER
    _SUMMARISER_PROVIDER = fn
    return {"ok": True}


def resolve_summariser():
    """The current summariser, or None (no LLM available). Never raises."""
    if _SUMMARISER_PROVIDER is None:
        return None
    try:
        return _SUMMARISER_PROVIDER()
    except Exception:  # noqa: BLE001 — a dead provider is no provider
        return None

# ---------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------

def _record_run(kind, data):
    """Append one scheduled-agent event to the hash-chained ledger.
    Returns the event id, or "" when the ledger is unavailable.
    Never raises — a failed record is a failed record, not a crash."""
    try:
        return _ledger.append(kind, data)
    except Exception:  # noqa: BLE001 — ledger failures never crash a run
        return ""


# ---------------------------------------------------------------------------
# Morning digest — collect
# ---------------------------------------------------------------------------

_ACTIVITY_LINE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}) \| ([^|]+) \| (.+)$")


def _parse_activity_line(line):
    """(timestamp, event, outcome) for a well-formed activity line,
    else None (free-form lines are skipped, not forced into a shape)."""
    match = _ACTIVITY_LINE_RE.match(line.strip())
    if not match:
        return None
    try:
        when = datetime.datetime.fromisoformat(match.group(1))
    except ValueError:
        return None
    return when, match.group(2).strip(), match.group(3).strip()


def _read_activity(path, now, window_hours=DIGEST_WINDOW_HOURS):
    """Activity entries in the last window_hours before now.
    A missing log is an empty window, not an error — the digest is
    allowed to say nothing happened. A corrupt log (unreadable file)
    is reported honestly in the returned dict."""
    entries = []
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return {"entries": [], "activity_counts": {},
                "activity_available": False,
                "activity_reason": "activity log not found"}
    except OSError as exc:
        return {"entries": [], "activity_counts": {},
                "activity_available": False,
                "activity_reason": "activity log unreadable: %s" % exc}
    window_start = now - datetime.timedelta(hours=window_hours)
    for line in lines:
        parsed = _parse_activity_line(line)
        if parsed is None:
            continue
        when, event, outcome = parsed
        if window_start <= when <= now:
            entries.append({"at": when.isoformat(timespec="seconds"),
                            "event": event, "outcome": outcome})
    counts = {}
    for entry in entries:
        counts[entry["event"]] = counts.get(entry["event"], 0) + 1
    return {"entries": entries, "activity_counts": counts,
            "activity_available": True, "activity_reason": ""}


def _read_calendar(calendar_fn, within_hours=DIGEST_WINDOW_HOURS,
                   limit=DIGEST_CALENDAR_LIMIT):
    """Upcoming calendar events. calendar_fn, when given, is a
    zero-arg callable returning the next_events list; when None the
    real Google path is used (lazy import — google_services is
    heavy). Any failure is 'calendar unavailable', not a crash."""
    if calendar_fn is None:
        try:
            from . import google_services
            events = google_services.next_events(
                within_hours=within_hours, limit=limit)
        except Exception as exc:  # noqa: BLE001 — Google down is unavailable
            return [], False, "calendar unavailable: %s" % exc
    else:
        try:
            events = calendar_fn()
        except Exception as exc:  # noqa: BLE001 — a dead fake is unavailable
            return [], False, "calendar unavailable: %s" % exc
    if not isinstance(events, list):
        return [], False, "calendar unavailable: unexpected result"
    return events, True, ""


def _read_email_triage(triage_fn):
    """The digest's email input (Phase 14, 14d): 14a's triage as
    counts + needs-reply senders — never titles or bodies (the
    digest's counts-only rule, RET-1, applied to mail). A failed
    fetch is an unavailable input with its reason, never an
    empty inbox. `triage_fn` is the injectable triage_inbox;
    None means the live triage (lazy import — the Gmail module
    is heavy). Never raises."""
    if triage_fn is None:
        try:
            from .google_services_gmail import triage_inbox as _triage
            triage_fn = _triage
        except Exception as exc:  # noqa: BLE001 — no triage, no input
            return {"available": False,
                    "reason": "email triage unavailable (%s)" % exc,
                    "unread": 0, "needs": 0, "senders": []}
    try:
        data = triage_fn()
    except Exception as exc:  # noqa: BLE001 — a dead triage is unavailable
        return {"available": False,
                "reason": "couldn't read your mail just now (%s)" % exc,
                "unread": 0, "needs": 0, "senders": []}
    if not isinstance(data, dict) or not data.get("ok"):
        error = (data.get("error") if isinstance(data, dict)
                 else "couldn't read your mail just now.")
        return {"available": False, "reason": str(error),
                "unread": 0, "needs": 0, "senders": []}
    needs = data.get("needs_reply") or []
    return {"available": True, "reason": "",
            "unread": int(data.get("unread") or 0),
            "needs": len(needs),
            "senders": [str(r.get("sender") or "Unknown sender")
                        for r in needs]}


def collect_digest_inputs(now=None, activity=None, calendar_fn=None,
                          triage_fn=None, include_email=True):
    """Collect the digest's inputs: the last 24h of activity + the
    next 24h of calendar. `now` and `activity` are injectable for
    tests (activity is a path; None means the real log). Returns a
    plain dict the prompt builder and the self-eval both read.
    `include_email` gates the 14d email input (the manifest must
    allow the "email" source — a stored pre-14d manifest does not,
    and the digest then runs without mail, saying so)."""
    now = now or datetime.datetime.now()
    path = activity if activity is not None else activity_path()
    activity_data = _read_activity(path, now)
    events, calendar_available, calendar_reason = _read_calendar(calendar_fn)
    # RET-1: the forgiving daily count rides the same input path as
    # activity/calendar (B-203) — a dict, never a parallel briefing.
    # A dead count reads as unavailable, never as a crash.
    try:
        from . import daily_count as _dc

        daily = _dc.daily_count_item(now=now, activity_path=path)
    except Exception:  # noqa: BLE001 — the count is an input, never a blocker
        daily = {"available": False, "this_week": 0, "last_week": 0,
                 "week_start": "", "display": ""}
    # Phase 14 (14d): the email triage rides the same input path
    # (D1-A — Gmail is a picked daily-job surface). Counts +
    # needs-reply senders only, fetched at fire time like the
    # other inputs — never a background slurp.
    if include_email:
        email = _read_email_triage(triage_fn)
    else:
        email = {"available": False,
                 "reason": "email not allowed by this manifest",
                 "unread": 0, "needs": 0, "senders": []}
    return {
        "now": now.isoformat(timespec="seconds"),
        "window_hours": DIGEST_WINDOW_HOURS,
        "activity": activity_data["entries"][-DIGEST_ACTIVITY_KEEP:],
        "activity_counts": activity_data["activity_counts"],
        "activity_available": activity_data["activity_available"],
        "activity_reason": activity_data["activity_reason"],
        "events": events,
        "calendar_available": calendar_available,
        "calendar_reason": calendar_reason,
        "daily_count": daily,
        "email": email,
    }


# ---------------------------------------------------------------------------
# Morning digest — summarise
# ---------------------------------------------------------------------------

def _headline_items(items):
    """The items the summary must cover: the most frequent activity
    event names (up to 5) + the upcoming event titles (up to 5)."""
    headlines = []
    counts = items.get("activity_counts", {}) or {}
    for event in sorted(counts, key=lambda e: (-counts[e], e))[:5]:
        headlines.append(event)
    for event in (items.get("events") or [])[:5]:
        title = event.get("title") if isinstance(event, dict) else None
        if title:
            headlines.append(title)
    return headlines


def _build_digest_prompt(items, tight=False):
    """The LLM prompt. `tight` is the regenerate pass: a lower word
    cap and the headline items named explicitly."""
    lines = []
    if tight:
        lines.append(
            "Write a morning digest in at most %d words. Mention each of "
            "these items by name: %s." % (
                DIGEST_REGEN_WORD_CAP, ", ".join(_headline_items(items))))
    else:
        lines.append(
            "Write a morning digest in at most %d words: what happened in "
            "the last 24 hours (activity below) and what is coming up "
            "today (events below). Plain sentences, no greeting fluff."
            % DIGEST_WORD_CAP)
    if items.get("activity_available") and items.get("activity_counts"):
        lines.append("Activity in the last 24h (event: count):")
        for event, count in sorted(items["activity_counts"].items(),
                                   key=lambda kv: (-kv[1], kv[0])):
            lines.append("  %s: %d" % (event, count))
        for entry in items.get("activity", [])[-5:]:
            lines.append("  %s %s %s" % (entry["at"], entry["event"],
                                         entry["outcome"]))
    elif items.get("activity_available"):
        lines.append("No activity in the last 24h.")
    else:
        lines.append("Activity log unavailable: %s"
                     % items.get("activity_reason", "unknown"))
    if items.get("calendar_available") and items.get("events"):
        lines.append("Coming up in the next 24h:")
        for event in items["events"]:
            title = event.get("title", "?")
            start = event.get("start", "?")
            lines.append("  %s at %s" % (title, start))
    elif items.get("calendar_available"):
        lines.append("Nothing on the calendar in the next 24h.")
    else:
        lines.append("Calendar unavailable: %s"
                     % items.get("calendar_reason", "unknown"))
    email = items.get("email") or {}
    if email.get("available"):
        if email.get("unread", 0) == 0:
            lines.append("Email: inbox zero.")
        else:
            line = ("Email: %d unread, %d need a reply"
                    % (email.get("unread", 0), email.get("needs", 0)))
            if email.get("senders"):
                line += " — from %s" % ", ".join(email["senders"][:3])
            lines.append(line + ".")
    elif email.get("reason"):
        lines.append("Email unavailable: %s" % email["reason"])
    return "\n".join(lines)


def _significant_words(text):
    """Words that prove a summary mentioned an item: lowercase,
    length >= 4, not a stopword."""
    return [w for w in re.split(r"[^a-z0-9]+", text.lower())
            if len(w) >= 4 and w not in _TITLE_STOPWORDS]


def _self_eval(summary, items):
    """Deterministic self-evaluation: word count + coverage of the
    headline items (fraction whose significant words appear in the
    summary). Weak when over the cap or under the coverage floor.
    Returns a plain dict — the numbers, not a judgement word."""
    words = len(summary.split())
    headlines = _headline_items(items)
    if not headlines:
        coverage = 1.0
    else:
        covered = 0
        summary_lower = summary.lower()
        for headline in headlines:
            sig = _significant_words(headline)
            if sig and any(word in summary_lower for word in sig):
                covered += 1
        coverage = covered / len(headlines)
    weak = words > DIGEST_WORD_CAP or coverage < DIGEST_MIN_COVERAGE
    return {"words": words, "coverage": round(coverage, 2),
            "headlines": len(headlines), "weak": bool(weak)}


def _extractive_digest(items):
    """The no-LLM fallback: a deterministic list of what happened
    and what is coming up, labelled as extractive in the text so it
    can never be mistaken for an LLM summary."""
    lines = []
    if items.get("activity_counts"):
        top = sorted(items["activity_counts"].items(),
                     key=lambda kv: (-kv[1], kv[0]))[:3]
        lines.append("In the last 24 hours: %s." % ", ".join(
            "%s %d times" % (event, count) for event, count in top))
    else:
        lines.append("Nothing recorded in the last 24 hours.")
    if items.get("events"):
        lines.append("Coming up: %s." % ", ".join(
            "%s at %s" % (e.get("title", "?"), e.get("start", "?"))
            for e in items["events"][:5]))
    else:
        lines.append("Nothing on the calendar in the next 24 hours.")
    email = items.get("email") or {}
    if email.get("available"):
        if email.get("unread", 0) == 0:
            lines.append("Email: inbox zero.")
        else:
            line = ("Email: %d unread, %d need a reply"
                    % (email.get("unread", 0), email.get("needs", 0)))
            if email.get("senders"):
                line += " — from %s" % ", ".join(email["senders"][:3])
            lines.append(line + ".")
    elif email.get("reason"):
        lines.append("Email unavailable: %s" % email["reason"])
    lines.append("(Extractive list — no LLM summary was available.)")
    return " ".join(lines)


def _call_summariser(summariser, prompt):
    """Call the summariser and normalise the result: a non-empty
    string, or None (empty / wrong type / raised = no summary)."""
    try:
        text = summariser(prompt)
    except Exception:  # noqa: BLE001 — a dead LLM is no LLM
        return None
    if not isinstance(text, str):
        return None
    text = text.strip()
    return text or None

# ---------------------------------------------------------------------------
# Morning digest — run, store, speak
# ---------------------------------------------------------------------------

def _store_digest(record):
    """Append one digest record to digests.jsonl and read the last
    line back to prove the write (A1-store). Returns (ok, reason)."""
    path = Path(digests_path())
    line = json.dumps(record, sort_keys=True)
    try:
        store_base.append_line(path, line, fsync=True)
    except OSError as exc:
        return False, "digest store unwritable: %s" % exc
    last = load_last_digest()
    if last is None or last.get("id") != record.get("id"):
        return False, "digest store write not verified on re-read"
    return True, ""


def load_last_digest():
    """The most recent stored digest record, or None (no digest yet
    or the store is unreadable — callers say so honestly)."""
    path = Path(digests_path())
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except (FileNotFoundError, OSError):
        return None
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("id"):
            return record
    return None


def _interpret_speak_result(result):
    """Turn a funnel execute() return (or a raw speak return) into a
    plain {"ok": bool, "reason": str} spoken verdict. Fail-closed:
    only a verified Outcome (or the verified message wording) counts
    as spoken — an unverified or failed outcome is 'not spoken'."""
    if isinstance(result, dict):
        if result.get("status") != "success":
            reason = result.get("message") or result.get("kind") or "speak refused"
            return {"ok": False, "reason": str(reason)}
        return _interpret_speak_result(result.get("result"))
    verified = getattr(result, "verified", None)
    if verified is not None:
        if verified:
            return {"ok": True, "reason": ""}
        message = getattr(result, "message", "") or "speak not verified"
        return {"ok": False, "reason": str(message)}
    if isinstance(result, str):
        if "Reading aloud now" in result:
            return {"ok": True, "reason": ""}
        return {"ok": False, "reason": result or "speak not verified"}
    if result is None:
        return {"ok": False, "reason": "speak returned nothing"}
    return {"ok": False, "reason": "speak returned an unverified result"}


def _default_speak_fn(registry):
    """The digest's speak step, routed through the funnel so the
    manifest check is real: the agent checks speak_text is allowed,
    then the funnel runs it (confirm gate, audit). Returns a
    speak_fn(text) -> {"ok": bool, "reason": str}."""
    def _speak(text):
        try:
            result = registry.execute("speak_text", {"text": text})
        except Exception as exc:  # noqa: BLE001 — a dead funnel is not spoken
            return {"ok": False, "reason": "speak_text call failed: %s" % exc}
        return _interpret_speak_result(result)
    return _speak


def run_digest(now=None, summariser=None, speak_fn=None, registry=None,
               activity=None, calendar_fn=None, speak=True,
               triage_fn=None, include_email=True):
    """Run one morning digest: collect -> summarise (self-eval,
    regenerate once if weak, extractive fallback) -> speak (when
    `speak` is True) -> store. Returns {"ok": bool, "digest": record}
    or {"ok": False, "reason": ...} when the record could not be
    stored (a digest that cannot prove itself is not reported as
    done). The run is NOT recorded in the ledger here — the caller
    (OperativeAgent.run_job) records the run event once, with the
    outcome."""
    now = now or datetime.datetime.now()
    items = collect_digest_inputs(now=now, activity=activity,
                                  calendar_fn=calendar_fn,
                                  triage_fn=triage_fn,
                                  include_email=include_email)
    summ = summariser if summariser is not None else resolve_summariser()
    text = None
    kind = "extractive"
    evaluation = None
    if summ is not None:
        text = _call_summariser(summ, _build_digest_prompt(items))
        if text is not None:
            evaluation = _self_eval(text, items)
            if evaluation["weak"]:
                retry = _call_summariser(
                    summ, _build_digest_prompt(items, tight=True))
                if retry is not None:
                    evaluation = _self_eval(retry, items)
                    text, kind = retry, "llm_regenerated"
                    if evaluation["weak"]:
                        text, kind = None, "extractive"
                else:
                    text, kind = None, "extractive"
            else:
                kind = "llm"
    if text is None:
        text = _extractive_digest(items)
        kind = "extractive"
        evaluation = _self_eval(text, items)
    # RET-1: the daily count renders as a fixed suffix on the final
    # text (spoken + stored), appended AFTER the self-eval — the eval
    # measures the summary (word cap + headline coverage), while the
    # suffix is a deterministic fact line, not summary prose. The
    # record's words count covers the full spoken text.
    daily = items.get("daily_count") or {}
    if daily.get("available") and daily.get("display"):
        text = "%s %s" % (text, daily["display"])
    spoken = {"ok": False, "reason": "speaking not allowed by this run"}
    if speak:
        if speak_fn is None:
            if registry is None:
                try:
                    from .funnel.tools_registry import tools as _tools
                    registry = _tools
                except Exception as exc:  # noqa: BLE001 — no registry, no speak
                    spoken = {"ok": False,
                              "reason": "speak unavailable: registry unavailable (%s)" % exc}
                    registry = None
            if registry is not None:
                speak_fn = _default_speak_fn(registry)
        if speak_fn is not None:
            try:
                spoken = speak_fn(text)
            except Exception as exc:  # noqa: BLE001 — a dead speaker is not spoken
                spoken = {"ok": False, "reason": "speak failed: %s" % exc}
            if not isinstance(spoken, dict) or "ok" not in spoken:
                spoken = {"ok": False,
                          "reason": "speaker returned an unusable result"}
    record = {
        "id": uuid.uuid4().hex,
        "at": now.isoformat(timespec="seconds"),
        "kind": kind,
        "text": text,
        "words": len(text.split()),
        "self_eval": evaluation,
        "spoken": spoken,
        "items": {
            "activity_events": len(items.get("activity", [])),
            "upcoming_events": len(items.get("events", [])),
            "activity_available": items.get("activity_available"),
            "calendar_available": items.get("calendar_available"),
            "daily_count": daily,
            "email": items.get("email") or {},
        },
    }
    ok, reason = _store_digest(record)
    if not ok:
        return {"ok": False, "reason": reason}
    return {"ok": True, "digest": record}

# ---------------------------------------------------------------------------
# OperativeAgent
# ---------------------------------------------------------------------------

def _refuse_run(job_id, reason, payload=None):
    """The refusal record: a refused run is a recorded run, not a
    silent skip. Returns the refusal dict."""
    record = {"ok": False, "reason": reason}
    _record_run("scheduled_agent_run", {
        "job_id": job_id, "kind": (payload or {}).get("kind"),
        "ok": False, "reason": reason,
    })
    return record


def run_job(payload, registry=None, summariser=None, speak_fn=None,
            activity=None, calendar_fn=None):
    """Run one scheduled job under its manifest. `payload` is the
    scheduler's payload ({"job_id", "kind", ...}); the manifest is
    looked up by job_id. Every outcome — done, refused, failed —
    is recorded in the ledger as one scheduled_agent_run event
    (receipts only: no digest text, no step arguments in the
    ledger). Never raises.

    Enforcement, in order:
    1. No manifest -> refused (fail-closed). A corrupt manifests
       store -> refused.
    2. An invalid manifest (unknown tool / data / side effect) ->
       refused.
    3. Digest kind: the manifest must allow the two reads
       (activity_log, calendar_upcoming) and the store side effect
       (store_digest); speaking happens only when the manifest
       allows speak_digest AND the speak_text tool. The email
       input is read only when the manifest also allows the
       "email" source (a stored pre-14d manifest runs without
       mail, saying so).
    4. Daily-nudge kind (RET-1): the manifest must allow the three
       pinned reads (activity_log, calendar_upcoming, reminders,
       routines) and both nudge side effects (speak_nudge,
       store_nudge); speaking happens only when the manifest
       allows speak_nudge AND the speak_text tool — otherwise the
       run is refused, never silently unspoken.
    5. Steps kind: "run_tool" must be in side_effects, and every
       step's tool must be in allowed_tools — a step outside the
       manifest refuses the WHOLE run and stops it (no later step
       runs). Each step runs through the funnel (registry.execute),
       so the funnel's own confirm gate still applies — a gated
       tool the funnel refuses is a refused step, and the run stops.
    """
    if not isinstance(payload, dict):
        return _refuse_run(None, "job payload must be a dict")
    job_id = payload.get("job_id")
    kind = payload.get("kind")
    if not isinstance(job_id, str) or not job_id:
        return _refuse_run(None, "job payload has no job_id")
    manifest, err = get_manifest(job_id)
    if err is not None:
        return _refuse_run(job_id, "manifests store unreadable: %s" % err,
                           payload)
    if manifest is None:
        return _refuse_run(
            job_id, "no manifest for job %r — refused, not run" % job_id,
            payload)
    if registry is None:
        try:
            from .funnel.tools_registry import tools as _tools
            registry = _tools
        except Exception as exc:  # noqa: BLE001 — no registry, no run
            return _refuse_run(
                job_id, "registry unavailable: %s" % exc, payload)
    known_tools = {d["name"] for d in registry.get_declarations()}
    ok, reason = validate_manifest(manifest, known_tools=known_tools)
    if not ok:
        return _refuse_run(job_id, "invalid manifest: %s" % reason, payload)
    if kind == "digest":
        return _run_digest_job(job_id, manifest, registry,
                               summariser=summariser, speak_fn=speak_fn,
                               activity=activity, calendar_fn=calendar_fn)
    if kind == "daily_nudge":
        return _run_nudge_job(job_id, manifest, registry,
                              speak_fn=speak_fn, activity=activity,
                              calendar_fn=calendar_fn)
    if kind == "folder_watch":
        return _run_folder_watch_job(job_id, manifest, registry,
                                     speak_fn=speak_fn)
    if kind == "steps":
        return _run_steps_job(job_id, manifest, payload, registry)
    if kind == "away":
        return _run_away_job(job_id, manifest, payload, registry)
    return _refuse_run(job_id, "unknown job kind %r" % (kind,), payload)


def _run_digest_job(job_id, manifest, registry, summariser=None,
                    speak_fn=None, activity=None, calendar_fn=None):
    """The digest run: collect + summarise + speak + store, under
    the digest manifest. Speaking is allowed only when the manifest
    allows both the speak_digest side effect and the speak_text
    tool; without either, the digest still runs and stores, and the
    record says it was not spoken (partial delivery, stated)."""
    allowed_data = manifest.get("allowed_data", [])
    for source in ("activity_log", "calendar_upcoming"):
        if source not in allowed_data:
            return _refuse_run(
                job_id, "manifest does not allow reading %s" % source,
                {"job_id": job_id, "kind": "digest"})
    if "store_digest" not in manifest.get("side_effects", []):
        return _refuse_run(
            job_id, "manifest does not allow storing the digest",
            {"job_id": job_id, "kind": "digest"})
    speak = ("speak_digest" in manifest.get("side_effects", [])
             and "speak_text" in manifest.get("allowed_tools", []))
    result = run_digest(summariser=summariser, speak_fn=speak_fn,
                        registry=registry, activity=activity,
                        calendar_fn=calendar_fn, speak=speak,
                        include_email=("email" in allowed_data))
    if not result.get("ok"):
        _record_run("scheduled_agent_run", {
            "job_id": job_id, "kind": "digest", "ok": False,
            "reason": result.get("reason", "digest failed"),
        })
        return {"ok": False, "reason": result.get("reason", "digest failed")}
    digest = result["digest"]
    _record_run("scheduled_agent_run", {
        "job_id": job_id, "kind": "digest", "ok": True,
        "digest_id": digest["id"], "digest_kind": digest["kind"],
        "spoken": digest["spoken"].get("ok", False),
        "words": digest["words"],
    })
    return {"ok": True, "job_id": job_id, "kind": "digest",
            "digest_id": digest["id"], "digest_kind": digest["kind"],
            "spoken": digest["spoken"]}


def _run_nudge_job(job_id, manifest, registry, speak_fn=None,
                   activity=None, calendar_fn=None):
    """The daily-nudge run (RET-1): fire once under the nudge
    manifest. Speaking is allowed only when the manifest allows
    both the speak_nudge side effect and the speak_text tool;
    without either, the run is refused — a nudge that cannot speak
    is not a nudge, and the day must not be consumed by a
    misconfigured job. Every outcome is recorded in the ledger
    as one scheduled_agent_run event."""
    allowed_data = manifest.get("allowed_data", [])
    for source in ("activity_log", "calendar_upcoming",
                   "reminders", "routines"):
        if source not in allowed_data:
            return _refuse_run(
                job_id, "manifest does not allow reading %s" % source,
                {"job_id": job_id, "kind": "daily_nudge"})
    for effect in ("speak_nudge", "store_nudge"):
        if effect not in manifest.get("side_effects", []):
            return _refuse_run(
                job_id, "manifest does not allow %s" % effect,
                {"job_id": job_id, "kind": "daily_nudge"})
    if "speak_text" not in manifest.get("allowed_tools", []):
        return _refuse_run(
            job_id, "manifest does not allow the speak_text tool",
            {"job_id": job_id, "kind": "daily_nudge"})
    from . import daily_count as _dc

    result = _dc.fire_nudge(speak_fn=speak_fn, registry=registry,
                            activity_path=activity,
                            calendar_fn=calendar_fn)
    _record_run("scheduled_agent_run", {
        "job_id": job_id, "kind": "daily_nudge",
        "ok": bool(result.get("ok")),
        "outcome": result.get("outcome"),
        "reason": result.get("reason", ""),
    })
    return {"ok": bool(result.get("ok")), "job_id": job_id,
            "kind": "daily_nudge",
            "outcome": result.get("outcome"),
            "reason": result.get("reason", "")}


def _run_folder_watch_job(job_id, manifest, registry, speak_fn=None):
    """The folder-watch poll run (Wave 4f, W-40): drain the
    service and speak new arrivals, under the folder-watch
    manifest. Speaking is allowed only when the manifest allows
    both the speak_folder_watch side effect and the speak_text
    tool; without either, the run is refused — an arrival that
    cannot be spoken is not delivered, and the drain must not
    silently consume it. With nothing new, the run records
    "nothing_new" and speaks nothing. Every outcome is recorded
    in the ledger as one scheduled_agent_run event."""
    allowed_data = manifest.get("allowed_data", [])
    if "folder_watch" not in allowed_data:
        return _refuse_run(
            job_id, "manifest does not allow reading folder_watch",
            {"job_id": job_id, "kind": "folder_watch"})
    for effect in ("speak_folder_watch", "store_folder_watch"):
        if effect not in manifest.get("side_effects", []):
            return _refuse_run(
                job_id, "manifest does not allow %s" % effect,
                {"job_id": job_id, "kind": "folder_watch"})
    if "speak_text" not in manifest.get("allowed_tools", []):
        return _refuse_run(
            job_id, "manifest does not allow the speak_text tool",
            {"job_id": job_id, "kind": "folder_watch"})
    from .desktop import folder_watch as _fw

    service = _fw.get_folder_watch_service()
    try:
        service.sweep()
    except Exception:  # noqa: BLE001 — a failed sweep still drains
        pass
    events = service.drain()
    if not events:
        _record_run("scheduled_agent_run", {
            "job_id": job_id, "kind": "folder_watch", "ok": True,
            "outcome": "nothing_new",
        })
        return {"ok": True, "job_id": job_id, "kind": "folder_watch",
                "outcome": "nothing_new", "arrivals": 0}
    text = _fw.format_folder_events(events)
    if speak_fn is None:
        speak_fn = _default_speak_fn(registry)
    try:
        spoken = speak_fn(text)
    except Exception as exc:  # noqa: BLE001 — a dead speaker is not spoken
        spoken = {"ok": False, "reason": "speak failed: %s" % exc}
    if not isinstance(spoken, dict) or "ok" not in spoken:
        spoken = {"ok": False,
                  "reason": "speaker returned an unusable result"}
    _record_run("scheduled_agent_run", {
        "job_id": job_id, "kind": "folder_watch",
        "ok": bool(spoken.get("ok")), "outcome": "spoken",
        "arrivals": len(events),
        "reason": spoken.get("reason", ""),
    })
    return {"ok": bool(spoken.get("ok")), "job_id": job_id,
            "kind": "folder_watch", "outcome": "spoken",
            "arrivals": len(events),
            "reason": spoken.get("reason", "")}


def _run_steps_job(job_id, manifest, payload, registry):
    """A steps job: run each step through the funnel, in order,
    under the manifest, with the same conditional semantics as
    planner.run_routine: a step's `when` probe runs first (probe
    tool must be inside the manifest), a failed probe or action
    follows `on_fail` (skip / halt / goto, jump-bounded), a result
    `check` that fails is a failed step, and a refusal returned as
    success text counts as refused, never done. A step outside
    the manifest, or a nested routine dispatch, stops the run."""
    if "run_tool" not in manifest.get("side_effects", []):
        return _refuse_run(
            job_id, "manifest does not allow running tools", payload)
    allowed = set(manifest.get("allowed_tools", []))
    steps = payload.get("steps") or []
    if not isinstance(steps, list) or not steps:
        return _refuse_run(job_id, "steps job has no steps", payload)
    from .brain.planner_plans import (
        _runtime_on_fail, _runtime_when, check_result)
    from .funnel.tool_result import is_refusal_text
    outcomes = [{"tool": (step.get("tool") if isinstance(step, dict)
                          else None),
                 "outcome": "not_run", "reason": "",
                 "duration_ms": None} for step in steps]
    done_records = []

    def _halt(index, tool, status, kind, reason, duration_ms=None):
        outcomes[index] = {
            "tool": tool,
            "outcome": "refused" if status == "refused" else "failed",
            "reason": reason, "duration_ms": duration_ms}
        _record_run("scheduled_agent_run", {
            "job_id": job_id, "kind": "steps", "ok": False,
            "reason": "step %d (%s) %s: %s" % (
                index, tool, outcomes[index]["outcome"], reason),
            "step": index, "tool": tool,
        })
        return {"ok": False, "job_id": job_id, "kind": "steps",
                "reason": "step %d (%s) %s: %s" % (
                    index, tool, outcomes[index]["outcome"], reason),
                "steps_run": len(done_records), "steps": done_records,
                "outcomes": outcomes,
                "halted_at": index,
                "halted_step": {"tool": tool, "status": status,
                                "kind": kind, "reason": reason,
                                "duration_ms": duration_ms}}

    jumps = 0
    max_jumps = len(steps) * 3 + 10
    index = 0
    while index < len(steps):
        step = steps[index]
        if not isinstance(step, dict) or not isinstance(step.get("tool"), str):
            return _halt(index, None, "failed", "malformed",
                         "step %d is not a tool call" % index)
        tool = step["tool"]
        args = step.get("args") or {}
        if not isinstance(args, dict):
            return _halt(index, tool, "failed", "malformed",
                         "step %d (%s): args must be an object"
                         % (index, tool))
        from .brain.planner_plans import nested_dispatch_reason
        nested = nested_dispatch_reason(tool, args)
        if nested is None and tool in ("save_routine", "delete_routine",
                                       "delete_plan", "create_plan"):
            nested = "'%s' may not edit routines/plans inside a steps job" % tool
        if nested:
            return _halt(index, tool, "refused", "refused", nested)
        if tool not in allowed:
            return _halt(index, tool, "refused", "refused",
                         "tool %r is outside the manifest — refused, "
                         "not run" % tool)
        on_fail, on_fail_error = _runtime_on_fail(step)
        if on_fail_error:
            return _halt(index, tool, "failed", "malformed",
                         "the step's on_fail is invalid (%s)"
                         % on_fail_error)
        if isinstance(on_fail, dict) and not 1 <= on_fail["goto"] <= len(steps):
            return _halt(index, tool, "failed", "malformed",
                         "the step's on_fail goto %d is outside the "
                         "%d step(s)" % (on_fail["goto"], len(steps)))
        when, when_error = _runtime_when(step)
        if when_error:
            return _halt(index, tool, "failed", "malformed",
                         "the step's 'when' is invalid (%s)" % when_error)
        if when is not None:
            probe_tool = when.get("tool", "")
            from .brain.planner_plans import nested_dispatch_reason as _ndr
            if _ndr(probe_tool, when.get("args") or {}, probe=True):
                passed_when = False
                when_reason = ("the 'when' tool '%s' cannot nest "
                               "plans/routines" % probe_tool)
            elif probe_tool not in allowed:
                passed_when = False
                when_reason = ("the 'when' tool '%s' is outside the "
                               "manifest" % probe_tool)
            else:
                try:
                    probe = registry.execute(
                        probe_tool, dict(when.get("args") or {}))
                except Exception as exc:  # noqa: BLE001
                    probe = {"status": "error", "kind": "exception",
                             "message": plain_error_text(exc)}
                if isinstance(probe, dict) and str(
                        probe.get("status") or "").strip().lower() \
                        == "cancelled":
                    return _halt(
                        index, tool, "cancelled", "cancelled",
                        "the 'when' probe was cancelled at the "
                        "user's request; steps after it did not run")
                expected_status = str(
                    when.get("expect_status") or "").strip().lower()
                if expected_status and expected_status != "success":
                    check = {"status": expected_status}
                    if when.get("expect_contains"):
                        check["contains"] = when["expect_contains"]
                    passed_when, when_reason = check_result(check, probe)
                    if not passed_when:
                        when_reason = (
                            "the 'when' probe '%s' result check "
                            "failed (%s)" % (probe_tool, when_reason))
                elif not isinstance(probe, dict) or \
                        probe.get("status") != "success" or \
                        is_refusal_text(str(probe.get("result", ""))):
                    passed_when = False
                    when_reason = (
                        "the 'when' probe '%s' did not succeed (%s)"
                        % (probe_tool,
                           (probe.get("message") or probe.get("result")
                            or probe.get("kind") or "refused")
                           if isinstance(probe, dict) else "refused"))
                else:
                    check = {}
                    if when.get("expect_contains"):
                        check["contains"] = when["expect_contains"]
                    if when.get("expect_status"):
                        check["status"] = when["expect_status"]
                    passed_when, when_reason = check_result(
                        check or None, probe)
                    if not passed_when:
                        when_reason = (
                            "the 'when' probe '%s' result check "
                            "failed (%s)" % (probe_tool, when_reason))
            if not passed_when:
                decision = on_fail if on_fail is not None else "skip"
                if decision == "skip":
                    outcomes[index] = {
                        "tool": tool, "outcome": "skipped",
                        "reason": "'when' condition not met (%s)"
                                  % when_reason,
                        "duration_ms": None}
                    index += 1
                    continue
                if decision == "halt":
                    return _halt(index, tool, "failed", "when_not_met",
                                 "'when' condition not met (%s)"
                                 % when_reason)
                jumps += 1
                if jumps > max_jumps:
                    return _halt(index, tool, "failed", "jump_limit",
                                 "'when' condition not met and the "
                                 "goto jump limit was reached — "
                                 "refusing to loop")
                outcomes[index] = {
                    "tool": tool, "outcome": "skipped",
                    "reason": "'when' condition not met (%s); jumped "
                              "to step %d" % (when_reason,
                                              decision["goto"]),
                    "duration_ms": None}
                index = decision["goto"] - 1
                continue
        t0 = time.monotonic()
        try:
            result = registry.execute(tool, step.get("args", {}))
        except Exception as exc:  # noqa: BLE001 — a dead funnel is a failed step
            result = {"status": "error", "kind": "exception",
                      "message": str(exc)}
        duration_ms = int(round((time.monotonic() - t0) * 1000))
        failure = None
        if not isinstance(result, dict) or result.get("status") != "success":
            reason = ""
            if isinstance(result, dict):
                reason = str(result.get("message") or result.get("kind")
                             or "funnel refused the step")
            kind = (result.get("kind")
                    if isinstance(result, dict) else "unknown")
            status = (result.get("status")
                      if isinstance(result, dict) else "error")
            if kind in ("refused", "not_confirmed", "confirm_refused"):
                status = "refused"
            failure = (status, kind, reason)
        elif is_refusal_text(str(result.get("result", ""))):
            failure = ("refused", "refused",
                       str(result.get("result", "")))
        else:
            passed, reason = check_result(step.get("check"), result)
            if not passed:
                failure = ("failed", "check_failed",
                           "result check failed (%s)" % reason)
        if failure is not None:
            status, kind, reason = failure
            if on_fail == "skip":
                outcomes[index] = {
                    "tool": tool,
                    "outcome": "skipped",
                    "reason": "%s: %s" % (
                        "refused" if status == "refused" else "failed",
                        reason),
                    "duration_ms": duration_ms}
                index += 1
                continue
            if isinstance(on_fail, dict):
                jumps += 1
                if jumps > max_jumps:
                    return _halt(index, tool, status, kind,
                                 "%s (and the goto jump limit was "
                                 "reached — refusing to loop)" % reason,
                                 duration_ms)
                outcomes[index] = {
                    "tool": tool,
                    "outcome": "refused" if status == "refused"
                               else "failed",
                    "reason": "%s; jumped to step %d" % (
                        reason, on_fail["goto"]),
                    "duration_ms": duration_ms}
                index = on_fail["goto"] - 1
                continue
            return _halt(index, tool, status, kind, reason, duration_ms)
        outcomes[index] = {"tool": tool, "outcome": "done",
                           "reason": "", "duration_ms": duration_ms}
        done_records.append({"tool": tool, "status": "success",
                             "duration_ms": duration_ms})
        index += 1
    _record_run("scheduled_agent_run", {
        "job_id": job_id, "kind": "steps", "ok": True,
        "steps": len(done_records),
    })
    return {"ok": True, "job_id": job_id, "kind": "steps",
            "steps": done_records, "outcomes": outcomes,
            "steps_run": len(done_records)}


# ---------------------------------------------------------------------------
# Away jobs (Phase 15, item 15.1) — work while you're away.
#
# A job as a thing: a TaskLedger task (the memory) + a manifest (the
# permission), created together (D1). Neither alone is a job: a
# manifest without a ledger task is refused (nothing to resume); a
# ledger task without a manifest never runs unattended (nothing
# bounds it). The manifest is the permission; the ledger is the
# memory.
#
# D2 — the unattended allow-list is narrower than the watched one.
# A step the funnel would confirm-gate when watched is REFUSED in
# an away job unless the owner pre-approved that exact step, for
# that exact job, in advance (per-job, per-step, recorded in the
# manifest, expiring when the job ends). A gated step with no
# pre-approval pauses the job with a pending_approval record and
# the job waits for the owner's return; it never runs unconfirmed
# and never silently skips. Sends, deletes, purchases and anything
# irreversible are refused by default even if the same tool is
# un-gated when watched.
#
# D3 — every away job ends in exactly one report record in the
# fixed shape below, built ONLY from ledger-verified outcomes. A
# step with an intent but no outcome is "unknown — needs you",
# never "done". A report that does not cover every step is refused
# by the builder, not written.
#
# D4 — delivery: spoken on return (the startup-recovery offer
# gains a completed-job line, gui/pending_recovery.py) + saved as
# a file under data/away_reports/ (one file per job, named by job
# id + date). The spoken text is generated FROM the saved record,
# never composed separately, so the two agree by construction.
# Which briefing surface the spoken report rides on is ruling
# R15-1 — this code does not pick it; the delivery surface
# question is recorded as open (see away_report_speech).
#
# D5 — kills are 10c's three kills, applied to a job nobody is
# watching, with one deliberate tightening: after ANY kill, an
# away job waits for the owner before any effectful step. A
# pure-reads remainder may re-run ONLY to complete the report.
# away_resume_gate() is the gate: "wait_owner" or "reads_only".
#
# D6 — missed, late and overlapping jobs are reported, never
# dropped. Overlapping manifests queue (queued_after); a job
# whose scheduled start passed while the PC was off gets a
# "missed" report (away_missed_report). A job that runs longer
# than its manifest's max_duration_s pauses with needs_you.
#
# D7 — "away" is the command, not a sensor. No idle/lock
# detection is built here. The job runs under away rules because
# the owner said "while I'm away", whether or not they left.
# ---------------------------------------------------------------------------

_AWAY_REPORTS_DIR_NAME = "away_reports"
_AWAY_REPORTS_INDEX = "away_reports.jsonl"
_AWAY_DEFAULT_MAX_DURATION_S = 3600

# Tool-name fragments that are never pre-approvable in an away job,
# however the manifest reads: sends, deletes, purchases, and other
# irreversible effects. The list is a denylist over names, not a
# judgement about a tool's intent — a tool whose name carries one
# of these fragments needs a human in the room, full stop.
_AWAY_NEVER_PREAPPROVABLE = (
    "send", "delete", "remove", "purchase", "buy", "uninstall",
    "format", "shutdown", "reboot", "wipe", "purge",
)

_AWAY_REPORT_STATUSES = ("done", "partial", "stopped", "failed",
                        "refused", "missed")


def away_reports_path():
    """Path of the away-reports index (one JSON object per line)."""
    return _DATA_DIR / _AWAY_REPORTS_INDEX


def away_report_file_path(job_id, date_str=None):
    """The saved file for one away job's report."""
    date_str = date_str or datetime.datetime.now().strftime("%Y-%m-%d")
    safe_job = "".join(c if c.isalnum() or c in "-_" else "_"
                       for c in str(job_id))
    return _DATA_DIR / _AWAY_REPORTS_DIR_NAME / ("%s-%s.json"
                                                % (safe_job, date_str))


def _away_step_needs_preapproval(tool, args):
    """True when an away step needs a per-job pre-approval to run.

    A pure local read never needs one. Anything else — a write, a
    network read, an unknown/unclassifiable tool — does, and a tool
    whose name carries an irreversible fragment always does, even
    if the read classifier would call it a read.
    """
    name = str(tool or "").lower()
    if any(fragment in name for fragment in _AWAY_NEVER_PREAPPROVABLE):
        return True
    try:
        from .funnel.tools_gate_readclass import _is_read_class
        from .funnel.tools_gate import _is_egress_read
    except Exception:  # noqa: BLE001 — no classifier, no trust
        return True
    try:
        if not _is_read_class(tool, args or {}):
            return True
        if _is_egress_read(tool):
            return True
    except Exception:  # noqa: BLE001 — an unclassifiable step never runs free
        return True
    return False


def build_away_report_for_steps(job_id, steps, step_results, *, status,
                                started_at, finished_at, ledger_task_id="",
                                refusal_reason="", report_id="",
                                cloud_calls=0):
    """Build one away-job report in the §1c D3 shape.

    ``steps`` is the job's full step list (dicts with at least
    "tool"); ``step_results`` is one entry per step, in step order,
    each {"step": int, "tool": str, "label": str, "status":
    "success" | "failed" | "refused" | "unknown" | "skipped" |
    "needs_you", "verified_how": str, "kind": str, "reason": str,
    "what": str, "what_to_say": str}. The
    coverage check refuses (ValueError) a report whose results do
    not cover every step index exactly once — a report that omits
    a step is never written. A step with no outcome must be passed
    as status "unknown" by the caller; the builder also maps any
    result whose status is missing to "unknown — interrupted
    before the outcome landed".
    """
    if status not in _AWAY_REPORT_STATUSES:
        raise ValueError("unknown away report status %r" % (status,))
    n_steps = len(steps or [])
    results = list(step_results or [])
    seen = [int(r.get("step", -1)) for r in results
            if isinstance(r, dict)]
    if sorted(seen) != list(range(n_steps)):
        raise ValueError(
            "away report for job %r covers steps %s, not every step "
            "0..%d — refusing to write an incomplete report"
            % (job_id, seen, n_steps - 1))
    did, couldnt, needs_you, skipped = [], [], [], []
    for index, result in enumerate(results):
        step = steps[index] if index < len(steps) else {}
        tool = str(result.get("tool") or step.get("tool") or "")
        label = str(result.get("label") or step.get("label") or tool)
        entry_status = str(result.get("status") or "unknown")
        verified = str(result.get("verified_how") or "")
        reason = str(result.get("reason") or "")
        if entry_status == "success":
            did.append({"step": index, "tool": tool, "label": label,
                        "outcome": "success",
                        "verified_how": verified or "funnel success"})
        elif entry_status == "skipped":
            skipped.append({"step": index, "tool": tool, "label": label,
                            "reason": reason or "skipped by the job"})
        elif entry_status == "needs_you":
            needs_you.append({
                "step": index, "tool": tool, "label": label,
                "what": str(result.get("what") or label),
                "why": reason or "needs the owner's decision",
                "what_to_say": str(result.get("what_to_say")
                                   or "Say continue or stop for step %d."
                                   % (index + 1))})
        else:
            # failed / refused / unknown (and anything unrecognised
            # — an unrecognised status is unknown, never "done").
            if entry_status not in ("failed", "refused"):
                entry_status = "unknown"
                reason = (reason or "unknown — interrupted before the "
                          "outcome landed")
            couldnt.append({"step": index, "tool": tool, "label": label,
                            "kind": entry_status, "reason": reason})
    now = datetime.datetime.now().isoformat(timespec="seconds")
    return {
        "job_id": str(job_id),
        "kind": "away",
        "report_id": report_id or "away-%s-%s" % (job_id, now),
        "ledger_task_id": str(ledger_task_id or ""),
        "started_at": started_at,
        "finished_at": finished_at,
        "status": status,
        "did": did,
        "couldnt": couldnt,
        "needs_you": needs_you,
        "skipped": skipped,
        "spent": {"steps": n_steps, "cloud_calls": int(cloud_calls),
                  "estimated_cost": "$0"},
        "refusal_reason": refusal_reason or "",
        "receipts": [],
    }


def save_away_report(report, data_dir=None):
    """Save one away report: one file per job + an index line.

    Returns (ok, path-or-reason). The file is the record the
    spoken report is generated from, so saving is what makes the
    spoken report checkable.
    """
    base = Path(data_dir) if data_dir is not None else _DATA_DIR
    job_id = str((report or {}).get("job_id") or "")
    if not job_id:
        return False, "report has no job_id"
    finished = str((report or {}).get("finished_at") or "")
    date_str = finished[:10] if len(finished) >= 10 else None
    safe_job = "".join(c if c.isalnum() or c in "-_" else "_"
                       for c in job_id)
    rel = "%s-%s.json" % (safe_job, date_str or datetime.datetime.now().strftime("%Y-%m-%d"))
    path = base / _AWAY_REPORTS_DIR_NAME / rel
    try:
        store_base.atomic_write(
            path, json.dumps(report, indent=1, sort_keys=True))
        index_path = base / _AWAY_REPORTS_INDEX
        store_base.append_line(index_path, json.dumps(
            {"job_id": job_id, "status": report.get("status"),
             "finished_at": report.get("finished_at"),
             "file": rel}))
    except OSError as exc:
        return False, "away report unwritable: %s" % exc
    return True, str(path)


def load_away_report(job_id, data_dir=None):
    """The saved report for a job, or (None, reason). Never raises."""
    base = Path(data_dir) if data_dir is not None else _DATA_DIR
    try:
        index_path = base / _AWAY_REPORTS_INDEX
        lines = index_path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        lines = []
    rel = None
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("job_id") == job_id:
            rel = entry.get("file")
            break
    if not rel:
        return None, "no saved report for job %r" % job_id
    try:
        report = json.loads(
            (base / _AWAY_REPORTS_DIR_NAME / rel).read_text(
                encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, "saved report for job %r unreadable: %s" % (job_id, exc)
    if not isinstance(report, dict):
        return None, "saved report for job %r is not an object" % job_id
    return report, None


def list_away_reports(data_dir=None):
    """Saved away reports, newest first. Never raises."""
    base = Path(data_dir) if data_dir is not None else _DATA_DIR
    try:
        lines = (base / _AWAY_REPORTS_INDEX).read_text(
            encoding="utf-8").splitlines()
    except OSError:
        return []
    reports = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or not entry.get("job_id"):
            continue
        report, _err = load_away_report(entry["job_id"], data_dir=base)
        if report is not None:
            reports.append(report)
    reports.sort(key=lambda r: str(r.get("finished_at") or ""),
                 reverse=True)
    return reports


def away_report_speech(report):
    """The spoken completion report, generated FROM the saved record.

    The speech and the file agree by construction: this function
    reads only the report dict, so the spoken lines and the saved
    lines cannot drift apart. R15-1 (open): which briefing surface
    this speech rides on is the owner's pick — this function is
    the text, not the channel.
    """
    report = report or {}
    job_id = str(report.get("job_id") or "that job")
    status = str(report.get("status") or "unknown")
    did = report.get("did") or []
    couldnt = report.get("couldnt") or []
    needs_you = report.get("needs_you") or []
    skipped = report.get("skipped") or []
    if status == "refused":
        return ("While you were away, the job %s was refused: %s. "
                "Nothing ran."
                % (job_id, report.get("refusal_reason") or "no reason given"))
    if status == "missed":
        return ("While you were away, the job %s was missed: %s. "
                "It did not run. Say run it now, or skip it."
                % (job_id, report.get("refusal_reason") or "the PC was off"))
    lines = ["While you were away, I finished the job %s." % job_id]
    if did:
        lines.append("I did %d step%s: %s." % (
            len(did), "s" if len(did) != 1 else "",
            "; ".join(str(d.get("label") or d.get("tool")) for d in did)))
    else:
        lines.append("I finished no steps.")
    for entry in couldnt:
        lines.append("I could not do %s: %s." % (
            entry.get("label") or entry.get("tool"),
            entry.get("reason") or "no reason recorded"))
    for entry in needs_you:
        lines.append("%s needs you: %s." % (
            entry.get("what") or entry.get("label") or "A step",
            entry.get("why") or "it needs your decision"))
    if skipped:
        lines.append("I skipped %d step%s: %s." % (
            len(skipped), "s" if len(skipped) != 1 else "",
            "; ".join(str(s.get("label") or s.get("tool")) for s in skipped)))
    if status == "stopped":
        lines.append("The job was stopped, not failed — say resume to continue it.")
    elif status == "partial":
        lines.append("The job is partial — the steps above that need you are waiting.")
    return " ".join(lines)


def away_missed_report(job_id, scheduled_at, reason, *, steps=None,
                       ledger_task_id=""):
    """A report for a job whose start passed while the PC was off.

    A missed run is reported, never silently dropped (the job
    scheduler's get_missed is the engine-level record; this is
    the away layer's owner-readable one). Status "missed", zero
    steps run.
    """
    steps = steps or []
    results = [{"step": i, "tool": str(s.get("tool") or ""),
                "label": str(s.get("label") or s.get("tool") or ""),
                "status": "skipped",
                "reason": "missed — did not run"}
               for i, s in enumerate(steps)]
    report = build_away_report_for_steps(
        job_id, steps, results, status="missed",
        started_at=str(scheduled_at or ""),
        finished_at=datetime.datetime.now().isoformat(timespec="seconds"),
        ledger_task_id=ledger_task_id,
        refusal_reason=str(reason or "scheduled start passed while the PC was off"))
    return report


def away_resume_gate(record):
    """The D5 gate: what may happen to an interrupted away job.

    ``record`` is a ledger record dict (task_ledger shape). Returns
    {"decision": "not_interrupted" | "wait_owner" | "reads_only",
    "reason": str, "remaining": [step dicts]}. After ANY kill, an
    away job waits for the owner before any effectful step — the
    10c all-pure-reads auto-resume is deliberately tightened here:
    a pure-reads remainder may re-run ONLY to complete the report,
    never to re-execute an effectful step.
    """
    record = record or {}
    state = str(record.get("state") or "")
    steps = record.get("steps") or []
    outcomes = record.get("outcomes") or []
    if state not in ("interrupted", "paused"):
        return {"decision": "not_interrupted",
                "reason": "job state %r is not interrupted" % state,
                "remaining": []}
    done = 0
    for outcome in outcomes:
        if isinstance(outcome, dict) and str(outcome.get("status") or "") == "success":
            done += 1
        else:
            break
    remaining = list(steps[done:])
    if not remaining:
        return {"decision": "reads_only",
                "reason": "no steps remain; only the report is outstanding",
                "remaining": []}
    try:
        from .brain.task_ledger import remaining_all_reads
        reads_only = remaining_all_reads(remaining)
    except Exception:  # noqa: BLE001 — no classifier, no trust
        reads_only = False
    if reads_only:
        return {"decision": "reads_only",
                "reason": ("remaining %d step(s) are pure local reads — "
                           "they may re-run only to complete the report"
                           % len(remaining)),
                "remaining": remaining}
    return {"decision": "wait_owner",
            "reason": ("interrupted with %d effectful step(s) remaining — "
                       "waiting for the owner before touching anything "
                       "effectful again" % len(remaining)),
            "remaining": remaining}


def check_away_overlap(job_id, targets, manifests=None):
    """(conflicting_job_id-or-None, reason).

    Two away jobs whose manifests name the same targets (files,
    folders, apps) do not run concurrently: the second queues
    behind the first (queued_after) and starts only after the
    first's report is written. No targets means no overlap to
    check — a targetless job cannot collide.
    """
    targets = [str(t) for t in (targets or []) if str(t).strip()]
    if not targets:
        return None, ""
    if manifests is None:
        manifests, _err = load_manifests()
    for other_id, manifest in (manifests or {}).items():
        if str(other_id) == str(job_id):
            continue
        payload = (manifest or {}).get("payload") or {}
        if payload.get("kind") != "away":
            continue
        other_targets = [str(t) for t in (payload.get("targets") or [])]
        if set(targets) & set(other_targets):
            # An already-reported job is done — it no longer blocks.
            _report, err = load_away_report(other_id)
            if err is None:
                continue
            return (str(other_id),
                    "job %r targets %s, which job %r already targets — "
                    "queued behind it" % (
                        job_id,
                        sorted(set(targets) & set(other_targets)),
                        other_id))
    return None, ""


def create_away_job(job_id, name, steps, *, pre_approved=(),
                    max_duration_s=_AWAY_DEFAULT_MAX_DURATION_S,
                    targets=(), ledger=None, data_dir=None,
                    known_tools=None):
    """Create an away job: ledger task + manifest, together (D1).

    ``steps`` is a list of {tool, args, label} dicts. ``pre_approved``
    is the list of step indexes the owner approved in advance for
    THIS job (per-job, per-step, expiring when the job ends) —
    a gated/irreversible step not in it pauses with
    pending_approval instead of running. Either half missing is a
    refusal: a manifest-store failure rolls the ledger task back
    (abandoned), and a ledger failure stores no manifest.
    Returns {"ok": True, "job_id", "task_id", "queued_after"} or
    {"ok": False, "reason"}.
    """
    from .brain.task_coordinator_steps import StepDef
    from .brain.task_coordinator_task import Task
    from .brain.task_ledger import TaskLedger

    if not isinstance(job_id, str) or not job_id.strip():
        return {"ok": False, "reason": "job_id must be a non-empty string"}
    if not isinstance(name, str) or not name.strip():
        return {"ok": False, "reason": "name must be a non-empty string"}
    if not isinstance(steps, list) or not steps:
        return {"ok": False, "reason": "an away job needs at least one step"}
    for index, step in enumerate(steps):
        if not isinstance(step, dict) or not isinstance(step.get("tool"), str):
            return {"ok": False,
                    "reason": "step %d is not a tool call" % index}
        if not isinstance(step.get("args", {}), dict):
            return {"ok": False,
                    "reason": "step %d args must be a dict" % index}
    pre = sorted({int(i) for i in (pre_approved or [])})
    if any(i < 0 or i >= len(steps) for i in pre):
        return {"ok": False,
                "reason": "pre_approved names a step that does not exist"}
    # D2, enforced at creation: a step that can never be
    # pre-approved (irreversible by name) in pre_approved is a
    # creation refusal, not a runtime surprise.
    for index in pre:
        step = steps[index]
        if _away_step_needs_preapproval(step["tool"], step.get("args", {})):
            name_frag = [f for f in _AWAY_NEVER_PREAPPROVABLE
                         if f in str(step["tool"]).lower()]
            if name_frag:
                return {"ok": False,
                        "reason": ("step %d (%s) can never be pre-approved "
                                   "in an away job — it is irreversible"
                                   % (index, step["tool"]))}
    base = Path(data_dir) if data_dir is not None else _DATA_DIR
    own_ledger = ledger if ledger is not None else TaskLedger()
    # (1) The memory: a ledger task with the full step definitions.
    task = Task(title=name, classification="away",
                steps=[StepDef(tool=str(s["tool"]),
                               args=dict(s.get("args", {}) or {}),
                               label=str(s.get("label") or s["tool"]))
                       for s in steps])
    try:
        own_ledger.upsert_task(task)
    except Exception as exc:  # noqa: BLE001 — no ledger, no job
        return {"ok": False,
                "reason": "ledger task could not be created: %s" % exc}
    # D6: overlapping jobs queue behind the first.
    queued_after, overlap_reason = check_away_overlap(
        job_id, list(targets or []))
    # (2) The permission: a manifest naming exactly the tools /
    # data / side effects those steps may use, kind "away", and
    # the ledger task id. Narrow by construction: allowed_tools
    # is exactly the steps' tools, nothing more.
    payload = {
        "job_id": job_id,
        "kind": "away",
        "steps": [{"tool": str(s["tool"]),
                   "args": dict(s.get("args", {}) or {}),
                   "label": str(s.get("label") or s["tool"])}
                  for s in steps],
        "ledger_task_id": task.id,
        "max_duration_s": max_duration_s,
        "pre_approved": pre,
        "targets": [str(t) for t in (targets or [])],
    }
    if queued_after:
        payload["queued_after"] = queued_after
    manifest = create_manifest(
        job_id, name,
        allowed_tools=sorted({str(s["tool"]) for s in steps}),
        allowed_data=["away_report_store"],
        side_effects=["run_tool", "store_away_report"],
        confirm_required=True,
        payload=payload)
    ok, reason = store_manifest(manifest, known_tools=known_tools)
    if not ok:
        # Either half missing is a refusal: roll the ledger task
        # back so no orphan task can ever run unattended. A fresh
        # task is "pending", not interrupted, so abandon_record
        # (interrupted-only) cannot take it — instead the task is
        # re-recorded as cancelled, which is honest history: it
        # was created, its manifest could not be stored, it will
        # never run.
        try:
            task.state = "cancelled"
            own_ledger.upsert_task(task)
        except Exception:  # noqa: BLE001 — rollback best-effort
            pass
        return {"ok": False, "reason": reason}
    _record_run("scheduled_agent_run", {
        "job_id": job_id, "kind": "away", "ok": True,
        "ledger_task_id": task.id,
        "queued_after": queued_after or "",
        "reason": overlap_reason,
    })
    return {"ok": True, "job_id": job_id, "task_id": task.id,
            "queued_after": queued_after or ""}


def _run_away_job(job_id, manifest, payload, registry):
    """Run an away job's steps under its manifest, then report.

    Mirrors _run_steps_job's dispatch (funnel execute, halt on
    refusal) with the away rules layered on: queued jobs wait,
    gated/irreversible steps without pre-approval pause with
    pending_approval, max_duration pauses with needs_you, and
    EVERY run — done, partial, stopped, failed, refused — ends in
    exactly one saved report built from ledger-verified outcomes.
    """
    started_at = datetime.datetime.now().isoformat(timespec="seconds")
    started_mono = time.monotonic()
    # The scheduler fires with the manifest payload, but run_job may
    # also be called with just {job_id, kind} — the manifest payload
    # is the fallback for every away field.
    mpayload = manifest.get("payload") or {}
    merged = dict(mpayload)
    if isinstance(payload, dict):
        for key, value in payload.items():
            if value not in (None, "", [], {}):
                merged[key] = value
    payload = merged
    ledger_task_id = str(payload.get("ledger_task_id") or "")

    def _finish(status, results, refusal_reason=""):
        report = build_away_report_for_steps(
            job_id, payload.get("steps") or [], results, status=status,
            started_at=started_at,
            finished_at=datetime.datetime.now().isoformat(timespec="seconds"),
            ledger_task_id=ledger_task_id,
            refusal_reason=refusal_reason)
        ok, saved = save_away_report(report)
        _record_run("scheduled_agent_run", {
            "job_id": job_id, "kind": "away",
            "ok": status in ("done", "partial", "stopped"),
            "status": status, "ledger_task_id": ledger_task_id,
            "report_saved": bool(ok), "report_path": saved if ok else "",
            "reason": refusal_reason,
        })
        return {"ok": status in ("done", "partial", "stopped"),
                "job_id": job_id, "kind": "away", "status": status,
                "report": report, "report_saved": bool(ok),
                "reason": refusal_reason}

    if "run_tool" not in manifest.get("side_effects", []):
        reason = "manifest does not allow running tools"
        _record_run("scheduled_agent_run", {
            "job_id": job_id, "kind": "away", "ok": False,
            "reason": reason})
        return _finish("refused", [], refusal_reason=reason)
    queued_after = payload.get("queued_after")
    if queued_after:
        _report, err = load_away_report(queued_after)
        if err is not None:
            return {"ok": False, "job_id": job_id, "kind": "away",
                    "status": "queued",
                    "reason": ("queued behind job %r — it has no report "
                               "yet, so this job waits" % queued_after),
                    "queued_after": queued_after}
    allowed = set(manifest.get("allowed_tools", []))
    steps = payload.get("steps") or []
    if not isinstance(steps, list) or not steps:
        reason = "away job has no steps"
        _record_run("scheduled_agent_run", {
            "job_id": job_id, "kind": "away", "ok": False,
            "reason": reason})
        return _finish("refused", [], refusal_reason=reason)
    max_duration = payload.get("max_duration_s") or _AWAY_DEFAULT_MAX_DURATION_S
    pre_approved = set(payload.get("pre_approved") or [])
    results = []
    for index, step in enumerate(steps):
        if not isinstance(step, dict) or not isinstance(step.get("tool"), str):
            results.append({"step": index, "tool": "",
                            "status": "failed",
                            "reason": "step %d is not a tool call" % index})
            for rest in range(index + 1, len(steps)):
                results.append({"step": rest,
                                "tool": str(steps[rest].get("tool") or ""),
                                "status": "unknown",
                                "reason": "never reached — the run stopped"})
            return _finish("failed", results,
                           refusal_reason="step %d is not a tool call" % index)
        tool = step["tool"]
        args = step.get("args", {}) or {}
        # D6: max_duration pauses with needs_you, never open-ended.
        if time.monotonic() - started_mono > max_duration:
            results.append({
                "step": index, "tool": tool, "status": "needs_you",
                "label": str(step.get("label") or tool),
                "what": str(step.get("label") or tool),
                "reason": ("still running after %s seconds — say continue "
                           "or stop" % max_duration),
                "what_to_say": "Say continue or stop for this job."})
            for rest in range(index + 1, len(steps)):
                results.append({"step": rest,
                                "tool": str(steps[rest].get("tool") or ""),
                                "status": "unknown",
                                "reason": "never reached — the job paused"})
            return _finish("partial", results)
        if tool not in allowed:
            results.append({"step": index, "tool": tool, "status": "refused",
                            "reason": "tool %r is outside the manifest — "
                                      "refused, not run" % tool})
            for rest in range(index + 1, len(steps)):
                results.append({"step": rest,
                                "tool": str(steps[rest].get("tool") or ""),
                                "status": "unknown",
                                "reason": "never reached — the run stopped"})
            return _finish("refused", results,
                           refusal_reason="tool %r is outside the manifest"
                                          % tool)
        # D2: a gated/irreversible step without a per-job
        # pre-approval pauses with pending_approval — it never
        # runs unconfirmed and never silently skips.
        if (_away_step_needs_preapproval(tool, args)
                and index not in pre_approved):
            results.append({
                "step": index, "tool": tool, "status": "needs_you",
                "label": str(step.get("label") or tool),
                "what": str(step.get("label") or tool),
                "reason": ("needs your approval first — away jobs never "
                           "run a gated step unconfirmed"),
                "what_to_say": ("Say approve step %d, or stop this job."
                                % (index + 1))})
            for rest in range(index + 1, len(steps)):
                results.append({"step": rest,
                                "tool": str(steps[rest].get("tool") or ""),
                                "status": "unknown",
                                "reason": "never reached — waiting for you"})
            return _finish("partial", results)
        t0 = time.monotonic()
        try:
            result = registry.execute(tool, args)
        except Exception as exc:  # noqa: BLE001 — a dead funnel is a failed step
            result = {"status": "error", "kind": "exception",
                      "message": str(exc)}
        duration_ms = int(round((time.monotonic() - t0) * 1000))
        if not isinstance(result, dict) or result.get("status") != "success":
            reason = ""
            if isinstance(result, dict):
                reason = str(result.get("message") or result.get("kind")
                             or "funnel refused the step")
            results.append({"step": index, "tool": tool, "status": "failed",
                            "label": str(step.get("label") or tool),
                            "reason": reason, "kind": str(
                                result.get("kind") if isinstance(result, dict)
                                else "unknown")})
            for rest in range(index + 1, len(steps)):
                results.append({"step": rest,
                                "tool": str(steps[rest].get("tool") or ""),
                                "status": "unknown",
                                "reason": "never reached — the run stopped"})
            return _finish("failed", results,
                           refusal_reason="step %d (%s) refused: %s"
                                          % (index, tool, reason))
        results.append({"step": index, "tool": tool, "status": "success",
                        "label": str(step.get("label") or tool),
                        "verified_how": "funnel success in %d ms"
                                        % duration_ms})
    return _finish("done", results)


def operative_agent_handler(payload):
    """The scheduler handler (registered under HANDLER_NAME): the
    function the engine calls when a job fires. Never raises — an
    unexpected failure is recorded and returned as a dict, so the
    engine's missed log does not mistake a policy refusal for an
    engine error."""
    try:
        return run_job(payload)
    except Exception as exc:  # noqa: BLE001 — the handler never raises
        job_id = payload.get("job_id") if isinstance(payload, dict) else None
        _record_run("scheduled_agent_run", {
            "job_id": job_id, "kind": None, "ok": False,
            "reason": "agent error: %s" % exc,
        })
        return {"ok": False, "reason": "agent error: %s" % exc}


def ensure_engine_running():
    """Start the engine (idempotent) so persisted jobs fire after a
    restart, with the operative-agent handler registered. This is
    the app-startup hook: call it once at startup. Returns the
    engine's start result."""
    try:
        from .desktop import job_scheduler
    except Exception as exc:  # noqa: BLE001 — no scheduler module, no engine
        return {"ok": False, "reason": "engine_unavailable",
                "detail": "job_scheduler unavailable: %s" % exc}
    try:
        job_scheduler.register_handler(HANDLER_NAME, operative_agent_handler)
    except Exception as exc:  # noqa: BLE001 — registration failure is honest
        return {"ok": False, "reason": "handler registration failed",
                "detail": str(exc)}
    return job_scheduler.start()


# ---------------------------------------------------------------------------
# Tool: scheduled_agents
# ---------------------------------------------------------------------------

def _scheduler():
    """The scheduler module (lazy import — the engine is heavy)."""
    from .desktop import job_scheduler
    return job_scheduler


def _find_job(job_scheduler, job_id):
    """The listed job with this id, or None (plus the list error)."""
    listed = job_scheduler.list_jobs()
    if not isinstance(listed, dict) or not listed.get("ok"):
        return None, listed
    for job in listed.get("jobs", []):
        if isinstance(job, dict) and job.get("job_id") == job_id:
            return job, listed
    return None, listed


def _collect_reminders():
    """(reminders, error-or-None): the ProactiveScheduler's reminders,
    each tagged source="reminder" + address=label. Never raises — a
    failure reads as an empty list plus the error, so one broken
    source never hides the other two (GAPS-26, S-V6)."""
    try:
        from .scheduler import scheduler as _sched
        out = []
        for r in _sched.get_all_reminders():
            entry = dict(r)
            entry["source"] = "reminder"
            entry["address"] = r.get("label")
            out.append(entry)
        return out, None
    except Exception as exc:  # noqa: BLE001 — a broken source reports, never raises
        return [], "reminders unreadable: %s" % exc


def _collect_routines():
    """(routines, error-or-None): the scheduled routines from
    data/routines.json with their next run (planner.next_run) and
    last run (routine_state.json), each tagged source="routine" +
    address=name. Routines with no schedule are listed too (their
    next_run is None) — an unscheduled routine is still a job the
    user owns. Times are local wall time, the same rendering the
    reminders list uses. Never raises (GAPS-26, S-V6)."""
    try:
        from .brain import planner as _planner
        from .brain import routine_scheduler as _rs
        import datetime as _dt
        state = _rs._load_state()
        now = _dt.datetime.now()
        out = []
        for routine in _planner.get_routines():
            if not isinstance(routine, dict):
                continue
            name = routine.get("name")
            last_raw = state.get(name) if isinstance(name, str) else None
            last = _rs._parse_iso(last_raw) if last_raw else None
            try:
                nxt = _planner.next_run(routine, now, last)
            except Exception:  # noqa: BLE001 — an unparseable schedule reads as None
                nxt = None
            out.append({
                "name": name,
                "schedule": routine.get("schedule"),
                "next_run": (nxt.strftime("%Y-%m-%d %H:%M")
                             if nxt is not None else None),
                "last_run": (last.strftime("%Y-%m-%d %H:%M")
                             if last is not None else None),
                "source": "routine",
                "address": name,
            })
        return out, None
    except Exception as exc:  # noqa: BLE001 — a broken source reports, never raises
        return [], "routines unreadable: %s" % exc


# ---------------------------------------------------------------------------
# RET-2: named saved routines — save_routine / run_routine actions
# ---------------------------------------------------------------------------


def _routine_job_id(name):
    """The transient manifest's job id for a routine run."""
    return "routine:%s" % name


def render_routine_steps_for_confirmation(steps):
    """Render a routine's steps for the save confirmation: one line
    per step, tool + args, redacted by the same H22 rules the
    confirm popup uses (confirm_gate_scrub.summarize_args — a
    secret-looking value is masked wherever it appears, and a
    sensitive exact key is masked too). `steps` may be the parsed
    list or the raw JSON string the caller passed; an unparseable
    value renders as-is — the save handler refuses it afterwards,
    but the human still sees what was asked. A name-only confirm
    is not a confirmation: the caller must show this list."""
    from .confirm_gate_scrub import summarize_args
    parsed = steps
    if isinstance(steps, str):
        try:
            parsed = json.loads(steps)
        except Exception:  # noqa: BLE001 — render the raw value
            return "steps: %s" % steps
    if not isinstance(parsed, list):
        return "steps: %r" % (steps,)
    lines = []
    for index, step in enumerate(parsed):
        if not isinstance(step, dict) or not isinstance(step.get("tool"), str):
            lines.append("%d. (not a tool call: %r)" % (index + 1, step))
            continue
        args = step.get("args") or {}
        if not isinstance(args, dict):
            lines.append("%d. %s (args not an object: %r)"
                         % (index + 1, step["tool"], args))
            continue
        line = "%d. %s %s" % (index + 1, step["tool"],
                              summarize_args(args, limit=1000))
        when = step.get("when")
        if isinstance(when, dict) and when.get("tool"):
            line += " [only when %s succeeds" % when["tool"]
            if when.get("expect_contains"):
                line += " and its result contains %r" % (
                    when["expect_contains"],)
            line += "]"
        on_fail = step.get("on_fail")
        if on_fail == "skip":
            line += " [on failure: skip]"
        elif on_fail == "halt":
            line += " [on failure: stop the routine]"
        elif isinstance(on_fail, dict) and on_fail.get("goto"):
            line += " [on failure: jump to step %s]" % on_fail["goto"]
        check = step.get("check")
        if isinstance(check, dict) and check:
            line += " [result must match %s]" % (
                ", ".join("%s=%r" % item for item in check.items()),)
        if isinstance(step.get("expect"), str) and step["expect"].strip():
            line += " [expected: %s]" % step["expect"].strip()
        lines.append(line)
    return "\n".join(lines)


def _validate_routine_steps(steps, registry):
    """Validate every step against the registry: the tool must
    exist and its args must validate against its schema. Returns
    (ok, reason) — the save and the run both refuse whole on the
    first dead step, with the step named. `registry` may be a fake
    with validate_args (the suite/prover pass one); None means the
    live registry."""
    if registry is None:
        from .funnel.tools_registry import tools as _tools
        registry = _tools
    expanded = []
    for step in steps:
        expanded.append(step)
        when = step.get("when") if isinstance(step, dict) else None
        if isinstance(when, dict) and isinstance(when.get("tool"), str):
            expanded.append({"tool": when["tool"],
                             "args": when.get("args") or {}})
    for index, step in enumerate(expanded):
        tool = step.get("tool")
        args = step.get("args") or {}
        if not isinstance(args, dict):
            return False, ("step %d (%s): args must be an object"
                           % (index + 1, tool))
        try:
            err = registry.validate_args(tool, args)
        except Exception as exc:  # noqa: BLE001 — no validation, no trust
            return False, ("step %d (%s): args could not be validated: %s"
                           % (index + 1, tool, exc))
        if err is not None:
            return False, "step %d (%s): %s" % (index + 1, tool, err)
    return True, None


def _save_routine_action(name, steps, schedule, registry=None):
    """save_routine's work, separated from the handler so the suite
    and prover can drive it with a fake registry. Validates the
    steps against the registry, then saves through
    planner_routines.save_routine — which re-parses the steps and
    the schedule, refuses an unparseable schedule whole, and
    preserves a stored schedule when none is given (the
    preserve-schedule rule: a re-save without a schedule must not
    silently unschedule). Returns the tool-shaped dict; "replaces"
    is True when the name already existed (the planner's verb
    says "updated")."""
    from .brain import planner_routines as _proutines
    clean = str(name or "").strip()
    if not clean:
        return {"ok": False, "reason": "save_routine needs a name"}
    parsed, error = _proutines._parse_actions(steps)
    if error:
        return {"ok": False,
                "reason": "could not save routine %r: %s" % (clean, error)}
    ok, reason = _validate_routine_steps(parsed, registry)
    if not ok:
        return {"ok": False,
                "reason": "could not save routine %r: %s" % (clean, reason)}
    result = _proutines.save_routine(clean, parsed, schedule)
    if result.startswith(("Could not save", "Cannot save")):
        return {"ok": False, "reason": result}
    replaces = " updated " in result
    record = next((r for r in _proutines.get_routines()
                   if _proutines.routine_name_key(r.get("name", "")) == _proutines.routine_name_key(clean)), {})
    return {"ok": True, "routine": clean, "steps": len(parsed),
            "schedule": record.get("schedule_text"),
            "replaces": replaces, "message": result}


def _routine_report(name, steps, result, elapsed_ms, manifest_note):
    """Build the run report: one outcome per step (done / refused /
    failed / not_run), elapsed time, step count, and a speakable
    summary. The outcome mapping, from the funnel's result: status
    "success" is done; a halted step whose funnel kind is a refusal
    (refused / not_confirmed / confirm_refused) is refused; any
    other halt is failed, carrying the funnel's reason verbatim.
    Steps after the halt never ran — they are not_run, never
    silently counted as done. The durations are execution times
    only; v1 has no user-supplied baseline, so no comparison
    against doing it by hand is ever made."""
    ran = result.get("steps") or []
    halted_at = result.get("halted_at")
    halted = result.get("halted_step") or {}
    given = result.get("outcomes")
    if isinstance(given, list) and len(given) == len(steps):
        outcomes = []
        for index, step in enumerate(steps):
            record = given[index] if isinstance(given[index], dict) else {}
            outcome = record.get("outcome") or "not_run"
            outcomes.append({
                "tool": step.get("tool"), "outcome": outcome,
                "reason": record.get("reason") or (
                    ("routine stopped at step %d" % (halted_at + 1))
                    if outcome == "not_run" and halted_at is not None
                    else ""),
                "duration_ms": record.get("duration_ms")})
    else:
        outcomes = []
        for index, step in enumerate(steps):
            tool = step.get("tool")
            if index < len(ran):
                record = ran[index]
                outcomes.append({"tool": tool, "outcome": "done",
                                 "reason": "",
                                 "duration_ms": record.get("duration_ms")})
            elif halted_at is not None and index == halted_at:
                kind = halted.get("kind") or ""
                status = halted.get("status") or ""
                refused = (status == "refused"
                           or kind in ("refused", "not_confirmed",
                                       "confirm_refused"))
                outcomes.append({"tool": tool,
                                 "outcome": "refused" if refused else "failed",
                                 "reason": halted.get("reason") or "",
                                 "duration_ms": halted.get("duration_ms")})
            else:
                outcomes.append({
                    "tool": tool, "outcome": "not_run",
                    "reason": ("routine stopped at step %d" % (halted_at + 1))
                              if halted_at is not None else "",
                    "duration_ms": None})
    seconds = elapsed_ms / 1000.0
    count = len(steps)
    plural = "" if count == 1 else "s"
    done_count = sum(1 for o in outcomes if o["outcome"] == "done")
    skipped_count = sum(1 for o in outcomes if o["outcome"] == "skipped")
    if result.get("ok") and done_count == count:
        summary = ("Routine '%s' ran %d step%s in %.1f seconds: all done."
                   % (name, count, plural, seconds))
    elif result.get("ok"):
        parts = ["%d done" % done_count]
        if skipped_count:
            parts.append("%d skipped" % skipped_count)
        not_run_count = sum(
            1 for o in outcomes if o["outcome"] == "not_run")
        if not_run_count:
            parts.append("%d did not run" % not_run_count)
        summary = ("Routine '%s' finished %d step%s in %.1f seconds: %s."
                   % (name, count, plural, seconds, ", ".join(parts)))
    elif halted_at is not None:
        halted_outcome = outcomes[halted_at]
        remaining = sum(1 for o in outcomes if o["outcome"] == "not_run")
        summary = ("Routine '%s' ran %d of %d steps in %.1f seconds, then "
                   "stopped at step %d (%s): %s — %s."
                   % (name, done_count + skipped_count + 1, count, seconds,
                      halted_at + 1,
                      halted_outcome["tool"], halted_outcome["outcome"],
                      halted_outcome["reason"]))
        if remaining:
            summary += (" The remaining %d step%s did not run."
                        % (remaining, "" if remaining == 1 else "s"))
    else:
        summary = ("Routine '%s' did not run: %s"
                   % (name, result.get("reason") or "refused"))
    report = {"ok": bool(result.get("ok")), "routine": name,
              "steps": outcomes, "steps_total": count,
              "steps_run": sum(
                  1 for o in outcomes if o["outcome"] != "not_run"),
              "elapsed_ms": elapsed_ms, "halted_at": halted_at,
              "halt_reason": result.get("reason") if not result.get("ok") else None,
              "summary": summary}
    if manifest_note:
        report["manifest_note"] = manifest_note
    return report


def _create_away_job_action(job_id, name, steps, registry=None):
    """create_away_job's work, separated from the handler so the suite
    and prover can drive it with a fake registry. Parses the steps
    (a list of {tool, args} calls, or a JSON string of the same —
    the save_routine shape), validates every step against the live
    registry, then creates the away job: ledger task + manifest,
    together. No pre-approvals are ever passed from the voice path
    (there is no pre_approved property on this tool): a gated or
    irreversible step without one pauses with pending_approval
    instead of running — the D2-safe default. Returns the
    tool-shaped dict."""
    from .brain import planner_routines as _proutines
    clean_id = str(job_id or "").strip()
    if not clean_id:
        return {"ok": False, "reason": "create_away_job needs a job_id"}
    clean_name = str(name or "").strip()
    if not clean_name:
        return {"ok": False, "reason": "create_away_job needs a name"}
    parsed, error = _proutines._parse_actions(steps)
    if error:
        return {"ok": False,
                "reason": "could not create away job %r: %s" % (clean_id, error)}
    ok, reason = _validate_routine_steps(parsed, registry)
    if not ok:
        return {"ok": False,
                "reason": "could not create away job %r: %s" % (clean_id, reason)}
    return create_away_job(clean_id, clean_name, parsed)


def _away_report_action(job_id):
    """away_report's work: read back a saved away-job completion
    report as the speech generated FROM the saved record (the
    spoken report and the file agree by construction). With a
    job_id, that job's report; without one, the latest report.
    A job with no saved report yet is named, never invented."""
    clean_id = str(job_id or "").strip()
    if clean_id:
        report, _err = load_away_report(clean_id)
        if report is None:
            return {"ok": False,
                    "reason": "no away report for job %r yet" % clean_id}
        return {"ok": True, "job_id": clean_id, "report": report,
                "speech": away_report_speech(report)}
    reports = list_away_reports()
    if not reports:
        return {"ok": False, "reason": "no away reports saved yet"}
    report = reports[0]
    return {"ok": True, "job_id": str(report.get("job_id") or ""),
            "report": report, "speech": away_report_speech(report)}


def _missed_action():
    """missed's work: turn the engine's persisted missed log into
    owner-readable missed-job reports (W-36).

    Each missed job becomes an away_missed_report — the report
    whose "missed" speech branch had no production caller — built
    from the job's manifest steps when one survives, saved into
    the away-reports store (so the startup offer and the
    away_report action read it back), and spoken via
    away_report_speech. A job with a saved report already reuses
    it instead of saving a duplicate. A missed job with no
    manifest contributes its id + scheduled time only — the
    report says what was missed, never invents steps. The speech
    carries the run-late-or-skip offer ("Say run it now, or skip
    it") from away_report_speech itself.
    """
    job_scheduler = _scheduler()
    missed = job_scheduler.get_missed()
    missed_jobs = (missed.get("missed", [])
                   if isinstance(missed, dict) else [])
    if not missed_jobs:
        return {"ok": True, "missed": 0, "reports": [],
                "speech": "No scheduled jobs were missed."}
    manifests, _manifests_error = load_manifests()
    reports = []
    speeches = []
    for job in missed_jobs:
        if not isinstance(job, dict):
            continue
        job_id = str(job.get("job_id") or job.get("id") or "").strip()
        if not job_id:
            continue
        saved, _err = load_away_report(job_id)
        if saved is not None:
            reports.append(saved)
            speeches.append(away_report_speech(saved))
            continue
        manifest = (manifests.get(job_id)
                    if isinstance(manifests, dict) else None)
        payload = (manifest or {}).get("payload") or {}
        steps = payload.get("steps") or []
        report = away_missed_report(
            job_id,
            job.get("scheduled_at") or job.get("recorded_at") or "",
            job.get("reason") or "",
            steps=steps,
            ledger_task_id=str(payload.get("ledger_task_id") or ""))
        ok, _path = save_away_report(report)
        if not ok:
            # An unsaved report is still spoken — the save is
            # what makes it re-readable, not what makes it true.
            pass
        reports.append(report)
        speeches.append(away_report_speech(report))
    if not reports:
        return {"ok": True, "missed": len(missed_jobs), "reports": [],
                "speech": ("The missed jobs are recorded, but I "
                           "couldn't read any of them — ask for the "
                           "job list and I'll name them.")}
    return {"ok": True, "missed": len(reports), "reports": reports,
            "speech": " ".join(speeches)}


def _run_routine_action(name, registry=None):
    from .brain import planner_routines as _proutines
    claim = _proutines.claim_routine_run(name)
    if claim is False:
        return {"ok": False,
                "reason": _proutines.routine_claim_refusal_text(
                    str(name or "").strip())}
    try:
        return _run_routine_action_claimed(name, registry=registry)
    finally:
        _proutines.release_routine_run(claim)


def _run_routine_action_claimed(name, registry=None):
    """run_routine's work, separated from the handler so the suite
    and prover can drive it with a fake registry. The run action
    itself is free (dispatch); each gated STEP is confirmed at run
    time by the funnel — the creation-time confirmation covered
    the routine's SHAPE only, never a blanket pre-approval of
    future runs. At run start every step is re-validated against
    the live registry; a step whose tool no longer exists (or
    whose args no longer validate) refuses the run WHOLE, before
    anything runs. The run goes through run_job under a transient
    manifest whose allowed_tools is exactly the routine's steps;
    the manifest is deleted in a finally (an orphan from a crash
    is overwritten by the next run's upsert, and the args are
    already durably stored in data/routines.json)."""
    from .brain import planner_routines as _proutines
    clean = str(name or "").strip()
    if not clean:
        return {"ok": False, "reason": "run_routine needs a name"}
    routine = next((r for r in _proutines.get_routines()
                    if _proutines.routine_name_key(r.get("name", "")) == _proutines.routine_name_key(clean)),
                   None)
    if routine is None:
        return {"ok": False,
                "reason": "no routine named %r — save one first" % clean}
    clean = str(routine.get("name") or clean)
    steps = routine.get("actions") or []
    if not steps:
        return {"ok": False,
                "reason": "routine %r has no steps" % clean}
    ok, reason = _validate_routine_steps(steps, registry)
    if not ok:
        return {"ok": False,
                "reason": ("routine %r cannot run: %s — the routine has "
                           "changed since it was saved; save it again to "
                           "fix it" % (clean, reason))}
    probes = [{"tool": step["when"]["tool"],
               "args": step["when"].get("args") or {}}
              for step in steps
              if isinstance(step.get("when"), dict)
              and isinstance(step["when"].get("tool"), str)]
    ok, reason = _validate_routine_steps(probes, registry)
    if not ok:
        return {"ok": False,
                "reason": ("routine %r cannot run: its 'when' probe "
                           "is invalid: %s" % (clean, reason))}
    tools = []
    for step in steps:
        if step.get("tool") not in tools:
            tools.append(step.get("tool"))
    for probe in probes:
        if probe["tool"] not in tools:
            tools.append(probe["tool"])
    job_id = _routine_job_id(clean)
    payload = {"job_id": job_id, "kind": "steps", "steps": steps}
    manifest = create_manifest(
        job_id, "routine: %s" % clean, allowed_tools=tools,
        allowed_data=[], side_effects=["run_tool"],
        confirm_required=True, payload=payload)
    if registry is None:
        from .funnel.tools_registry import tools as _tools
        registry = _tools
    known = {d["name"] for d in registry.get_declarations()}
    stored, store_reason = store_manifest(manifest, known_tools=known)
    if not stored:
        return {"ok": False,
                "reason": "could not build the run manifest: %s"
                          % store_reason}
    t0 = time.monotonic()
    manifest_note = None
    try:
        result = run_job(payload, registry=registry)
    finally:
        deleted, delete_reason = delete_manifest(job_id)
        if not deleted:
            manifest_note = "manifest not removed: %s" % delete_reason
    elapsed_ms = int(round((time.monotonic() - t0) * 1000))
    return _routine_report(clean, steps, result, elapsed_ms, manifest_note)


def _plain_job_reason(result) -> str:
    if not isinstance(result, dict):
        return "the scheduler returned an unexpected result"
    reason = str(result.get("reason") or "").strip()
    if reason == "engine_unavailable":
        return ("the scheduling engine is not available in this "
                "install, so timed jobs cannot be read or changed "
                "here; restart VYUK, and if it still says this, "
                "the install needs repair")
    return reason or "the scheduler gave no reason"


def scheduled_agents(action, job_id="", timezone=DIGEST_TIMEZONE,
                     name="", steps=None, schedule=None):
    """The user-facing tool. Actions: list / status / setup_digest /
    cancel / run_now / digest / save_routine / run_routine /
    create_away_job / away_report / missed / nudge.
    setup_digest, cancel, run_now, save_routine and create_away_job are
    confirm-gated (the args-aware branch in tools_gate.py); the
    other five are free reads, except run_routine, which is free
    dispatch — the run itself asks nothing, but every gated STEP
    still asks at run time through the funnel. nudge enrols the
    daily nudge (confirm-gated, like setup_digest) and reports the
    enrolment when already enrolled. list is the ONE
    listing for all three schedulers (agent jobs, reminders,
    routines — each entry tagged with its source and address);
    status reports misfires in detail (missed_jobs +
    missed_reminders), not just a count (GAPS-26, S-V6)."""
    if action not in _ACTIONS:
        return {"ok": False,
                "reason": "unknown action %r (actions: %s)"
                          % (action, ", ".join(_ACTIONS))}
    if action == "list":
        job_scheduler = _scheduler()
        listed = job_scheduler.list_jobs()
        if not isinstance(listed, dict) or not listed.get("ok"):
            return {"ok": False,
                    "reason": "could not list jobs: %s"
                              % _plain_job_reason(listed)}
        manifests, err = load_manifests()
        jobs = []
        for job in listed.get("jobs", []):
            entry = dict(job)
            manifest = manifests.get(entry.get("job_id")) if err is None else None
            entry["manifest"] = manifest.get("name") if manifest else None
            entry["has_manifest"] = manifest is not None
            # GAPS-26 (S-V6): the unified listing — every entry
            # carries its source and its address, so the three
            # schedulers (agent jobs: job_id, reminders: label,
            # routines: name) read as one list, not three.
            entry["source"] = "agent_job"
            entry["address"] = entry.get("job_id")
            jobs.append(entry)
        reminders, reminders_error = _collect_reminders()
        routines, routines_error = _collect_routines()
        return {"ok": True, "jobs": jobs,
                "reminders": reminders,
                "routines": routines,
                "manifests": len(manifests) if err is None else 0,
                "manifests_error": err,
                "reminders_error": reminders_error,
                "routines_error": routines_error}
    if action == "status":
        job_scheduler = _scheduler()
        status = job_scheduler.engine_status()
        listed = job_scheduler.list_jobs()
        missed = job_scheduler.get_missed()
        missed_jobs = (missed.get("missed", [])
                       if isinstance(missed, dict) else [])
        # GAPS-26 (S-V6): misfire reporting is the DETAILS, not a
        # count — the missed jobs (persisted across restarts) and
        # the missed reminders (get_missed_events had no production
        # consumer before this) are both surfaced here.
        try:
            from .scheduler import scheduler as _sched
            missed_reminders = _sched.get_missed_events()
            missed_reminders_error = None
        except Exception as exc:  # noqa: BLE001 — a broken source reports
            missed_reminders = []
            missed_reminders_error = "missed reminders unreadable: %s" % exc
        manifests, err = load_manifests()
        last = load_last_digest()
        return {"ok": True,
                "engine": status,
                "jobs": (len(listed.get("jobs", []))
                         if isinstance(listed, dict) and listed.get("ok") else 0),
                "manifests": len(manifests) if err is None else 0,
                "manifests_error": err,
                "missed": len(missed_jobs),
                "missed_jobs": missed_jobs,
                "missed_reminders": missed_reminders,
                "missed_reminders_error": missed_reminders_error,
                "last_digest": ({
                    "id": last["id"], "at": last["at"],
                    "kind": last["kind"], "words": last["words"],
                    "spoken": last["spoken"].get("ok", False),
                } if last else None)}
    if action == "digest":
        last = load_last_digest()
        if last is None:
            return {"ok": False, "reason": "no digest stored yet"}
        return {"ok": True, "digest": last}
    if action == "setup_digest":
        try:
            ZoneInfo(timezone)
        except Exception:  # noqa: BLE001 — ZoneInfo raises on bad names
            return {"ok": False,
                    "reason": "unknown timezone %r" % timezone}
        job_scheduler = _scheduler()
        existing, listed = _find_job(job_scheduler, DIGEST_JOB_ID)
        if isinstance(listed, dict) and not listed.get("ok"):
            return {"ok": False,
                    "reason": "could not check existing jobs: %s"
                              % _plain_job_reason(listed)}
        if existing is not None:
            return {"ok": False,
                    "reason": "morning digest is already set up "
                              "(next fire %s) — cancel it first"
                              % existing.get("next_fire")}
        manifest = digest_manifest()
        ok, reason = store_manifest(manifest)
        if not ok:
            return {"ok": False, "reason": "could not store manifest: %s" % reason}
        payload = {"job_id": DIGEST_JOB_ID, "kind": "digest"}
        scheduled = job_scheduler.schedule_cron(
            job_id=DIGEST_JOB_ID, handler=HANDLER_NAME, timezone=timezone,
            payload=payload,
            misfire_grace_time=DIGEST_MISFIRE_GRACE_SECONDS,
            name=DIGEST_JOB_NAME, hour=DIGEST_HOUR, minute=DIGEST_MINUTE)
        if not isinstance(scheduled, dict) or not scheduled.get("ok"):
            delete_manifest(DIGEST_JOB_ID)  # roll back: no orphan manifest
            return {"ok": False,
                    "reason": "could not schedule the digest: %s"
                              % _plain_job_reason(scheduled)}
        started = ensure_engine_running()
        result = {"ok": True, "job_id": DIGEST_JOB_ID,
                  "timezone": timezone, "hour": DIGEST_HOUR,
                  "minute": DIGEST_MINUTE,
                  "next_fire": scheduled.get("next_fire"),
                  "engine_running": started.get("running", False)}
        if not started.get("ok"):
            result["note"] = ("digest is persisted, but the engine could "
                              "not start (%s) — it will fire when the engine "
                              "starts" % _plain_job_reason(started))
        return result
    if action == "nudge":
        # Wave 4f (W-14): the voice enrolment for the daily nudge
        # — accept the opt-in at the stored time (or the 7am
        # default) and schedule the job, the same two calls the
        # Settings surface makes (set_opt_in + ensure_nudge_job).
        # The first-voice-task precondition belongs to the OFFER
        # (nudge_offer), not to enrolment: the Settings surface
        # already enrols on demand, and voice enrolment is the
        # same on-demand opt-in. When already enrolled, report
        # the enrolment instead of re-enrolling. The import is
        # function-level: daily_count imports this module for its
        # manifest helpers.
        from . import daily_count as _dc

        store = _dc.DailyCountStore()
        state = store.read()
        if state.get("opted_in"):
            job_scheduler = _scheduler()
            existing, listed = _find_job(job_scheduler, _dc.NUDGE_JOB_ID)
            if isinstance(listed, dict) and not listed.get("ok"):
                return {"ok": False,
                        "reason": "could not check existing jobs: %s"
                                  % _plain_job_reason(listed)}
            return {"ok": True, "enrolled": True,
                    "time": state.get("nudge_time")
                            or _dc.DEFAULT_NUDGE_TIME,
                    "next_fire": (existing.get("next_fire")
                                  if existing is not None else None)}
        try:
            _dc.accept_offer(store=store)
        except ValueError as exc:
            return {"ok": False, "reason": str(exc)}
        ensured = _dc.ensure_nudge_job(store=store, timezone=timezone)
        if not isinstance(ensured, dict) or not ensured.get("ok"):
            return {"ok": False,
                    "reason": _plain_job_reason(ensured)
                              if isinstance(ensured, dict)
                              else "could not schedule the nudge"}
        enrolled_state = store.read()
        return {"ok": True, "enrolled": True,
                "time": enrolled_state.get("nudge_time")
                        or _dc.DEFAULT_NUDGE_TIME,
                "next_fire": ensured.get("next_fire"),
                "engine_running": ensured.get("engine_running", False)}
    if action == "cancel":
        if not isinstance(job_id, str) or not job_id.strip():
            return {"ok": False, "reason": "cancel needs a job_id"}
        job_scheduler = _scheduler()
        cancelled = job_scheduler.cancel(job_id)
        if not isinstance(cancelled, dict) or not cancelled.get("ok"):
            return {"ok": False,
                    "reason": "could not cancel job %r: %s"
                              % (job_id, _plain_job_reason(cancelled))}
        ok, reason = delete_manifest(job_id)
        result = {"ok": True, "job_id": job_id,
                  "was_next": cancelled.get("next_run_time")}
        if not ok:
            result["manifest_note"] = "manifest not removed: %s" % reason
        return result
    if action == "run_now":
        if not isinstance(job_id, str) or not job_id.strip():
            return {"ok": False, "reason": "run_now needs a job_id"}
        job_scheduler = _scheduler()
        existing, listed = _find_job(job_scheduler, job_id)
        if isinstance(listed, dict) and not listed.get("ok"):
            return {"ok": False,
                    "reason": "could not check scheduled jobs: %s"
                              % _plain_job_reason(listed)}
        if existing is None:
            return {"ok": False,
                    "reason": "no scheduled job %r — set it up first" % job_id}
        manifest, err = get_manifest(job_id)
        if err is not None:
            return {"ok": False, "reason": "manifests store unreadable: %s" % err}
        if manifest is None:
            return {"ok": False,
                    "reason": "no manifest for job %r — refused, not run" % job_id}
        payload = manifest.get("payload")
        if not isinstance(payload, dict):
            return {"ok": False,
                    "reason": "manifest for job %r has no payload" % job_id}
        return run_job(payload)
    if action == "save_routine":
        return _save_routine_action(name, steps, schedule)
    if action == "run_routine":
        return _run_routine_action(name)
    if action == "create_away_job":
        return _create_away_job_action(job_id, name, steps)
    if action == "away_report":
        return _away_report_action(job_id)
    if action == "missed":
        return _missed_action()
    return {"ok": False, "reason": "unhandled action %r" % action}


def register_all(registry):
    """Register the tool and the scheduler handler. Called by the
    tool pack (tools_handlers_pack_waves._register_scheduled_agents_tools)."""
    registry.register(
        name="scheduled_agents",
        description=_TOOL_DESCRIPTION,
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "description": "list, status, setup_digest, cancel, run_now, digest, save_routine, run_routine, create_away_job, away_report, missed, or nudge",
                },
                "job_id": {
                    "type": "string",
                    "description": "Job id, for cancel, run_now, create_away_job and away_report (morning_digest for the digest)",
                },
                "timezone": {
                    "type": "string",
                    "description": "IANA timezone for setup_digest (default Asia/Kolkata)",
                },
                "name": {
                    "type": "string",
                    "description": "Routine name, for save_routine and run_routine; job name, for create_away_job",
                },
                "steps": {
                    "type": ["array", "string"],
                    "description": "Ordered steps for save_routine and create_away_job: a list of {tool, args} calls, or a JSON string of the same (frozen args — never re-resolved from live state)",
                },
                "schedule": {
                    "type": "string",
                    "description": "Schedule for save_routine ('daily HH:MM', 'interval 45m', 'once YYYY-MM-DD HH:MM'); omit on re-save to keep the stored schedule",
                },
            },
            "required": ["action"],
        },
        handler=scheduled_agents,
    )
    from .desktop import job_scheduler
    job_scheduler.register_handler(HANDLER_NAME, operative_agent_handler)
