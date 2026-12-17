import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from PIL import Image
from PIL.PngImagePlugin import PngInfo

from core.skills_files2_pdf_files import image_info
from core.skills_files3_inspect import strip_image_metadata
from core.skills_files4_image import image_compare, make_sprite_sheet
from core.skills_media_convert import convert_image, resize_image
from core.skills_media_image import compress_image
from core.skills_photo_edit import adjust_image, crop_image, rotate_image


def _gps_jpeg(path, size=(40, 30), orient=6):
    img = Image.new("RGB", size, (200, 30, 30))
    exif = Image.Exif()
    exif[274] = orient
    exif[306] = "2020:01:02 03:04:05"
    exif[271] = "TestCam"
    exif[34853] = {1: "N", 2: (51.0, 30.0, 0.0),
                   3: "W", 4: (0.0, 7.0, 0.0)}
    img.save(path, exif=exif.tobytes(), icc_profile=b"FAKEICC" * 20)
    return path


def _huge_header_png(path, width=20000, height=20000):
    def chunk(kind, data):
        body = struct.pack(">I", len(data)) + kind + data
        return body + struct.pack(
            ">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    Path(path).write_bytes(
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
        + chunk(b"IEND", b""))
    return path


class PhotoImageCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _gps_of(self, path):
        image = Image.open(path)
        image.load()
        exif = image.getexif()
        try:
            return dict(exif.get_ifd(0x8825))
        except Exception:
            return {}


class TestMetadataCarryDisclosure(PhotoImageCase):
    def test_resize_carries_gps_and_icc_and_says_so(self):
        src = _gps_jpeg(self.dir / "gps.jpg")
        result = resize_image(str(src), width=20)
        self.assertIn("GPS location, were carried", result)
        out = self.dir / "gps_resized.jpg"
        self.assertTrue(self._gps_of(out))
        image = Image.open(out)
        self.assertTrue(image.info.get("icc_profile"))
        self.assertEqual(image.getexif().get(274), 1)

    def test_convert_and_compress_carry_and_say_so(self):
        src = _gps_jpeg(self.dir / "gps.jpg")
        result = convert_image(str(src), "png")
        self.assertIn("GPS location, were carried", result)
        self.assertTrue(self._gps_of(self.dir / "gps.png"))
        result = compress_image(str(src))
        self.assertIn("GPS location, were carried", result)
        self.assertTrue(self._gps_of(self.dir / "gps_compressed.jpg"))

    def test_crop_and_adjust_carry_and_say_so(self):
        src = _gps_jpeg(self.dir / "gps.jpg")
        self.assertIn("GPS location, were carried",
                      crop_image(str(src), 0, 0, 10, 10))
        self.assertIn("GPS location, were carried",
                      adjust_image(str(src), brightness=1.1))
        self.assertTrue(self._gps_of(self.dir / "gps_adjusted.jpg"))

    def test_bmp_drop_is_disclosed(self):
        src = _gps_jpeg(self.dir / "gps.jpg")
        result = convert_image(str(src), "bmp")
        self.assertIn("BMP cannot carry EXIF", result)
        self.assertIn("ICC colour profile could not be carried",
                      result)
        self.assertFalse(self._gps_of(self.dir / "gps.bmp"))

    def test_png_text_chunks_drop_is_disclosed(self):
        img = Image.new("RGB", (20, 20), (1, 2, 3))
        meta = PngInfo()
        meta.add_text("Author", "Secret Person")
        src = self.dir / "meta.png"
        img.save(src, pnginfo=meta)
        result = resize_image(str(src), width=10)
        self.assertIn("embedded text chunk(s) were not carried",
                      result)
        out = Image.open(self.dir / "meta_resized.png")
        self.assertEqual(getattr(out, "text", {}), {})


class TestFormatHonesty(PhotoImageCase):
    def test_convert_output_name_mismatch_refuses(self):
        src = self.dir / "a.png"
        Image.new("RGBA", (20, 20), (255, 0, 0, 128)).save(src)
        result = convert_image(str(src), "png",
                               output=str(self.dir / "o.jpg"))
        self.assertIn("would not open as what its name claims",
                      result)
        self.assertFalse((self.dir / "o.jpg").exists())

    def test_resize_unknown_extension_refuses(self):
        src = self.dir / "b.jpg"
        Image.new("RGB", (20, 20), (0, 255, 0)).save(src)
        result = resize_image(str(src), width=10,
                              output=str(self.dir / "o.txt"))
        self.assertIn("not an image format", result)
        self.assertFalse((self.dir / "o.txt").exists())

    def test_resize_rgba_to_jpg_flattens_with_note(self):
        src = self.dir / "a.png"
        Image.new("RGBA", (20, 20), (255, 0, 0, 128)).save(src)
        out = self.dir / "o.jpg"
        result = resize_image(str(src), width=10, output=str(out))
        self.assertIn("flattened onto white", result)
        self.assertIn("saved as JPEG instead of the original PNG",
                      result)
        image = Image.open(out)
        self.assertEqual(image.format, "JPEG")

    def test_crop_format_change_is_named(self):
        src = self.dir / "b.jpg"
        Image.new("RGB", (20, 20), (0, 255, 0)).save(src)
        result = crop_image(str(src), 0, 0, 10, 10,
                            output=str(self.dir / "o.png"))
        self.assertIn("saved as PNG instead of the original JPEG",
                      result)

    def test_misnamed_source_is_named(self):
        src = self.dir / "fake.png"
        Image.new("RGB", (20, 20), (0, 255, 0)).save(
            src, format="JPEG")
        result = convert_image(str(src), "png")
        self.assertIn("contents are not the format its name claims",
                      result)
        self.assertIn("contents are JPEG", image_info(str(src)))

    def test_sprite_output_must_be_png(self):
        folder = self.dir / "imgs"
        folder.mkdir()
        Image.new("RGB", (10, 10), (1, 1, 1)).save(folder / "a.png")
        result = make_sprite_sheet(
            str(folder), output_path=str(self.dir / "sheet.jpg"))
        self.assertIn(".png ending", result)
        self.assertFalse((self.dir / "sheet.jpg").exists())


class TestAnimatedDisclosure(PhotoImageCase):
    def _animated(self):
        frames = [Image.new("RGB", (20, 20), (255, 0, 0)),
                  Image.new("RGB", (20, 20), (0, 0, 255))]
        src = self.dir / "anim.gif"
        frames[0].save(src, save_all=True,
                       append_images=frames[1:], duration=100,
                       loop=0)
        return src

    def test_crop_compress_strip_name_first_frame(self):
        src = self._animated()
        self.assertIn("only the first frame",
                      crop_image(str(src), 0, 0, 10, 10))
        self.assertIn("only the first frame",
                      compress_image(str(src)))
        self.assertIn("only the first frame",
                      strip_image_metadata(str(src)))
        self.assertIn("Animated: 2 frames", image_info(str(src)))

    def test_compare_names_first_frame_and_orients(self):
        src = self._animated()
        other = self.dir / "still.png"
        Image.new("RGB", (20, 20), (255, 0, 0)).save(other)
        result = image_compare(str(src), str(other))
        self.assertIn("only the first frame was compared", result)

    def test_compare_orientation_same_picture(self):
        upright = self.dir / "up.jpg"
        Image.new("RGB", (40, 30), (10, 120, 200)).save(upright)
        sideways = _gps_jpeg(self.dir / "side.jpg", size=(30, 40),
                             orient=6)
        result = image_compare(str(upright), str(sideways))
        self.assertIn("40×30", result)
        self.assertNotIn("dimensions differ", result)


class TestBoundsAndNumbers(PhotoImageCase):
    def test_huge_header_refused_before_load(self):
        src = _huge_header_png(self.dir / "huge.png")
        for result in (crop_image(str(src), 0, 0, 10, 10),
                       strip_image_metadata(str(src)),
                       resize_image(str(src), width=10)):
            self.assertIn("100-megapixel safety cap", result)

    def test_resize_output_area_cap(self):
        src = self.dir / "b.jpg"
        Image.new("RGB", (20, 20), (0, 255, 0)).save(src)
        result = resize_image(str(src), width=20000, height=20000)
        self.assertIn("100-megapixel safety cap", result)
        self.assertFalse((self.dir / "b_resized.jpg").exists())

    def test_non_finite_and_bool_numbers_refuse(self):
        src = self.dir / "b.jpg"
        Image.new("RGB", (20, 20), (0, 255, 0)).save(src)
        for result in (
                resize_image(str(src), width=float("inf")),
                resize_image(str(src), width=True),
                resize_image(str(src), width=10.9),
                convert_image(str(src), "jpg", quality=float("inf")),
                crop_image(str(src), float("inf"), 0, 10, 10),
                compress_image(str(src), quality=float("inf")),
                compress_image(str(src), target_kb=float("inf")),
                compress_image(str(src), quality=200)):
            self.assertTrue(
                "whole number" in result or "between" in result,
                result)

    def test_truncated_refuses_and_writes_nothing(self):
        src = self.dir / "b.jpg"
        Image.new("RGB", (40, 40), (0, 255, 0)).save(src)
        data = src.read_bytes()
        trunc = self.dir / "trunc.jpg"
        trunc.write_bytes(data[:len(data) // 2])
        result = resize_image(str(trunc), width=10)
        self.assertIn("Could not read", result)
        self.assertFalse((self.dir / "trunc_resized.jpg").exists())


class TestColourShapes(PhotoImageCase):
    def test_cmyk_and_deep_notes(self):
        cmyk = self.dir / "cmyk.jpg"
        Image.new("CMYK", (20, 20), (0, 100, 100, 0)).save(cmyk)
        self.assertIn("CMYK (print colours)",
                      convert_image(str(cmyk), "png"))
        deep = self.dir / "deep.png"
        Image.new("I;16", (20, 20), 40000).save(deep)
        self.assertIn("more than 8 bits per channel",
                      convert_image(str(deep), "jpg"))

    def test_strip_keeps_palette_transparency(self):
        pal = Image.new("P", (20, 20), 1)
        pal.putpalette([0, 0, 0, 255, 0, 0] + [0] * 762)
        pal.info["transparency"] = 1
        src = self.dir / "pal.png"
        pal.save(src)
        strip_image_metadata(str(src))
        out = Image.open(self.dir / "pal_clean.png")
        self.assertEqual(out.info.get("transparency"), 1)

    def test_strip_names_xmp(self):
        src = self.dir / "x.jpg"
        Image.new("RGB", (20, 20), (1, 2, 3)).save(src)
        data = src.read_bytes()
        packet = (b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
                  b"</x:xmpmeta>")
        segment = (b"\xff\xe1" + struct.pack(
            ">H", len(packet) + 31)
            + b"http://ns.adobe.com/xap/1.0/\x00" + packet)
        src.write_bytes(data[:2] + segment + data[2:])
        result = strip_image_metadata(str(src))
        self.assertIn("XMP metadata packet", result)
        self.assertIn("no EXIF, GPS, ICC or text metadata remains",
                      result)


if __name__ == "__main__":
    unittest.main()
