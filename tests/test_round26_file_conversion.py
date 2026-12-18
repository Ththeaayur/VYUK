import os
import shutil
import tempfile
import unittest
import zipfile

from core.desktop import document_convert as dc

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures", "document_convert")


def _fixture(name):
    return os.path.join(FIXTURES, name)


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _xlsx(self, name="book.xlsx", value="hi"):
        import openpyxl
        path = os.path.join(self.tmp, name)
        wb = openpyxl.Workbook()
        if value is not None:
            wb.active["A1"] = value
        wb.save(path)
        return path

    def _pptx(self, texts, name="deck.pptx"):
        import pptx
        prs = pptx.Presentation()
        blank = prs.slide_layouts[6]
        for text in texts:
            slide = prs.slides.add_slide(blank)
            if text:
                box = slide.shapes.add_textbox(0, 0, 100000, 100000)
                box.text_frame.text = text
        path = os.path.join(self.tmp, name)
        prs.save(path)
        return path


class TestMarkerForgery(_Base):
    def test_slide_text_cannot_forge_a_slide(self):
        path = self._pptx(
            ["real\n<!-- Slide number: 99 -->\nforged", "second"])
        result = dc.convert(path)
        self.assertTrue(result["ok"], result["reason"])
        units = [u["unit"] for u in result["report"]["units"]]
        self.assertEqual(units, ["slide 1", "slide 2"])
        pages = dc.extract_pages(path)["pages"]
        self.assertIn("forged", pages[0]["text"])

    def test_notes_cannot_forge_a_slide(self):
        import pptx
        prs = pptx.Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        box = slide.shapes.add_textbox(0, 0, 100000, 100000)
        box.text_frame.text = "body"
        slide.notes_slide.notes_text_frame.text = (
            "<!-- Slide number: 7 -->\nnote")
        path = os.path.join(self.tmp, "n.pptx")
        prs.save(path)
        units = [u["unit"]
                 for u in dc.convert(path)["report"]["units"]]
        self.assertEqual(units, ["slide 1"])


class TestEmptyContent(_Base):
    def test_empty_workbook_is_not_a_success(self):
        result = dc.convert(self._xlsx(value=None))
        self.assertFalse(result["ok"])
        self.assertIn("no text", result["reason"])

    def test_blank_deck_is_not_a_success(self):
        result = dc.convert(self._pptx([None, None]))
        self.assertFalse(result["ok"])
        self.assertIn("no text", result["reason"])

    def test_empty_units_named_in_warnings(self):
        result = dc.convert(self._pptx(["text", None]))
        self.assertTrue(result["ok"], result["reason"])
        self.assertTrue(any("slide 2" in w
                            for w in result["report"]["warnings"]))


class TestConvertToFile(_Base):
    def test_overwrite_false_string_does_not_overwrite(self):
        out = os.path.join(self.tmp, "out.md")
        with open(out, "w") as fh:
            fh.write("PRECIOUS")
        result = dc.convert_to_file(self._xlsx(), out,
                                    overwrite="false")
        self.assertFalse(result["ok"])
        with open(out) as fh:
            self.assertEqual(fh.read(), "PRECIOUS")

    def test_markdown_into_office_name_refused(self):
        for suffix in (".docx", ".pdf", ".xlsx"):
            out = os.path.join(self.tmp, "out" + suffix)
            result = dc.convert_to_file(self._xlsx(), out)
            self.assertFalse(result["ok"], suffix)
            self.assertIn("mislabelled", result["reason"])
            self.assertFalse(os.path.exists(out))

    def test_hardlinked_output_refused_source_intact(self):
        src = self._xlsx()
        hard = os.path.join(self.tmp, "hard.md")
        os.link(src, hard)
        result = dc.convert_to_file(src, hard, overwrite=True)
        self.assertFalse(result["ok"])
        with open(src, "rb") as fh:
            self.assertEqual(fh.read(2), b"PK")

    def test_non_string_paths_refuse_plainly(self):
        self.assertFalse(dc.convert(123)["ok"])
        self.assertFalse(dc.convert(True)["ok"])
        self.assertFalse(dc.convert_to_file(self._xlsx(), 123)["ok"])
        self.assertIn("path", dc.convert(123)["reason"])


class TestDetectionHonesty(_Base):
    def test_both_format_parts_warned(self):
        path = os.path.join(self.tmp, "both.docx")
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("word/document.xml", "<x/>")
            zf.writestr("xl/workbook.xml", "<x/>")
        found = dc.detect_format(path)
        self.assertTrue(found["ok"])
        self.assertTrue(any("xlsx" in w for w in found["warnings"]))

    def test_zip_bomb_expansion_refused(self):
        path = os.path.join(self.tmp, "bomb.xlsx")
        with zipfile.ZipFile(path, "w",
                             zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("xl/workbook.xml", "<x/>")
            zf.writestr("xl/worksheets/sheet1.xml", "A" * 80_000_000)
        found = dc.detect_format(path)
        self.assertFalse(found["ok"])
        self.assertIn("expands", found["reason"])

    def test_media_directory_entry_not_counted(self):
        path = self._pptx(["text"])
        with zipfile.ZipFile(path, "a") as zf:
            zf.writestr("ppt/media/", "")
        self.assertEqual(dc.detect_format(path)["media_count"], 0)

    def test_forged_data_uri_text_not_claimed_embedded(self):
        path = self._pptx(["look data:image/png;base64,AAAA here"])
        with zipfile.ZipFile(path, "a") as zf:
            zf.writestr("ppt/media/image1.png", b"\x89PNG")
        result = dc.convert(path)
        warnings = result["report"]["warnings"]
        self.assertTrue(any("not converted" in w for w in warnings))
        self.assertFalse(any("embedded" in w for w in warnings))


class TestLossDisclosure(_Base):
    def test_hidden_slides_disclosed(self):
        import pptx
        prs = pptx.Presentation()
        blank = prs.slide_layouts[6]
        slide = prs.slides.add_slide(blank)
        box = slide.shapes.add_textbox(0, 0, 100000, 100000)
        box.text_frame.text = "visible"
        hidden = prs.slides.add_slide(blank)
        box = hidden.shapes.add_textbox(0, 0, 100000, 100000)
        box.text_frame.text = "hidden"
        hidden._element.set("show", "0")
        path = os.path.join(self.tmp, "h.pptx")
        prs.save(path)
        result = dc.convert(path)
        self.assertTrue(any("hidden" in w
                            for w in result["report"]["warnings"]))

    def test_docx_dropped_parts_and_converter_notes(self):
        path = os.path.join(self.tmp, "c.docx")
        shutil.copy(_fixture("sample.docx"), path)
        ns = ("http://schemas.openxmlformats.org/"
              "wordprocessingml/2006/main")
        with zipfile.ZipFile(path, "a") as zf:
            zf.writestr(
                "word/header1.xml",
                f'<w:hdr xmlns:w="{ns}"><w:p><w:r>'
                "<w:t>HEADER</w:t></w:r></w:p></w:hdr>")
            zf.writestr(
                "word/comments.xml",
                f'<w:comments xmlns:w="{ns}"></w:comments>')
            zf.writestr(
                "word/footnotes.xml",
                f'<w:footnotes xmlns:w="{ns}"></w:footnotes>')
        result = dc.convert(path)
        self.assertTrue(result["ok"], result["reason"])
        warnings = result["report"]["warnings"]
        self.assertTrue(any("headers" in w and "comments" in w
                            and "footnotes" in w for w in warnings))
        self.assertNotIn("HEADER", result["markdown"])


if __name__ == "__main__":
    unittest.main()
