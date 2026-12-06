# Skills split (Phase A): shared house helpers moved verbatim from core/skills_files_ops.py.
import sys
import threading
from pathlib import Path


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _is_windows() -> bool:
    return sys.platform.startswith("win")


def _human_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "bytes" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _existing_file(path: str, what: str = "file") -> Path | None | str:
    """Resolve a user path to an existing file, or return an error string."""
    if not path or not str(path).strip():
        return f"That needs the path of a {what}."
    target = Path(str(path)).expanduser()
    if not target.exists():
        return f"File not found: {target}"
    if not target.is_file():
        return f"That's a folder, not a file: {target}"
    return target


# The one shared non-clobbering claim (#24): thirteen copies of this
# helper used to live across core/ (files2/3/4/5_helpers, the creative
# and photo helpers, media_convert, basic_pitch, system_bench,
# wormhole), all check-then-return — two callers asking for the same
# name at once were both handed the free name and the second write
# overwrote the first. The claim below closes that race in-process.
# It deliberately does NOT create the file (no O_EXCL): VYUK is
# single-instance (main.py calls presence.acquire_single_instance),
# so no second VYUK process can claim the same name, and creating a
# placeholder would leave an empty file behind whenever a write
# fails — the old code left nothing. The claim is therefore a
# per-process reservation under _CLAIMED_LOCK, held for the life of
# the process: a name claimed by a failed write is skipped next time
# (the number drifts up by one) rather than ever being handed out
# twice. That is the honest trade — a gap in numbering, never an
# overwrite and never a phantom file. The set is bounded by the
# number of files this process creates, the same order as the user's
# own file count.
_CLAIMED_PATHS: set[Path] = set()
_CLAIMED_LOCK = threading.Lock()


def _non_clobbering(dest: Path, *, style: str = "parens") -> Path:
    """Return `dest`, or the first free variant — claimed for this
    process, so a second caller can never be handed the same name.

    `style="parens"` (the house rule): 'stem (2).suffix',
    'stem (3).suffix', … — the name the user sees. `style="underscore"`
    is wormhole's older scheme ('stem_1', 'stem_2', …), kept so a
    transfer still lands under the name its users and tests pin.
    The returned path is reserved, not created: the caller writes it.
    Never the taken name."""
    if style not in ("parens", "underscore"):
        raise ValueError(f"unknown _non_clobbering style: {style!r}")
    with _CLAIMED_LOCK:
        if dest not in _CLAIMED_PATHS and not dest.exists():
            _CLAIMED_PATHS.add(dest)
            return dest
        counter = 2 if style == "parens" else 1
        while True:
            if style == "parens":
                candidate = dest.with_name(
                    f"{dest.stem} ({counter}){dest.suffix}")
            else:
                candidate = dest.with_name(
                    f"{dest.stem}_{counter}{dest.suffix}")
            if candidate not in _CLAIMED_PATHS and not candidate.exists():
                _CLAIMED_PATHS.add(candidate)
                return candidate
            counter += 1


def _load_pypdf():
    """Return (module, None) or (None, error string) — pypdf is optional."""
    try:
        import pypdf

        return pypdf, None
    except ImportError:
        return None, ("PDF work isn't available in this build of VYUK — "
                      "the PDF part didn't make it into the package.")


def _load_pil():
    """Return (Image, None) or (None, error string) — Pillow is a house dep."""
    try:
        from PIL import Image

        return Image, None
    except ImportError:
        return None, ("Image work isn't available in this build of VYUK — the "
                      "image part didn't make it into the package.")
