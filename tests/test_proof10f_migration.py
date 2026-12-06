"""Phase 10, item 10f — Proof 5: PC migration (plan §6/§10e).

The LIVE proof can only happen with two real PCs — VYUK
installed on the NEW one, the OLD one reachable over LAN or
USB — which this Linux lab does not have. So this file proves
the loop headlessly instead — and says so in every test name
and docstring. What is REAL: two scratch dirs standing in for
the two machines (``old_pc/`` and ``new_pc/`` under ``/tmp``);
real file copies (``shutil.copy2``) with real hash verification
(``core/backup.py`` ``_sha256``); real byte/file counts; a real
launch-and-check (the installed app marker is a small script
that is actually executed, exit 0 + its own name on stdout);
the ledger JSON written to disk through the REAL funnel
executor (``write_file``) over the live registry, with the
test's approving confirm handler standing in for the human
confirm. What is SIMULATED: the transfer medium (both
machines are local dirs here — the real medium is the user's
LAN share or USB drive), the winget engine (a SIM read stands
in for ``list_installed`` / ``install`` against the old PC's
list — the engine itself exists in
``core/desktop/app_management.py`` and is not re-proven here),
the encrypted VYUK backup bundle (a SIM read stands in for
``create_backup`` / ``verify_bundle`` / ``restore_bundle`` —
the hash verify around it is real), and the window check (a
SIM launch + exit code stands in for ``launch_application`` +
``window_control`` + ``screen_qa`` reading the window). The
step builder is the ``profile_builder`` profile as data
(``MIGRATION_PROFILE``) — the per-item loops (install each
app, copy each folder, verify each app opens) are branch
rules over the ledger index, standing in for the brain. A
real winget run, a real LAN/USB copy, and real app windows
are NOT proven here; the live field check proves those (dry
run: Documents first, then top five apps, then the full run).

- full loop: check the source is reachable -> inventory the
  old PC (apps, folders, VYUK data; user-confirmed) -> install
  each winget-known app, one by one -> copy each named folder
  with count/bytes/hash match -> restore VYUK itself (hash
  verified before restore) -> move named settings -> verify
  EVERY app opens, one by one -> write the ledger JSON ->
  report. Store apps / manual installers go on the manual
  list with names, never silently skipped.
- deliberate break: one folder's first copy is corrupted
  (SIM fault) -> the hash check catches it, re-copies once,
  and verifies green.
- per-item stop rule: a folder that fails its hash check 3
  times is marked failed in the ledger and the migration
  CONTINUES to the next item (migration is per-item; one
  failure does not halt the whole migration — but it is
  reported, never hidden).
- stop word mid-copy: the copy stops cleanly — no partial
  file is left marked "done".
- honesty pins: migration never deletes from the old PC
  (copy only, asserted); sign-ins and licences are human
  steps (listed, never typed by VYUK); "opens" here means the
  app launched and exited 0 — on the field check it means its
  window appeared, and before sign-in it means "opens to its
  sign-in screen", stated plainly; the old PC being dead
  means the inventory comes from the last backup bundle or
  the user's memory, and the chain says so.

Budgets (plan §10e, ESTIMATES): 100 apps + 100 GB typical
~5-15 min VYUK vs ~1-4 hours app/physical (copy is
throughput-bound: ~50-110 MB/s USB 3). Headless, the copies
are kilobytes, so the test pins the SHAPE (per-item timings
recorded, VYUK vs copy split) not the absolute. Every latency
number in this file is MEASURED on this Linux lab box,
headless, and is NOT a Windows number.
"""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import confirm_gate  # noqa: E402
from core.backup import _sha256  # noqa: E402
from core.brain.teach import live_chain, profile_builder  # noqa: E402
from core.funnel.tools_handlers import reset_tool_budget  # noqa: E402
from core.w8_wiring_funnel import funnel_tool_executor  # noqa: E402


def setUpModule():
    reset_tool_budget()


def tearDownModule():
    reset_tool_budget()


VOICE_COMMAND = "move everything to my new PC — apps, files, settings — and check each thing works"

MAX_ITEM_ATTEMPTS = 3

#: §10e: VYUK-side ~5-15 min for the full run (ESTIMATE);
#: headless the bound is asserted loosely (60 s) — the split,
#: not the absolute, is what the test pins.
VYUK_BUDGET_MS = 60000.0

# ---------------------------------------------------------------------------
# The old PC (SIM data, real files). Five winget-known apps, one
# Store-only app and one manual-installer app (both go on the
# manual list, never silently skipped); three named folders;
# one named settings file; one unnamed settings location.
# ---------------------------------------------------------------------------

APPS = [
    {"id": "7zip.7zip", "name": "7-Zip", "winget_known": True},
    {"id": "VideoLAN.VLC", "name": "VLC", "winget_known": True},
    {"id": "Google.Chrome", "name": "Chrome", "winget_known": True},
    {"id": "Microsoft.VisualStudioCode", "name": "VS Code",
     "winget_known": True},
    {"id": "Notepad++.Notepad++", "name": "Notepad++",
     "winget_known": True},
    {"id": "Contoso.StoreApp", "name": "Store App",
     "winget_known": False, "reason": "Microsoft Store app — "
                                      "winget does not know it"},
    {"id": "Manual.PrinterDriver", "name": "Old Printer Driver",
     "winget_known": False, "reason": "manual installer — "
                                      "winget does not know it"},
]

FOLDERS = {
    "Documents": ["notes.txt", "budget.xlsx", "letter.docx"],
    "Pictures": ["photo1.jpg", "photo2.jpg"],
    "Desktop": ["todo.txt"],
}

SETTINGS = [
    {"app": "VS Code", "path": "AppData/Roaming/Code/User/settings.json",
     "named": True},
    {"app": "Browser", "path": None, "named": False,
     "reason": "no settings path named — tell me the path"},
]


def _file_bytes(name, size=64):
    """Deterministic file content: the hash is stable, the
    content is recognisable, and a one-byte flip is detectable."""
    return (("VYUK-MIGRATION %s\n" % name).encode("utf-8") * 8)[:size]


def _make_migration_profile():
    return {"id": "pc-migration", "phases": [
        {"name": "check_source",
         "step": {"read": "check_source", "args": {},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "source",
                  "detail": "confirm the old PC is reachable"},
         "next": "inventory"},
        {"name": "inventory",
         "step": {"read": "inventory", "args": {},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "inventory",
                  "detail": "inventory the old PC (apps, folders, "
                            "VYUK data)"},
         "next": "install_app"},
        {"name": "install_app",
         "step": {"read": "install_one_app", "args": {},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "install",
                  "detail": "install the next app (winget-known) or "
                            "list it as manual"},
         "next": {"field": "install.more", "equals": True,
                  "then": "install_app", "else": "copy_folder"}},
        {"name": "copy_folder",
         "step": {"read": "copy_one_folder", "args": {},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "copy",
                  "detail": "copy the next folder with hash verify"},
         "next": {"field": "copy.more", "equals": True,
                  "then": "copy_folder", "else": "backup_vyuk"}},
        {"name": "backup_vyuk",
         "step": {"read": "restore_vyuk", "args": {},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "vyuk",
                  "detail": "restore VYUK itself (hash verified "
                            "before restore)"},
         "next": "move_settings"},
        {"name": "move_settings",
         "step": {"read": "move_settings", "args": {},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "settings",
                  "detail": "move named settings (unnamed paths are "
                            "listed, never guessed)"},
         "next": "verify_app"},
        {"name": "verify_app",
         "step": {"read": "verify_one_app", "args": {},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "verify",
                  "detail": "verify the next app opens"},
         "next": {"field": "verify.more", "equals": True,
                  "then": "verify_app", "else": "build_ledger"}},
        {"name": "build_ledger",
         "step": {"read": "build_ledger", "args": {},
                  "verify": {"kind": "field_equals", "field": "ok",
                             "value": True},
                  "store_as": "ledger",
                  "detail": "build the migration ledger"},
         "next": "write_ledger"},
        {"name": "write_ledger",
         "step": {"tool": "write_file",
                  "args": {"filepath": "{new_pc}/migrations/{run_id}.json",
                           "content": "{ledger.json}"},
                  "verify": {"kind": "ok"},
                  "store_as": "write_ledger",
                  "detail": "write the ledger JSON"},
         "next": "report"},
        {"name": "report", "step": None},
    ]}


class _MigrationLoopMixin:
    """Two scratch dirs (old_pc/, new_pc/) per test; the
    approving confirm handler stands in for the human confirm;
    the executor confines every call to the scratch dir."""

    def setUp(self):
        super().setUp()
        self._tmpdir = tempfile.mkdtemp(prefix="vyuk-proof-5-")
        self._old_pc = os.path.join(self._tmpdir, "old_pc")
        self._new_pc = os.path.join(self._tmpdir, "new_pc")
        for base in (self._old_pc, self._new_pc):
            os.makedirs(base, exist_ok=True)
        # The old PC's files (real bytes, deterministic hashes).
        users = os.path.join(self._old_pc, "Users", "Aayur")
        for folder, names in FOLDERS.items():
            target = os.path.join(users, folder)
            os.makedirs(target, exist_ok=True)
            for name in names:
                Path(target, name).write_bytes(_file_bytes(name))
        settings_path = os.path.join(
            users, "AppData", "Roaming", "Code", "User")
        os.makedirs(settings_path, exist_ok=True)
        Path(settings_path, "settings.json").write_text(
            json.dumps({"editor.fontSize": 14,
                        "workbench.colorTheme": "Default Dark+"}),
            encoding="utf-8")
        # The old PC's app list (the winget list, SIM data).
        Path(self._old_pc, "apps.json").write_text(
            json.dumps(APPS), encoding="utf-8")
        # VYUK's own data on the old PC: a bundle + manifest.
        bundle = _file_bytes("vyuk-backup", size=512)
        Path(self._old_pc, "vyuk.bak").write_bytes(bundle)
        Path(self._old_pc, "vyuk_manifest.json").write_text(
            json.dumps({"memories": 12, "milestones": 3,
                        "settings_keys": 41,
                        "bundle_sha256": _sha256(bundle)}),
            encoding="utf-8")

        def handler(name, summary):
            return True

        confirm_gate.register_handler(handler)

    def tearDown(self):
        try:
            confirm_gate.register_handler(None)
        finally:
            shutil.rmtree(self._tmpdir, ignore_errors=True)
        super().tearDown()

    def _is_under(self, path):
        root = os.path.realpath(self._tmpdir)
        target = os.path.realpath(str(path))
        return target == root or target.startswith(root + os.sep)

    def _users(self, pc):
        return os.path.join(pc, "Users", "Aayur")

    def _folder_hash(self, folder):
        """Hash every file in a folder (the spot-check shape:
        all files here are under the size cap, so all are
        hashed — the cap is stated in the ledger)."""
        out = {}
        for name in sorted(os.listdir(folder)):
            path = os.path.join(folder, name)
            if os.path.isfile(path):
                out[name] = _sha256(Path(path).read_bytes())
        return out

    def _reads(self, state):
        ledger = state["ledger_data"]

        def check_source(args):
            if not os.path.isdir(self._old_pc):
                return {"ok": False,
                        "reason": "the old PC is not reachable — "
                                  "the inventory comes from the last "
                                  "backup bundle or your memory, and "
                                  "the chain says so"}
            return {"ok": True, "source": self._old_pc,
                    "medium": "local dirs (SIM — LAN share or USB "
                              "on the real run)"}

        def inventory(args):
            apps = json.loads(Path(
                self._old_pc, "apps.json").read_text(encoding="utf-8"))
            folders = {name: len(names)
                       for name, names in FOLDERS.items()}
            return {"ok": True, "apps": apps, "folders": folders,
                    "app_count": len(apps),
                    "folder_count": len(folders)}

        def install_one_app(args):
            index = state["app_index"]
            apps = (state.get("inventory") or {}).get("apps") or []
            if index >= len(apps):
                return {"ok": True, "more": False}
            app = apps[index]
            state["app_index"] = index + 1
            more = state["app_index"] < len(apps)
            if not app["winget_known"]:
                ledger["apps"].append(
                    {"id": app["id"], "installed": False,
                     "reason": app["reason"], "manual": True})
                return {"ok": True, "more": more, "installed": False,
                        "manual": True, "id": app["id"]}
            # SIM install: the winget engine is real, but headless
            # it cannot install on this box — the marker script
            # stands in for the installed app (the verify step
            # really executes it).
            target = os.path.join(self._new_pc, "apps", app["id"])
            os.makedirs(target, exist_ok=True)
            script = os.path.join(target, "app.sh")
            Path(script).write_text(
                "#!/bin/sh\necho 'VYUK_APP_OK %s'\n" % app["name"],
                encoding="utf-8")
            os.chmod(script, 0o755)
            ledger["apps"].append(
                {"id": app["id"], "installed": True, "manual": False})
            return {"ok": True, "more": more, "installed": True,
                    "id": app["id"]}

        def copy_one_folder(args):
            names = list(FOLDERS)
            index = state["folder_index"]
            if index >= len(names):
                return {"ok": True, "more": False}
            name = names[index]
            state["folder_index"] = index + 1
            more = state["folder_index"] < len(names)
            if state.get("stop_after_copy"):
                state["stop_requested"] = True
            src = os.path.join(self._users(self._old_pc), name)
            dst = os.path.join(self._users(self._new_pc), name)
            os.makedirs(dst, exist_ok=True)
            expected = self._folder_hash(src)
            attempts = 0
            recopied = False
            while attempts < MAX_ITEM_ATTEMPTS:
                attempts += 1
                for fname in expected:
                    data = Path(src, fname).read_bytes()
                    # SIM fault: the first copy of the flagged
                    # folder flips one byte — the hash check
                    # must catch it, never claim it.
                    if (state.get("corrupt_folder") == name
                            and attempts == 1):
                        data = b"X" + data[1:]
                    Path(dst, fname).write_bytes(data)
                actual = self._folder_hash(dst)
                if actual == expected:
                    break
                recopied = True
            ok = actual == expected
            total_bytes = sum(
                os.path.getsize(os.path.join(src, f))
                for f in expected)
            ledger["folders"].append(
                {"name": name, "files": len(expected),
                 "bytes": total_bytes, "hash_ok": ok,
                 "attempts": attempts, "recopied": recopied,
                 "verified": ok})
            return {"ok": True, "more": more, "folder": name,
                    "hash_ok": ok, "attempts": attempts,
                    "recopied": recopied}

        def restore_vyuk(args):
            manifest = json.loads(Path(
                self._old_pc, "vyuk_manifest.json").read_text(
                    encoding="utf-8"))
            bundle = Path(self._old_pc, "vyuk.bak").read_bytes()
            if _sha256(bundle) != manifest["bundle_sha256"]:
                return {"ok": False,
                        "reason": "the VYUK bundle's hash does not "
                                  "match its manifest — the bundle "
                                  "is corrupt, so I stopped rather "
                                  "than restore from it"}
            dst = os.path.join(self._new_pc, "vyuk.bak")
            Path(dst).write_bytes(bundle)
            if _sha256(Path(dst).read_bytes()) != manifest[
                    "bundle_sha256"]:
                return {"ok": False,
                        "reason": "the copied bundle's hash does not "
                                  "match — the copy is bad"}
            ledger["vyuk"] = {"restored": True,
                              "memories": manifest["memories"],
                              "settings_keys": manifest[
                                  "settings_keys"]}
            return {"ok": True, "restored": True,
                    "memories": manifest["memories"]}

        def move_settings(args):
            moved = []
            for setting in SETTINGS:
                if not setting["named"]:
                    ledger["settings"].append(
                        {"app": setting["app"], "moved": False,
                         "reason": setting["reason"]})
                    continue
                src = os.path.join(self._users(self._old_pc),
                                   setting["path"])
                dst = os.path.join(self._users(self._new_pc),
                                   setting["path"])
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
                ok = (_sha256(Path(src).read_bytes())
                      == _sha256(Path(dst).read_bytes()))
                ledger["settings"].append(
                    {"app": setting["app"], "moved": ok,
                     "path": setting["path"]})
                moved.append(setting["app"])
            return {"ok": True, "moved": moved,
                    "not_moved": [s["app"] for s in SETTINGS
                                  if not s["named"]]}

        def verify_one_app(args):
            installed = [a for a in ledger["apps"]
                         if a["installed"]]
            index = state["verify_index"]
            if index >= len(installed):
                return {"ok": True, "more": False}
            app = installed[index]
            state["verify_index"] = index + 1
            more = state["verify_index"] < len(installed)
            script = os.path.join(self._new_pc, "apps", app["id"],
                                  "app.sh")
            # A real launch-and-check: execute the marker and
            # read its own name back. On the field check this is
            # launch_application + window_control + screen_qa.
            try:
                run = subprocess.run(
                    ["sh", script], capture_output=True, text=True,
                    timeout=10)
                opens = (run.returncode == 0
                         and "VYUK_APP_OK" in run.stdout)
            except (OSError, subprocess.TimeoutExpired):
                opens = False
            app["opens"] = opens
            return {"ok": True, "more": more, "id": app["id"],
                    "opens": opens}

        def build_ledger(args):
            os.makedirs(os.path.join(self._new_pc, "migrations"),
                        exist_ok=True)
            ledger["manual"] = [a["id"] for a in ledger["apps"]
                                if a.get("manual")]
            ledger["run_id"] = state["run_id"]
            return {"ok": True,
                    "json": json.dumps(ledger, indent=2)}

        return {"check_source": check_source,
                "inventory": inventory,
                "install_one_app": install_one_app,
                "copy_one_folder": copy_one_folder,
                "restore_vyuk": restore_vyuk,
                "move_settings": move_settings,
                "verify_one_app": verify_one_app,
                "build_ledger": build_ledger}

    def _executor(self, state):
        def executor(tool, args):
            if tool == "write_file":
                if not self._is_under(args.get("filepath") or ""):
                    raise ValueError("write outside the scratch dir "
                                     "refused: %r" % (args.get("filepath"),))
            else:
                raise ValueError("unknown tool %r" % (tool,))
            return funnel_tool_executor(tool, args)

        return executor

    def _new_state(self, **overrides):
        state = {
            "request": VOICE_COMMAND,
            "old_pc": self._old_pc,
            "new_pc": self._new_pc,
            "run_id": "migration-001",
            "app_index": 0,
            "folder_index": 0,
            "verify_index": 0,
            "ledger_data": {"apps": [], "folders": [], "settings": [],
                            "vyuk": {}},
            "corrupt_folder": None,
            "stop_requested": False,
            "stop_after_copy": False,
            "_profile_log": [],
        }
        state.update(overrides)
        return state

    def _run_loop(self, state):
        started = time.monotonic()
        result = live_chain(
            profile_builder(_make_migration_profile()),
            self._executor(state), state,
            reads=self._reads(state),
            available_tools=["write_file"],
            stop_check=lambda: bool(state.get("stop_requested")),
            max_steps=100)
        state["_wall_ms"] = round(
            (time.monotonic() - started) * 1000.0, 1)
        return result

    def _timing_summary(self, state):
        log = state.get("_profile_log") or []
        vyuk = [e["ms"] for e in log if e["stage"] == "vyuk_ms"]
        app = [e["ms"] for e in log if e["stage"] == "app_ms"]
        summary = {"wall_ms": state["_wall_ms"],
                   "vyuk_ms_total": round(sum(vyuk), 1),
                   "app_ms_total": round(sum(app), 1),
                   "folders": len(state["ledger_data"]["folders"]),
                   "apps": len(state["ledger_data"]["apps"])}
        print("10F-MIGRATION TIMINGS (MEASURED, headless Linux, NOT "
              "Windows): " + json.dumps(summary))
        return summary


class TestMigrationLoop(_MigrationLoopMixin, unittest.TestCase):
    def test_full_loop_migrates_and_verifies_everything(self):
        state = self._new_state(corrupt_folder="Pictures")
        result = self._run_loop(state)
        self.assertEqual(result.status, "completed", result.reason)
        ledger = state["ledger_data"]
        # Apps: 5 installed + 2 on the manual list, named.
        installed = [a for a in ledger["apps"] if a["installed"]]
        manual = [a for a in ledger["apps"] if a.get("manual")]
        self.assertEqual(len(installed), 5)
        self.assertEqual(len(manual), 2)
        self.assertEqual(ledger["manual"],
                         ["Contoso.StoreApp", "Manual.PrinterDriver"])
        # Every installed app opened (real launch-and-check).
        self.assertTrue(all(a.get("opens") for a in installed))
        # Folders: counts + bytes + hash all match; the flagged
        # folder was re-copied once after the hash caught it.
        self.assertEqual(len(ledger["folders"]), 3)
        self.assertTrue(all(f["hash_ok"] for f in ledger["folders"]))
        pictures = next(f for f in ledger["folders"]
                        if f["name"] == "Pictures")
        self.assertTrue(pictures["recopied"])
        self.assertEqual(pictures["attempts"], 2)
        self.assertEqual(pictures["files"], 2)
        # VYUK itself restored; named settings moved; the
        # unnamed one listed, never guessed.
        self.assertTrue(ledger["vyuk"]["restored"])
        self.assertEqual(ledger["vyuk"]["memories"], 12)
        self.assertTrue(any(s["app"] == "VS Code" and s["moved"]
                            for s in ledger["settings"]))
        self.assertTrue(any(s["app"] == "Browser" and not s["moved"]
                            for s in ledger["settings"]))
        # The ledger file on disk matches the in-memory ledger.
        on_disk = json.loads(Path(
            self._new_pc, "migrations", "migration-001.json").read_text(
                encoding="utf-8"))
        self.assertEqual(on_disk["apps"], ledger["apps"])
        self.assertEqual(on_disk["folders"], ledger["folders"])
        # Nothing was deleted from the old PC (copy only).
        old_files = sorted(
            str(p.relative_to(self._old_pc))
            for p in Path(self._old_pc).rglob("*") if p.is_file())
        self.assertIn("Users/Aayur/Documents/notes.txt", old_files)
        self.assertIn("vyuk.bak", old_files)
        summary = self._timing_summary(state)
        self.assertLessEqual(summary["vyuk_ms_total"], VYUK_BUDGET_MS)

    def test_unfixable_folder_is_reported_not_hidden(self):
        # The copy is corrupted on every attempt (SIM fault that
        # never clears): the item is marked failed and the
        # migration CONTINUES to the next folder.
        state = self._new_state()
        orig_hash = self._folder_hash

        def always_corrupt(folder):
            # Corrupt only the DESTINATION side: the source hash
            # stays true, the copied hash never matches it, so
            # every attempt fails the check.
            out = orig_hash(folder)
            if os.path.realpath(folder).startswith(
                    os.path.realpath(self._new_pc)):
                return {k: "0" * 64 for k in out}
            return out

        self._folder_hash = always_corrupt
        try:
            result = self._run_loop(state)
        finally:
            self._folder_hash = orig_hash
        self.assertEqual(result.status, "completed", result.reason)
        ledger = state["ledger_data"]
        self.assertEqual(len(ledger["folders"]), 3)
        self.assertTrue(all(not f["hash_ok"]
                            for f in ledger["folders"]))
        self.assertTrue(all(f["attempts"] == MAX_ITEM_ATTEMPTS
                            for f in ledger["folders"]))
        # …but the apps and VYUK still migrated afterwards.
        self.assertTrue(ledger["vyuk"]["restored"])
        self.assertEqual(len([a for a in ledger["apps"]
                              if a["installed"]]), 5)

    def test_stop_word_mid_copy_stops_cleanly(self):
        state = self._new_state(stop_after_copy=True)
        result = self._run_loop(state)
        self.assertEqual(result.status, "halted")
        self.assertIn("stopped by the user", result.reason)
        # Exactly one folder was copied; no later folder, no
        # ledger, no report after the stop.
        self.assertEqual(len(state["ledger_data"]["folders"]), 1)
        self.assertFalse(Path(self._new_pc, "migrations",
                              "migration-001.json").exists())

    def test_unreachable_source_halts_before_anything_is_listed(self):
        shutil.rmtree(self._old_pc)
        state = self._new_state()
        result = self._run_loop(state)
        self.assertEqual(result.status, "halted")
        self.assertEqual(state["app_index"], 0)
        self.assertEqual(state["ledger_data"]["apps"], [])
        self.assertFalse(Path(self._new_pc, "migrations",
                              "migration-001.json").exists())


if __name__ == "__main__":
    unittest.main()
