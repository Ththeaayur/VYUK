"""Tier 7 Group A — regression tests for A-H2.

sync_folder with mirror_delete=true used to delete live destination
files once the source passed the 5,000-file cap: files past the cap
were never inventoried, so their destination copies were classed as
"extras" and unlinked. The fix skips the delete pass entirely when
the source cap is hit (dry run included) and says the extras list is
incomplete.

The tests patch _SYNC_MAX_FILES small so the cap is reachable with a
handful of files instead of 5,001.
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import skills_files2_pdf_files as s2


def _message(result) -> str:
    return getattr(result, "message", str(result))


class TestSyncFolderCapMirrorDelete(unittest.TestCase):
    def _setup_tree(self, tmp, n_src=7):
        src = Path(tmp) / "src"
        dst = Path(tmp) / "dst"
        src.mkdir()
        dst.mkdir()
        for i in range(n_src):
            (src / f"file_{i:02d}.txt").write_text(f"contents {i}")
            # Destination already holds a copy of every source file.
            (dst / f"file_{i:02d}.txt").write_text(f"contents {i}")
        # One genuine extra: in the destination, not in the source.
        (dst / "stale.txt").write_text("gone from source")
        return src, dst

    def test_mirror_delete_skipped_when_source_cap_hit(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = self._setup_tree(tmp)
            with mock.patch.object(s2, "_SYNC_MAX_FILES", 5):
                result = s2.sync_folder(str(src), str(dst),
                                        mirror_delete=True)
            message = _message(result)
            self.assertIn("Mirror delete SKIPPED", message)
            self.assertIn("incomplete", message)
            # Nothing past the cap was deleted, and neither was the
            # genuine extra: with an incomplete inventory no delete
            # is safe to run at all.
            for name in ("file_05.txt", "file_06.txt", "stale.txt"):
                self.assertTrue((dst / name).exists(),
                                f"{name} was deleted from the destination")
            self.assertNotIn("removed 3 destination file(s)", message)

    def test_mirror_delete_dry_run_skipped_when_source_cap_hit(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = self._setup_tree(tmp)
            with mock.patch.object(s2, "_SYNC_MAX_FILES", 5):
                result = s2.sync_folder(str(src), str(dst),
                                        mirror_delete=True, dry_run=True)
            message = _message(result)
            self.assertIn("Mirror delete SKIPPED", message)
            self.assertNotIn("would remove", message)
            for name in ("file_05.txt", "file_06.txt", "stale.txt"):
                self.assertTrue((dst / name).exists())

    def test_mirror_delete_still_works_under_the_cap(self):
        # Control: with the inventory complete, mirror delete
        # removes exactly the genuine extra and nothing else.
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = self._setup_tree(tmp)
            result = s2.sync_folder(str(src), str(dst),
                                    mirror_delete=True)
            message = _message(result)
            self.assertNotIn("SKIPPED", message)
            self.assertIn("removed 1 destination file(s)", message)
            self.assertFalse((dst / "stale.txt").exists())
            for i in range(7):
                self.assertTrue((dst / f"file_{i:02d}.txt").exists())


if __name__ == "__main__":
    unittest.main()
