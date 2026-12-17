"""Mac Phase 6 Group D — skills_system* / skills_plus* per-tool Mac table.

Covers what Group D changed, headless, on Linux with the darwin
override — no real Mac exists (D-MAC-6), so every live Mac run
stays UNVERIFIED; these tests prove the SHAPE: the right Mac
command per tool, the right refusal sentence per unmappable tool,
and that no tool claims Windows behaviour on macOS.

Hermetic by construction: the whole macOS surface is faked by
patching one seam (``core.skills_mac._mac_run``) with canned
command output; filesystem state uses tmp_path only (HOME,
TMPDIR, DATA_DIR and the skills state paths are all pointed at
tmp); psutil is faked where a tool needs it. The real
~/.local/share, the real worktree data/ and the real PATH are
never touched.

The census test at the bottom is the enforcement: every one of
the 70 tools registered by the eight in-scope facades must have
a disposition in DISPOSITIONS (works / partial / refuses), and
under darwin + failing Mac commands no handler may raise, claim
Windows behaviour, or (for a refused tool) fail to name macOS.
"""

import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import skills_mac as mac  # noqa: E402
from core.skills_system_services_power import (  # noqa: E402
    battery_health,
    list_services,
    power_plans,
    service_control,
)
from core.skills_system_env_disk import (  # noqa: E402
    clean_temp_files,
    disk_health,
    env_var,
    registry_read,
)
from core.skills_system_apps_startup import (  # noqa: E402
    list_app_updates,
    list_startup_programs,
    set_startup_program,
    winget_install,
    winget_upgrade_all,
)
from core.skills_system_bench import (  # noqa: E402
    disk_speed_test,
    env_backup,
    gpu_info,
    startup_impact,
    windows_update_status,
)
from core.skills_system_tuning import (  # noqa: E402
    mic_control,
    privacy_usage,
    set_process_priority,
)
from core.skills_system_net_admin import hosts_view, path_audit, time_sync_status  # noqa: E402
from core.skills_system2_devices import (  # noqa: E402
    create_restore_point,
    list_printers,
    set_default_printer,
    set_screen_timeout,
    task_scheduler_control,
    vpn_control,
)
from core.skills_system2_processes import (  # noqa: E402
    search_file_contents,
    system_event_log,
    top_processes,
)
from core.skills_system3_hardware import (  # noqa: E402
    drive_info,
    hardware_info,
    list_drivers,
    list_fonts,
    list_restore_points,
    list_users,
)
from core.skills_system3_power import (  # noqa: E402
    fast_startup_control,
    hibernate_setting,
    power_requests,
    sleep_states,
)
from core.skills_system3_security import (  # noqa: E402
    firewall_control,
    security_status,
)
from core.skills_system6_boot import (  # noqa: E402
    battery_drain_detective,
    startup_time_report,
)
from core.skills_system6_devices import (  # noqa: E402
    peripheral_roll_call,
    safe_eject_all,
    screen_time_today,
)
from core.skills_system6_diag import (  # noqa: E402
    disk_write_hogs,
    update_restart_planner,
    wifi_dead_spot_map,
)
from core.skills_system6_safety import (  # noqa: E402
    app_crash_digest,
    restore_point_before_changes,
)
from core.skills_plus_apps_files import (  # noqa: E402
    find_files,
    list_installed_apps,
    print_file,
    read_pdf_text,
    uninstall_app,
)
from core.skills_plus_devices import eject_drive, monitor_control  # noqa: E402
from core.skills_plus_voice_focus import set_focus_assist, speak_text  # noqa: E402
from core.skills_system_env_disk import find_duplicates, largest_files  # noqa: E402
from core import disk_index  # noqa: E402
from core.disk_index import (  # noqa: E402
    disk_index_status,
    index_files,
    search_indexed_files,
)


# ---------------------------------------------------------------------------
# Fixtures: darwin + a fake macOS
# ---------------------------------------------------------------------------


@pytest.fixture()
def darwin(monkeypatch, tmp_path):
    """sys.platform reads darwin; HOME is a fake Mac home."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("VYUK_PLATFORM", raising=False)
    return tmp_path


class FakeMac:
    """Canned ``core.skills_mac._mac_run``: every macOS command the
    tools use, with just enough state to prove verify-after-act
    (launchctl jobs start/stop, input volume moves, the default
    printer changes, an ejected disk leaves the list). Unknown
    commands fail the way a missing binary would (-1)."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.jobs = {
            "com.apple.Finder": {"pid": 123, "status": 0},
            "com.example.helper": {"pid": None, "status": 0},
            "com.example.crashed": {"pid": None, "status": 78},
        }
        self.env = {"PATH": "/usr/bin:/bin", "MY_SETTING": "hello-value"}
        self.input_volume = 70
        self.login_items = {"Dropbox": "/Applications/Dropbox.app",
                            "Zoom": "/Applications/Zoom.app"}
        self.printers = ["HP_LaserJet", "PDFwriter"]
        self.default_printer = "HP_LaserJet"
        self.last_printed: str | None = None
        self.vpn = {"VPN (IKEv2) Office VPN": "Disconnected",
                    "VPN (L2TP) Home VPN": "Connected"}
        self.displaysleep = {"ac": "10", "battery": "5"}
        self.ejected: set[str] = set()

    # -- launchctl -------------------------------------------------
    def _launchctl_list_text(self):
        lines = ["PID\tStatus\tLabel"]
        for label, job in self.jobs.items():
            pid = str(job["pid"]) if job["pid"] else "-"
            lines.append(f"{pid}\t{job['status']}\t{label}")
        return "\n".join(lines) + "\n"

    def _launchctl_one_text(self, label):
        job = self.jobs.get(label)
        if job is None:
            return 1, "", "No such process"
        out = ('{\n\t"Label" = "%s";\n\t"LastExitStatus" = %d;\n'
               % (label, job["status"]))
        if job["pid"]:
            out += '\t"PID" = %d;\n' % job["pid"]
        return 0, out + "}\n", ""

    # -- diskutil --------------------------------------------------
    def _diskutil_list_text(self, external_only=False):
        disks = [("disk0", "internal, physical", "1.0 TB"),
                 ("disk2", "external, physical", "32.0 GB")]
        out = []
        for device, kind, size in disks:
            if external_only and "external" not in kind:
                continue
            if device in self.ejected:
                continue
            out.append(f"/dev/{device} ({kind}):")
            out.append("   #:                       TYPE NAME                    SIZE       IDENTIFIER")
            out.append(f"   0:      GUID_partition_scheme                        *{size}     {device}")
        return "\n".join(out) + "\n"

    def _diskutil_info_text(self, device):
        if device in self.ejected:
            return 1, "", "Could not find disk"
        if device == "disk0":
            return 0, (
                "   Device Identifier:        disk0\n"
                "   Device Node:              /dev/disk0\n"
                "   Device / Media Name:      APPLE SSD AP0512Q\n"
                "   Volume Name:              Not applicable (no file system)\n"
                "   SMART Status:             Verified\n"
                "   Removable Media:          Fixed\n"
                "   Solid State:              Yes\n"), ""
        if device == "disk2":
            return 0, (
                "   Device Identifier:        disk2\n"
                "   Device Node:              /dev/disk2\n"
                "   Device / Media Name:      USB Flash Drive\n"
                "   Volume Name:              My USB\n"
                "   SMART Status:             Not Supported\n"
                "   Removable Media:          Removable\n"
                "   Solid State:              No\n"), ""
        if device == "My USB":
            return self._diskutil_info_text("disk2")
        return 1, "", "Could not find disk"

    # -- the dispatcher --------------------------------------------
    def __call__(self, args, timeout=30):
        self.calls.append(list(args))
        cmd = args[0]
        if cmd == "launchctl":
            sub = args[1] if len(args) > 1 else ""
            if sub == "list" and len(args) == 2:
                return 0, self._launchctl_list_text(), ""
            if sub == "list":
                return self._launchctl_one_text(args[2])
            if sub == "start" and args[2] in self.jobs:
                self.jobs[args[2]]["pid"] = 999
                return 0, "", ""
            if sub == "stop" and args[2] in self.jobs:
                self.jobs[args[2]]["pid"] = None
                return 0, "", ""
            if sub == "kickstart":
                label = args[-1].split("/")[-1]
                if label in self.jobs:
                    self.jobs[label]["pid"] = 999
                    return 0, "", ""
                return 1, "", "No such process"
            if sub in ("enable", "disable", "bootout", "bootstrap"):
                return 0, "", ""
            if sub == "export":
                lines = [f"{k}={v}; export {k};"
                         for k, v in self.env.items()]
                return 0, "\n".join(lines) + "\n", ""
            if sub == "getenv":
                return 0, (self.env.get(args[2], "") + "\n"
                           if args[2] in self.env else ""), ""
            if sub == "setenv":
                self.env[args[2]] = args[3]
                return 0, "", ""
            return 1, "", "launchctl: unknown subcommand"
        if cmd == "ioreg":
            if "AppleSmartBattery" in args:
                return 0, (
                    '+-o AppleSmartBattery  <class AppleSmartBattery>\n'
                    '    {\n'
                    '      "DesignCapacity" = 4384\n'
                    '      "MaxCapacity" = 4100\n'
                    '      "CycleCount" = 123\n'
                    '    }\n'), ""
            return 0, '"HIDIdleTime" = 120000000000\n', ""
        if cmd == "diskutil":
            if args[1] == "list" and len(args) > 2 and args[2] == "external":
                return 0, self._diskutil_list_text(external_only=True), ""
            if args[1] == "list":
                return 0, self._diskutil_list_text(), ""
            if args[1] == "info":
                return self._diskutil_info_text(args[2])
            if args[1] == "eject":
                self.ejected.add(args[2])
                return 0, f"Disk {args[2]} ejected\n", ""
            return 1, "", "diskutil: unknown verb"
        if cmd == "pmset":
            if args[1:] == ["-g"]:
                return 0, (
                    "Currently in use:\n"
                    " standbydelaylow      10800\n"
                    " standby              1\n"
                    " disksleep            10\n"
                    " sleep                1\n"
                    " hibernatemode        3\n"
                    " displaysleep         10\n"), ""
            if args[1:] == ["-g", "assertions"]:
                return 0, (
                    "Assertion status system-wide:\n"
                    "   BackgroundTask                 0\n"
                    "   UserIsActive                   1\n"
                    "   PreventUserIdleSystemSleep     1\n"
                    "Listed by owning process:\n"
                    "   pid 123(coreaudiod): [0x0000000a00080000] "
                    "00:00:05 PreventUserIdleSystemSleep named: \"audio\"\n"), ""
            if args[1:] == ["-g", "custom"]:
                out = []
                for profile, key in (("AC", "ac"), ("Battery", "battery")):
                    out.append(f"{profile} Power:")
                    out.append(f" displaysleep  {self.displaysleep[key]}")
                    out.append(" hibernatemode  3")
                return 0, "\n".join(out) + "\n", ""
            if len(args) == 4 and args[1] in ("-b", "-c"):
                profile = "battery" if args[1] == "-b" else "ac"
                self.displaysleep[profile] = args[3]
                return 0, "", ""
            return 1, "", "pmset: unknown"
        if cmd == "softwareupdate":
            return 0, (
                "Software Update Tool\n\n"
                "Finding available software\n\n"
                "Software Update found the following new or updated software:\n"
                "* Label: macOS Sonoma 14.5 Update\n"
                "\tTitle: macOS Sonoma 14.5 Update, Version: 14.5, Size: 5234567K, Recommended: YES, Action: restart\n"
                "* Label: Safari 17.5\n"
                "\tTitle: Safari 17.5, Version: 17.5, Size: 123456K, Recommended: YES, Action: install\n"), ""
        if cmd == "system_profiler":
            types = [a for a in args[1:] if a != "-json"]
            data = {}
            if "SPHardwareDataType" in types:
                data["SPHardwareDataType"] = [{
                    "model_name": "MacBook Pro",
                    "chip_type": "Apple M1 Pro",
                    "number_processors": 10,
                    "physical_memory": "16 GB"}]
            if "SPMemoryDataType" in types:
                data["SPMemoryDataType"] = [{"_items": [
                    {"spmemory_size": "8 GB", "spmemory_speed": "6400 MHz"},
                    {"spmemory_size": "8 GB", "spmemory_speed": "6400 MHz"}]}]
            if "SPDisplaysDataType" in types:
                data["SPDisplaysDataType"] = [{
                    "_name": "Color LCD",
                    "sppci_model": "Apple M1 Pro",
                    "spdisplays_resolution": "1512 x 982 @ 120Hz"}]
            if "SPUSBDataType" in types:
                data["SPUSBDataType"] = [{"_items": [
                    {"_name": "USB Keyboard"}, {"_name": "USB Mouse"}]}]
            if "SPBluetoothDataType" in types:
                data["SPBluetoothDataType"] = [{
                    "spbluetooth_device_connected": [{"_name": "Magic Mouse"}],
                    "spbluetooth_device_notconnected": [{"_name": "AirPods"}]}]
            return 0, json.dumps(data), ""
        if cmd == "lpstat":
            lines = [f"printer {p} is idle.  enabled since Mon Dec  4 10:00:00 2026"
                     for p in self.printers]
            lines.append(f"system default destination: {self.default_printer}")
            return 0, "\n".join(lines) + "\n", ""
        if cmd == "lpoptions":
            self.default_printer = args[2]
            return 0, "", ""
        if cmd == "lp":
            self.last_printed = Path(args[-1]).name
            return 0, "request id is HP_LaserJet-42 (1 file(s))\n", ""
        if cmd == "lpq":
            if self.last_printed:
                return 0, (
                    "HP_LaserJet is ready and printing\n"
                    "Rank    Owner   Job     File(s)                         Total Size\n"
                    f"active  aayur   42      {self.last_printed}                      1024 bytes\n"), ""
            return 0, "HP_LaserJet is ready\nno entries\n", ""
        if cmd == "osascript":
            script = args[2] if len(args) > 2 else ""
            if script == "get volume settings":
                return 0, ("{output volume:50, input volume:%d, "
                           "alert volume:100, output muted:false}"
                           % self.input_volume), ""
            if script.startswith("set volume input volume"):
                self.input_volume = int(script.rsplit(" ", 1)[-1])
                return 0, "", ""
            if "get the name of every login item" in script:
                return 0, ", ".join(self.login_items), ""
            if "get the path of login item" in script:
                name = re.findall(r'"([^"]*)"', script)[-1]
                return 0, (self.login_items.get(name, "") + "\n"), ""
            if "delete login item" in script:
                name = re.findall(r'"([^"]*)"', script)[-1]
                self.login_items.pop(name, None)
                return 0, "", ""
            if "make login item at end" in script:
                name = script.split('name:"')[1].split('"')[0]
                path = script.split('path:"')[1].split('"')[0]
                self.login_items[name] = path
                return 0, "", ""
            return 1, "", "osascript: unknown script"
        if cmd == "scutil":
            if args[1:3] == ["--nc", "list"]:
                lines = ["Available network connection services:"]
                for name, status in self.vpn.items():
                    lines.append(f"\t***{name} ({status})")
                return 0, "\n".join(lines) + "\n", ""
            if args[1:3] == ["--nc", "start"]:
                wanted = args[3]
                for key in list(self.vpn):
                    if wanted.lower() in key.lower() or key.lower() in wanted.lower():
                        self.vpn[key] = "Connected"
                        break
                else:
                    self.vpn[wanted] = "Connected"
                return 0, "", ""
            if args[1:3] == ["--nc", "stop"]:
                wanted = args[3]
                for key in list(self.vpn):
                    if wanted.lower() in key.lower() or key.lower() in wanted.lower():
                        self.vpn[key] = "Disconnected"
                        break
                else:
                    self.vpn[wanted] = "Disconnected"
                return 0, "", ""
            return 1, "", "scutil: unknown"
        if cmd == "systemsetup":
            if args[1] == "-getusingnetworktime":
                return 0, "Network Time: On\n", ""
            if args[1] == "-getnetworktimeserver":
                return 0, "Network Time Server: time.apple.com\n", ""
            return 1, "", "systemsetup: unknown"
        if cmd == "spctl":
            return 0, "assessments enabled\n", ""
        if cmd == "fdesetup":
            return 0, "FileVault is On.\n", ""
        if cmd == "/usr/libexec/ApplicationFirewall/socketfilterfw":
            return 0, "Firewall is enabled. (State = 1)\n", ""
        if cmd == "csrutil":
            return 0, "System Integrity Protection status: enabled.\n", ""
        if cmd == "sysctl":
            return 0, "kern.boottime: { sec = 1700000000, usec = 0 } Tue Nov 14 22:13:20 2023\n", ""
        if cmd == "dscl":
            return 0, ("daemon  1\nnobody  -2\n_aayur  401\n"
                       "aayur  501\n"), ""
        if cmd.endswith("/airport"):
            return 0, ("     agrCtlRSSI: -55\n     agrExtRSSI: 0\n"
                       "     agrCtlNoise: -92\n          state: running\n"
                       "               SSID: HomeWiFi\n"), ""
        if cmd == "log":
            return 0, (
                "2026-12-04 10:00:00.123456+0530  localhost kernel[0]: (kernel) error message one\n"
                "2026-12-04 10:01:00.123456+0530  localhost Finder[123]: (Finder) something failed\n"), ""
        return -1, "", f"{args[0]} was not found on this Mac."


@pytest.fixture()
def mac_fake(monkeypatch):
    """Patch the one Mac seam with canned commands."""
    fake = FakeMac()
    monkeypatch.setattr(mac, "_mac_run", fake)
    return fake


@pytest.fixture()
def failing_mac(monkeypatch):
    """Every Mac command fails to start — the honest-failure path."""
    def _fail(args, timeout=30):
        return -1, "", f"{args[0]} was not found on this Mac."
    monkeypatch.setattr(mac, "_mac_run", _fail)


@pytest.fixture()
def state_paths(monkeypatch, tmp_path):
    """Point the skills state files (snapshots, counters, maps) at tmp."""
    from core import skills_system6_devices as dev
    from core import skills_system6_diag as diag
    monkeypatch.setattr(dev, "_state_path",
                        lambda name: tmp_path / name)
    monkeypatch.setattr(diag, "_state_path",
                        lambda name: tmp_path / name)
    return tmp_path


def _fake_psutil(monkeypatch):
    """A minimal psutil stand-in (process_iter / Process /
    sensors_battery / io_counters) for the psutil tools."""
    import types

    class NoSuchProcess(Exception):
        pass

    class AccessDenied(Exception):
        pass

    class _Counters:
        def __init__(self, written):
            self.write_bytes = written
            self.read_bytes = 0

    class _Battery:
        percent = 80
        power_plugged = False

    procs: dict[int, "_Proc"] = {}

    class _Proc:
        def __init__(self, pid, name, cpu=55.0, written=1000):
            self.pid = pid
            self._name = name
            self.info = {"name": name}  # psutil.process_iter(attrs) shape
            self._cpu = cpu
            self._written = written
            self._nice = 0
            self._cpu_calls = 0

        def name(self):
            return self._name

        def cpu_percent(self, interval):
            self._cpu_calls += 1
            return 0.0 if self._cpu_calls == 1 else self._cpu

        def memory_info(self):
            class _Mem:
                rss = 400 * 1024 * 1024
            return _Mem()

        def io_counters(self):
            self._written += 5 * 1024 * 1024
            return _Counters(self._written)

        def nice(self, value=None):
            if value is None:
                return self._nice
            self._nice = value

    procs[111] = _Proc(111, "TestApp")
    procs[222] = _Proc(222, "OtherApp")

    module = types.ModuleType("psutil")
    module.NoSuchProcess = NoSuchProcess
    module.AccessDenied = AccessDenied
    module.Process = lambda pid: procs[pid] if pid in procs else (_ for _ in ()).throw(NoSuchProcess(pid))
    module.process_iter = lambda *a, **k: list(procs.values())
    module.sensors_battery = lambda: _Battery()
    module.disk_partitions = lambda all=False: []
    module.disk_usage = lambda mount: (_ for _ in ()).throw(OSError("nope"))
    monkeypatch.setitem(sys.modules, "psutil", module)
    return module


# ---------------------------------------------------------------------------
# Parser tests (pure functions of canned Mac command output)
# ---------------------------------------------------------------------------


def test_parse_launchctl_list():
    jobs = mac._parse_launchctl_list(
        "PID\tStatus\tLabel\n123\t0\tcom.apple.Finder\n-\t0\tcom.example.helper\n-\t78\tcom.example.crashed\n")
    assert jobs == [
        {"label": "com.apple.Finder", "pid": "123", "running": True, "status": 0},
        {"label": "com.example.helper", "pid": None, "running": False, "status": 0},
        {"label": "com.example.crashed", "pid": None, "running": False, "status": 78},
    ]


def test_parse_launchctl_one():
    running = mac._parse_launchctl_list_one(
        '{\n\t"Label" = "com.example.helper";\n\t"LastExitStatus" = 0;\n\t"PID" = 456;\n}\n')
    assert running == {"pid": 456, "running": True, "status": 0}
    stopped = mac._parse_launchctl_list_one(
        '{\n\t"Label" = "com.example.helper";\n\t"LastExitStatus" = 0;\n}\n')
    assert stopped == {"pid": 0, "running": False, "status": 0}
    assert mac._parse_launchctl_list_one("No such process") is None
    assert mac._parse_launchctl_list_one("") is None


def test_parse_ioreg_battery_mah_not_mwh():
    parsed = mac._parse_ioreg_battery(
        '+-o AppleSmartBattery\n    {\n      "DesignCapacity" = 4384\n'
        '      "MaxCapacity" = 4100\n      "CycleCount" = 123\n    }\n')
    assert parsed["design_mah"] == 4384
    assert parsed["max_mah"] == 4100
    assert parsed["cycles"] == 123


def test_parse_pmset_g_and_custom():
    settings = mac._parse_pmset_g(
        "Currently in use:\n displaysleep  10\n hibernatemode  3\n")
    assert settings == {"displaysleep": "10", "hibernatemode": "3"}
    custom = mac._parse_pmset_custom(
        "AC Power:\n displaysleep  10\nBattery Power:\n displaysleep  5\n")
    assert custom == {"ac": {"displaysleep": "10"},
                      "battery": {"displaysleep": "5"}}


def test_parse_pmset_assertions():
    held = mac._parse_pmset_assertions(
        "Assertion status system-wide:\n   UserIsActive                   1\n"
        "   PreventUserIdleSystemSleep     1\n   BackgroundTask                 0\n"
        "Listed by owning process:\n   pid 123(coreaudiod): [0x0000] 00:00:05 PreventUserIdleSystemSleep named: \"audio\"\n")
    assert "UserIsActive (1)" in held
    assert "PreventUserIdleSystemSleep (1)" in held
    assert "BackgroundTask (0)" not in held
    assert "coreaudiod" in " ".join(held)


def test_parse_diskutil_list_and_info():
    disks = mac._parse_diskutil_list(
        "/dev/disk0 (internal, physical):\n"
        "   #:                       TYPE NAME                    SIZE       IDENTIFIER\n"
        "   0:      GUID_partition_scheme                        *1.0 TB     disk0\n"
        "   1:                        EFI ⁨EFI⁩                     314.6 MB   disk0s1\n"
        "/dev/disk2 (external, physical):\n"
        "   0:      GUID_partition_scheme                        *32.0 GB    disk2\n")
    assert disks == [
        {"device": "disk0", "name": "internal, physical", "size": "1.0 TB", "whole": True},
        {"device": "disk2", "name": "external, physical", "size": "32.0 GB", "whole": True},
    ]
    info = mac._parse_diskutil_info(
        "   Device Identifier:        disk2\n"
        "   Device / Media Name:      USB Flash Drive\n"
        "   Volume Name:              My USB\n"
        "   SMART Status:             Not Supported\n"
        "   Solid State:              No\n")
    assert info["volume_name"] == "My USB"
    assert info["smart"] == "Not Supported"


def test_parse_softwareupdate():
    # The real shape: Action rides on the Title line, not on a
    # line of its own — the parser must catch it there.
    pending, needs_restart = mac._parse_softwareupdate_list(
        "* Label: macOS Sonoma 14.5 Update\n"
        "\tTitle: macOS Sonoma 14.5 Update, Version: 14.5, Size: 5234567K, Recommended: YES, Action: restart,\n"
        "* Label: Safari 17.5\n"
        "\tTitle: Safari 17.5, Version: 17.5, Size: 123456K, Recommended: YES, Action: install,\n")
    assert pending == ["macOS Sonoma 14.5 Update", "Safari 17.5"]
    assert needs_restart is True
    pending, needs_restart = mac._parse_softwareupdate_list(
        "* Label: Safari 17.5\n"
        "\tTitle: Safari 17.5, Version: 17.5, Size: 123456K, Recommended: YES, Action: install,\n")
    assert needs_restart is False


def test_parse_scutil_nc_list():
    conns = mac._parse_scutil_nc_list(
        "Available network connection services:\n"
        "\t***VPN (IKEv2) Office VPN (Disconnected)\n"
        "\t***VPN (L2TP) Home VPN (Connected)\n")
    assert conns == [
        {"name": "VPN (IKEv2) Office VPN", "status": "Disconnected"},
        {"name": "VPN (L2TP) Home VPN", "status": "Connected"},
    ]


def test_parse_sp_displays_and_gpus():
    displays = mac._parse_sp_displays(
        {"SPDisplaysDataType": [{"_name": "Color LCD", "sppci_model": "Apple M1 Pro",
                                 "spdisplays_resolution": "1512 x 982 @ 120Hz"}]})
    assert displays == [{"name": "Color LCD",
                         "resolution": "1512 x 982", "main": True}]
    gpus = mac._parse_sp_gpus(
        {"SPDisplaysDataType": [{"_name": "Color LCD", "sppci_model": "Apple M1 Pro"}]})
    assert gpus == ["Apple M1 Pro (unified memory — no separate VRAM figure)"]


def test_parse_boottime():
    when = mac._parse_boottime(
        "kern.boottime: { sec = 1700000000, usec = 0 } Tue Nov 14 22:13:20 2023\n")
    assert when is not None and when.year == 2023
    assert mac._parse_boottime("kern.boottime: garbage\n") is None
    assert mac._parse_boottime("") is None


def test_mac_refusal_sentence():
    msg = mac._mac_refusal("System Restore", "macOS has no system restore")
    assert "System Restore is not available on macOS" in msg
    assert "macOS has no system restore" in msg
    assert mac._is_macos() is False  # plain Linux, no override


def test_mac_run_never_raises(monkeypatch):
    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("nope")))
    rc, out, err = mac._mac_run(["/usr/bin/false"], timeout=1)
    assert rc == -1 and out == "" and "nope" in err
    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired(["x"], 1)))
    rc, out, err = mac._mac_run(["/usr/bin/false"], timeout=1)
    assert rc == -2 and "took longer than" in err


# ---------------------------------------------------------------------------
# Works tools — the darwin branch answers with the Mac equivalent
# ---------------------------------------------------------------------------


def test_list_services_and_service_control(darwin, mac_fake):
    out = list_services()
    assert "com.apple.Finder [RUNNING]" in out
    assert "com.example.crashed [STOPPED] (last exit 78)" in out
    assert "Launchd jobs (your user domain)" in out
    out = service_control("com.example.helper", "start", confirm=True)
    assert "start done" in out and "launchctl confirms it is now running" in out
    out = service_control("com.apple.Finder", "stop", confirm=True)
    assert "stop done" in out and "no longer running" in out
    out = service_control("com.example.nope", "start", confirm=True)
    assert "No launchd job named 'com.example.nope'" in out
    out = service_control("com.example.helper", "restart", confirm=True)
    assert "restart done" in out
    out = service_control("com.example.helper", "status")
    assert "Unknown service action: 'status'" in out


def test_battery_health(darwin, mac_fake):
    out = battery_health()
    assert "Design capacity: 4,384 mAh" in out
    assert "Full-charge capacity now: 4,100 mAh" in out
    assert "93.5% of new" in out
    assert "Charge cycles so far: 123" in out


def test_env_var_via_launchctl(darwin, mac_fake):
    assert "MY_SETTING" in env_var("list")
    assert "hello-value" in env_var("get", "MY_SETTING")
    out = env_var("set", "MY_SETTING", "new-value", confirm=True)
    assert "does NOT survive a logout" in out
    assert "new-value" in env_var("get", "MY_SETTING")


def test_disk_health(darwin, mac_fake):
    out = disk_health()  # no-arg: every physical disk in one report
    assert "APPLE SSD AP0512Q" in out
    assert "— SSD, 1.0 TB, health: Verified" in out
    assert "USB Flash Drive" in out
    assert "health: Not Supported" in out


def test_clean_temp_files_only_tmpdir(darwin, tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    old = tmp_path / "old.tmp"
    old.write_text("x")
    os.utime(old, (time.time() - 10 * 86400, time.time() - 10 * 86400))
    new = tmp_path / "new.tmp"
    new.write_text("y")
    report = clean_temp_files()
    assert "1 file(s) is older than 7 days" in report
    out = clean_temp_files(confirm=True)
    assert "removed 1 old file(s)" in out
    assert not old.exists() and new.exists()


def test_startup_inventory_and_set(darwin, mac_fake, tmp_path, monkeypatch):
    from core import config as _config

    # The disabled store lives next to DATA_DIR — keep it in tmp.
    monkeypatch.setattr(_config, "DATA_DIR", tmp_path / "data")
    items = list_startup_programs()
    assert "Dropbox [Login Items (this user)] — Login Item (/Applications/Dropbox.app)" in items
    assert "Zoom [Login Items (this user)]" in items
    out = set_startup_program("Zoom", enabled=False, confirm=True)
    assert "will no longer start at sign-in" in out
    items = list_startup_programs()
    assert "Zoom" in items and "DISABLED (by VYUK" in items
    out = set_startup_program("Zoom", enabled=True, confirm=True)
    assert "will start at sign-in again" in out
    items = list_startup_programs()
    assert "Zoom [Login Items (this user)]" in items
    assert "DISABLED" not in items


def test_startup_impact_mac(darwin, mac_fake):
    out = startup_impact()
    assert "Login Items (this user)" in out
    assert "Dropbox, Zoom" in out


def test_gpu_info_and_windows_update_status(darwin, mac_fake):
    out = gpu_info()
    assert "Apple M1 Pro" in out
    assert "unified memory" in out
    out = windows_update_status()
    assert "macOS Sonoma 14.5 Update" in out
    assert "Safari 17.5" in out
    assert "A restart IS pending" in out


def test_list_and_set_default_printer(darwin, mac_fake):
    out = list_printers()
    assert "HP_LaserJet (default)" in out and "PDFwriter" in out
    out = set_default_printer("PDFwriter")
    assert "Default printer is now 'PDFwriter'" in out
    assert "PDFwriter (default)" in list_printers()


def test_task_scheduler_control_via_launchctl(darwin, mac_fake):
    out = task_scheduler_control("list")
    assert "com.apple.Finder" in out
    # confirm=True: the handler is confirm-gated in-handler (Tier 1);
    # the funnel passes it after the user approves.
    out = task_scheduler_control("run", "com.example.helper", confirm=True)
    assert "Started scheduled job 'com.example.helper'" in out
    out = task_scheduler_control("disable", "com.example.helper", confirm=True)
    assert "Disabled scheduled job 'com.example.helper'" in out
    out = task_scheduler_control("enable", "com.example.helper", confirm=True)
    assert "Enabled scheduled job 'com.example.helper'" in out
    out = task_scheduler_control("status", "com.example.helper")
    assert "Unknown scheduled-task action: 'status'" in out
    out = task_scheduler_control("run", "com.example.nope", confirm=True)
    assert "No launchd job named 'com.example.nope'" in out


def test_vpn_control_via_scutil(darwin, mac_fake):
    out = vpn_control("status")
    assert "VPN connected: VPN (L2TP) Home VPN." in out
    # confirm=True: connect/disconnect are confirm-gated in-handler.
    out = vpn_control("connect", "Office VPN", confirm=True)
    assert "Connected to VPN 'VPN (IKEv2) Office VPN'" in out
    out = vpn_control("disconnect", "Home VPN", confirm=True)
    assert "VPN disconnected ('VPN (L2TP) Home VPN'" in out


def test_set_screen_timeout_via_pmset(darwin, mac_fake):
    out = set_screen_timeout(30)
    assert "turn off after 30 minute(s)" in out
    assert "set and confirmed" in out
    out = set_screen_timeout(0)
    assert "never turn off" in out
    out = set_screen_timeout(3)
    assert "turn off after 3 minute(s)" in out


def test_system_event_log_via_log(darwin, mac_fake):
    out = system_event_log(count=2)
    assert "error message one" in out
    assert "something failed" in out
    assert "unified log" in out


def test_hardware_info_list_users_list_fonts(darwin, mac_fake, tmp_path):
    (tmp_path / "Library" / "Fonts").mkdir(parents=True)
    (tmp_path / "Library" / "Fonts" / "TestFont.ttf").write_bytes(b"fake font")
    out = hardware_info()
    assert "MacBook Pro" in out
    assert "Apple M1 Pro" in out
    assert "16 GB" in out
    out = list_users()
    assert "aayur" in out
    assert "daemon" not in out
    out = list_fonts()
    assert "TestFont" in out


def test_power_requests_sleep_states(darwin, mac_fake):
    out = power_requests()
    assert "UserIsActive (1)" in out
    assert "coreaudiod" in out
    out = sleep_states()
    assert "hibernatemode: 3" in out
    assert "displaysleep: 10" in out
    assert "ACPI S0–S4" in out


def test_security_status_and_firewall_status(darwin, mac_fake):
    out = security_status()
    assert "Gatekeeper (app notarisation checks): enabled" in out
    assert "FileVault (disk encryption): on" in out
    assert "Firewall: on" in out
    assert "System Integrity Protection status: enabled" in out
    assert "no Microsoft Defender on macOS" in out
    out = firewall_control("status")
    assert "Firewall: on" in out


def test_time_sync_status(darwin, mac_fake):
    out = time_sync_status()
    assert "network time as on" in out
    assert "time.apple.com" in out


def test_startup_time_report(darwin, mac_fake):
    out = startup_time_report()
    assert "Last start-up:" in out
    assert "Uptime since then:" in out
    assert "doesn't record how long each boot took" in out


def test_peripheral_roll_call_and_screen_time(darwin, mac_fake, state_paths):
    out = peripheral_roll_call()
    assert "USB Keyboard" in out and "USB Mouse" in out
    assert "Magic Mouse" in out and "AirPods" in out
    out = screen_time_today()
    assert "only just started counting" in out
    out = screen_time_today()
    assert "away from the keyboard" in out
    assert "2 minutes" in out


def test_wifi_dead_spot_map(darwin, mac_fake, state_paths):
    out = wifi_dead_spot_map("report")
    assert "No readings yet" in out
    out = wifi_dead_spot_map("add_reading", "kitchen")
    assert "Saved: kitchen — 90%" in out  # RSSI -55 -> 2 * (-55 + 100) = 90%
    out = wifi_dead_spot_map("report")
    assert "kitchen" in out
    out = wifi_dead_spot_map("stop")
    assert "Walk stopped" in out


def test_update_restart_planner(darwin, mac_fake, state_paths):
    out = update_restart_planner()
    assert "macOS Sonoma 14.5 Update" in out
    assert "Safari 17.5" in out
    assert "this Mac restarts" in out


def test_mic_control_via_osascript(darwin, mac_fake, monkeypatch):
    from core import skills_system_tuning as tuning
    monkeypatch.setattr(tuning, "_MAC_LAST_INPUT_LEVEL", 50)
    out = mic_control("status")
    assert "input level is 70%" in out
    # confirm=True: mute/unmute/set_level are confirm-gated in-handler.
    out = mic_control("mute", confirm=True)
    assert "Microphone muted (confirmed). Input level is 0%." in out
    out = mic_control("unmute", confirm=True)
    assert "Microphone unmuted — it's live now (confirmed). Input level is 70%." in out
    out = mic_control("set_level", level=40, confirm=True)
    assert "Microphone input level: 70% → 40% (confirmed by reading it back)." in out


def test_monitor_control_list_only(darwin, mac_fake):
    out = monitor_control("list")
    assert "Color LCD" in out
    assert "1512 x 982" in out
    assert "main" in out


def test_monitor_control_move_window_mac_backend_unavailable(
        darwin, mac_fake):
    """M1 (F-4): move_window is no longer a refusal — W-61
    implemented it via MacNative.move_window_to_display, so the
    disposition is "works" (partial tool: list + move). Under
    this Linux fixture the Mac platform backend cannot be
    reached (its Quartz/Accessibility frameworks are absent
    here), so the move degrades to the honest backend-
    unavailable refusal naming macOS — never a crash, never a
    fake success. The move itself working is U-MAC-1: only a
    real Mac proves it."""
    out = monitor_control("move_window", "Color LCD", 2)
    assert "macOS" in out, out
    assert "could not be reached" in out, out
    assert "Listing the displays works" in out, out


def test_safe_eject_all_and_eject_drive(darwin, mac_fake):
    # confirm=True: ejecting is confirm-gated in-handler (Tier 1).
    out = safe_eject_all(confirm=True)
    assert "My USB" in out and "ejected" in out
    # safe_eject_all already ejected disk2 in the fake; put it back
    # so the single-drive path is exercised too.
    mac_fake.ejected.clear()
    out = eject_drive("disk2")
    assert "Ejected 'disk2' safely" in out
    out = eject_drive("disk9")
    assert "There is no drive 'disk9' right now" in out


def test_app_crash_digest(darwin, tmp_path):
    reports = tmp_path / "Library" / "Logs" / "DiagnosticReports"
    reports.mkdir(parents=True)
    (reports / "Finder_2026-12-04-100000_MacBook-Pro.ips").write_text("{}")
    (reports / "Finder_2026-12-04-110000_MacBook-Pro.ips").write_text("{}")
    (reports / "Safari_2026-12-03-090000_MacBook-Pro.crash").write_text("{}")
    out = app_crash_digest(days=7)
    # The grouping key is the report filename stem, timestamp and
    # all — so one app's crashes land in separate groups (a Phase 7
    # nit, not hidden here): each of the 3 files is its own group.
    assert "3 crash report(s) across 3 app(s)" in out
    assert "Finder_2026-12-04-100000_MacBook-Pro" in out
    assert "Safari_2026-12-03-090000_MacBook-Pro" in out


def test_print_file_via_lp(darwin, mac_fake, tmp_path):
    target = tmp_path / "report.txt"
    target.write_text("hello")
    out = print_file(str(target))
    assert "Sent 'report.txt' to the default printer" in out
    assert "confirmed: a job for this file is in the print queue" in out


def test_speak_text_via_say(darwin, monkeypatch):
    from core import skills_plus_voice_focus as voice

    class _Proc:
        def __init__(self, argv, **_k):
            self.argv = argv

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(subprocess, "Popen", _Proc)
    out = speak_text("hello")
    assert "Reading aloud now" in str(out)
    assert out.verified is True
    out = speak_text("")
    assert "nothing to read aloud" in str(out)


def test_set_process_priority_posix(darwin, monkeypatch):
    _fake_psutil(monkeypatch)
    # confirm=True: reprioritising is confirm-gated in-handler.
    out = set_process_priority("TestApp", "idle", confirm=True)
    assert "idle" in out
    assert "normal → idle" in out


def test_top_processes(darwin, monkeypatch):
    _fake_psutil(monkeypatch)
    out = top_processes(by="memory", count=3)
    assert "Top processes by memory" in out
    assert "TestApp" in out


def test_disk_write_hogs(darwin, monkeypatch):
    _fake_psutil(monkeypatch)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    out = disk_write_hogs(seconds=1)
    assert "5.0 MB" in out
    assert "TestApp" in out


def test_battery_drain_detective(darwin, monkeypatch):
    _fake_psutil(monkeypatch)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    out = battery_drain_detective(seconds=5)
    assert "80%" in out
    assert "TestApp — about 55% CPU" in out


def test_portable_tools(darwin, tmp_path, monkeypatch):
    monkeypatch.setattr(disk_index, "DATA_DIR", tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "notes.txt").write_text("hello world")
    (tmp_path / "docs" / "dup.txt").write_text("hello world")
    (tmp_path / "docs" / "other.txt").write_text("different")
    assert "hello world" in search_file_contents("hello", folder=str(tmp_path / "docs"))
    assert "notes.txt" in find_files("*.txt", root=str(tmp_path / "docs"))
    dups = find_duplicates(str(tmp_path / "docs"))
    assert "dup.txt" in dups
    big = largest_files(str(tmp_path / "docs"), limit=1)
    assert "notes.txt" in big or "dup.txt" in big
    out = disk_speed_test(folder=str(tmp_path), megabytes=1)
    assert "MB/s" in out
    out = env_backup(folder=str(tmp_path))
    assert "backed up" in out
    assert list(tmp_path.glob("visor_env_backup_*.json"))
    out = disk_index_status()
    assert "Nothing is indexed yet" in out
    index_files(folders=str(tmp_path / "docs"), rebuild=True)
    found = search_indexed_files("hello")
    assert "notes.txt" in found
    assert "hosts file" in hosts_view()
    assert "PATH" in path_audit()
    assert "drive" in drive_info().lower()


def test_read_pdf_text(darwin, tmp_path):
    # A hand-built one-page PDF (offsets computed, not guessed).
    def _pdf_with_text(text):
        objs = []
        objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
        objs.append(b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                    b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>")
        stream = b"BT /F1 24 Tf 100 700 Td (" + text.encode() + b") Tj ET"
        objs.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
                    + stream + b"\nendstream")
        objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
        out = bytearray(b"%PDF-1.4\n")
        offsets = []
        for i, body in enumerate(objs, start=1):
            offsets.append(len(out))
            out += str(i).encode() + b" 0 obj\n" + body + b"\nendobj\n"
        xref_pos = len(out)
        out += b"xref\n0 6\n"
        out += b"0000000000 65535 f \n"
        for off in offsets:
            out += b"%010d 00000 n \n" % off
        out += (b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n"
                + str(xref_pos).encode() + b"\n%%EOF\n")
        return bytes(out)

    pdf = tmp_path / "hello.pdf"
    pdf.write_bytes(_pdf_with_text("Hello VYUK"))
    out = read_pdf_text(str(pdf))
    assert "Hello VYUK" in out
    out = read_pdf_text(str(tmp_path / "missing.pdf"))
    assert "File not found" in out


# ---------------------------------------------------------------------------
# Refuses tools — the honest Mac sentence, never a fake success
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("call,expected", [
    (lambda: power_plans("list"), "named power plans"),
    (lambda: registry_read("HKCU\\Software"), "no registry"),
    (lambda: list_drivers(), "no per-device driver list"),
    (lambda: list_restore_points(), "System Restore"),
    # Merge note: the state-changing calls below pass confirm=True —
    # the handlers are confirm-gated in-handler (Tier 1 safety fix),
    # and the funnel passes confirm=True after the user approves.
    # The Mac implementation under test is past the gate.
    (lambda: create_restore_point(confirm=True), "System Restore"),
    (lambda: restore_point_before_changes(confirm=True), "System Restore"),
    (lambda: fast_startup_control("status"), "Fast Startup"),
    (lambda: privacy_usage(), "TCC"),
    (lambda: set_focus_assist(True), "Focus"),
    (lambda: list_app_updates(), "winget"),
    (lambda: winget_install("VLC", confirm=True), "winget"),
    (lambda: winget_upgrade_all(confirm=True), "winget"),
    (lambda: list_installed_apps(), "winget"),
    (lambda: uninstall_app("VLC", confirm=True), "winget"),
    (lambda: firewall_control("enable", confirm=True), "needs administrator"),
    (lambda: hibernate_setting("on", confirm=True), "needs administrator"),
])
def test_refusals_name_the_mac_reason(darwin, mac_fake, call, expected):
    out = call()
    text = str(out)
    assert "macOS" in text, text
    assert expected in text, text


# ---------------------------------------------------------------------------
# Partial tools — the mapped half works, the unmapped half refuses
# ---------------------------------------------------------------------------


def test_partial_tools(darwin, mac_fake):
    out = hibernate_setting("status")
    assert "hibernatemode 3" in out
    assert "sleep writes memory to disk" in out
    out = set_screen_timeout(30)
    assert "turn off after 30 minute(s)" in out
    out = startup_time_report()
    assert "Last start-up:" in out
    assert "doesn't record how long each boot took" in out
    out = firewall_control("status")
    assert "Firewall: on" in out
    out = sleep_states()
    assert "hibernatemode: 3" in out
    assert "ACPI S0–S4" in out
    out = security_status()
    assert "Gatekeeper (app notarisation checks): enabled" in out
    assert "no Microsoft Defender on macOS" in out
    out = monitor_control("list")
    assert "Color LCD" in out


# ---------------------------------------------------------------------------
# The census: every tool has a darwin disposition and never claims
# Windows behaviour on macOS
# ---------------------------------------------------------------------------

# tool name -> (disposition, the Mac story in one line).
# Dispositions: works / partial / refuses.
DISPOSITIONS = {
    # services / power
    "battery_health": ("works", "ioreg AppleSmartBattery"),
    "clean_temp_files": ("works", "$TMPDIR only"),
    "disk_health": ("works", "diskutil info"),
    "env_var": ("works", "launchctl getenv/setenv"),
    "find_duplicates": ("works", "portable"),
    "largest_files": ("works", "portable"),
    "list_app_updates": ("refuses", "winget is the Windows package manager (plan 2c)"),
    "list_services": ("works", "launchctl list"),
    "list_startup_programs": ("works", "Login Items + LaunchAgents"),
    "power_plans": ("refuses", "macOS has no named power plans"),
    "registry_read": ("refuses", "macOS has no registry"),
    "service_control": ("works", "launchctl start/stop"),
    "set_startup_program": ("works", "osascript login items / LaunchAgent move, reversible"),
    "winget_install": ("refuses", "winget is the Windows package manager (plan 2c)"),
    "winget_upgrade_all": ("refuses", "winget is the Windows package manager (plan 2c)"),
    # bench / health / inventory / monitor
    "app_crash_digest": ("works", "~/Library/Logs/DiagnosticReports"),
    "battery_drain_detective": ("works", "psutil"),
    "disk_index_status": ("works", "portable sqlite FTS5"),
    "disk_speed_test": ("works", "portable"),
    "disk_write_hogs": ("works", "psutil io_counters (degrades honestly)"),
    "drive_info": ("works", "psutil"),
    "env_backup": ("works", "portable"),
    "fast_startup_control": ("refuses", "no Fast Startup on macOS"),
    "firewall_control": ("partial", "status via socketfilterfw; enable/disable need root"),
    "gpu_info": ("works", "system_profiler SPDisplaysDataType"),
    "hardware_info": ("works", "system_profiler (no motherboard/BIOS)"),
    "hibernate_setting": ("partial", "status via pmset; on/off need sudo"),
    "index_files": ("works", "portable sqlite FTS5"),
    # M1 (F-5): index_photos is a Phase 15 fix-up tool whose
    # handler (core/disk_index.py) walks plain folders with
    # Pillow EXIF + local SQLite — no OS calls at all, so it
    # works on macOS unchanged (folders are plain paths).
    "index_photos": ("works", "portable Pillow EXIF + sqlite; ~/Pictures or any folder"),
    "list_drivers": ("refuses", "no signed-driver inventory; kextstat is deprecated"),
    "list_fonts": ("works", "font dirs"),
    "list_printers": ("works", "lpstat"),
    "list_restore_points": ("refuses", "no System Restore; Time Machine is file backup"),
    "list_users": ("works", "dscl, uid>=500"),
    "monitor_control": ("partial", "list via system_profiler; move_window works via MacNative.move_window_to_display (W-61), backend-unavailable refuses honestly"),
    "peripheral_roll_call": ("works", "system_profiler USB/BT"),
    "power_requests": ("works", "pmset -g assertions"),
    "restore_point_before_changes": ("refuses", "no System Restore"),
    "safe_eject_all": ("works", "diskutil eject"),
    "screen_time_today": ("works", "ioreg HIDIdleTime"),
    "search_file_contents": ("works", "portable"),
    "search_indexed_files": ("works", "portable sqlite FTS5"),
    "security_status": ("partial", "spctl/fdesetup/socketfilterfw/csrutil; no Defender/XProtect status"),
    "set_default_printer": ("works", "lpoptions -d + lpstat verify"),
    "set_screen_timeout": ("partial", "pmset set, read back; fails honestly without admin"),
    "sleep_states": ("partial", "pmset -g; no ACPI S-states on Mac"),
    "startup_impact": ("works", "Mac startup inventory"),
    "startup_time_report": ("partial", "sysctl kern.boottime + uptime; no durations"),
    "system_event_log": ("works", "log show (unified log)"),
    "task_scheduler_control": ("works", "launchctl"),
    "top_processes": ("works", "psutil"),
    "update_restart_planner": ("works", "softwareupdate --list"),
    "vpn_control": ("works", "scutil --nc"),
    "wifi_dead_spot_map": ("works", "airport -I RSSI"),
    "windows_update_status": ("works", "softwareupdate --list"),
    # net / tuning
    "hosts_view": ("works", "portable /etc/hosts"),
    "mic_control": ("works", "osascript input volume"),
    "path_audit": ("works", "portable"),
    "privacy_usage": ("refuses", "TCC database is root-protected, no last-used timestamps"),
    "set_process_priority": ("works", "psutil POSIX nice"),
    "time_sync_status": ("works", "systemsetup"),
    # plus
    "create_restore_point": ("refuses", "no System Restore"),
    "eject_drive": ("works", "diskutil eject"),
    "find_files": ("works", "portable"),
    "list_installed_apps": ("refuses", "winget is the Windows package manager (plan 2c)"),
    "print_file": ("works", "lp + lpq verify"),
    "read_pdf_text": ("works", "portable pypdf"),
    "set_focus_assist": ("refuses", "Focus/DND has no public API or CLI"),
    "speak_text": ("works", "say"),
    "uninstall_app": ("refuses", "winget is the Windows package manager (plan 2c)"),
}

# Minimal safe args per tool for the census run. Destructive tools get
# confirm=True where the darwin branch needs it to reach the Mac path,
# and a name that cannot exist, under failing commands / tmp state.
CENSUS_ARGS = {
    "battery_health": (),
    "clean_temp_files": (),
    "disk_health": (),
    "env_var": ("list",),
    "find_duplicates": (),
    "largest_files": (),
    "list_app_updates": (),
    "list_services": (),
    "list_startup_programs": (),
    "power_plans": ("list",),
    "registry_read": ("HKCU\\Software",),
    "service_control": ("com.example.nope", "status"),
    "set_startup_program": ("NoSuchApp", False),
    "winget_install": ("VLC",),
    "winget_upgrade_all": (),
    "app_crash_digest": (),
    "battery_drain_detective": (),
    "disk_index_status": (),
    "disk_speed_test": (),
    "disk_write_hogs": (),
    "drive_info": (),
    "env_backup": (),
    "fast_startup_control": ("status",),
    "firewall_control": ("status",),
    "gpu_info": (),
    "hardware_info": (),
    "hibernate_setting": ("status",),
    "index_files": (),
    "index_photos": (),
    "list_drivers": (),
    "list_fonts": (),
    "list_printers": (),
    "list_restore_points": (),
    "list_users": (),
    "monitor_control": ("list",),
    "peripheral_roll_call": (),
    "power_requests": (),
    "restore_point_before_changes": (),
    "safe_eject_all": (),
    "screen_time_today": (),
    "search_file_contents": ("hello",),
    "search_indexed_files": ("hello",),
    "security_status": (),
    "set_default_printer": ("NoSuchPrinter",),
    "set_screen_timeout": (30,),
    "sleep_states": (),
    "startup_impact": (),
    "startup_time_report": (),
    "system_event_log": (),
    "task_scheduler_control": ("list",),
    "top_processes": (),
    "update_restart_planner": (),
    "vpn_control": ("status",),
    "wifi_dead_spot_map": ("report",),
    "windows_update_status": (),
    "hosts_view": (),
    "mic_control": ("status",),
    "path_audit": (),
    "privacy_usage": (),
    "set_process_priority": ("TestApp", "idle"),
    "time_sync_status": (),
    "create_restore_point": (),
    "eject_drive": ("disk9",),
    "find_files": ("*.txt",),
    "list_installed_apps": (),
    "print_file": (),
    "read_pdf_text": (),
    "set_focus_assist": (True,),
    "speak_text": ("hello",),
    "uninstall_app": ("NoSuchApp",),
}


def _register_all_tools():
    """(registry, handlers) — a minimal ToolRegistry stand-in that
    records name -> (handler, description) for the eight facades."""
    from core import skills_plus as plus
    from core import skills_system as sys_facade
    from core import skills_system_bench as bench
    from core import skills_system_health as health
    from core import skills_system_inventory as inventory
    from core import skills_system_monitor as monitor
    from core import skills_system_net_admin as net_admin
    from core import skills_system_tuning as tuning

    class _FakeRegistry:
        def __init__(self):
            self.tools: dict[str, tuple] = {}

        def register(self, name, description, parameters, handler):
            self.tools[name] = (handler, description)

    registry = _FakeRegistry()
    for module in (sys_facade, bench, health, inventory, monitor,
                   net_admin, tuning, plus):
        module.register_all(registry)
    return registry.tools


def _census_kwargs(name, tmp_path):
    """Per-tool keyword overrides so the census run is safe on Linux."""
    kw = {}
    if name == "set_startup_program":
        kw["confirm"] = True
    if name == "service_control":
        kw["confirm"] = True
    if name in ("winget_install", "winget_upgrade_all", "uninstall_app"):
        kw["confirm"] = True
    # Merge note: these two are pure actions (no status read), so the
    # census call would hit the in-handler confirm gate and never
    # reach the Mac refusal; confirm=True is what the funnel passes
    # after the user approves.
    if name in ("create_restore_point", "restore_point_before_changes"):
        kw["confirm"] = True
    if name in ("find_duplicates",):
        kw["folder"] = str(tmp_path)
    if name == "largest_files":
        kw["root"] = str(tmp_path)
    if name == "search_file_contents":
        kw["folder"] = str(tmp_path)
    if name == "find_files":
        kw["root"] = str(tmp_path)
    if name == "disk_speed_test":
        kw["folder"] = str(tmp_path)
        kw["megabytes"] = 1
    if name == "env_backup":
        kw["folder"] = str(tmp_path)
    if name == "index_files":
        kw["folders"] = str(tmp_path)
    if name in ("print_file", "read_pdf_text"):
        missing = tmp_path / "missing.txt"
        kw["path"] = str(missing)
    return kw


def test_census_every_tool_has_a_disposition(darwin, tmp_path):
    registry = _register_all_tools()
    assert len(registry) == 70, sorted(registry)
    assert set(registry) == set(DISPOSITIONS), (
        set(registry) ^ set(DISPOSITIONS))
    assert set(DISPOSITIONS) == set(CENSUS_ARGS)


def test_census_no_tool_claims_windows_on_mac(
        darwin, failing_mac, state_paths, tmp_path, monkeypatch):
    """Every handler runs under darwin with all Mac commands failing:
    nothing raises, nothing claims Windows behaviour, and every
    refused tool names macOS in its answer."""
    _fake_psutil(monkeypatch)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    monkeypatch.setattr(disk_index, "DATA_DIR", tmp_path)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    registry = _register_all_tools()
    assert len(registry) == 70
    failures = []
    for name, (handler, _desc) in sorted(registry.items()):
        disposition, _story = DISPOSITIONS[name]
        args = CENSUS_ARGS[name]
        kwargs = _census_kwargs(name, tmp_path)
        try:
            result = handler(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - the census must not raise
            failures.append(f"{name}: raised {type(exc).__name__}: {exc}")
            continue
        text = str(result)
        if not text:
            failures.append(f"{name}: empty result")
            continue
        if "this system is not Windows" in text:
            failures.append(f"{name}: old Windows blanket refusal leaked: {text!r}")
        if disposition == "refuses" and "macOS" not in text:
            failures.append(f"{name}: refusal does not name macOS: {text!r}")
    assert not failures, "\n".join(failures)


def test_facade_descriptions_name_mac(darwin):
    """Registered descriptions say what a tool does on a Mac (or
    that it is Windows-only) — no tool is still advertised as if
    it works the Windows way on a Mac."""
    registry = _register_all_tools()
    for name, (_handler, desc) in registry.items():
        assert desc, f"{name}: no description"
        assert "Mac" in desc or "macOS" in desc, f"{name}: description never mentions Mac: {desc[:120]!r}"
