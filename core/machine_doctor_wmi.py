"""Phase 15 (15.2) — Windows readers for core/machine_doctor.py.

The machine doctor was staged with INJECTED reader callables and
no callers: "Platform readers (WMI/sysfs) belong in the coordinator
layer, not here." This module is that layer. It reads through CIM
(the modern WMI surface) via PowerShell's Get-CimInstance, parsed
as JSON — no new dependency, no bundled binary.

Contract (machine_doctor's reader contracts, verbatim):
- battery: {"design_capacity_mwh", "full_charge_mwh", "source"}
- disk: {"smart_status", "predictive_failure", "reallocated_sectors",
  "pending_sectors", "source"}
- gpu: [{"name", "driver_version", "source"}]
- temperatures: [{"sensor", "value_c", "source"}]

Every reader returns None when its sensor is unavailable — on a
non-Windows machine, when PowerShell is missing, when a CIM class
is absent, or when a query fails. A reader NEVER raises and NEVER
guesses: an unknown sensor is "unknown" in the doctor, never an
alarm and never a guessed value. Thresholds are the doctor's own
(battery 25%, temp 95 C, disk failing-set only) and are not
re-decided here.
"""

from __future__ import annotations

import json
import subprocess
import sys

_SOURCE = "wmi/cim"


def _cim(query: str, *, namespace: str | None = None, timeout: int = 30):
    """Run one Get-CimInstance query; parsed JSON rows, or None.

    Returns a list of row dicts (a single object is wrapped), or
    None when anything at all goes wrong — the caller treats None
    as "unknown sensor", never as an error to surface.
    """
    if not sys.platform.startswith("win"):
        return None
    command = "Get-CimInstance -Query '%s'" % query.replace("'", "''")
    if namespace:
        command += " -Namespace '%s'" % namespace.replace("'", "''")
    command += " | ConvertTo-Json -Compress -Depth 2"
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive",
             "-Command", command],
            capture_output=True, text=True, timeout=timeout)
    except Exception:  # noqa: BLE001 — no PowerShell, no reading
        return None
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        return None
    try:
        parsed = json.loads(proc.stdout)
    except ValueError:
        return None
    if parsed is None:
        return None
    if isinstance(parsed, dict):
        return [parsed]
    if isinstance(parsed, list):
        return parsed
    return None


def read_battery() -> dict | None:
    """Win32_Battery capacities (mWh) — wear = (design - full)/design."""
    rows = _cim("SELECT DesignCapacity, FullChargeCapacity "
                "FROM Win32_Battery")
    if not rows:
        return None
    row = rows[0]
    design = row.get("DesignCapacity")
    full = row.get("FullChargeCapacity")
    if not isinstance(design, (int, float)) or design <= 0:
        return None
    if not isinstance(full, (int, float)):
        return None
    return {"design_capacity_mwh": design, "full_charge_mwh": full,
            "source": _SOURCE}


def read_disk() -> dict | None:
    """Disk health: Win32_DiskDrive status + predictive-failure flag.

    Win32_DiskDrive Status "Pred Fail" is the failing signal; the
    root\\wmi MSStorageDriver_FailurePredictStatus class carries the
    explicit PredictFailure flag. Either one failing is "failing";
    anything else is "not failing" — raw counters are reported,
    never alarmed on (the doctor's rule).
    """
    rows = _cim("SELECT Status FROM Win32_DiskDrive")
    if not rows:
        return None
    status = str((rows[0] or {}).get("Status") or "").strip()
    smart = "failing" if status.lower() in ("pred fail", "failed",
                                            "failing", "bad") else "ok"
    predictive = False
    pred_rows = _cim(
        "SELECT PredictFailure FROM MSStorageDriver_FailurePredictStatus",
        namespace=r"root\wmi")
    if pred_rows:
        for row in pred_rows:
            if isinstance(row, dict) and row.get("PredictFailure") is True:
                predictive = True
    if predictive:
        smart = "failing"
    return {"smart_status": smart, "predictive_failure": predictive,
            "reallocated_sectors": None, "pending_sectors": None,
            "source": _SOURCE}


def read_gpu() -> list[dict] | None:
    """Win32_VideoController name + driver version (reported only —
    the doctor holds no known-good version table, so it never warns
    that a driver is old)."""
    rows = _cim("SELECT Name, DriverVersion FROM Win32_VideoController")
    if not rows:
        return None
    gpus = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("Name") or "").strip()
        if not name:
            continue
        gpus.append({"name": name,
                     "driver_version": str(row.get("DriverVersion") or ""),
                     "source": _SOURCE})
    return gpus or None


def read_temperatures() -> list[dict] | None:
    """MSAcpi_ThermalZoneTemperature, tenths of Kelvin -> Celsius."""
    rows = _cim("SELECT InstanceName, CurrentTemperature "
                "FROM MSAcpi_ThermalZoneTemperature",
                namespace=r"root\wmi")
    if not rows:
        return None
    readings = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw = row.get("CurrentTemperature")
        if not isinstance(raw, (int, float)):
            continue
        # Tenths of Kelvin; 2732 = 0 C. Values below freezing or
        # above boiling are sensor nonsense, not a temperature.
        celsius = raw / 10.0 - 273.15
        if celsius < -20 or celsius > 150:
            continue
        readings.append({
            "sensor": str(row.get("InstanceName") or "thermal zone"),
            "value_c": round(celsius, 1),
            "source": _SOURCE})
    return readings or None


def wmi_readers() -> dict:
    """The reader dict core/machine_doctor.MachineDoctor expects."""
    return {
        "battery": read_battery,
        "disk": read_disk,
        "gpu": read_gpu,
        "temperatures": read_temperatures,
    }


def run_machine_doctor_with_wmi() -> dict:
    """MachineDoctor.run() with the real Windows readers wired in.

    On a machine without WMI/PowerShell every sensor reads unknown
    — the doctor still runs and still reports, it just warns about
    nothing, which is the honest answer when nothing can be read.
    """
    from .machine_doctor import MachineDoctor

    return MachineDoctor(wmi_readers()).run()
