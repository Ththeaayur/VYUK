# Photo editing house helpers (shared by the edit + finish tools).
# Split out of core/skills_photo.py (skills split Phase A batch A17).

import math
from pathlib import Path
from .skills_files2_helpers import _non_clobbering

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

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




def _load_pil():
    """Return (Image, None) or (None, error string) — Pillow is a house dep."""
    try:
        from PIL import Image

        return Image, None
    except ImportError:
        return None, ("Image work isn't available in this build of VYUK — the "
                      "image part didn't make it into the package.")


_MAX_PIXELS = 100000000

_FORMAT_ALIASES = {"JPG": "JPEG", "TIF": "TIFF"}


def _gps_present(image) -> bool:
    try:
        exif = image.getexif()
        return bool(exif and exif.get_ifd(0x8825))
    except Exception:
        return False


def _record_source(image, target) -> None:
    try:
        info = image.info
        info["_vyuk_frames"] = int(getattr(image, "n_frames", 1) or 1)
        info["_vyuk_src_gps"] = 1 if _gps_present(image) else 0
        info["_vyuk_src_exif"] = 1 if image.getexif() else 0
        info["_vyuk_src_icc"] = 1 if info.get("icc_profile") else 0
        try:
            info["_vyuk_src_text"] = len(getattr(image, "text", None) or {})
        except Exception:
            info["_vyuk_src_text"] = 0
        suffix = target.suffix.lower().lstrip(".").upper()
        suffix = _FORMAT_ALIASES.get(suffix, suffix)
        actual = (image.format or "").upper()
        info["_vyuk_src_mismatch"] = 1 if (
            suffix and actual and suffix != actual) else 0
    except Exception:
        pass


def _inherit_metadata(result, source):
    try:
        for key, value in (getattr(source, "info", None) or {}).items():
            if key.startswith("_vyuk_") or key in ("exif", "icc_profile"):
                result.info.setdefault(key, value)
    except Exception:
        pass
    return result


def _load_oriented(path):
    """Load one image with its EXIF orientation baked in.

    THE shared loader for every tool in this pack: validate the
    path exists, open the file, fully load it, then apply
    ImageOps.exif_transpose so all geometry from here on is the
    displayed geometry (the v4.7 rule).
    Returns (image, target, None) or (None, None, error string).
    """
    target = _existing_file(path, "image file")
    if isinstance(target, str):
        return None, None, target
    Image, err = _load_pil()
    if err:
        return None, None, err
    image, err = _try_open_image(Image, target)
    if err:
        return None, None, err
    _record_source(image, target)
    markers = {k: v for k, v in image.info.items()
               if k.startswith("_vyuk_")}
    source_format = image.format
    try:
        from PIL import ImageOps

        image = ImageOps.exif_transpose(image)
        image.format = source_format
    except Exception:  # noqa: BLE001 — no usable EXIF: work with stored pixels
        pass
    try:
        image.info.update(markers)
    except Exception:
        pass
    return image, target, None


_HEIC_SUFFIXES = (".heic", ".heif")
_RAW_SUFFIXES = (".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf",
                 ".rw2", ".raf")


def _try_open_image(Image, target):
    """Open + fully load one image, with a lazy HEIC retry (P-6).

    Returns (image, None) or (None, error string). A HEIC photo is
    retried once after registering the optional pillow-heif opener
    (BSD-3-Clause, lazy import — absent means an honest refusal
    naming the format and the fix, never a silent failure). A RAW
    photo is refused naming the format — VYUK has no RAW reader.
    """
    try:
        image = Image.open(target)
        if image.size[0] * image.size[1] > _MAX_PIXELS:
            return None, (
                f"'{target.name}' is {image.size[0]}x{image.size[1]} "
                "pixels - over the 100-megapixel safety cap, so it "
                "was not loaded. Nothing was written.")
        image.load()
        return image, None
    except Exception as first_err:  # noqa: BLE001 — the retry/refusal below
        if "decompression bomb" in str(first_err):
            return None, f"'{target.name}' is over the 100-megapixel safety cap, so it was not loaded. Nothing was written."
        suffix = target.suffix.lower()
        if suffix in _HEIC_SUFFIXES:
            try:
                from pillow_heif import register_heif_opener
            except ImportError:
                return None, ("Could not read '%s': it is a HEIC photo "
                              "and the optional pillow-heif reader isn't "
                              "installed — convert it in Photos first."
                              % target.name)
            try:
                register_heif_opener()
                image = Image.open(target)
                if image.size[0] * image.size[1] > _MAX_PIXELS:
                    return None, (
                        f"'{target.name}' is {image.size[0]}x"
                        f"{image.size[1]} pixels - over the "
                        "100-megapixel safety cap, so it was not "
                        "loaded. Nothing was written.")
                image.load()
                return image, None
            except Exception as e:  # noqa: BLE001
                return None, ("Could not read '%s' as a HEIC photo: %s. "
                              "The file may be corrupt." % (target.name, e))
        if suffix in _RAW_SUFFIXES:
            return None, ("Could not read '%s': it is a RAW photo (%s) "
                          "and VYUK has no RAW reader — convert it in "
                          "Photos first." % (target.name, suffix))
        return None, (f"Could not read '{target.name}' as an image: "
                      f"{first_err}. The file may be corrupt or in a "
                      "format Pillow doesn't support.")


def _has_alpha(image) -> bool:
    """True when the image carries a real alpha channel."""
    if image.mode in ("RGBA", "LA"):
        return True
    if image.mode == "P" and "transparency" in image.info:
        return True
    return False


def _flatten_on_white(Image, image):
    """Composite an image over an opaque white background → RGB."""
    rgba = image.convert("RGBA")
    background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    return Image.alpha_composite(background, rgba).convert("RGB")


def _resolve_output(target: Path, output: str, default_name: str) -> Path:
    """The caller's output path, or `default_name` beside the input."""
    if output and str(output).strip():
        return Path(str(output)).expanduser()
    return target.with_name(default_name)


def _carry_exif(image):
    """EXIF bytes to carry into the saved file, or None (P-7).

    _load_oriented already baked the orientation into the pixels, so
    the Orientation tag is reset to 1 — carrying the original tag
    would transpose the picture AGAIN on the next load. DateTimeOriginal
    / GPS / DateTime survive, so the organiser keeps filing the edited
    photo under its taken date instead of today. Never raises.
    """
    raw = (getattr(image, "info", None) or {}).get("exif")
    if not raw:
        return None
    try:
        from PIL import Image as _PILImage

        exif = _PILImage.Exif()
        exif.load(raw)
        exif[274] = 1  # Orientation: pixels are already oriented
        return exif.tobytes()
    except Exception:  # noqa: BLE001 — unparseable EXIF: save without it
        return None


def _save_result(Image, image, dest: Path, fallback_format: str | None):
    """Save `image` to `dest` without ever overwriting.

    JPEG/BMP can't hold transparency: an image with alpha is
    flattened onto WHITE first and the returned notes say so (the
    convert_image behaviour). A name that is taken gets a
    " (2)"-style suffix, also noted. The source photo's EXIF
    (DateTimeOriginal, GPS, DateTime) is carried into the saved file
    with Orientation reset to 1 (P-7 — the pixels are already
    oriented); a format that cannot carry EXIF saves without it and
    the notes say so. Returns (final_path, notes)
    or (None, error string); a half-written file is removed.
    """
    notes: list[str] = []
    info = getattr(image, "info", None) or {}
    frames = info.get("_vyuk_frames", 1)
    src_gps = bool(info.get("_vyuk_src_gps"))
    src_exif = bool(info.get("_vyuk_src_exif"))
    src_icc = bool(info.get("_vyuk_src_icc"))
    src_text = int(info.get("_vyuk_src_text", 0) or 0)
    src_mismatch = bool(info.get("_vyuk_src_mismatch"))
    pil_format = fallback_format
    if dest.suffix:
        try:
            Image.init()
            named_format = Image.EXTENSION.get(dest.suffix.lower())
        except Exception:
            named_format = None
        if named_format is None:
            return None, (
                f"The output name '{dest.name}' ends in "
                f"'{dest.suffix}', which is not an image format "
                "VYUK can write - name it .jpg, .png, .webp, .bmp, "
                ".gif or .tiff so the file opens as what it is. "
                "Nothing was written.")
        pil_format = named_format
        if fallback_format and named_format != fallback_format:
            notes.append(
                f"The output name asks for {named_format}, so the "
                f"copy was saved as {named_format} instead of the "
                f"original {fallback_format}.")
    final = _non_clobbering(dest)
    if final != dest:
        notes.append(f"'{dest.name}' already existed, so the suffixed "
                     f"name '{final.name}' was used.")
    to_save = image
    cmyk_converted = False
    deep_converted = False
    if pil_format in ("JPEG", "BMP"):
        if _has_alpha(to_save):
            to_save = _flatten_on_white(Image, to_save)
            notes.append(f"{pil_format} can't hold transparency, so the "
                         "image was flattened onto white.")
        elif to_save.mode not in ("RGB", "L") and not (
                to_save.mode == "CMYK" and pil_format == fallback_format):
            deep_converted = to_save.mode in ("I", "I;16", "F")
            cmyk_converted = to_save.mode == "CMYK"
            to_save = to_save.convert("RGB")
    elif pil_format in ("PNG", "WEBP", "GIF") and to_save.mode == "CMYK":
        to_save = to_save.convert("RGB")
        cmyk_converted = True
    elif pil_format == "WEBP" and to_save.mode in ("I", "I;16", "F"):
        to_save = to_save.convert("RGB")
        deep_converted = True
    if cmyk_converted:
        notes.append(
            f"The original is CMYK (print colours); {pil_format} "
            "holds RGB, so the colours were converted and may "
            "shift slightly.")
    if deep_converted:
        notes.append(
            "The original carries more than 8 bits per channel; "
            f"{pil_format} holds 8, so the extra depth was "
            "reduced.")
    exif_bytes = _carry_exif(image)
    icc_bytes = info.get("icc_profile")
    if cmyk_converted:
        icc_bytes = None
    save_kwargs: dict = {}
    if pil_format in ("JPEG", "PNG", "WEBP", "TIFF"):
        if exif_bytes is not None:
            save_kwargs["exif"] = exif_bytes
        if icc_bytes:
            save_kwargs["icc_profile"] = icc_bytes
    carried_exif = "exif" in save_kwargs
    carried_icc = "icc_profile" in save_kwargs
    try:
        for key in [k for k in to_save.info if k.startswith("_vyuk_")]:
            del to_save.info[key]
    except Exception:
        pass
    try:
        final.parent.mkdir(parents=True, exist_ok=True)
        to_save.save(final, format=pil_format or "PNG", **save_kwargs)
    except Exception as e:  # noqa: BLE001
        try:
            if final.exists():
                final.unlink()  # never leave a half-written image behind
        except OSError:
            pass
        return None, f"The edited image couldn't be written: {e}"
    if frames and frames > 1:
        notes.append(
            f"The source is animated ({frames} frames); only the "
            "first frame is in the copy.")
    if src_mismatch:
        notes.append(
            "The original file's contents are not the format its "
            "name claims; the copy is saved as "
            f"{pil_format or 'PNG'} as named.")
    if src_exif and carried_exif:
        if src_gps:
            notes.append(
                "The original's EXIF details, including its GPS "
                "location, were carried into the copy - run "
                "strip_image_metadata on it before sharing if "
                "that matters.")
        else:
            notes.append(
                "The original's EXIF details (such as the date "
                "taken) were carried into the copy.")
    elif src_exif and not carried_exif:
        notes.append(
            f"{pil_format} cannot carry EXIF, so the copy has "
            "none of the original's date/location details.")
    if src_icc and not carried_icc:
        notes.append(
            "The original's ICC colour profile could not be "
            f"carried into {pil_format}, so colours may shift "
            "slightly in some viewers.")
    if src_text:
        notes.append(
            f"The original's {src_text} embedded text chunk(s) "
            "were not carried into the copy.")
    return final, notes


def _result_line(verb: str, target: Path, old_size, new_size,
                 final: Path, notes: list[str]) -> str:
    lines = [
        f"{verb} '{target.name}': {old_size[0]}×{old_size[1]} → "
        f"{new_size[0]}×{new_size[1]} pixels, saved to {final} "
        f"({_human_size(final.stat().st_size)})."
    ]
    lines.extend(notes)
    return " ".join(lines)


def _as_int(value, name: str):
    """Coerce to int, or return an error string naming the field."""
    if isinstance(value, bool):
        return f"{name} must be a whole number (got {value!r})."
    if isinstance(value, float):
        if not math.isfinite(value) or value != int(value):
            return f"{name} must be a whole number (got {value!r})."
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return f"{name} must be a whole number (got {value!r})."


def _as_float(value, name: str):
    """Coerce to a finite float, or return an error string."""
    if isinstance(value, bool):
        return f"{name} must be a number (got {value!r})."
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return f"{name} must be a number (got {value!r})."
    if not math.isfinite(result):
        return f"{name} must be a finite number (got {value!r})."
    return result


def _rgb_ready(image):
    """Palette/CMYK images → RGB(A): enhancement and filter maths
    must run on real colour bands, not palette indexes."""
    if image.mode == "P":
        return image.convert("RGBA" if _has_alpha(image) else "RGB")
    if image.mode == "CMYK":
        return image.convert("RGB")
    return image
