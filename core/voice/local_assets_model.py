"""Model asset family (SKILLS SPLIT PHASE B, local_assets batch 1).

Tier/config, bundled/data model paths, and model readiness, split out
of core/voice/local_assets.py. The facade (local_assets.py) re-exports
every name here; behaviour is unchanged.
"""

import os
import sys
from pathlib import Path

from ..config import DATA_DIR, config
from .. import config_spec
from ..model_tiers import MODEL_TIERS

# MODEL_TIERS is the one canonical tier table (GAPS-22, B-V1/B-V2);
# it lives in core/model_tiers.py now — this module imports it, as
# does core/model_manager.py, so the two can never drift apart.
DEFAULT_MODEL_URL = MODEL_TIERS["balanced"]["url"]

MODELS_DIR = DATA_DIR / "models"


def _package_root() -> Path | None:
    """The package root (the folder holding main.py, core/, data/).

    Derived from DATA_DIR — config.py builds DATA_DIR as
    <package root>/data, so its parent IS the package root. Deriving
    it here (rather than importing config.PROJECT_ROOT) keeps this
    module importable against config stand-ins that predate that
    name, and the probe must never raise: bundled resolution sits
    inside readiness checks all over the app, so any surprise here
    degrades to "no bundled pack", never to a broken check."""
    try:
        return Path(DATA_DIR).resolve().parent
    except Exception:  # noqa: BLE001 — fail-safe by design (see above)
        return None


def bundled_assets_dir() -> Path | None:
    """The bundled assets root, or None when this install carries no
    bundled pack (a plain source checkout, the shipped source zip).

    Resolution, first hit wins:
      1. $NOVA_ASSETS_DIR — explicit override (dev staging, tests).
      2. Frozen (PyInstaller) builds: <exe_dir>/assets — the layout
         installer/vyuk.iss installs ({app}\\vyuk.exe + {app}\\assets).
      3. Dev staging: an assets/ folder inside the package root, or
         beside it (the project-root layout the packaging scripts
         stage into).
    A candidate only counts when it is an existing directory; a set
    but missing env var is ignored rather than fatal."""
    env = (config_spec.explicit("NOVA_ASSETS_DIR") or "").strip()
    if env:
        candidate = Path(env).expanduser()
        if candidate.is_dir():
            return candidate
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        # Mac Phase 2 (D-MAC-8): the frozen .app layout is not the
        # Windows layout. On Windows the spec relayouts assets to
        # <exe_dir>/assets; on macOS the .app bundle puts the
        # executable at Contents/MacOS/vyuk, and PyInstaller datas
        # land in Contents/Resources/ (or _internal/ beside the
        # executable, depending on the Mac spec's relayout — Phase
        # 7). Try the Windows layout first (a relayout Mac build
        # may use it too), then the .app candidates, first existing
        # directory wins. Non-darwin behaviour is unchanged: the
        # darwin candidates are only tried on darwin. Finding
        # nothing here falls through to the package-root check
        # below, exactly as before.
        candidate = exe_dir / "assets"
        if candidate.is_dir():
            return candidate
        if sys.platform == "darwin":
            for mac_candidate in (
                    exe_dir / "_internal" / "assets",
                    exe_dir.parent / "Resources" / "assets",
                    exe_dir.parent / "Resources" / "_internal" / "assets",
            ):
                if mac_candidate.is_dir():
                    return mac_candidate
    package_root = _package_root()
    if package_root is not None:
        for base in (package_root, package_root.parent):
            candidate = base / "assets"
            if candidate.is_dir():
                return candidate
    return None


def _bundled_child(*parts: str) -> Path | None:
    """Path inside the bundled root, or None when there is no root."""
    root = bundled_assets_dir()
    return root.joinpath(*parts) if root is not None else None


def model_tier_for(filename: str) -> tuple[str, dict] | None:
    """Returns (tier_name, tier_dict) when `filename` is one of the
    auto-downloadable tier models, else None (a custom model)."""
    if not isinstance(filename, str):
        return None
    for tier_name, tier in MODEL_TIERS.items():
        if tier["file"].casefold() == filename.casefold():
            return (tier_name, tier)
    return None


def model_url_for(filename: str) -> str | None:
    """The download URL for a tier filename, or None for custom files
    (which are never auto-downloaded — the user places them by hand)."""
    found = model_tier_for(filename)
    return found[1]["url"] if found else None


def _valid_ram_gb(value) -> float | None:
    import math

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    ram = float(value)
    if not math.isfinite(ram) or ram <= 0 or ram > 100000:
        return None
    return ram


def total_ram_gb() -> float | None:
    """Total physical RAM in GB via psutil, or None when unknown
    (psutil missing or the total unreadable). Never raises. A
    broken reading (zero, negative, NaN, infinite, non-numeric)
    is unknown, never a size: NaN comparisons are all false, so
    an unvalidated NaN used to fall through every tier rule to
    the Quality brain on a machine of unknown size."""
    try:
        import psutil

        raw = psutil.virtual_memory().total
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return None
        return _valid_ram_gb(raw / 1_000_000_000)
    except Exception:  # noqa: BLE001 — sizing must never break setup
        return None


def auto_tier_for_ram(ram_gb: float | None) -> str:
    """The RAM-sized default tier (pure; rules in the section header).
    An invalid figure reads as unknown (balanced), never quality."""
    ram = _valid_ram_gb(ram_gb)
    if ram is None:
        return "balanced"
    if ram <= 10:
        return "lite"
    if ram <= 20:
        return "balanced"
    return "quality"


#: The machine profile's file, beside the ledger and the cost
#: ledger in data/ (Phase 18 §6c, D-PC-1). A JSON file, not a
#: config field: the profile is measured state (RAM, cores, GPU,
#: disk), not a user setting, and the data folder is where the
#: user's measured state already lives (the Track A quota file
#: sets the precedent).
MACHINE_PROFILE_FILENAME = "machine_profile.json"

#: The CPU probe's hard budget, in seconds (D-PC-1: the whole
#: first-run measurement stays under 5 s — RAM read + bounded
#: CPU probe + GPU query).
CPU_PROBE_BUDGET_S = 2.0


def _cpu_probe(budget_s: float = CPU_PROBE_BUDGET_S) -> dict:
    """A bounded CPU speed probe: count iterations of a small
    arithmetic kernel until the budget expires. Returns
    {"iters": int, "seconds": float}. The count is a rough speed
    signal, only ever compared against itself on this machine —
    never a benchmark score. Never raises; zero iterations is
    the honest "could not run", never a fabricated number. The
    budget is validated and clamped: a NaN or infinite budget
    never satisfies the elapsed check and would probe forever,
    so a broken budget reads as the default and any budget is
    capped at 5 s (the whole first-run measurement budget)."""
    import math
    import time

    if isinstance(budget_s, bool) \
            or not isinstance(budget_s, (int, float)) \
            or not math.isfinite(float(budget_s)):
        budget_s = CPU_PROBE_BUDGET_S
    budget_s = min(max(float(budget_s), 0.0), 5.0)
    start = time.perf_counter()
    iters = 0
    x = 0
    try:
        while True:
            for _ in range(1000):
                x += 1
                x = (x * 1103515245 + 12345) & 0x7FFFFFFF
                x ^= x >> 13
            iters += 1000
            if time.perf_counter() - start >= budget_s:
                break
    except Exception:  # noqa: BLE001 — a broken probe is unknown
        pass
    return {"iters": iters,
            "seconds": round(time.perf_counter() - start, 3)}


def _gpu_name() -> str:
    """The dedicated graphics name, or "" when none is found.
    Best-effort: a missing GPU is "no GPU found", never an
    error. gpu_info() (skills_system_bench) returns sentences,
    not a bare name — "Graphics card: <name>." for one adapter,
    "N graphics adapters:" + "• <name>" lines for several, and
    an "I couldn't read..." sentence when no source answers —
    so this parses the public shapes, and any other shape reads
    as no GPU rather than as a name. The Windows path
    (nvidia-smi / WMI) and the Linux path (lspci) both live in
    skills_system_bench."""
    try:
        from ..skills_system_bench import gpu_info

        text = str(gpu_info() or "").strip()
        if text.startswith("Graphics card: "):
            name = text[len("Graphics card: "):].strip()
            if name.endswith("."):
                name = name[:-1]
            return name[:60]
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("• "):
                return line[2:].strip()[:60]
        return ""
    except Exception:  # noqa: BLE001 — unknown GPU, not an error
        return ""


def measure_machine_profile(
        *, cpu_budget_s: float = CPU_PROBE_BUDGET_S,
        data_dir=None) -> dict:
    """Measure this PC once, for first-run sizing (Phase 18 §6c,
    D-PC-1): RAM total (reuses total_ram_gb), CPU cores + a
    bounded speed probe (< 2 s), GPU presence (best-effort),
    disk free. The profile is written to data/ atomically and
    returned. Never raises — an unreadable value is None (or ""
    for the GPU), never a guessed number. The Whisper tier
    recorded here is the effective tier (small/turbo/custom)
    with its reason: this tree has no "tiny" selection path —
    tiny exists only as the model.bin sanity floor — so the
    profile records the tier the ears will actually use rather
    than inventing a fallback tier."""
    import datetime
    import shutil

    ram_gb = total_ram_gb()
    try:
        cores = os.cpu_count()
    except Exception:  # noqa: BLE001 — unknown cores, not an error
        cores = None
    if isinstance(cores, bool) or not isinstance(cores, int) \
            or cores < 1:
        cores = None
    probe = _cpu_probe(cpu_budget_s)
    try:
        import math

        raw_free = shutil.disk_usage(
            Path(data_dir) if data_dir is not None
            else DATA_DIR).free
        if isinstance(raw_free, bool) \
                or not isinstance(raw_free, (int, float)) \
                or not math.isfinite(float(raw_free)) \
                or raw_free < 0:
            disk_free = None
        else:
            disk_free = float(raw_free) / 1_000_000_000
    except Exception:  # noqa: BLE001 — unknown disk, not an error
        disk_free = None
    try:
        from .local_assets_whisper import effective_whisper_model

        whisper = effective_whisper_model()
        whisper_tier = str(whisper.get("tier") or "small")
        whisper_source = str(whisper.get("source") or "auto")
    except Exception:  # noqa: BLE001 — the tier read is best-effort
        whisper_tier, whisper_source = "small", "auto"
    profile = {
        "ram_gb": (round(ram_gb, 2) if ram_gb is not None else None),
        "cpu_cores": cores,
        "cpu_probe_iters": probe["iters"],
        "cpu_probe_seconds": probe["seconds"],
        "gpu": _gpu_name(),
        "disk_free_gb": (round(disk_free, 2)
                         if disk_free is not None else None),
        "local_tier": auto_tier_for_ram(ram_gb),
        "whisper_tier": whisper_tier,
        "whisper_source": whisper_source,
        "measured_at": datetime.datetime.now().astimezone().isoformat(
            timespec="seconds"),
    }
    try:
        write_machine_profile(profile, data_dir=data_dir)
    except Exception:  # noqa: BLE001 — the return is the record
        pass
    return profile


def machine_profile_path(data_dir=None) -> Path:
    """The profile file's path (data/machine_profile.json)."""
    base = Path(data_dir) if data_dir is not None else DATA_DIR
    return base / MACHINE_PROFILE_FILENAME


def write_machine_profile(profile: dict, data_dir=None) -> Path:
    """Write the profile atomically (tmp + replace). Returns the
    path written. Raises on failure — the caller decides whether
    a failed write matters (measure_machine_profile treats it as
    best-effort)."""
    import json

    if not isinstance(profile, dict):
        raise ValueError("machine profile must be a record")
    text = json.dumps(profile, indent=2, sort_keys=True)
    if len(text) > 65536:
        raise ValueError("machine profile is too large")
    path = machine_profile_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    import tempfile

    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return path


def read_machine_profile(data_dir=None) -> dict | None:
    """The stored profile, or None when absent or unreadable.
    Never raises — a corrupt profile reads as "not measured"."""
    import json

    try:
        profile_path = machine_profile_path(data_dir)
        if profile_path.is_symlink() \
                or profile_path.stat().st_size > 65536:
            return None
        data = json.loads(profile_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — absent/corrupt: not measured
        return None
    return data if isinstance(data, dict) else None


def machine_profile_needs_refresh(profile: dict | None = None,
                                  *, data_dir=None) -> bool:
    """True when the profile should be re-measured (D-PC-2): no
    profile stored, or the stored RAM differs from today's RAM
    by more than 1 GB (RAM added/removed), or the core count
    changed. A re-measure never re-downloads anything — the
    tier resolution (local_assets) only sizes fresh downloads,
    and a fully-downloaded tier always wins — so a bigger
    machine is offered the bigger tier by the existing rules,
    not by silent re-downloads."""
    if profile is None:
        profile = read_machine_profile(data_dir=data_dir)
    if not isinstance(profile, dict):
        return True
    stored_ram = _valid_ram_gb(profile.get("ram_gb"))
    stored_cores = profile.get("cpu_cores")
    if profile.get("ram_gb") is not None and stored_ram is None:
        return True
    if stored_cores is not None and (
            isinstance(stored_cores, bool)
            or not isinstance(stored_cores, int)
            or stored_cores < 1):
        return True
    ram_gb = total_ram_gb()
    if ram_gb is not None and stored_ram is not None:
        if abs(ram_gb - stored_ram) > 1.0:
            return True
    try:
        cores = os.cpu_count()
    except Exception:  # noqa: BLE001 — unknown cores: no refresh
        cores = None
    if isinstance(cores, bool) or not isinstance(cores, int) \
            or cores < 1:
        cores = None
    if cores is not None and stored_cores is not None:
        if cores != stored_cores:
            return True
    return False


def machine_profile_sentence(profile: dict | None) -> str:
    """The profile in plain words for Settings (D-PC-1), e.g.
    "8 GB RAM, 4 cores, no dedicated graphics — running the
    Lite brain." Unknown values read as unknown, never guessed.
    None (never measured) says so plainly."""
    if not isinstance(profile, dict):
        return ("This PC hasn't been measured yet — it measures "
                "on first run.")
    ram = _valid_ram_gb(profile.get("ram_gb"))
    ram_part = (f"{round(ram)} GB RAM"
                if ram is not None else "RAM unknown")
    cores = profile.get("cpu_cores")
    if isinstance(cores, bool) or not isinstance(cores, int) \
            or cores < 1 or cores > 100000:
        cores = None
    cores_part = (f"{cores} core" + ("s" if cores != 1 else "")
                  if cores is not None else "cores unknown")
    gpu_raw = profile.get("gpu")
    gpu = " ".join(gpu_raw.split())[:60] \
        if isinstance(gpu_raw, str) else ""
    gpu_part = (f"dedicated graphics ({gpu})" if gpu
                else "no dedicated graphics")
    tier = profile.get("local_tier")
    if not isinstance(tier, str) or tier not in MODEL_TIERS:
        tier = "balanced"
    tier_part = f"running the {tier.capitalize()} brain"
    return f"{ram_part}, {cores_part}, {gpu_part} — {tier_part}."


def explicit_model_file() -> str | None:
    """The LOCAL_MODEL_FILE the user explicitly set (environment or
    .env), or None when nothing was set and the config value is just
    the built-in default — the distinction that makes a file "their
    pick" rather than "the default"."""
    raw = config_spec.explicit("LOCAL_MODEL_FILE")
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    if not value or len(value) > 255:
        return None
    if value != Path(value).name or value in (".", ".."):
        return None
    if any(c in value for c in '\\/:*?"<>|') \
            or any(ord(c) < 32 or ord(c) == 127
                   or 0x202A <= ord(c) <= 0x202E
                   or 0x2066 <= ord(c) <= 0x2069
                   or ord(c) in (0x200B, 0x200C, 0x200D, 0xFEFF)
                   for c in value):
        return None
    if value.endswith((".", " ")):
        return None
    stem = value.split(".", 1)[0].upper()
    if not stem:
        return None
    if stem in {"CON", "PRN", "AUX", "NUL"} or (
            len(stem) == 4 and stem[:3] in ("COM", "LPT")
            and stem[3].isdigit()):
        return None
    return value


def _existing_tier_file() -> str | None:
    configured = (config.local_model_file or "").strip() or None
    candidates = []
    if configured is not None and model_tier_for(configured):
        candidates.append(model_tier_for(configured)[1]["file"])
    for tier_name in ("quality", "balanced", "lite"):
        filename = MODEL_TIERS[tier_name]["file"]
        if filename not in candidates:
            candidates.append(filename)
    for filename in candidates:
        if _gguf_plausible(MODELS_DIR / filename):
            return filename
    return None


def _serving_file_for(filename: str) -> str:
    if _gguf_plausible(MODELS_DIR / filename):
        return filename
    bundled = bundled_model_path()
    return bundled.name if bundled is not None else filename


def effective_model() -> dict:
    """The model the built-in brain will use, and why.

    Returns {"file", "tier" (tier name, or None for a custom file),
    "label", "source" ("your pick" | "already downloaded" | "auto"),
    "ram_gb" (float or None)}. Pure reads — safe to call from the
    doctor, the GUI and tests."""
    ram_gb = total_ram_gb()
    picked = explicit_model_file()
    if picked:
        found = model_tier_for(picked)
        return {
            "file": picked,
            "tier": found[0] if found else None,
            "label": found[1]["label"] if found else picked,
            "source": "your pick",
            "ram_gb": ram_gb,
            "serving_file": _serving_file_for(picked),
        }
    existing = _existing_tier_file()
    if existing:
        tier_name, tier = model_tier_for(existing)
        return {
            "file": existing,
            "tier": tier_name,
            "label": tier["label"],
            "source": "already downloaded",
            "ram_gb": ram_gb,
            "serving_file": existing,
        }
    tier_name = auto_tier_for_ram(ram_gb)
    tier = MODEL_TIERS[tier_name]
    return {
        "file": tier["file"],
        "tier": tier_name,
        "label": tier["label"],
        "source": "auto",
        "ram_gb": ram_gb,
        "serving_file": _serving_file_for(tier["file"]),
    }


def effective_model_file() -> str:
    """The filename of effective_model() — the one name the download,
    the readiness checks and the llama load all agree on."""
    return effective_model()["file"]


def explicit_n_ctx() -> int | None:
    """The LLM_N_CTX the user explicitly set (environment or .env —
    config.py loads .env into os.environ, so one probe covers
    both), parsed as a positive int, or None when unset or
    unreadable. Mirrors explicit_model_file(): a hand-set value is
    the user's own tuning and always wins over the RAM rules."""
    raw = (config_spec.explicit("LLM_N_CTX") or "").strip()
    if not raw or not raw.isascii() or not raw.isdigit():
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    if value <= 0:
        return None
    return min(max(value, 1024), 32768)


def effective_n_ctx() -> int:
    """The llama context window the built-in brain runs with.

    Resolution: an explicit LLM_N_CTX wins; a PC with ≤10 GB RAM
    gets 2048; otherwise 4096 (the v3.2 default — the value
    core/voice/local_client.py's LLM_N_CTX names)."""
    picked = explicit_n_ctx()
    if picked is not None:
        return picked
    ram_gb = total_ram_gb()
    if ram_gb is not None and ram_gb <= 10:
        return 2048
    return 4096


def effective_idle_unload_s() -> float:
    """Seconds of quiet before the idle unload drops the brain and
    the ears: 300 s on a ≤10 GB PC, else 600 s (the default
    core/voice/local_client.py's IDLE_UNLOAD_S names)."""
    ram_gb = total_ram_gb()
    if ram_gb is not None and ram_gb <= 10:
        return 300.0
    return 600.0


MIN_MODEL_BYTES = 1_000_000_000          # sanity floor: real tier GGUFs are 1.1 / 2.5 / 5.0 GB


MIN_CUSTOM_MODEL_BYTES = 10_000_000


def _gguf_plausible(path: Path) -> bool:
    import stat as _stat

    try:
        info = path.lstat()
    except OSError:
        return False
    if path.is_symlink() or not _stat.S_ISREG(info.st_mode):
        return False
    floor = MIN_MODEL_BYTES
    found = model_tier_for(path.name)
    if found:
        try:
            gb = float(found[1].get("gb") or 0)
        except (TypeError, ValueError):
            gb = 0
        if gb > 0:
            floor = max(floor, int(gb * 800_000_000))
    picked = explicit_model_file()
    if picked and path.name.casefold() == picked.casefold() \
            and model_tier_for(picked) is None:
        floor = MIN_CUSTOM_MODEL_BYTES
    if info.st_size <= floor:
        return False
    try:
        with open(path, "rb") as handle:
            return handle.read(4) == b"GGUF"
    except OSError:
        return False


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _regular_size(path: Path) -> int:
    import stat as _stat

    try:
        info = path.lstat()
    except (OSError, TypeError, ValueError):
        return 0
    if path.is_symlink() or not _stat.S_ISREG(info.st_mode):
        return 0
    return info.st_size


def bundled_model_path() -> Path | None:
    """The bundled brain GGUF, when the install carries one: any tier
    file in the bundled models dir that clears the readiness floor —
    the same resolution ``_existing_tier_file`` runs over
    data/models, through ``model_manager.resolve_model`` (GAPS-22,
    B-V1: one resolution, not a second candidate loop). None when
    there is no bundled root or no usable GGUF."""
    models = _bundled_child("models")
    if models is None or not models.is_dir():
        return None
    from ..model_manager import discover_models, resolve_model

    configured = (config.local_model_file or "").strip() or None
    if configured is not None and model_tier_for(configured) is None:
        configured = None
    resolved = resolve_model(discover_models(models.parent),
                             preferred_file=configured,
                             min_bytes=MIN_MODEL_BYTES)
    if resolved["status"] != "ok":
        return None
    candidate = models / resolved["file"]
    return candidate if _gguf_plausible(candidate) else None


def model_path() -> Path:
    """Where the built-in LLM file lives — the RESOLVED path every
    consumer (model_ready(), the llama load, the doctor) reads.

    Commercial Phase 2: a DOWNLOADED copy of the effective model
    wins over the bundled one. v4.0 made the bundled GGUF win
    unconditionally, which silently broke the upgrade path the
    installer plan promises: a Lite-bundled install whose user
    picked Balanced in Settings would download the 2.5 GB file
    into data/models and then keep loading the bundled Lite
    forever, because the load path reads this function. The
    bundled copy is now the FLOOR a fresh install starts from,
    not a ceiling: the effective file (explicit pick, else a tier
    already on disk, else the RAM-sized tier — see
    effective_model()) serves from data/ as soon as it clears
    the readiness floor, and the bundled copy serves only while
    it has not landed yet — so the Lite brain keeps working
    during a bigger-brain download and hands over on the next
    local connect. With no downloaded copy the behaviour is
    exactly as before (bundled, else the effective path under
    data/models)."""
    downloaded = MODELS_DIR / effective_model_file()
    if _gguf_plausible(downloaded):
        return downloaded
    bundled = bundled_model_path()
    if bundled is not None:
        return bundled
    return MODELS_DIR / effective_model_file()


def download_model_path() -> Path:
    """Where a brain (re)download lands: ALWAYS data/models. The
    install tree is never written by the app — the bundled copy is
    the floor a fresh install starts from, data/ is the repair and
    upgrade path on top of it."""
    return MODELS_DIR / effective_model_file()


def model_is_bundled() -> bool:
    """True when the resolved brain (model_path()) is the bundled
    install copy — the doctor's "(bundled)" note reads this."""
    bundled = bundled_model_path()
    return bundled is not None and model_path() == bundled


def model_ready() -> bool:
    return _gguf_plausible(model_path())


def brain_ready() -> bool:
    """The brain piece of the pack: the configured GGUF is on disk."""
    return model_ready()
