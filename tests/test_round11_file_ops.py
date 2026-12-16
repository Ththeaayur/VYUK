import os
import shutil
import tempfile
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

from core.desktop import control_files as cf
from core.desktop.control_files import file_control
from core.skills_files2_helpers import _non_clobbering
from core.skills_files2_pdf_files import shred_file, sync_folder
from core.skills_media_files import batch_rename


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.trash = self.base / "trash"
        patcher = mock.patch.dict(
            os.environ, {"VYUK_TRASH_DIR": str(self.trash)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, rel, text="data"):
        path = self.base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path


class ContainmentTests(_Base):
    def test_move_folder_into_itself_refused_files_intact(self):
        src = self.base / "a"
        self.write("a/f.txt", "keep")
        out = file_control("move", str(src), str(src / "sub"))
        self.assertIn("inside it", str(out))
        self.assertEqual((src / "f.txt").read_text(), "keep")

    def test_copy_folder_onto_itself_overwrite_refused(self):
        src = self.base / "b"
        self.write("b/f.txt", "keep")
        out = file_control("copy", str(src), str(src), overwrite=True)
        self.assertIn("same folder", str(out))
        self.assertEqual((src / "f.txt").read_text(), "keep")

    def test_copy_file_onto_hardlink_alias_refused(self):
        src = self.write("c.txt", "precious")
        alias = self.base / "alias.txt"
        os.link(src, alias)
        out = file_control("copy", str(src), str(alias), overwrite=True)
        self.assertIn("same file", str(out))
        self.assertEqual(src.read_text(), "precious")

    def test_copy_file_onto_existing_folder_refused_no_stray(self):
        src = self.write("g.txt", "g")
        dest = self.base / "gdir"
        dest.mkdir()
        out = file_control("copy", str(src), str(dest), overwrite=True)
        self.assertIn("existing folder", str(out))
        self.assertEqual(list(dest.iterdir()), [])

    def test_move_empty_folder_onto_file_is_failed_outcome(self):
        src = self.base / "empty"
        src.mkdir()
        dest = self.write("afile.txt", "x")
        out = file_control("move", str(src), str(dest))
        self.assertFalse(out.verified)
        self.assertTrue(src.is_dir())

    def test_destination_parent_is_file_refused_before_touching(self):
        src = self.base / "tree"
        self.write("tree/1.txt", "one")
        blocker = self.write("blocker.txt", "x")
        out = file_control("copy", str(src), str(blocker / "tree"))
        self.assertIn("blocked", str(out))
        self.assertFalse((blocker / "tree").exists())


class SymlinkTests(_Base):
    def test_move_folder_preserves_links_and_empty_dirs(self):
        outside = self.base / "outside"
        self.write("outside/secret.txt", "secret")
        src = self.base / "d"
        self.write("d/real.txt", "real")
        os.symlink(outside, src / "linkdir")
        os.symlink(outside / "secret.txt", src / "linkfile.txt")
        (src / "empty_sub").mkdir()
        dest = self.base / "d-dest"
        out = file_control("move", str(src), str(dest))
        self.assertTrue(out.verified, str(out))
        self.assertTrue((dest / "linkdir").is_symlink())
        self.assertTrue((dest / "linkfile.txt").is_symlink())
        self.assertTrue((dest / "empty_sub").is_dir())
        self.assertEqual((outside / "secret.txt").read_text(), "secret")
        self.assertFalse(os.path.lexists(src))

    def test_copy_folder_copies_link_not_target_content(self):
        outside = self.write("outside.txt", "secret")
        src = self.base / "e"
        src.mkdir()
        os.symlink(outside, src / "link.txt")
        dest = self.base / "e-dest"
        out = file_control("copy", str(src), str(dest))
        self.assertTrue(out.verified, str(out))
        self.assertTrue((dest / "link.txt").is_symlink())
        self.assertEqual(os.readlink(dest / "link.txt"), str(outside))

    def test_delete_broken_link_and_restore_it(self):
        link = self.base / "broken.txt"
        os.symlink(self.base / "nope.txt", link)
        out = file_control("delete", str(link), confirm=True)
        self.assertTrue(out.verified, str(out))
        self.assertFalse(os.path.lexists(link))
        out = file_control("restore", str(link))
        self.assertTrue(out.verified, str(out))
        self.assertTrue(link.is_symlink())

    def test_create_file_at_broken_link_never_writes_target(self):
        target = self.base / "victim.txt"
        link = self.base / "broken.txt"
        os.symlink(target, link)
        out = file_control("create_file", str(link), content="pwned")
        self.assertFalse(out.verified)
        self.assertFalse(target.exists())

    def test_copy_onto_broken_link_destination_is_collision(self):
        src = self.write("src.txt", "new")
        target = self.base / "victim.txt"
        link = self.base / "dest.txt"
        os.symlink(target, link)
        out = file_control("copy", str(src), str(link))
        self.assertIn("Refused", str(out))
        self.assertFalse(target.exists())
        out = file_control("copy", str(src), str(link), overwrite=True)
        self.assertTrue(out.verified, str(out))
        self.assertFalse(link.is_symlink())
        self.assertEqual(link.read_text(), "new")
        self.assertFalse(target.exists())

    def test_info_and_list_name_broken_link(self):
        link = self.base / "broken.txt"
        os.symlink(self.base / "nope.txt", link)
        self.assertIn("Type: link", str(file_control("info", str(link))))
        self.assertIn("broken link", str(file_control("list", str(link))))

    def test_shred_refuses_link_and_hardlink(self):
        target = self.write("real.txt", "secret")
        link = self.base / "link.txt"
        os.symlink(target, link)
        out = shred_file(str(link))
        self.assertIn("is a link", str(out))
        self.assertEqual(target.read_text(), "secret")
        alias = self.base / "alias.txt"
        os.link(target, alias)
        out = shred_file(str(target))
        self.assertIn("hard links", str(out))
        self.assertEqual(alias.read_text(), "secret")


class CaseAndUnicodeTests(_Base):
    def test_case_only_rename_file_and_folder(self):
        src = self.write("Case.txt", "case")
        out = file_control("rename", str(src), str(self.base / "case.txt"))
        self.assertTrue(out.verified, str(out))
        self.assertEqual((self.base / "case.txt").read_text(), "case")
        self.assertFalse(os.path.lexists(src))
        folder = self.base / "Dir"
        self.write("Dir/F.txt", "x")
        out = file_control("rename", str(folder), str(self.base / "dir"))
        self.assertTrue(out.verified, str(out))
        self.assertTrue((self.base / "dir" / "F.txt").exists())

    def test_case_only_rename_windows_shape_same_file(self):
        src = self.write("Case.txt", "case")
        dest = self.base / "case.txt"
        os.link(src, dest)
        out = file_control("rename", str(src), str(dest))
        self.assertTrue(out.verified, str(out))
        self.assertEqual(dest.read_text(), "case")
        self.assertFalse(os.path.lexists(src))

    def test_copy_onto_case_variant_is_collision_then_rescue(self):
        src = self.write("incoming.txt", "new")
        dest_dir = self.base / "uni"
        dest_dir.mkdir()
        existing = dest_dir / "Report.txt"
        existing.write_text("old")
        dest = dest_dir / "report.txt"
        out = file_control("copy", str(src), str(dest))
        self.assertIn("Refused", str(out))
        self.assertEqual(existing.read_text(), "old")
        out = file_control("copy", str(src), str(dest), overwrite=True)
        self.assertTrue(out.verified, str(out))
        self.assertEqual(dest.read_text(), "new")
        self.assertFalse(os.path.lexists(existing))

    def test_copy_onto_normalization_variant_is_collision(self):
        nfc = unicodedata.normalize("NFC", "café.txt")
        nfd = unicodedata.normalize("NFD", "café.txt")
        dest_dir = self.base / "uni"
        dest_dir.mkdir()
        (dest_dir / nfc).write_text("old")
        src = self.write("incoming.txt", "new")
        out = file_control("copy", str(src), str(dest_dir / nfd))
        self.assertIn("Refused", str(out))
        self.assertEqual((dest_dir / nfc).read_text(), "old")

    def test_create_file_case_variant_refused(self):
        self.write("Report.txt", "old")
        out = file_control(
            "create_file", str(self.base / "report.txt"), content="new")
        self.assertFalse(out.verified)
        self.assertIn("case or accents", str(out))

    def test_batch_rename_folded_targets_collide(self):
        self.write("batch/a_x.txt", "1")
        self.write("batch/A_y.txt", "2")
        out = batch_rename(str(self.base / "batch"), "_", "Z",
                           confirm=True)
        self.assertIn("Renamed 2", str(out))
        self.write("batch2/one.txt", "1")
        self.write("batch2/ONE.md", "2")
        out = batch_rename(str(self.base / "batch2"), "one", "two",
                           confirm=False)
        self.assertIn("blocked", str(out))


class PartialFailureTests(_Base):
    def test_partial_copy_removes_partial_and_names_failure(self):
        src = self.base / "h"
        self.write("h/1.txt", "one")
        self.write("h/2.txt", "two")
        dest = self.base / "h-dest"
        real_copy2 = shutil.copy2
        calls = []

        def flaky(s, d, *args, **kwargs):
            calls.append(str(s))
            if len(calls) == 2:
                Path(d).write_bytes(b"part")
                raise OSError(28, "No space left on device")
            return real_copy2(s, d, *args, **kwargs)

        with mock.patch.object(cf.shutil, "copy2", flaky):
            out = file_control("copy", str(src), str(dest))
        self.assertFalse(out.verified)
        self.assertIn("FAILED 1", str(out))
        self.assertIn("partial destination was removed", str(out))
        remaining = sorted(p.name for p in dest.iterdir())
        self.assertEqual(len(remaining), 1)

    def test_cross_volume_move_source_locked_both_copies_named(self):
        src = self.write("locked.txt", "data")
        dest = self.base / "moved.txt"
        real_copy2 = shutil.copy2

        def move_then_fail(s, d):
            real_copy2(s, d)
            raise PermissionError(32, "file in use")

        real_unlink = Path.unlink

        def locked_unlink(self, missing_ok=False):
            if self.name == "locked.txt":
                raise PermissionError(32, "file in use")
            return real_unlink(self, missing_ok=missing_ok)

        with mock.patch.object(cf.shutil, "move", move_then_fail), \
                mock.patch.object(Path, "unlink", locked_unlink):
            out = file_control("move", str(src), str(dest))
        self.assertFalse(out.verified)
        self.assertIn("both copies exist", str(out))
        self.assertNotIn("Nothing was transferred", str(out))
        self.assertEqual(dest.read_text(), "data")
        self.assertEqual(src.read_text(), "data")

    def test_cross_volume_move_readonly_source_completed(self):
        src = self.write("ro.txt", "data")
        src.chmod(0o444)
        self.addCleanup(lambda: src.exists() and src.chmod(0o644))
        dest = self.base / "moved.txt"
        real_copy2 = shutil.copy2

        def move_then_fail(s, d):
            real_copy2(s, d)
            raise PermissionError(5, "read-only")

        with mock.patch.object(cf.shutil, "move", move_then_fail):
            out = file_control("move", str(src), str(dest))
        self.assertTrue(out.verified, str(out))
        self.assertEqual(dest.read_text(), "data")
        self.assertFalse(os.path.lexists(src))

    def test_locked_destination_rescue_failure_victim_intact(self):
        src = self.base / "tree"
        self.write("tree/a.txt", "new-a")
        self.write("tree/b.txt", "new-b")
        dest = self.base / "dest"
        self.write("dest/a.txt", "old-a")
        self.write("dest/b.txt", "old-b")
        real_rescue = cf._rescue_overwrite_victim

        def flaky_rescue(victim):
            if victim.name == "a.txt":
                raise PermissionError(32, "file in use")
            return real_rescue(victim)

        with mock.patch.object(
                cf, "_rescue_overwrite_victim", flaky_rescue):
            out = file_control("copy", str(src), str(dest),
                               overwrite=True)
        self.assertFalse(out.verified)
        self.assertIn("a.txt", str(out))
        self.assertEqual((dest / "a.txt").read_text(), "old-a")
        self.assertEqual((dest / "b.txt").read_text(), "new-b")

    def test_every_failed_item_named_not_truncated(self):
        src = self.base / "tree"
        for i in range(8):
            self.write(f"tree/file{i}.txt", "x")
        dest = self.base / "dest"

        def always_fail(s, d, *args, **kwargs):
            raise PermissionError(32, "file in use")

        with mock.patch.object(cf.shutil, "copy2", always_fail):
            out = file_control("copy", str(src), str(dest))
        for i in range(8):
            self.assertIn(f"file{i}.txt", str(out))
        self.assertIn("Nothing was transferred", str(out))


class LongPathTests(_Base):
    def test_extended_path_helper_windows_shapes(self):
        long_drive = "C:\\Users\\a\\" + "x" * 260 + "\\f.txt"
        self.assertEqual(
            str(cf._extended_path(long_drive, windows=True)),
            "\\\\?\\" + long_drive)
        long_unc = "\\\\server\\share\\" + "x" * 260 + "\\f.txt"
        self.assertTrue(str(cf._extended_path(
            long_unc, windows=True)).startswith("\\\\?\\UNC\\server"))
        self.assertEqual(
            str(cf._extended_path(long_drive, windows=False)),
            long_drive)
        self.assertEqual(
            str(cf._extended_path("C:\\short.txt", windows=True)),
            "C:\\short.txt")

    def test_manifest_declares_long_path_aware(self):
        manifest = Path(__file__).resolve().parent.parent / \
            "installer" / "vyuk.exe.manifest"
        self.assertIn("longPathAware", manifest.read_text(
            encoding="utf-8"))

    def test_delete_very_long_name_trashes_and_restores(self):
        name = "x" * 250 + ".txt"
        src = self.write(name, "long")
        out = file_control("delete", str(src), confirm=True)
        self.assertTrue(out.verified, str(out))
        self.assertFalse(os.path.lexists(src))
        out = file_control("restore", str(src))
        self.assertTrue(out.verified, str(out))
        self.assertEqual(src.read_text(), "long")

    def test_deep_nested_move(self):
        rel = "/".join(f"level{i:02d}" for i in range(20))
        src = self.base / rel
        self.write(f"{rel}/deep.txt", "deep")
        dest = self.base / "moved-deep"
        out = file_control("move", str(src), str(dest))
        self.assertTrue(out.verified, str(out))
        self.assertEqual((dest / "deep.txt").read_text(), "deep")


class SyncTests(_Base):
    def test_sync_dest_folder_in_way_no_stray_copy(self):
        src = self.base / "src"
        self.write("src/a.txt", "new")
        dest = self.base / "dest"
        (dest / "a.txt").mkdir(parents=True)
        out = sync_folder(str(src), str(dest))
        self.assertFalse(out.verified)
        self.assertIn("a folder already exists", str(out))
        self.assertEqual(list((dest / "a.txt").iterdir()), [])

    def test_sync_never_writes_through_destination_link(self):
        src = self.base / "src"
        self.write("src/sub/a.txt", "new")
        outside = self.base / "outside"
        outside.mkdir()
        dest = self.base / "dest"
        dest.mkdir()
        os.symlink(outside, dest / "sub")
        out = sync_folder(str(src), str(dest))
        self.assertFalse(out.verified)
        self.assertIn("link pointing outside", str(out))
        self.assertEqual(list(outside.iterdir()), [])

    def test_sync_folded_source_names_none_copied(self):
        src = self.base / "src"
        self.write("src/Report.txt", "one")
        self.write("src/report.txt", "two")
        dest = self.base / "dest"
        out = sync_folder(str(src), str(dest))
        self.assertFalse(out.verified)
        self.assertIn("name collision", str(out))
        self.assertEqual(list(dest.iterdir()), [])

    def test_sync_empty_dirs_created_and_partial_cleaned(self):
        src = self.base / "src"
        (src / "empty").mkdir(parents=True)
        self.write("src/a.txt", "new")
        dest = self.base / "dest"
        out = sync_folder(str(src), str(dest))
        self.assertTrue(out.verified, str(out))
        self.assertTrue((dest / "empty").is_dir())
        self.assertIn("empty folder", str(out))

    def test_sync_partial_copy_removed_victim_rescued(self):
        src = self.base / "src"
        self.write("src/a.txt", "new-content")
        dest = self.base / "dest"
        self.write("dest/a.txt", "old")
        import core.skills_files2_pdf_files as pdf

        def flaky(s, d, *args, **kwargs):
            Path(d).write_bytes(b"part")
            raise OSError(28, "No space left on device")

        with mock.patch.object(pdf.shutil, "copy2", flaky):
            out = sync_folder(str(src), str(dest))
        self.assertFalse(out.verified)
        self.assertFalse(os.path.lexists(dest / "a.txt"))


class BatchRenameTests(_Base):
    def test_chain_rename_runs_in_safe_order(self):
        folder = self.base / "batch"
        self.write("batch/x1.txt", "first")
        self.write("batch/xx1.txt", "second")
        out = batch_rename(str(folder), "x1", "xx1", confirm=True)
        self.assertIn("Renamed 2", str(out))
        self.assertEqual((folder / "xx1.txt").read_text(), "first")
        self.assertEqual((folder / "xxx1.txt").read_text(), "second")

    def test_invalid_windows_names_blocked_in_preview(self):
        folder = self.base / "batch"
        self.write("batch/a.txt", "1")
        out = batch_rename(str(folder), "a", "CON", confirm=True)
        self.assertIn("reserved Windows", str(out))
        self.assertTrue((folder / "a.txt").exists())
        self.write("batch/b", "2")
        out = batch_rename(str(folder), "b", "c ", confirm=True)
        self.assertIn("space or dot", str(out))
        self.assertTrue((folder / "b").exists())

    def test_case_only_batch_rename(self):
        folder = self.base / "batch"
        self.write("batch/Report.txt", "data")
        out = batch_rename(str(folder), "R", "r", confirm=True)
        self.assertIn("Renamed 1", str(out))
        self.assertEqual((folder / "report.txt").read_text(), "data")


class NonClobberingTests(_Base):
    def test_broken_link_and_fold_variant_are_taken(self):
        dest = self.base / "out.txt"
        os.symlink(self.base / "nope.txt", dest)
        claimed = set()
        picked = _non_clobbering(dest, claimed=claimed)
        self.assertEqual(picked.name, "out (2).txt")
        variant = self.write("Report.txt", "old")
        picked = _non_clobbering(
            self.base / "report.txt", claimed=set())
        self.assertEqual(picked.name, "report (2).txt")
        self.assertTrue(variant.exists())

    def test_local_claims_do_not_burn_process_names(self):
        dest = self.base / "fresh.txt"
        first = _non_clobbering(dest, claimed=set())
        second = _non_clobbering(dest, claimed=set())
        self.assertEqual(first, second)


class OrganiseTests(_Base):
    def _photo(self, rel):
        from PIL import Image
        path = self.base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (4, 4), (10, 20, 30)).save(path)
        return path

    def test_same_name_photos_never_overwrite_and_preview_stable(self):
        from core.photo_organise import organise_photos
        self._photo("src/one/IMG.jpg")
        self._photo("src/two/IMG.jpg")
        dest = self.base / "dest"
        preview = organise_photos(str(self.base / "src"), str(dest),
                                  dry_run=True)
        out = organise_photos(str(self.base / "src"), str(dest),
                              dry_run=False)
        self.assertIn("Moved 2", str(out))
        moved = sorted(p.name for p in dest.rglob("*.jpg"))
        self.assertEqual(len(moved), 2)
        self.assertEqual(len(set(moved)), 2)
        self.assertIn("IMG.jpg", preview)

    def test_linked_photo_skipped_not_followed(self):
        from core.photo_organise import organise_photos
        real = self._photo("outside/IMG.jpg")
        src = self.base / "src"
        src.mkdir()
        os.symlink(real, src / "IMG.jpg")
        dest = self.base / "dest"
        out = organise_photos(str(src), str(dest), dry_run=False)
        self.assertIn("linked image", str(out))
        self.assertTrue(real.exists())
        self.assertTrue((src / "IMG.jpg").is_symlink())


if __name__ == "__main__":
    unittest.main()
