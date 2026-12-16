import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.creative_exif_marking import read_exif, write_exif
from core.desktop import clipboard_monitor, desktop_clipboard
from core.photo_organise import (
    _coarse_location, _dms_to_decimal, _parse_exif_datetime, _read_gps)
from core.skills_desktop_tiling import _summarise_paths


class ClipboardSnapshotCapTests(unittest.TestCase):
    def tearDown(self):
        desktop_clipboard.set_clipboard_backend(None)

    def test_oversize_format_skipped_not_retained(self):
        big = b"x" * (20 * 1024 * 1024)
        desktop_clipboard.set_clipboard_backend(
            {"formats": {13: big, 1: b"small"}})
        snap = desktop_clipboard.save_clipboard()
        self.assertIsNotNone(snap)
        self.assertLessEqual(
            snap.total_bytes, desktop_clipboard._CLIPBOARD_MAX_BYTES)
        self.assertEqual(snap.skipped, 1)
        self.assertNotIn(13, snap.formats)
        self.assertIn(1, snap.formats)

    def test_format_count_capped(self):
        formats = {i: b"a" for i in range(600)}
        desktop_clipboard.set_clipboard_backend({"formats": formats})
        snap = desktop_clipboard.save_clipboard()
        self.assertLessEqual(
            len(snap.formats),
            desktop_clipboard._CLIPBOARD_MAX_FORMATS)
        self.assertGreaterEqual(snap.skipped, 88)

    def test_paste_over_cap_refused_clipboard_untouched(self):
        backend = {"formats": {13: b"old"}}
        desktop_clipboard.set_clipboard_backend(backend)
        pasted, note = desktop_clipboard.clipboard_paste(
            "x" * 1000001, lambda: None)
        self.assertFalse(pasted)
        self.assertIn("cap", note)
        self.assertEqual(backend["formats"], {13: b"old"})

    def test_paste_note_names_skipped_formats(self):
        backend = {"formats": {13: b"x" * (20 * 1024 * 1024)}}
        desktop_clipboard.set_clipboard_backend(backend)
        pasted, note = desktop_clipboard.clipboard_paste(
            "hello", lambda: None)
        self.assertTrue(pasted)
        self.assertIn("could not", note)
        self.assertIn("may be lost", note)


class ClipboardMonitorPrivacyTests(unittest.TestCase):
    def tearDown(self):
        clipboard_monitor.set_history_probe(None)

    def test_monitor_retains_digest_not_text(self):
        monitor = clipboard_monitor.ClipboardMonitor()
        seen = []
        monitor.on_new_content = seen.append
        secret = "s" * 5000
        fake = mock.MagicMock()
        fake.paste.side_effect = [secret, secret, KeyboardInterrupt]
        monitor._running = True
        with mock.patch.dict(sys.modules, {"pyperclip": fake}), \
                mock.patch.object(
                    clipboard_monitor, "clipboard_excluded_from_history",
                    return_value=False), \
                mock.patch.object(
                    clipboard_monitor.time, "sleep",
                    side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                monitor._watch_loop()
        self.assertEqual(seen, [secret])
        self.assertFalse(hasattr(monitor, "_last_text"))
        self.assertEqual(len(monitor._last_digest), 16)
        self.assertNotIn(secret.encode(), monitor._last_digest)

    def test_excluded_content_suppressed(self):
        monitor = clipboard_monitor.ClipboardMonitor()
        seen = []
        monitor.on_new_content = seen.append
        fake = mock.MagicMock()
        fake.paste.return_value = "p" * 200
        monitor._running = True
        with mock.patch.dict(sys.modules, {"pyperclip": fake}), \
                mock.patch.object(
                    clipboard_monitor, "clipboard_excluded_from_history",
                    return_value=True), \
                mock.patch.object(
                    clipboard_monitor.time, "sleep",
                    side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                monitor._watch_loop()
        self.assertEqual(seen, [])


class ClipboardWriteSafetyTests(unittest.TestCase):
    def test_write_over_cap_refused(self):
        from core.desktop.control_system import write_clipboard

        result = write_clipboard("x" * 1000001)
        self.assertIn("Nothing was copied", result)
        self.assertIn("cap", result)

    def test_write_preview_hides_secret(self):
        from core.desktop import control_system

        store = {}
        fake = mock.MagicMock()
        fake.copy.side_effect = lambda text: store.__setitem__(
            "text", text)
        fake.paste.side_effect = lambda: store.get("text", "")
        secret = "sk-" + "A1b2C3d4" * 6
        with mock.patch.dict(sys.modules, {"pyperclip": fake}):
            result = control_system.write_clipboard(secret)
        self.assertNotIn(secret[:20], result)
        self.assertIn("preview hidden", result)

    def test_write_preview_scrubs_embedded_secret(self):
        from core.desktop import control_system

        store = {}
        fake = mock.MagicMock()
        fake.copy.side_effect = lambda text: store.__setitem__(
            "text", text)
        fake.paste.side_effect = lambda: store.get("text", "")
        with mock.patch.dict(sys.modules, {"pyperclip": fake}):
            result = control_system.write_clipboard(
                "my password is hunter2secret please keep it")
        self.assertNotIn("hunter2secret", result)


class ClipboardReadBoundTests(unittest.TestCase):
    def test_secret_shown_bounded(self):
        from core.funnel.tools_handlers_frame_launch import (
            _clipboard_secret_shown)

        self.assertIsNone(_clipboard_secret_shown("x" * 100000))
        self.assertIsNotNone(
            _clipboard_secret_shown("Ab3dEf7hIjKlMnOp"))

    def test_summarise_paths_total_honest(self):
        text = _summarise_paths(["a", "b"], total=5000)
        self.assertIn("holds 5000 files", text)
        self.assertIn("4998 more", text)


class GpsValidationTests(unittest.TestCase):
    def test_nan_and_inf_refused(self):
        self.assertIsNone(
            _dms_to_decimal((float("nan"), 0, 0), "N"))
        self.assertIsNone(
            _dms_to_decimal((float("inf"), 0, 0), "N"))
        self.assertIsNone(_dms_to_decimal((10, 90, 0), "N"))
        self.assertIsNone(_dms_to_decimal((10, 0, 90), "N"))
        self.assertIsNone(_dms_to_decimal((-10, 0, 0), "N"))
        self.assertIsNone(_dms_to_decimal((10, 0, 0), "X"))

    def test_coarse_location_never_crashes(self):
        self.assertEqual(
            _coarse_location(float("nan"), 0), "Unknown Location")
        self.assertEqual(
            _coarse_location(999, 999), "Unknown Location")
        self.assertTrue(
            _coarse_location(19.07, 72.87).startswith("GPS-"))

    def test_read_gps_range_checked(self):
        class FakeExif(dict):
            def get_ifd(self, _id):
                return {1: "N", 2: (999, 0, 0),
                        3: "E", 4: (72, 0, 0)}

        class FakeImage:
            def getexif(self):
                return FakeExif({1: 1})

        self.assertIsNone(_read_gps(FakeImage()))

    def test_exif_date_sanity(self):
        self.assertIsNone(_parse_exif_datetime("0001:01:01 00:00:00"))
        self.assertIsNone(_parse_exif_datetime("9999:01:01 00:00:00"))
        self.assertIsNone(_parse_exif_datetime("x" * 5000))
        self.assertIsNotNone(
            _parse_exif_datetime("2024:06:15 10:30:00"))


class ExifSegmentTests(unittest.TestCase):
    def test_replace_segment_length_correct(self):
        jpeg = (b"\xff\xd8" + b"\xff\xe1" + struct.pack(">H", 8)
                + b"Exif\x00\x00" + b"\xff\xd9")
        out = write_exif(
            jpeg, copyright_notice="A very long copyright notice")
        self.assertEqual(
            read_exif(out).get("copyright"),
            "A very long copyright notice")
        self.assertTrue(out.endswith(b"\xff\xd9"))

    def test_malformed_exif_never_crashes(self):
        blobs = [
            b"\xff\xd8\xff\xe1\x00\x10Exif\x00\x00II",
            b"\xff\xd8\xff\xe1\x00\x10Exif\x00\x00II*\x00\xff\xff\xff\x7f",
            b"\xff\xd8\xff\xe1\x00\x10Exif\x00\x00ZZ" + b"\x00" * 20,
            b"\xff\xd8\xff\xe1\xff\xffExif\x00\x00II*\x00\x08\x00\x00\x00",
            b"\xff\xd8\xff\xe1\x00\x02",
            b"not a jpeg",
            b"",
        ]
        for blob in blobs:
            try:
                result = read_exif(blob)
            except ValueError:
                continue
            self.assertIsInstance(result, dict)

    def test_big_endian_exif_reads(self):
        entry = struct.pack(
            ">HHII", 0x8298, 2, 6, 8 + 2 + 12 + 4)
        tiff = (b"MM" + struct.pack(">H", 42)
                + struct.pack(">I", 8)
                + struct.pack(">H", 1) + entry
                + struct.pack(">I", 0) + b"hello\x00")
        payload = b"Exif\x00\x00" + tiff
        jpeg = (b"\xff\xd8\xff\xe1"
                + struct.pack(">H", len(payload) + 2)
                + payload + b"\xff\xd9")
        self.assertEqual(read_exif(jpeg).get("copyright"), "hello")

    def test_oversize_payload_refused(self):
        jpeg = b"\xff\xd8\xff\xd9"
        with self.assertRaises(ValueError):
            write_exif(jpeg, copyright_notice="x" * 70000)


class ImageInfoSafetyTests(unittest.TestCase):
    def test_exif_strings_cleaned_and_capped(self):
        from PIL import Image

        from core.skills_files2_pdf_files import image_info

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "photo.jpg"
            image = Image.new("RGB", (8, 8), (10, 20, 30))
            exif = Image.Exif()
            exif[271] = "Evil\nCamera\x00" + "A" * 5000
            exif[306] = "2024:01:01 00:00:00\nInjected: yes"
            image.save(path, exif=exif)
            result = image_info(str(path))
        self.assertNotIn("\x00", result)
        self.assertNotIn("Injected: yes", result)
        self.assertLess(len(result), 2000)

    def test_corrupt_image_honest(self):
        from core.skills_files2_pdf_files import image_info

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "broken.jpg"
            path.write_bytes(b"\xff\xd8\xff\xe1garbage" * 10)
            result = image_info(str(path))
        self.assertIn("Could not read", result)

    def test_animated_convert_discloses_first_frame(self):
        from PIL import Image

        from core.skills_media_convert import convert_image

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "anim.gif"
            first = Image.new("RGB", (8, 8), (255, 0, 0))
            second = Image.new("RGB", (8, 8), (0, 0, 255))
            first.save(path, save_all=True, append_images=[second])
            result = convert_image(str(path), "png")
        self.assertIn("animated", result)
        self.assertIn("first frame", result)


if __name__ == "__main__":
    unittest.main()
