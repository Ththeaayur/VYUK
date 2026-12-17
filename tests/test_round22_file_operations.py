import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from core.desktop import control_files as cf
from core.desktop.control_files import file_control, purge_central_trash
from core.desktop.control_plus_files import zip_control
from core.skills_files2_pdf_files import shred_file, sync_folder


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


class WindowsNameTests(_Base):
    def test_create_file_reserved_and_invalid_names_refused(self):
        for name in ("CON.txt", "aux", "com1.log", "name.", "name ",
                     "a:b.txt", "x" * 300 + ".txt"):
            out = file_control("create_file", str(self.base / name),
                               content="hi")
            self.assertIn("cannot be used", str(out), name)
            self.assertFalse(os.path.lexists(self.base / name), name)

    def test_create_folder_fold_collision_and_reserved_refused(self):
        self.assertIn("Folder ready",
                      str(file_control("create_folder",
                                       str(self.base / "Foo"))))
        out = file_control("create_folder", str(self.base / "foo"))
        self.assertIn("collide", str(out))
        self.assertFalse((self.base / "foo").exists())
        out = file_control("create_folder", str(self.base / "nul"))
        self.assertIn("reserved", str(out))

    def test_copy_to_reserved_destination_refused(self):
        src = self.write("a.txt", "a")
        out = file_control("copy", str(src), str(self.base / "PRN.txt"))
        self.assertIn("reserved", str(out))
        self.assertFalse((self.base / "PRN.txt").exists())

    def test_copy_folder_with_invalid_member_name_refused(self):
        self.write("folder/CON.txt", "con")
        self.write("folder/ok.txt", "ok")
        out = file_control("copy", str(self.base / "folder"),
                           str(self.base / "dest"))
        self.assertIn("names Windows cannot use", str(out))
        self.assertFalse((self.base / "dest").exists())

    def test_non_string_arguments_refused_plainly(self):
        src = self.write("a.txt", "a")
        self.assertIn("destination as text",
                      str(file_control("copy", str(src), 123)))
        self.assertIn("content as text",
                      str(file_control("create_file",
                                       str(self.base / "b.txt"),
                                       content=123)))
        self.assertFalse((self.base / "b.txt").exists())


class VerifyAndCancelTests(_Base):
    def test_copy_verify_failure_removes_wrong_destination(self):
        src = self.write("s.txt", "right content here")
        dest = self.base / "d.txt"
        with mock.patch.object(
                cf.shutil, "copy2",
                lambda s, d: Path(d).write_text("WRONG")):
            out = file_control("copy", str(src), str(dest))
        self.assertIn("wrong destination copy was removed", str(out))
        self.assertFalse(dest.exists())
        self.assertEqual(src.read_text(), "right content here")

    def test_copy_cancelled_before_first_item(self):
        self.write("folder/a.txt", "a")
        self.write("folder/b.txt", "b")

        class Token:
            cancelled = True

        out = file_control("copy", str(self.base / "folder"),
                           str(self.base / "dest"),
                           cancel_token=Token())
        self.assertEqual(out["status"], "cancelled")
        self.assertFalse((self.base / "dest" / "a.txt").exists())

    def test_delete_trash_root_and_ancestor_refused(self):
        self.trash.mkdir(parents=True, exist_ok=True)
        out = file_control("delete", str(self.trash), confirm=True)
        self.assertIn("Refused", str(out))
        self.assertTrue(self.trash.exists())
        out = file_control("delete", str(self.base), confirm=True)
        self.assertIn("Refused", str(out))
        self.assertTrue(self.base.exists())

    def test_purge_rejects_non_finite_and_bool(self):
        for value in (float("nan"), float("inf"), True):
            with self.assertRaises(ValueError):
                purge_central_trash(value)


class ZipTests(_Base):
    def test_zip_onto_existing_file_rescues_victim(self):
        src = self.write("a.txt", "hello")
        victim = self.write("important.txt", "PRECIOUS")
        out = zip_control("zip", str(src), str(victim))
        self.assertIn("previous file", out)
        self.assertTrue(zipfile.is_zipfile(victim))
        rescued = [p for p in self.trash.iterdir()
                   if p.name.startswith("important_")]
        self.assertEqual(len(rescued), 1)
        self.assertEqual(rescued[0].read_text(), "PRECIOUS")

    def test_zip_folder_links_not_followed_empty_dir_kept(self):
        self.write("folder/real.txt", "real")
        outside = self.write("outside.txt", "OUTSIDE")
        os.symlink(outside, self.base / "folder" / "linkfile.txt")
        (self.base / "folder" / "emptydir").mkdir()
        os.symlink(self.base / "nope", self.base / "folder" / "broken.txt")
        dest = self.base / "out.zip"
        out = zip_control("zip", str(self.base / "folder"), str(dest))
        self.assertIn("not followed", out)
        with zipfile.ZipFile(dest) as zf:
            names = zf.namelist()
            blob = b"".join(zf.read(n) for n in names
                            if not n.endswith("/"))
        self.assertIn("folder/emptydir/", names)
        self.assertNotIn(b"OUTSIDE", blob)

    def test_zip_cancelled_writes_nothing(self):
        self.write("folder/a.txt", "a")
        victim = self.write("keep.zip", "KEEP")

        class Token:
            cancelled = True

        out = zip_control("zip", str(self.base / "folder"),
                          str(victim), cancel_token=Token())
        self.assertEqual(out["status"], "cancelled")
        self.assertEqual(victim.read_text(), "KEEP")

    def test_unzip_duplicate_reserved_trailing_members_refused(self):
        arc = self.base / "dup.zip"
        with zipfile.ZipFile(arc, "w") as zf:
            zf.writestr("x.txt", "first")
            zf.writestr("x.txt", "second")
            zf.writestr("CON.txt", "con")
            zf.writestr("trail. ", "trail")
            zf.writestr("Case.txt", "upper")
            zf.writestr("case.txt", "lower")
        out = zip_control("unzip", str(arc), str(self.base / "unz"))
        self.assertIn("Nothing was extracted", out)
        self.assertFalse((self.base / "unz").exists())

    def test_unzip_backslash_and_symlink_members_refused(self):
        arc = self.base / "evil.zip"
        with zipfile.ZipFile(arc, "w") as zf:
            zf.writestr("..\\evil.txt", "evil")
            info = zipfile.ZipInfo("link.txt")
            info.external_attr = 0o120777 << 16
            zf.writestr(info, "/etc/passwd")
        out = zip_control("unzip", str(arc), str(self.base / "unz"))
        self.assertIn("Nothing was extracted", out)
        self.assertFalse((self.base / "unz").exists())

    def test_unzip_overwrite_rescues_victim(self):
        arc = self.base / "a.zip"
        with zipfile.ZipFile(arc, "w") as zf:
            zf.writestr("x.txt", "new")
        dest = self.base / "unz"
        dest.mkdir()
        (dest / "x.txt").write_text("OLD ONLY COPY")
        out = zip_control("unzip", str(arc), str(dest))
        self.assertIn("central trash", out)
        self.assertEqual((dest / "x.txt").read_text(), "new")
        rescued = [p for p in self.trash.iterdir()
                   if p.name.startswith("x_")]
        self.assertEqual(len(rescued), 1)
        self.assertEqual(rescued[0].read_text(), "OLD ONLY COPY")

    def test_list_zip_names_duplicate_members(self):
        arc = self.base / "dup.zip"
        with zipfile.ZipFile(arc, "w") as zf:
            zf.writestr("x.txt", "first")
            zf.writestr("X.txt", "second")
        out = zip_control("list_zip", str(arc))
        self.assertIn("repeat or collide", out)


class SyncAndShredTests(_Base):
    def test_sync_mirror_delete_rescues_extra(self):
        self.write("src/keep.txt", "k")
        self.write("dst/extra.txt", "EXTRA ONLY COPY")
        out = sync_folder(str(self.base / "src"),
                          str(self.base / "dst"), mirror_delete=True)
        self.assertIn("central trash", str(out))
        self.assertFalse((self.base / "dst" / "extra.txt").exists())
        rescued = [p for p in self.trash.iterdir()
                   if p.name.startswith("extra_")]
        self.assertEqual(len(rescued), 1)
        self.assertEqual(rescued[0].read_text(), "EXTRA ONLY COPY")

    def test_sync_mirror_dry_run_names_trash_and_changes_nothing(self):
        self.write("src/keep.txt", "k")
        extra = self.write("dst/extra.txt", "EXTRA")
        out = sync_folder(str(self.base / "src"),
                          str(self.base / "dst"), mirror_delete=True,
                          dry_run=True)
        self.assertIn("would be moved to the central trash", str(out))
        self.assertTrue(extra.exists())

    def test_shred_bool_and_fractional_passes_refused(self):
        for passes in (True, 1.5):
            target = self.write(f"s{passes}.txt", "secret")
            out = shred_file(str(target), passes=passes)
            self.assertIn("whole number", str(out))
            self.assertTrue(target.exists())


if __name__ == "__main__":
    unittest.main()
