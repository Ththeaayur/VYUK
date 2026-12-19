import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core import disk_index as di
from core import document_memory as dm
from core.desktop import folder_watch as fw


class IndexFreshnessTests(unittest.TestCase):
    def setUp(self):
        if not di.fts5_available():
            self.skipTest("SQLite FTS5 is unavailable")
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.data = self.tmp / "data"
        self.data.mkdir()
        di.set_data_dir(str(self.data))
        self.addCleanup(di.set_data_dir, None)
        self.kdb = str(self.tmp / "knowledge.db")
        self.root = self.tmp / "docs"
        self.root.mkdir()
        from core.funnel import toolbox_embeddings
        patcher = mock.patch.object(
            toolbox_embeddings, "request_embedding_model_download",
            return_value={"started": False})
        patcher.start()
        self.addCleanup(patcher.stop)

    def index(self, folders=""):
        return di.index_files(folders, knowledge_db_path=self.kdb)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_overlapping_roots_index_and_refresh(self):
        self.write("sub/a.txt", "alpha overlapping root " * 5)
        result = self.index(f"{self.root},{self.root / 'sub'}")
        self.assertIn("Indexed 1 file(s), 1 new", result)
        refresh = self.index()
        self.assertIn("1 unchanged", refresh)
        self.assertIn("holds 1 file(s)", refresh)

    def test_alias_root_does_not_duplicate(self):
        self.write("a.txt", "zebra alias root " * 5)
        link = self.tmp / "docs_link"
        link.symlink_to(self.root, target_is_directory=True)
        self.index(str(self.root))
        result = self.index(str(link))
        self.assertIn("holds 1 file(s) across 1 folder(s)", result)
        found = di.search_indexed_files("zebra")
        self.assertIn("Found 1 indexed file(s)", found)
        self.assertTrue(di.remove_root(str(link)))
        self.assertEqual(di._load_roots(), [])
        self.assertIn("Nothing is indexed yet",
                      di.search_indexed_files("zebra"))

    def test_unreadable_file_keeps_previous_entry(self):
        path = self.write("a.txt", "alpha locked file " * 5)
        self.index(str(self.root))
        path.write_text("alpha changed content " * 5,
                        encoding="utf-8")
        with mock.patch.object(
                di, "_readable_text_reason",
                return_value=(None, "unreadable")):
            result = self.index()
        self.assertIn("1 unreadable right now", result)
        self.assertIn("holds 1 file(s)", result)
        self.assertNotIn("removed (no longer on disk)", result)
        found = di.search_indexed_files("locked")
        self.assertIn("Found 1 indexed file(s)", found)
        passages = dm.get_document_passages(str(path),
                                             db_path=self.kdb)
        self.assertEqual(passages["count"], 1)

    def test_binary_transition_still_removes_entry(self):
        path = self.write("a.txt", "alpha soon binary " * 5)
        self.index(str(self.root))
        path.write_bytes(b"\x00\x01\x02" + b"x" * 100)
        result = self.index()
        self.assertIn("1 removed (no longer on disk)", result)
        self.assertIn("holds 0 file(s)", result)

    def test_same_mtime_size_swap_is_reindexed(self):
        path = self.write("a.txt", "uniqueone " + "x" * 100)
        self.index(str(self.root))
        stat = path.stat()
        replacement = self.write("tmp.txt", "uniquetwo " + "x" * 100)
        os.utime(replacement, (stat.st_atime, stat.st_mtime))
        os.replace(replacement, path)
        result = self.index()
        self.assertIn("1 updated", result)
        self.assertIn("Found 1 indexed file(s)",
                      di.search_indexed_files("uniquetwo"))
        self.assertIn("No indexed file mentions 'uniqueone'",
                      di.search_indexed_files("uniqueone"))
        passages = dm.get_document_passages(str(path),
                                             db_path=self.kdb)
        self.assertIn("uniquetwo",
                      passages["passages"][0]["passage"])

    def test_in_place_same_mtime_size_swap_is_reindexed(self):
        path = self.write("a.txt", "uniqueone " + "x" * 100)
        self.index(str(self.root))
        stat = path.stat()
        path.write_text("uniquetwo " + "x" * 100, encoding="utf-8")
        os.utime(path, (stat.st_atime, stat.st_mtime))
        result = self.index()
        self.assertIn("1 updated", result)
        self.assertIn("Found 1 indexed file(s)",
                      di.search_indexed_files("uniquetwo"))

    def test_file_changing_during_read_keeps_previous_entry(self):
        path = self.write("a.txt", "alpha stable version " * 5)
        self.index(str(self.root))
        path.write_text("alpha newer version " * 5,
                        encoding="utf-8")
        calls = {"n": 0}
        real = di._readable_text_reason

        def mutating(p):
            calls["n"] += 1
            text, reason = real(p)
            with open(p, "a", encoding="utf-8") as handle:
                handle.write("more")
            return text, reason

        with mock.patch.object(di, "_readable_text_reason",
                               side_effect=mutating):
            result = self.index()
        self.assertIn("1 still changing", result)
        self.assertIn("holds 1 file(s)", result)
        self.assertIn("Found 1 indexed file(s)",
                      di.search_indexed_files("stable"))

    def test_readable_text_reasons_and_bound(self):
        path = self.write("a.txt", "hello world")
        self.assertEqual(di._readable_text_reason(path),
                         ("hello world", ""))
        self.assertEqual(
            di._readable_text_reason(self.root / "gone.txt")[1],
            "vanished")
        binary = self.root / "b.txt"
        binary.write_bytes(b"a\x00b")
        self.assertEqual(di._readable_text_reason(binary)[1],
                         "binary")
        with mock.patch.object(di, "_INDEX_SIZE_CAP", 4):
            self.assertEqual(di._readable_text_reason(path)[1],
                             "too_large")
        with mock.patch("builtins.open",
                        side_effect=PermissionError("locked")):
            self.assertEqual(di._readable_text_reason(path)[1],
                             "unreadable")

    def test_depth_pruning_is_disclosed(self):
        deep = self.root
        for i in range(30):
            deep = deep / f"d{i}"
            deep.mkdir()
        (deep / "deep.txt").write_text("deepterm " * 5)
        result = self.index(str(self.root))
        self.assertIn("deeper than 25 levels were not indexed",
                      result)

    def test_linked_folder_loop_is_pruned_and_disclosed(self):
        self.write("real/a.txt", "alpha real folder " * 5)
        self.write("loopdir/b.txt", "beta loop folder " * 5)
        base_stat = self.root.stat()
        real_stat = Path.stat

        def fake_stat(self_path, *args, **kwargs):
            if self_path.name == "loopdir":
                return base_stat
            return real_stat(self_path, *args, **kwargs)

        with mock.patch.object(Path, "stat", fake_stat):
            result = self.index(str(self.root))
        self.assertIn("1 linked folder(s) skipped", result)
        self.assertIn("Found 1 indexed file(s)",
                      di.search_indexed_files("alpha"))

    def test_rename_and_delete_propagate(self):
        path = self.write("old.txt", "gamma rename me " * 5)
        self.index(str(self.root))
        path.rename(self.root / "new.txt")
        result = self.index()
        self.assertIn("1 new", result)
        self.assertIn("1 removed", result)
        found = di.search_indexed_files("gamma")
        self.assertIn("new.txt", found)
        self.assertNotIn("old.txt", found)
        (self.root / "new.txt").unlink()
        self.assertIn("every hit checked is a file that no "
                      "longer exists",
                      di.search_indexed_files("gamma"))
        self.index()
        self.assertIn("Nothing is indexed yet",
                      di.search_indexed_files("gamma"))

    def test_churn_storm_refresh_counts(self):
        for i in range(300):
            self.write(f"f{i:03d}.txt", f"stormterm file {i} " * 3)
        self.index(str(self.root))
        for i in range(100):
            (self.root / f"f{i:03d}.txt").unlink()
        for i in range(100, 150):
            self.write(f"f{i:03d}.txt", "stormterm changed " * 3)
        for i in range(300, 350):
            self.write(f"f{i:03d}.txt", "stormterm fresh " * 3)
        result = self.index()
        self.assertIn("holds 250 file(s)", result)
        self.assertIn("100 removed", result)
        self.assertIn("50 new", result)
        self.assertIn("50 updated", result)

    def test_search_scans_past_many_dead_hits(self):
        live = self.write("live.txt", "commonterm live file")
        conn = di._connect()
        try:
            di._ensure_schema(conn)
            now = time.time()
            rows = []
            for i in range(1500):
                rows.append((f"{self.root}/dead{i:04d}.txt",
                             f"dead{i:04d}.txt",
                             "commonterm " + "dead " * 40,
                             now, 200, now))
            rows.append((str(live), "live.txt",
                         "commonterm live file", now,
                         live.stat().st_size, now))
            conn.executemany(
                "INSERT INTO files (path, name, content, mtime, "
                "size, indexed_at) VALUES (?, ?, ?, ?, ?, ?)", rows)
            conn.execute(
                "INSERT INTO files_fts (rowid, name, content) "
                "SELECT id, name, content FROM files")
            conn.commit()
        finally:
            conn.close()
        found = di.search_indexed_files("commonterm", limit=5)
        self.assertIn("live.txt", found)
        self.assertIn("1500 indexed hit(s) were files that no "
                      "longer exist", found)

    def test_search_discloses_index_age(self):
        self.write("a.txt", "alpha aged index " * 5)
        self.index(str(self.root))
        conn = di._connect()
        try:
            conn.execute("UPDATE files SET indexed_at = ?",
                         (time.time() - 3 * 86400,))
            conn.execute("UPDATE index_meta SET value = ?",
                         (time.time() - 3 * 86400,))
            conn.commit()
        finally:
            conn.close()
        self.assertIn("last refreshed",
                      di.search_indexed_files("alpha"))
        self.assertIn("last refreshed",
                      di.search_indexed_files("nosuchterm"))

    def test_status_names_missing_root_and_corrupt_roots(self):
        gone = self.tmp / "gone"
        gone.mkdir()
        (gone / "g.txt").write_text("goneterm " * 5)
        self.index(str(gone))
        shutil.rmtree(gone)
        status = di.disk_index_status()
        self.assertIn("don't exist right now", status)
        self.assertIn(str(gone), status)
        (self.data / "disk_index_roots.json").write_text("{bad")
        self.assertIn("remembered-folders file is damaged",
                      di.disk_index_status())
        self.assertIn("damaged", self.index())
        self.write("a.txt", "alpha recovered roots " * 5)
        result = self.index(str(self.root))
        self.assertIn("remembered-folders file was damaged",
                      result)
        self.assertEqual(di._load_roots(), [str(self.root)])

    def test_photo_alias_and_overlap_do_not_duplicate(self):
        try:
            from PIL import Image
        except Exception:
            self.skipTest("Pillow unavailable")
        sub = self.root / "sub"
        sub.mkdir()
        Image.new("RGB", (8, 8), color="red").save(sub / "p.png")
        link = self.tmp / "docs_link"
        link.symlink_to(self.root, target_is_directory=True)
        result = di.index_photos(
            f"{self.root},{sub},{link}")
        self.assertIn("Photo index: 1 photo(s) across 2 folder(s)",
                      result)
        refresh = di.index_photos()
        self.assertIn("1 unchanged", refresh)


class FakeBackend:
    def __init__(self):
        self.handler = None
        self.alive = True
        self.stopped = False

    def start(self, folder, handler, recursive=True):
        self.handler = handler

    def stop(self):
        self.stopped = True

    def is_alive(self):
        return self.alive


class WatchFreshnessTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.clock = [1000.0]
        self.backends = []

    def factory(self):
        backend = FakeBackend()
        self.backends.append(backend)
        return backend

    def watcher(self):
        watch = fw.FolderWatch(clock=lambda: self.clock[0],
                               backend_factory=self.factory)
        self.addCleanup(watch.close)
        return watch

    def settle(self, watch):
        self.clock[0] += 2.0
        watch.sweep()
        return watch.drain()

    def test_move_in_and_out_are_reported(self):
        watched = self.tmp / "watched"
        watched.mkdir()
        watch = self.watcher()
        watch.register(str(watched))
        handler = self.backends[0].handler
        inside = watched / "in.txt"
        inside.write_text("hi")
        handler("moved", str(self.tmp / "outside.txt"),
                str(inside), False)
        leaving = watched / "out.txt"
        leaving.write_text("hi")
        handler("moved", str(leaving),
                str(self.tmp / "moved_out.txt"), False)
        events = self.settle(watch)["events"]
        self.assertEqual(
            [(e["kind"], Path(e["path"]).name) for e in events],
            [("created", "in.txt"), ("deleted", "out.txt")])

    def test_directory_rename_rekeys_pending_children(self):
        watched = self.tmp / "watched"
        (watched / "sub").mkdir(parents=True)
        child = watched / "sub" / "c.txt"
        child.write_text("hi")
        watch = self.watcher()
        watch.register(str(watched))
        handler = self.backends[0].handler
        handler("modified", str(child), None, False)
        (watched / "sub").rename(watched / "sub2")
        handler("moved", str(watched / "sub"),
                str(watched / "sub2"), True)
        events = self.settle(watch)["events"]
        kinds = {(e["kind"], e["path"]) for e in events}
        self.assertIn(("modified",
                       str(watched / "sub2" / "c.txt")), kinds)
        self.assertNotIn(("deleted", str(child)), kinds)

    def test_directory_delete_drops_created_children(self):
        settler = fw.Settler(now=lambda: self.clock[0],
                             stat_fn=lambda p: (_ for _ in ()).throw(
                                 OSError()))
        settler.note("created", "/w/sub/new.txt")
        settler.note("modified", "/w/sub/old.txt")
        settler.note("deleted", "/w/sub", is_directory=True)
        events = settler.sweep(now=self.clock[0] + 2.0)
        paths = {(e["kind"], e["path"]) for e in events}
        self.assertNotIn(("created", "/w/sub/new.txt"), paths)
        self.assertIn(("deleted", "/w/sub/old.txt"), paths)
        self.assertIn(("deleted", "/w/sub"), paths)

    def test_moved_then_deleted_reports_source(self):
        settler = fw.Settler(now=lambda: self.clock[0],
                             stat_fn=lambda p: (_ for _ in ()).throw(
                                 OSError()))
        settler.note("moved", "/w/a.txt", "/w/b.txt")
        settler.note("deleted", "/w/b.txt")
        events = settler.sweep(now=self.clock[0] + 2.0)
        self.assertEqual([(e["kind"], e["path"]) for e in events],
                         [("deleted", "/w/a.txt")])

    def test_format_moved_names_source_and_destination(self):
        line = fw.format_folder_events([{
            "kind": "moved", "path": "/w/new.txt",
            "src_path": "/w/old.txt"}])
        self.assertEqual(line, "Moved: old.txt to /w/new.txt")

    def test_pending_overflow_is_bounded_and_counted(self):
        settler = fw.Settler(now=lambda: self.clock[0],
                             stat_fn=lambda p: (_ for _ in ()).throw(
                                 OSError()))
        with mock.patch.object(fw, "MAX_PENDING", 10):
            for i in range(25):
                settler.note("created", f"/w/{i}.txt")
        self.assertEqual(settler.pending_count(), 10)
        self.assertEqual(settler.dropped_overflow, 15)

    def test_settled_overflow_is_bounded_and_disclosed(self):
        watched = self.tmp / "watched"
        watched.mkdir()
        watch = self.watcher()
        watch.register(str(watched))
        handler = self.backends[0].handler
        for i in range(12):
            path = watched / f"f{i}.txt"
            path.write_text("x")
            handler("created", str(path), None, False)
        with mock.patch.object(fw, "MAX_SETTLED", 5):
            drained = self.settle(watch)
        self.assertEqual(len(drained["events"]), 5)
        self.assertEqual(drained["dropped"], 7)

    def test_churn_storm_settles_every_path_once(self):
        import types
        settler = fw.Settler(
            now=lambda: self.clock[0],
            stat_fn=lambda p: types.SimpleNamespace(
                st_size=1, st_mtime=1.0))
        for i in range(2000):
            settler.note("created", f"/w/{i}.txt")
            settler.note("modified", f"/w/{i}.txt")
        for i in range(0, 2000, 2):
            settler.note("deleted", f"/w/{i}.txt")
        events = settler.sweep(now=self.clock[0] + 2.0)
        self.assertEqual(len(events), 1000)
        self.assertTrue(all(e["kind"] == "created"
                            for e in events))

    def test_service_keeps_and_heals_missing_armed_folder(self):
        store = self.tmp / "watches.json"
        usb = self.tmp / "usb"
        store.write_text(json.dumps(
            [{"folder": str(usb), "recursive": True}]))
        service = fw.FolderWatchService(
            store_path=store, clock=lambda: self.clock[0],
            backend_factory=self.factory)
        self.addCleanup(service.close)
        self.assertEqual(service.list_watched(), [str(usb)])
        self.assertFalse(service.health()["ok"])
        usb.mkdir()
        result = service.check()
        self.assertIn("Watching", result)
        self.assertIn("were not seen", result)
        self.assertTrue(service.health()["ok"])

    def test_service_disarm_missing_folder(self):
        store = self.tmp / "watches.json"
        usb = self.tmp / "usb"
        store.write_text(json.dumps(
            [{"folder": str(usb), "recursive": True}]))
        service = fw.FolderWatchService(
            store_path=store, clock=lambda: self.clock[0],
            backend_factory=self.factory)
        self.addCleanup(service.close)
        self.assertTrue(service.disarm(str(usb))["ok"])
        self.assertEqual(service.list_watched(), [])

    def test_service_check_discloses_pending(self):
        watched = self.tmp / "watched"
        watched.mkdir()
        service = fw.FolderWatchService(
            store_path=self.tmp / "watches.json",
            clock=lambda: self.clock[0],
            backend_factory=self.factory)
        self.addCleanup(service.close)
        service.arm(str(watched))
        path = watched / "still.txt"
        path.write_text("x")
        self.backends[0].handler("created", str(path), None, False)
        result = service.check()
        self.assertIn("still changing", result)

    def test_backend_emitter_death_is_not_alive(self):
        backend = fw._WatchdogBackend.__new__(fw._WatchdogBackend)

        class Emitter:
            def is_alive(self):
                return False

        class Observer:
            _emitters = [Emitter()]

            def is_alive(self):
                return True

        backend._observer = Observer()
        self.assertFalse(backend.is_alive())


if __name__ == "__main__":
    unittest.main()
