"""Phase 20 Part 3 — photos: EXIF carry-through (P-7), HEIC/RAW open
(P-6), red-eye fix (P-2a), object removal / inpainting (P-2b)
(build plan §3).

Headless tests for core/skills_photo_helpers.py (_save_result EXIF,
_load_oriented HEIC/RAW) and core/skills_photo_edit.py (red_eye_fix,
remove_object). The OpenCV / pillow-heif positive paths run only
where those packages exist (skip otherwise); the refusal paths run
everywhere — they are the behaviour on a machine without them.
"""

import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from PIL import Image  # noqa: E402
from PIL.ExifTags import IFD  # noqa: E402

from core.skills_photo_edit import (  # noqa: E402
    crop_image, red_eye_fix, remove_object, rotate_image)
from core.skills_photo_helpers import _load_oriented  # noqa: E402

try:
    import cv2  # noqa: F401
    _CV2 = True
except ImportError:
    _CV2 = False

try:
    import pillow_heif  # noqa: F401
    _HEIF = True
except ImportError:
    _HEIF = False


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _photo_with_exif(path, size=(100, 80), orientation=6):
    """A JPEG with Orientation + DateTimeOriginal + GPS + DateTime."""
    img = Image.new("RGB", size, (200, 30, 40))
    exif = Image.Exif()
    exif[274] = orientation
    exif[36867] = "2026:12:05 10:11:12"  # DateTimeOriginal
    exif[306] = "2026:12:05 10:11:12"  # DateTime
    exif[IFD.GPSInfo] = {1: "N", 2: (19.0, 5.0, 0.0),
                         3: "E", 4: (72.0, 54.0, 0.0)}
    img.save(str(path), exif=exif)
    return path


def _exif_of(path):
    return Image.open(str(path)).getexif()


# ---------------------------------------------------------------------------
# P-7: EXIF carry-through
# ---------------------------------------------------------------------------
class TestExifCarryThrough(unittest.TestCase):
    def test_crop_keeps_taken_date_and_gps_resets_orientation(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = _photo_with_exif(Path(tmp) / "orig.jpg")
            before = _sha(src)
            # Displayed geometry is 80x100 (orientation 6 transposes).
            out = crop_image(str(src), 0, 0, 40, 50)
            self.assertIn("Cropped", out, out)
            edited = Path(tmp) / "orig_cropped.jpg"
            self.assertTrue(edited.exists())
            exif = _exif_of(edited)
            self.assertEqual(exif.get(36867), "2026:12:05 10:11:12")
            self.assertEqual(exif.get(306), "2026:12:05 10:11:12")
            self.assertIn(34853, exif)  # GPS survives
            self.assertEqual(exif.get(274), 1)  # Orientation reset
            # The input is byte-identical (never overwritten).
            self.assertEqual(_sha(src), before)
            # No double rotation: loading the output gives 40x50,
            # not a re-transposed 50x40.
            image, _, err = _load_oriented(str(edited))
            self.assertIsNone(err)
            self.assertEqual(image.size, (40, 50))

    def test_rotate_keeps_exif_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = _photo_with_exif(Path(tmp) / "orig.jpg")
            out = rotate_image(str(src), 90)
            self.assertIn("Rotated", out, out)
            exif = _exif_of(Path(tmp) / "orig_rotated.jpg")
            self.assertEqual(exif.get(36867), "2026:12:05 10:11:12")
            self.assertIn(34853, exif)
            self.assertEqual(exif.get(274), 1)

    def test_photo_without_exif_saves_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "plain.jpg"
            Image.new("RGB", (50, 50), (1, 2, 3)).save(str(src))
            out = crop_image(str(src), 0, 0, 10, 10)
            self.assertIn("Cropped", out, out)
            self.assertEqual(len(_exif_of(Path(tmp) / "plain_cropped.jpg")),
                             0)


# ---------------------------------------------------------------------------
# P-6: HEIC / RAW open
# ---------------------------------------------------------------------------
class TestHeicRawOpen(unittest.TestCase):
    @unittest.skipIf(_HEIF, "pillow-heif present — refusal not observable")
    def test_heic_refuses_without_pillow_heif(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "phone.heic"
            fake.write_bytes(b"not a real heic")
            _, _, err = _load_oriented(str(fake))
            self.assertIsNotNone(err)
            self.assertIn("HEIC", err)
            self.assertIn("pillow-heif", err)

    @unittest.skipUnless(_HEIF, "pillow-heif not installed")
    def test_heic_opens_with_pillow_heif(self):
        from pillow_heif import register_heif_opener

        register_heif_opener()
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "phone.heic"
            Image.new("RGB", (64, 48), (10, 120, 200)).save(str(src))
            image, _, err = _load_oriented(str(src))
            self.assertIsNone(err, err)
            self.assertEqual(image.size, (64, 48))
            out = crop_image(str(src), 0, 0, 32, 24)
            self.assertIn("Cropped", out, out)

    def test_raw_refuses_naming_the_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "shot.nef"
            fake.write_bytes(b"not a real raw")
            _, _, err = _load_oriented(str(fake))
            self.assertIsNotNone(err)
            self.assertIn("RAW", err)
            self.assertIn("Photos", err)


# ---------------------------------------------------------------------------
# P-2a: red-eye fix
# ---------------------------------------------------------------------------
def _eyes_photo(path):
    """White photo, two red-eye pupils, one orange + one dark-red
    decoy that must NOT change (outside the signature). PNG, not
    JPEG: the test asserts exact pixel values and JPEG's lossy
    blocks would perturb them."""
    img = Image.new("RGB", (200, 100), (255, 255, 255))
    px = img.load()
    for cx, cy in ((50, 40), (150, 40)):  # the eyes: pure red pupils
        for x in range(cx - 6, cx + 7):
            for y in range(cy - 6, cy + 7):
                px[x, y] = (255, 0, 0)
    for x in range(90, 111):  # orange decoy: R > 2*B but R < 2*G
        for y in range(70, 81):
            px[x, y] = (255, 165, 0)
    for x in range(10, 31):  # dark-red decoy: R <= 150
        for y in range(70, 81):
            px[x, y] = (100, 0, 0)
    img.save(str(path))
    return path


class TestRedEyeFix(unittest.TestCase):
    def test_eyes_fixed_decoys_untouched_input_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = _eyes_photo(Path(tmp) / "eyes.png")
            before = _sha(src)
            out = red_eye_fix(str(src))
            self.assertIn("Red-eye fixed", out, out)
            self.assertIn("pixel", out)
            edited = Image.open(str(Path(tmp) / "eyes_redeye.png"))
            px = edited.load()
            for cx, cy in ((50, 40), (150, 40)):
                r, g, b = px[cx, cy]
                self.assertEqual((r, g, b), (76, 76, 76))  # luminance grey
            self.assertEqual(px[100, 75], (255, 165, 0))  # orange kept
            self.assertEqual(px[20, 75], (100, 0, 0))  # dark red kept
            self.assertEqual(px[0, 0], (255, 255, 255))  # white kept
            self.assertEqual(_sha(src), before)

    def test_box_limits_the_fix_to_one_eye(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = _eyes_photo(Path(tmp) / "eyes.png")
            out = red_eye_fix(str(src), boxes=[[40, 30, 61, 51]])
            self.assertIn("Red-eye fixed", out, out)
            edited = Image.open(str(Path(tmp) / "eyes_redeye.png"))
            px = edited.load()
            r, g, b = px[50, 40]
            self.assertEqual((r, g, b), (76, 76, 76))
            self.assertEqual(px[150, 40], (255, 0, 0))  # other eye kept

    def test_no_red_eye_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "plain.jpg"
            Image.new("RGB", (40, 40), (10, 200, 90)).save(str(src))
            out = red_eye_fix(str(src))
            self.assertIn("No red-eye", out)
            self.assertFalse((Path(tmp) / "plain_redeye.jpg").exists())

    def test_bad_box_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = _eyes_photo(Path(tmp) / "eyes.png")
            out = red_eye_fix(str(src), boxes=[[50, 50, 10, 10]])
            self.assertIn("empty or inverted", out)


# ---------------------------------------------------------------------------
# P-2b: object removal (inpainting)
# ---------------------------------------------------------------------------
@unittest.skipUnless(_CV2, "OpenCV not installed in this interpreter")
class TestRemoveObject(unittest.TestCase):
    def test_red_square_removed_input_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "scene.jpg"
            img = Image.new("RGB", (100, 100), (30, 60, 200))
            px = img.load()
            for x in range(40, 61):
                for y in range(40, 61):
                    px[x, y] = (255, 0, 0)
            img.save(str(src))
            before = _sha(src)
            out = remove_object(str(src), [40, 40, 61, 61])
            self.assertIn("Object removed", out, out)
            self.assertIn("Check the result", out)
            edited = Image.open(str(Path(tmp) / "scene_cleaned.jpg"))
            r, g, b = edited.load()[50, 50]
            # Inpainted from the blue surroundings: blue dominates red.
            self.assertGreater(b, r)
            self.assertEqual(_sha(src), before)

    def test_no_box_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "scene.jpg"
            Image.new("RGB", (20, 20), (1, 2, 3)).save(str(src))
            out = remove_object(str(src), None)
            self.assertIn("needs a box", out)


class TestRemoveObjectNoCv2(unittest.TestCase):
    @unittest.skipIf(_CV2, "cv2 present — refusal path not observable")
    def test_remove_refuses_without_opencv(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "scene.jpg"
            Image.new("RGB", (20, 20), (1, 2, 3)).save(str(src))
            out = remove_object(str(src), [0, 0, 5, 5])
            self.assertIn("OpenCV", out)


if __name__ == "__main__":
    unittest.main()
