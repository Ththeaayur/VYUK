# SKILLS SPLIT PHASE A BATCH A21 INTENTIONAL: moved verbatim from
# core/skills_media.py (see that facade). Imports travel with the unit
# (plan SS2 P3); cross-part names imported with INTENTIONAL comments.

# INTENTIONAL (media split): shared names live in skills_media_helpers.
import io
import os

from .plain_errors import plain_error_text
from .skills_media_helpers import (
    _IMAGE_FORMATS,
    _apply_exif_orientation,
    _existing_file,
    _human_size,
    _load_pil,
    _non_clobbering,
    _truncate,
)


_MAX_PIXELS = 100000000


def _strict_int(value, name):
    import math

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


def _open_capped(Image, target):
    try:
        image = Image.open(target)
    except Exception as e:
        if "decompression bomb" in str(e):
            raise ValueError(
                f"'{target.name}' is over the 100-megapixel "
                "safety cap, so it was not loaded") from e
        raise
    if image.size[0] * image.size[1] > _MAX_PIXELS:
        raise ValueError(
            f"'{target.name}' is {image.size[0]}x{image.size[1]} "
            "pixels - over the 100-megapixel safety cap, so it "
            "was not loaded")
    image.load()
    return image


def _gps_present(image) -> bool:
    try:
        exif = image.getexif()
        return bool(exif and exif.get_ifd(0x8825))
    except Exception:
        return False


def _metadata_kwargs(image, pil_format, frames=None):
    kwargs = {}
    notes = []
    info = getattr(image, "info", None) or {}
    if frames is None:
        frames = int(getattr(image, "n_frames", 1) or 1)
    if frames > 1:
        notes.append(
            f"The source is animated ({frames} frames); only "
            "the first frame is in the copy.")
    raw_exif = info.get("exif")
    if pil_format in ("JPEG", "PNG", "WEBP", "TIFF") and raw_exif:
        try:
            from PIL import Image as _PILImage

            exif = _PILImage.Exif()
            exif.load(raw_exif)
            exif[274] = 1
            kwargs["exif"] = exif.tobytes()
        except Exception:
            pass
    if pil_format in ("JPEG", "PNG", "WEBP", "TIFF") and info.get("icc_profile"):
        kwargs["icc_profile"] = info["icc_profile"]
    try:
        has_exif = bool(image.getexif())
    except Exception:
        has_exif = False
    if has_exif and "exif" in kwargs:
        if _gps_present(image):
            notes.append(
                "The original's EXIF details, including its GPS "
                "location, were carried into the copy - run "
                "strip_image_metadata on it before sharing if "
                "that matters.")
        else:
            notes.append(
                "The original's EXIF details (such as the date "
                "taken) were carried into the copy.")
    elif has_exif:
        notes.append(
            f"{pil_format} cannot carry EXIF, so the copy has "
            "none of the original's date/location details.")
    if info.get("icc_profile") and "icc_profile" not in kwargs:
        notes.append(
            "The original's ICC colour profile could not be "
            f"carried into {pil_format}, so colours may shift "
            "slightly in some viewers.")
    return kwargs, notes


def convert_image(path: str, out_format: str) -> str:
    """Convert an image to png/jpg/webp/bmp, saved beside the original."""
    target = _existing_file(path, "image file")
    if isinstance(target, str):
        return target
    fmt_key = (out_format or "").strip().lower().lstrip(".")
    if fmt_key not in _IMAGE_FORMATS:
        return (f"Unknown output format: '{out_format}'. "
                "Use one of: png, jpg, webp, bmp.")
    Image, err = _load_pil()
    if err:
        return err
    try:
        with _open_capped(Image, target) as image:
            frames = int(getattr(image, "n_frames", 1) or 1)
            image = _apply_exif_orientation(image)
            dest = target.with_suffix("." + ("jpg" if fmt_key == "jpeg" else fmt_key))
            # Tier 7 A-L13: compare case-folded too — converting
            # photo.JPG → jpg names the same file on
            # case-insensitive Windows, and resolve() alone can
            # preserve the typed case and miss it.
            if os.path.normcase(str(dest.resolve())) == os.path.normcase(str(target.resolve())):
                # Converting to the format it already is — never overwrite
                # the original; write a clearly-named copy instead.
                dest = target.with_name(target.stem + "_converted" + dest.suffix)
            # Tier 7 A-M2: defence in depth — this handler is
            # shadowed in production by skills_media_convert's safe
            # override, but a direct call must not overwrite a
            # previous output either.
            dest = _non_clobbering(dest)
            to_save = image
            notes = []
            if _IMAGE_FORMATS[fmt_key] in ("JPEG", "BMP") and image.mode in ("RGBA", "LA", "P"):
                background = Image.new("RGB", image.size, (255, 255, 255))
                mask = image.convert("RGBA").split()[-1] if image.mode != "P" else None
                background.paste(image.convert("RGBA"), mask=mask)
                to_save = background
                notes.append(
                    f"{_IMAGE_FORMATS[fmt_key]} can't hold "
                    "transparency, so the image was flattened "
                    "onto white.")
            elif _IMAGE_FORMATS[fmt_key] in ("JPEG", "BMP", "PNG", "WEBP") and image.mode == "CMYK":
                to_save = image.convert("RGB")
                notes.append(
                    "The original is CMYK (print colours); "
                    f"{_IMAGE_FORMATS[fmt_key]} holds RGB, so the "
                    "colours were converted and may shift slightly.")
            elif _IMAGE_FORMATS[fmt_key] == "JPEG" and image.mode != "RGB":
                if image.mode in ("I", "I;16", "F"):
                    notes.append(
                        "The original carries more than 8 bits "
                        "per channel; JPEG holds 8, so the extra "
                        "depth was reduced.")
                to_save = image.convert("RGB")
            save_kwargs, meta_notes = _metadata_kwargs(
                image, _IMAGE_FORMATS[fmt_key], frames=frames)
            notes.extend(meta_notes)
            to_save.save(dest, _IMAGE_FORMATS[fmt_key], **save_kwargs)
    except Exception as e:  # noqa: BLE001
        return (f"Could not convert '{target.name}': {e}. "
                "The file may not be an image, or the format is unsupported.")
    return (f"Converted '{target.name}' to {fmt_key.upper()}: {dest} "
            f"({_human_size(target.stat().st_size)} → {_human_size(dest.stat().st_size)})."
            + (" " + " ".join(notes) if notes else ""))


def resize_image(path: str, width: int = 0, height: int = 0, keep_aspect: bool = True) -> str:
    """Resize an image, saving '<name>_resized.<ext>' beside the original."""
    target = _existing_file(path, "image file")
    if isinstance(target, str):
        return target
    width = _strict_int(width or 0, "width")
    if isinstance(width, str):
        return width
    height = _strict_int(height or 0, "height")
    if isinstance(height, str):
        return height
    if width <= 0 and height <= 0:
        return "Resizing needs a target width and/or height in pixels."
    for label, value in (("width", width), ("height", height)):
        if value and not (1 <= value <= 20000):
            return f"That {label} ({value}) is outside the sane range of 1–20000 pixels."
    Image, err = _load_pil()
    if err:
        return err
    try:
        with _open_capped(Image, target) as image:
            frames = int(getattr(image, "n_frames", 1) or 1)
            orig_format = image.format  # transposed copies lose .format
            # Display orientation first: the reported and computed
            # dimensions are the ones the user actually sees.
            image = _apply_exif_orientation(image)
            orig_w, orig_h = image.size
            if keep_aspect:
                if width and height:
                    scale = min(width / orig_w, height / orig_h)
                elif width:
                    scale = width / orig_w
                else:
                    scale = height / orig_h
                new_size = (max(1, round(orig_w * scale)), max(1, round(orig_h * scale)))
            else:
                if not width or not height:
                    return ("Exact resizing (keep_aspect=false) needs BOTH a width "
                            "and a height — one dimension can't be stretched alone.")
                new_size = (width, height)
            if new_size[0] * new_size[1] > _MAX_PIXELS:
                return (f"That would make the picture "
                        f"{new_size[0]}x{new_size[1]} - over the "
                        "100-megapixel safety cap, so nothing was "
                        "written.")
            resized = image.resize(new_size, Image.LANCZOS)
            dest = target.with_name(target.stem + "_resized" + target.suffix)
            # Tier 7 A-M2: defence in depth (see convert_image) —
            # a second resize must not overwrite the first.
            dest = _non_clobbering(dest)
            save_kwargs = {}
            if orig_format:
                save_kwargs["format"] = orig_format
            meta_kwargs, notes = _metadata_kwargs(
                image, orig_format or "PNG", frames=frames)
            save_kwargs.update(meta_kwargs)
            if resized.mode in ("RGBA", "LA") and orig_format in ("JPEG", "BMP"):
                background = Image.new("RGB", resized.size, (255, 255, 255))
                background.paste(
                    resized.convert("RGBA"),
                    mask=resized.convert("RGBA").split()[-1])
                resized = background
                notes.append(
                    f"{orig_format} can't hold transparency, so "
                    "the image was flattened onto white.")
            resized.save(dest, **save_kwargs)
    except Exception as e:  # noqa: BLE001
        return (f"Could not resize '{target.name}': {plain_error_text(e)} "
                "The file may not be an image, or the format is unsupported.")
    return (f"Resized '{target.name}' from {orig_w}×{orig_h} to "
            f"{new_size[0]}×{new_size[1]}: {dest} ({_human_size(dest.stat().st_size)})."
            + (" " + " ".join(notes) if notes else ""))


def compress_image(path: str, quality: int = 70, target_kb: int = 0) -> str:
    """Re-encode an image as a quality-tuned JPEG: '<name>_compressed.jpg'.

    target_kb > 0 asks for a SIZE instead of a quality: the encode
    starts at `quality` and steps down (never below 5) until the
    file fits the budget; when even quality 5 misses, the smallest
    encode is kept and the result says so honestly."""
    target = _existing_file(path, "image file")
    if isinstance(target, str):
        return target
    quality = _strict_int(quality, "quality")
    if isinstance(quality, str):
        return "Quality must be a whole number between 5 and 95."
    if not 5 <= quality <= 95:
        return (f"Quality must be between 5 and 95 (got "
                f"{quality}); nothing was written.")
    budget_kb = _strict_int(target_kb or 0, "target_kb")
    if isinstance(budget_kb, str):
        return "target_kb must be a whole number of kilobytes (0 = no target)."
    if budget_kb < 0:
        return "target_kb can't be negative — use 0 for no size target."
    Image, err = _load_pil()
    if err:
        return err
    used_quality = quality
    budget_note = ""
    try:
        with _open_capped(Image, target) as image:
            frames = int(getattr(image, "n_frames", 1) or 1)
            image = _apply_exif_orientation(image)
            notes = []
            if image.mode in ("RGBA", "LA") or (
                    image.mode == "P" and "transparency" in image.info):
                background = Image.new("RGB", image.size, (255, 255, 255))
                rgba = image.convert("RGBA")
                background.paste(rgba, mask=rgba.split()[-1])
                rgb = background
                notes.append(
                    "JPEG can't hold transparency, so the image "
                    "was flattened onto white.")
            elif image.mode == "CMYK":
                rgb = image.convert("RGB")
                notes.append(
                    "The original is CMYK (print colours); JPEG "
                    "holds RGB, so the colours were converted "
                    "and may shift slightly.")
            elif image.mode != "RGB":
                if image.mode in ("I", "I;16", "F"):
                    notes.append(
                        "The original carries more than 8 bits "
                        "per channel; JPEG holds 8, so the extra "
                        "depth was reduced.")
                rgb = image.convert("RGB")
            else:
                rgb = image
            meta_kwargs, meta_notes = _metadata_kwargs(image, "JPEG", frames=frames)
            notes.extend(meta_notes)
            dest = target.with_name(target.stem + "_compressed.jpg")
            # Tier 7 A-M1: the fixed name used to overwrite the
            # previous _compressed.jpg outright. A taken name gets
            # a suffixed sibling and the result names the real file.
            dest = _non_clobbering(dest)
            if budget_kb:
                budget = budget_kb * 1024
                blob = None
                q = quality
                while True:
                    buffer = io.BytesIO()
                    rgb.save(buffer, "JPEG", quality=q, optimize=True, **meta_kwargs)
                    blob = buffer.getvalue()
                    if len(blob) <= budget or q <= 5:
                        break
                    q = max(5, q - 10)
                used_quality = q
                dest.write_bytes(blob)
                if len(blob) <= budget:
                    budget_note = (f" Target was at most {budget_kb} KB "
                                   "— met.")
                else:
                    budget_note = (f" Target was at most {budget_kb} KB "
                                   "— even quality 5 couldn't get under "
                                   "it, so this is the smallest encode.")
            else:
                rgb.save(dest, "JPEG", quality=quality, optimize=True, **meta_kwargs)
    except Exception as e:  # noqa: BLE001
        return (f"Could not compress '{target.name}': {e}. "
                "The file may not be an image, or the format is unsupported.")
    before = target.stat().st_size
    after = dest.stat().st_size
    change = (1 - after / before) * 100 if before else 0.0
    if after < before:
        verdict = f"{change:.0f}% smaller"
    elif after == before:
        verdict = "exactly the same size — it was already tightly compressed"
    else:
        verdict = (f"{abs(change):.0f}% LARGER — the original was already compressed "
                   "harder than this quality setting")
    return (f"Compressed '{target.name}' at quality {used_quality}: {dest} "
            f"({_human_size(before)} → {_human_size(after)}, {verdict})."
            f"{budget_note}"
            + (" " + " ".join(notes) if notes else ""))


def ocr_file(path: str) -> str:
    """Extract the text from an image FILE with Tesseract OCR, if installed."""
    target = _existing_file(path, "image file")
    if isinstance(target, str):
        return target
    try:
        import pytesseract
    except ImportError:
        return "Text reading isn't available in this build of VYUK — the OCR part didn't make it into the package."
    except Exception as e:  # noqa: BLE001
        return f"Text reading couldn't start: the OCR library failed to load ({e})."
    from .voice import local_assets  # Phase 3 V2: local_assets moved to core/voice/

    if not local_assets.configure_pytesseract(pytesseract):
        return local_assets.tesseract_missing_reason()
    Image, err = _load_pil()
    if err:
        return err
    try:
        import pytesseract

        with _open_capped(Image, target) as image:
            text = pytesseract.image_to_string(image).strip()
    except Exception as e:  # noqa: BLE001
        return f"OCR failed: {e}"
    if not text:
        return f"OCR ran on '{target.name}', but no readable text was found in it."
    return f"Text in '{target.name}':\n" + _truncate(text, 1500)


# SKILLS SPLIT PHASE A BATCH A21 INTENTIONAL: handlers keep their public
# module path (core.skills_media) so the override allow-list in
# core/funnel/tools_registry.py — which matches on handler.__module__ —
# keeps working with NO change to that file. The facade is the module's
# public identity; the impl modules are its private home.
convert_image.__module__ = "core.skills_media"
resize_image.__module__ = "core.skills_media"
compress_image.__module__ = "core.skills_media"
ocr_file.__module__ = "core.skills_media"
