"""Phase 15, item 15.4 — find anything (metadata tier only).

Filenames, EXIF/date/GPS, FTS text search. The visual tier is
NOT built here — it rides on Phase 17; only the photo_captions
slot + caption_status field are reserved. Local-only, no cloud
rung ever for search. Tests build real JPEGs with EXIF dates and
run the real index on a temp data dir.
"""

import datetime
import tempfile
import time
import unittest
from pathlib import Path

from PIL import Image

from core import disk_index as di
from core import file_qa as fq


def _make_photo(path, exif_date=None):
    img = Image.new("RGB", (8, 8), color="red")
    if exif_date:
        exif = Image.Exif()
        exif[36867] = exif_date  # DateTimeOriginal
        img.save(path, exif=exif)
    else:
        img.save(path)


class _PhotoIndexCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name) / "data"
        self.data_dir.mkdir()
        self.photos_dir = Path(self.tmp.name) / "photos"
        self.photos_dir.mkdir()
        self._orig_data_dir = di.DATA_DIR
        di.DATA_DIR = self.data_dir

    def tearDown(self):
        di.DATA_DIR = self._orig_data_dir
        self.tmp.cleanup()

    def _seed_photos(self):
        _make_photo(self.photos_dir / "IMG_2041.jpg", "2025:03:12 19:04:00")
        _make_photo(self.photos_dir / "birthday_cake.jpg", "2025:03:14 12:00:00")
        _make_photo(self.photos_dir / "IMG_3000.jpg")  # no EXIF date
        (self.photos_dir / "notes.txt").write_text("not a photo",
                                                   encoding="utf-8")


class TestPhotoIndex(_PhotoIndexCase):
    def test_index_photos_reads_exif_dates(self):
        self._seed_photos()
        report = di.index_photos(str(self.photos_dir))
        self.assertIn("3 photo(s)", report)
        status = di.photo_index_status()
        self.assertIn("3 photo(s)", status)
        self.assertIn("3 with a usable date", status)
        self.assertIn("visual captions are not built yet", status)
        # The photo with no EXIF date falls back to its file date
        # (photo_organise's rule) — dated by mtime, and the match
        # reason says so, instead of the photo being dropped.
        found = di.search_photos_by_name("IMG_3000")
        self.assertEqual(len(found["results"]), 1)
        self.assertEqual(found["results"][0]["taken_source"], "mtime")

    def test_index_is_incremental(self):
        self._seed_photos()
        di.index_photos(str(self.photos_dir))
        report = di.index_photos(str(self.photos_dir))
        self.assertIn("3 unchanged", report)

    def test_search_by_month_day_finds_birthday_window(self):
        self._seed_photos()
        di.index_photos(str(self.photos_dir))
        found = di.search_photos_by_month_day(3, 12, window_days=3)
        self.assertTrue(found["available"])
        self.assertEqual(found["checked"], 3)
        self.assertEqual(found["no_exif_date"], 0)
        self.assertEqual(len(found["results"]), 2)
        for photo in found["results"]:
            self.assertTrue(photo["why_it_matched"])
            self.assertIn("EXIF date", photo["why_it_matched"])
            self.assertEqual(photo["caption_status"], "none")

    def test_search_by_name_matches_filename_only(self):
        self._seed_photos()
        di.index_photos(str(self.photos_dir))
        found = di.search_photos_by_name("birthday")
        self.assertEqual(len(found["results"]), 1)
        self.assertEqual(found["results"][0]["name"], "birthday_cake.jpg")
        self.assertIn("filename contains 'birthday'",
                      found["results"][0]["why_it_matched"])

    def test_search_before_indexing_names_how_to_index(self):
        found = di.search_photos_by_month_day(3, 12)
        self.assertFalse(found["available"])
        self.assertIn("no photos are indexed", found["reason"])

    def test_remove_photo_drops_its_row(self):
        self._seed_photos()
        di.index_photos(str(self.photos_dir))
        removed = di.remove_photo(str(self.photos_dir / "IMG_2041.jpg"))
        self.assertEqual(removed, 1)
        found = di.search_photos_by_month_day(3, 12, window_days=3)
        self.assertEqual(len(found["results"]), 1)

    def test_forget_photo_index_drops_everything(self):
        self._seed_photos()
        di.index_photos(str(self.photos_dir))
        dropped = di.forget_photo_index()
        self.assertEqual(dropped, 3)
        found = di.search_photos_by_month_day(3, 12)
        self.assertEqual(found["checked"], 0)

    def test_photo_captions_slot_reserved_but_empty(self):
        self._seed_photos()
        di.index_photos(str(self.photos_dir))
        import sqlite3
        conn = sqlite3.connect(str(di._index_db_path()))
        try:
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertIn("photo_captions", tables)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM photo_captions"
                             ).fetchone()[0], 0)
            cols = {row[1] for row in conn.execute("PRAGMA table_info(photos)")}
            self.assertIn("caption_status", cols)
        finally:
            conn.close()

    def test_no_cloud_call_in_photo_search(self):
        text = Path(di.__file__).read_text(encoding="utf-8")
        self.assertNotIn("urllib", text)
        self.assertNotIn("requests", text)


class TestBirthdayChain(unittest.TestCase):
    PEOPLE = [{"key": "Dad", "value": "Dad — father\nLoves cricket"}]
    FACTS = [{"category": "people", "key": "Dad birthday",
              "value": "Dad's birthday is 12 March"}]

    def _search(self, month, day, window_days=3, limit=10):
        assert (month, day) == (3, 12)
        return {"results": [
            {"kind": "photo", "path": "/photos/IMG_2041.jpg",
             "name": "IMG_2041.jpg",
             "taken_at": datetime.datetime(2025, 3, 12, 19, 4),
             "taken_source": "exif", "location": "",
             "why_it_matched": "EXIF date 12 March 2025 — within 3 day(s) of March 12"}],
            "checked": 3, "roots": ["/photos"], "no_exif_date": 1,
            "available": True, "reason": ""}

    def test_dads_birthday_resolves_person_date_window(self):
        found = fq.find_photo_by_person_date(
            "dad", people=self.PEOPLE, facts=self.FACTS,
            search_fn=self._search)
        self.assertTrue(found["ok"], found)
        self.assertEqual(found["person"], "Dad")
        self.assertEqual(found["birthday"], (3, 12))
        self.assertEqual(len(found["results"]), 1)
        self.assertIn("EXIF date",
                      found["results"][0]["why_it_matched"])

    def test_missing_birthday_is_asked_for_never_inferred(self):
        found = fq.find_photo_by_person_date(
            "dad", people=self.PEOPLE, facts=[],
            search_fn=self._search)
        self.assertFalse(found["ok"])
        self.assertEqual(found["reason"], "no_birthday")
        self.assertIn("don't have Dad's birthday stored", found["ask"])

    def test_unknown_person_is_asked_for(self):
        found = fq.find_photo_by_person_date(
            "zed", people=self.PEOPLE, facts=self.FACTS,
            search_fn=self._search)
        self.assertFalse(found["ok"])
        self.assertEqual(found["reason"], "unknown_person")

    def test_ambiguous_person_is_asked_never_picked(self):
        people = self.PEOPLE + [
            {"key": "Father", "value": "Father — father\nLives abroad"}]
        found = fq.find_photo_by_person_date(
            "dad", people=people, facts=self.FACTS,
            search_fn=self._search)
        self.assertFalse(found["ok"])
        self.assertEqual(found["reason"], "ambiguous")
        self.assertIn("Which one", found["ask"])


class TestPhotoEvidence(unittest.TestCase):
    PEOPLE = TestBirthdayChain.PEOPLE
    FACTS = TestBirthdayChain.FACTS

    def test_photo_question_gets_photo_results(self):
        evidence = fq.collect_photo_evidence(
            "find the photo from dad's birthday",
            people=self.PEOPLE, facts=self.FACTS,
            search_fn=TestBirthdayChain()._search)
        self.assertEqual(len(evidence["photo_results"]), 1)
        self.assertEqual(evidence["photo_note"], "")

    def test_no_match_states_roots_window_and_count(self):
        def empty_search(month, day, window_days=3, limit=10):
            return {"results": [], "checked": 3, "roots": ["/photos"],
                    "no_exif_date": 1, "available": True, "reason": ""}

        evidence = fq.collect_photo_evidence(
            "find the photo from dad's birthday",
            people=self.PEOPLE, facts=self.FACTS,
            search_fn=empty_search)
        self.assertEqual(evidence["photo_results"], [])
        self.assertIn("3 indexed photo(s)", evidence["photo_note"])
        self.assertIn("within 3 days", evidence["photo_note"])
        self.assertIn("widen", evidence["photo_note"])

    def test_whats_in_this_photo_is_honest_about_tier_1(self):
        evidence = fq.collect_photo_evidence("what's in this photo?")
        self.assertIn("can't see what's in a photo yet",
                      evidence["photo_note"])

    def test_non_photo_question_gets_no_photo_leg(self):
        evidence = fq.collect_photo_evidence(
            "find the invoice from last March")
        self.assertEqual(evidence["photo_results"], [])
        self.assertEqual(evidence["photo_note"], "")


class TestPhotoAnswer(_PhotoIndexCase):
    def test_answer_names_photos_with_dates_and_reasons(self):
        self._seed_photos()
        di.index_photos(str(self.photos_dir))
        # The text search is unavailable (no text index) — the
        # photo answer must still win.
        answer = fq.answer_file_question(
            "find the photo from dad's birthday",
            search=lambda q: {"available": False,
                              "reason": "no text index"},
            roots=lambda: [str(self.photos_dir)],
            people=TestBirthdayChain.PEOPLE,
            facts=TestBirthdayChain.FACTS)
        self.assertIn("IMG_2041.jpg", answer)
        self.assertIn("12 March 2025", answer)
        self.assertIn("Why it matched", answer)
        self.assertIn("EXIF date", answer)

    def test_forget_photos_names_the_count_then_drops(self):
        self._seed_photos()
        di.index_photos(str(self.photos_dir))
        ask = fq.forget_photos(confirm=False)
        self.assertIn("3 photo(s)", ask)
        self.assertIn("forget them", ask)
        done = fq.forget_photos(confirm=True)
        self.assertIn("3 photo(s) dropped", done)
        self.assertIn("0 photo(s)", di.photo_index_status())


class TestPhotoTiming(_PhotoIndexCase):
    def test_metadata_search_is_fast(self):
        self._seed_photos()
        start = time.monotonic()
        di.index_photos(str(self.photos_dir))
        index_ms = (time.monotonic() - start) * 1000
        start = time.monotonic()
        found = di.search_photos_by_month_day(3, 12, window_days=3)
        search_ms = (time.monotonic() - start) * 1000
        self.assertEqual(len(found["results"]), 2)
        # MEASURED (this Linux box, headless, 3 photos): the budget
        # is <= 2 s p95 for <= 5,000 photos on the user's PC; this
        # number is Linux headless, never a Windows number.
        self.assertLess(search_ms, 2000.0)
        print("\nMEASURED photo index (3 photos): %.1f ms; metadata "
              "search: %.1f ms (Linux headless, budget <= 2000 ms)"
              % (index_ms, search_ms))


if __name__ == "__main__":
    unittest.main()
