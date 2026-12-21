"""Install polish (commercial Phase 2) — one honest home for the
three first-install facts a new user meets before VYUK herself
can explain anything.

1. SmartScreen / unsigned installer. VYUK ships unsigned: a code-
   signing certificate costs roughly $200-500/year and VYUK is a
   $0 product, so there is no certificate and Windows SmartScreen
   shows "Unknown publisher" for VYUK-Setup-1.0.0.exe. That is the
   expected path, not a fault in the download — but it must be
   explained BEFORE the user meets the dialog, in the installer
   itself (installer/smartscreen-note.txt, shown by Inno Setup's
   InfoBeforeFile) and in docs/installing-vyuk.md. The copy lives
   here so the installer note, the doc and any in-app surface
   cannot drift apart: tests pin the key phrases in all of them.
2. Brain-pack first-run progress. The Slim installer bundles
   Whisper and the Kokoro voice, not a brain pack: the Lite,
   Balanced and Quality brains download on first run from
   Hugging Face via the existing downloader, and must never
   block first use.
   describe_pack_progress() turns the pack_progress() snapshot
   into honest per-stage lines — what is downloading, how big,
   how far, what works meanwhile — using real byte counts only.
   It also names the upgrade: a PC that qualifies for a bigger
   brain is told so, with the plain fact that the Lite brain
   keeps working until the bigger one lands.
3. Updates. UPDATE_FEED_URL is the feed check() reads; the
   default is the GitHub Pages URL (the Pages site already
   serves the homepage and privacy policy). build_update_manifest()
   builds the manifest shape check() expects; signing is done
   offline by packaging/sign_manifest.py with the ONE release
   key whose public half is pinned in core/health/updater_verify.py.

Stdlib only, no Qt, no core imports at module level (config_spec
imports UPDATE_FEED_URL from here, so this module must not
import config_spec back). Functions that need live state take it
as arguments or import lazily.
"""

from __future__ import annotations

import json
import math

from .model_tiers import MODEL_TIERS

# --- Updates ------------------------------------------------------------
# The update feed check() reads. Hosted on GitHub Pages (the same
# site that already serves the homepage and privacy policy), as a
# release asset would be the alternative — Pages is the $0 host
# with no release attached yet. Env UPDATE_FEED_URL still
# overrides the default (see core/config_spec.py).
UPDATE_FEED_URL = "https://ththeaayur.github.io/VYUK/updates.json"
UPDATE_FEED_HOST = "ththeaayur.github.io"

# --- Installer ----------------------------------------------------------
INSTALLER_FILENAME = "VYUK-Setup-1.0.0.exe"
GITHUB_RELEASES_URL = "https://github.com/Ththeaayur/VYUK/releases"
# GitHub Releases caps a single asset file at 2 GiB. The installer
# .exe must stay under it whole — frozen app + bundled pack.
MAX_INSTALLER_ASSET_BYTES = 2_147_483_648

# --- SmartScreen / unsigned installer -----------------------------------
SMARTSCREEN_TITLE = (
    "Windows SmartScreen will ask about this installer — that is expected"
)
SMARTSCREEN_WHY = (
    "VYUK is not code-signed. A signing certificate costs roughly "
    "$200-500 a year and VYUK is free, so there is no certificate and "
    "Windows shows the publisher as \"Unknown publisher\". The warning "
    "means Microsoft does not recognise the publisher — it does not "
    "mean the file was checked and found harmful. Each new release "
    "may show it again until the installer builds reputation with "
    "Microsoft."
)
SMARTSCREEN_STEPS = (
    "Double-click VYUK-Setup-1.0.0.exe. Windows SmartScreen says "
    "\"Windows protected your PC\" and that Microsoft Defender "
    "SmartScreen prevented an unrecognized app from starting.",
    "Click \"More info\" — small print under the main text.",
    "Click \"Run anyway\". The VYUK installer opens.",
    "If you downloaded the file from anywhere other than the VYUK "
    "releases page (github.com/Ththeaayur/VYUK/releases), stop — "
    "do not click \"Run anyway\".",
)
# The one phrase the installer note, the user doc and the tests
# all share, so the click-through can never be described two
# different ways.
SMARTSCREEN_CLICK_PHRASE = "\"More info\", then \"Run anyway\""


def smartscreen_note_text() -> str:
    """The plain-text SmartScreen note (installer/smartscreen-note.txt
    is a copy of this text)."""
    lines = [SMARTSCREEN_TITLE, "", SMARTSCREEN_WHY, ""]
    for i, step in enumerate(SMARTSCREEN_STEPS, 1):
        lines.append(f"{i}. {step}")
    lines.append("")
    lines.append(
        "File to expect: VYUK-Setup-1.0.0.exe, from the VYUK "
        "releases page only.")
    return "\n".join(lines) + "\n"


# --- Lite pack ----------------------------------------------------------
# What the installer stages under assets/ as the bundled Lite pack
# (relative path, minimum acceptable bytes, kind). Kinds: "file"
# (one file over its floor), "tree" (an extracted folder whose
# total clears its floor AND whose acoustic model file clears
# 1 MB — the same plausibility rule wake_model_path() applies),
# "whisper" (a faster-whisper snapshot folder whose model.bin
# clears its floor). Floors are the same sanity floors the
# readiness checks use (core/voice/local_assets_*.py); the
# suite pins them equal so a floor change here cannot drift.
# The GGUF's SHA-256 is pinned in MODEL_TIERS["lite"].
LITE_PACK_FILES = (
    ("voices/kokoro/kokoro-v1.0.onnx", 1_000_000, "file"),
    ("voices/kokoro/voices-v1.0.bin", 100_000, "file"),
    ("whisper", 10_000_000, "whisper"),
)

# Warning line for the staging check: the installer .exe must stay
# under the 2 GiB asset cap whole, and the frozen app itself takes
# room — staged assets past this line leave too little for it.
LITE_PACK_WARN_BYTES = 1_500_000_000


def _clean_count(value) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return min(value, 10 ** 15) if value > 0 else 0
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    if not math.isfinite(number) or number <= 0:
        return 0
    return int(number)


def _clean_pct(value, done: int, total) -> int | None:
    total_clean = _clean_count(total)
    if total_clean:
        return max(0, min(100, int(100.0 * done / total_clean)))
    if not isinstance(value, bool):
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            number = None
        if number is not None and math.isfinite(number):
            return max(0, min(100, int(number)))
    return None


_HIDDEN_CHARS = frozenset(
    chr(code) for code in (
        *range(0x200B, 0x2010), *range(0x202A, 0x202F),
        *range(0x2060, 0x2065), 0xFEFF, *range(0x80, 0xA0)))


def _flat(value, cap: int = 200) -> str:
    text = "".join(ch for ch in str(value or "")
                   if ch not in _HIDDEN_CHARS)
    return " ".join(text.split())[:cap]


def _stage_state(stage) -> str:
    if not isinstance(stage, dict):
        return "waiting"
    state = stage.get("state")
    if not isinstance(state, str):
        return "waiting"
    return state.strip().casefold() or "waiting"


def format_bytes(num_bytes: int) -> str:
    """Human size, same rules as core/voice/local_assets.format_bytes
    ("3.3 GB", "812 MB", "0 B" — one decimal, trailing ".0"
    dropped). Kept here so the installer scripts and the progress
    text can format bytes without importing the voice stack."""
    def one(value: float) -> str:
        text = f"{value:.1f}"
        return text[:-2] if text.endswith(".0") else text

    num_bytes = min(_clean_count(num_bytes), 10**15)
    if num_bytes >= 1_000_000_000:
        return f"{one(num_bytes / 1_000_000_000)} GB"
    if num_bytes >= 1_000_000:
        return f"{one(num_bytes / 1_000_000)} MB"
    if num_bytes >= 1000:
        return f"{one(num_bytes / 1000)} KB"
    return f"{num_bytes} B"


_STAGE_NAMES = {
    "ears": "Listening (speech recognition)",
    "voice": "Voice",
    "brain": "Brain",
}
_TIER_LABELS = {"lite": "Lite", "balanced": "Balanced", "quality": "Large"}


def tier_of_filename(filename: str) -> str | None:
    """The tier a GGUF filename belongs to ("lite" / "balanced" /
    "quality"), or None for a custom file. The GUI uses it to name
    the tier of the bundled file without importing the model
    tables itself."""
    if not isinstance(filename, str):
        return None
    base = filename.replace("\\", "/").rstrip("/").split("/")[-1]
    for name, tier in MODEL_TIERS.items():
        if tier["file"].casefold() == base.casefold():
            return name
    return None


def _stage_line(stage: dict) -> str:
    if not isinstance(stage, dict):
        stage = {}
    stage_id = stage.get("stage")
    name = _STAGE_NAMES.get(stage_id, "Setup") \
        if isinstance(stage_id, str) else "Setup"
    state = _stage_state(stage)
    done = _clean_count(stage.get("done_bytes"))
    total = _clean_count(stage.get("total_bytes")) or None
    if total is not None:
        done = min(done, total)
    pct = _clean_pct(stage.get("pct"), done, total)
    if state == "done":
        return f"{name}: Done"
    if state == "paused":
        kept = f" \u2014 {format_bytes(done)} kept" if done else ""
        return f"{name}: Paused{kept} (resume any time)"
    if state in ("downloading", "partial"):
        verb = "Downloading" if state == "downloading" else "Partly downloaded"
        if total:
            pct_text = f" ({pct}%)" if pct is not None else ""
            return (f"{name}: {verb} \u2014 {format_bytes(done)} of "
                    f"{format_bytes(total)}{pct_text}")
        if done:
            return (f"{name}: {verb} \u2014 {format_bytes(done)} so far "
                    "(total size not known yet)")
        return f"{name}: {verb}\u2026"
    if state == "waiting":
        return f"{name}: Waiting"
    error = _flat(stage.get("error"))
    if error or state in ("failed", "error"):
        return (f"{name}: Couldn't download \u2014 {error}"
                if error else f"{name}: Couldn't download")
    return f"{name}: Waiting"


def upgrade_line(*, bundled_tier: str | None, ram_tier: str | None,
                 downloaded_tier: str | None) -> str | None:
    """The bigger-brain line for a Lite-bundled install, or None
    when there is nothing to offer. Only when the install actually
    shipped Lite (bundled_tier == "lite") and this PC qualifies
    for a bigger tier — never a guess about a download that is
    not happening."""
    if bundled_tier != "lite":
        return None
    if ram_tier not in ("balanced", "quality"):
        return None
    tier = MODEL_TIERS[ram_tier]
    label = _TIER_LABELS[ram_tier]
    order = ("lite", "balanced", "quality")
    if downloaded_tier in order and \
            order.index(downloaded_tier) > order.index(ram_tier):
        return None
    if downloaded_tier == ram_tier:
        return (f"The {label} brain ({tier['gb']} GB) is downloaded — "
                "it takes over on your next local connect.")
    return (f"This PC can run the {label} brain ({tier['gb']} GB). "
            "Pick it in Settings → Brain — it downloads from "
            "Hugging Face in the background and the Lite brain "
            "keeps working until it lands.")


def describe_pack_progress(progress: dict, *, bundled_tier: str | None = None,
                           ram_tier: str | None = None,
                           downloaded_tier: str | None = None) -> dict:
    """Honest first-run progress from a pack_progress() snapshot.

    Returns {"headline", "stage_lines", "overall_line",
    "works_now", "upgrade_line"}. Never invents a number: a stage
    with no known total says so, and overall_pct is only quoted
    when the snapshot carries known totals. `bundled_tier` is the
    tier of the brain the install shipped with ("lite" for the
    6.3.0 installer, None when nothing was bundled);
    `downloaded_tier` is the tier already in data/models, if any.
    Pure — safe to call from the GUI, the doctor and tests."""
    if not isinstance(progress, dict):
        progress = {}
    stages = progress.get("stages") or []
    if not isinstance(stages, list):
        stages = []
    ready = progress.get("ready") or {}
    if not isinstance(ready, dict):
        ready = {}
    seen_stages = set()
    unique_stages = []
    for entry in stages:
        if isinstance(entry, dict):
            key = entry.get("stage")
            if isinstance(key, str):
                if key in seen_stages:
                    continue
                seen_stages.add(key)
        unique_stages.append(entry)
    stages = unique_stages
    stage_failed = any(
        _stage_state(s) in ("failed", "error") for s in stages)
    stage_active = any(
        _stage_state(s) in ("downloading", "partial", "waiting",
                            "paused")
        for s in stages)
    failed_stages = {s.get("stage") for s in stages
                     if isinstance(s, dict)
                     and isinstance(s.get("stage"), str)
                     and _stage_state(s) in ("failed", "error")}
    ready_all = all(ready.get(s) is True
                    for s in ("ears", "voice", "brain"))
    complete = progress.get("complete") is True and ready_all \
        and not stage_failed and not stage_active
    state = progress.get("state")
    state = state.strip().casefold() if isinstance(state, str) else ""
    if state not in ("idle", "downloading", "paused", "complete",
                     "failed", "error"):
        state = "idle"
    if stage_failed and state not in ("failed", "error"):
        state = "failed"
    stage_lines = [_stage_line(s) for s in stages]
    overall_done = _clean_count(progress.get("overall_done_bytes"))
    overall_total = _clean_count(progress.get("overall_total_bytes")) or None
    if overall_total is not None:
        overall_done = min(overall_done, overall_total)
    overall_pct = _clean_pct(
        progress.get("overall_pct"), overall_done, overall_total)
    overall_line = None
    if overall_total:
        pct_text = (f" ({overall_pct}%)"
                    if overall_pct is not None else "")
        overall_line = (f"Overall: {format_bytes(overall_done)} of "
                        f"{format_bytes(overall_total)}{pct_text}")
    elif overall_done:
        overall_line = (f"Overall: {format_bytes(overall_done)} "
                        "downloaded so far (total size not known yet)")
    if complete:
        headline = "VYUK is fully set up."
    elif state in ("failed", "error"):
        last_error = _flat(progress.get("last_error"))
        headline = ("Setup couldn't finish — " +
                    (last_error if last_error
                     else "check your connection and try again."))
    elif state == "paused":
        headline = "Setup paused — resume any time; nothing is lost."
    elif state == "downloading":
        current = progress.get("current_stage")
        name = _STAGE_NAMES.get(current, "the pack") \
            if isinstance(current, str) else "the pack"
        headline = f"Setting VYUK up — downloading {name}…"
    else:
        headline = "Setting VYUK up…"
    ready_names = [_STAGE_NAMES[s] for s in ("ears", "voice", "brain")
                   if ready.get(s) is True and s not in failed_stages]
    if complete:
        works_now = "Everything is ready — ears, voice and brain."
    elif ready_names:
        works_now = ("Working now: " + ", ".join(ready_names) + ". "
                     "VYUK starts with what's ready — the rest lands "
                     "in the background, and waiting here is optional.")
    else:
        works_now = ("Nothing is ready yet — the first pieces land "
                     "in a moment; VYUK starts as soon as her brain "
                     "is here.")
    return {
        "headline": headline,
        "stage_lines": stage_lines,
        "overall_line": overall_line,
        "works_now": works_now,
        "upgrade_line": upgrade_line(
            bundled_tier=bundled_tier, ram_tier=ram_tier,
            downloaded_tier=downloaded_tier),
    }


# --- Update feed manifest ----------------------------------------------
def build_update_manifest(version: str, *, url: str | None = None,
                          sha256: str | None = None, notes: str = "",
                          min_version: str | None = None,
                          rollout_pct: int | None = None,
                          cohorts: list[str] | None = None,
                          revoked: bool | None = None,
                          revoked_versions: list[str] | None = None
                          ) -> dict:
    """The manifest shape core/health/updater.check() expects.
    `url`/`sha256` name the update zip for a NEWER version and are
    omitted while the feed's version is the current one (check()
    reports "up_to_date" before requiring them). `min_version` is
    the oldest build the update can be applied from, when one
    applies.

    Rollout fields (updates Phase 5, U-04) — all validated, never
    silently defaulted: a malformed value raises ValueError, so a
    typo can never become a broken feed. `rollout_pct` is an int
    0-100 (a bool is not an int here); `cohorts` is a list of
    cohort names from core/health/updater_policy.COHORTS
    ("internal" / "early" / "general"); `revoked` is a bool;
    `revoked_versions` is a list of version strings. A field is
    omitted from the manifest unless it was passed — the existing
    callers, which pass none of these, are unchanged. The cohort
    set is imported lazily: this module must not import core at
    module level (config_spec imports UPDATE_FEED_URL from here)."""
    if rollout_pct is not None:
        if isinstance(rollout_pct, bool) or \
                not isinstance(rollout_pct, int) or \
                not 0 <= rollout_pct <= 100:
            raise ValueError(
                "rollout_pct must be an int 0-100, got "
                f"{rollout_pct!r}")
    if cohorts is not None:
        if not isinstance(cohorts, list):
            raise ValueError(
                f"cohorts must be a list of cohort names, got "
                f"{cohorts!r}")
        from .health.updater_policy import COHORTS
        for cohort in cohorts:
            if not isinstance(cohort, str) or cohort not in COHORTS:
                raise ValueError(
                    "cohorts must name known cohorts "
                    f"{list(COHORTS)}, got {cohort!r}")
    if revoked is not None and not isinstance(revoked, bool):
        raise ValueError(f"revoked must be a bool, got {revoked!r}")
    if revoked_versions is not None:
        if not isinstance(revoked_versions, list):
            raise ValueError(
                "revoked_versions must be a list of version "
                f"strings, got {revoked_versions!r}")
        for item in revoked_versions:
            if not isinstance(item, str) or not item:
                raise ValueError(
                    "revoked_versions must be non-empty version "
                    f"strings, got {item!r}")
    manifest = {"version": version}
    if url is not None:
        manifest["url"] = url
    if sha256 is not None:
        manifest["sha256"] = sha256
    manifest["notes"] = notes or ""
    if min_version is not None:
        manifest["min_version"] = min_version
    if rollout_pct is not None:
        manifest["rollout_pct"] = rollout_pct
    if cohorts is not None:
        manifest["cohorts"] = list(cohorts)
    if revoked is not None:
        manifest["revoked"] = revoked
    if revoked_versions is not None:
        manifest["revoked_versions"] = list(revoked_versions)
    return manifest


def update_manifest_bytes(manifest: dict) -> bytes:
    """Canonical manifest bytes — sorted keys, tight separators.
    The detached signature covers EXACTLY these bytes."""
    return json.dumps(manifest, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True).encode("utf-8")
