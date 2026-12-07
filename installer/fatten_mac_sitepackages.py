#!/usr/bin/env python3
"""Fatten thin (single-arch) Mach-O binaries in site-packages into universal2.

Why this exists (Mac installer Phase 1, run #4): the Mac freeze sets
``target_arch="universal2"`` (D-MAC-2), and PyInstaller 6.22.3 refuses to
collect ANY thin extension module in that mode — COLLECT raises
``IncompatibleBinaryArchError: ... is not a fat binary!`` (see
``PyInstaller/building/utils.py::process_collected_binary``: the check is
strict for EXTENSION entries and only advisory for BINARY entries, so a
thin ``.so`` fails the freeze outright while a thin ``.dylib`` would ship
broken Intel runtime instead).

The spec's deviation 2 assumed "universal2 wheels (PySide6, pyobjc,
...)" — that holds for PySide6 and pyobjc, but NOT for most of the tree:
audited 2026-12-07 against the full macOS cp312 dependency closure
(317 wheels/sdists), 23 distributions ship thin arm64 Mach-O files
(152 files): Pillow (8 .so + 18 .dylib), numpy (19 .so), opencv
(1 .so + 16 .dylib), av (67 .so), and 19 more. Pillow, numpy, opencv
and friends ship SEPARATE per-arch macOS wheels (no universal2 wheel
at any version back to 10.0.0) — there is nothing to pin to. So the
workflow fattens the installed tree instead, the same way it fattens
Tesseract: for every thin file, fetch the matching x86_64 wheel of the
SAME version and ``lipo -create`` the pair; where a universal2 wheel of
the same version exists (watchdog, websockets), reinstall that wheel
instead.

What this script does, in order:
  1. Walk site-packages for ``.so`` / ``.dylib`` files and classify each
     as fat / thin arm64 / thin x86_64 by parsing the Mach-O header
     (pure Python — no ``lipo`` needed for detection).
  2. Map every thin file to its distribution + version via RECORD.
  3. Per distribution, ask PyPI for that exact version's files and pick
     the counterpart wheel: a universal2 wheel with the same
     (python tag, abi tag) as the installed wheel wins; otherwise the
     x86_64 wheel with the same tags. (The installed wheel's tags come
     from the distribution's ``WHEEL`` metadata.)
  4. Universal2: ``pip install --force-reinstall --no-deps`` it.
     x86_64: download it, extract it, ``lipo -create`` every thin
     file with its same-path counterpart (via a ``.fat`` temp file,
     never ``-output`` onto an input), and verify both slices with
     ``lipo -archs``.
  5. Re-scan. Any thin file left — a distribution with NO Intel slice
     at all (no x86_64 wheel and no universal2 wheel for that version)
     or a file with no distribution (built from source, e.g.
     llama-cpp-python, which ships no wheels on PyPI) — FAILS LOUDLY
     naming every remaining package / version / file. That is the
     honest stop: the freeze would fail on the first of them anyway,
     and a universal2 app with thin libraries ships broken Intel
     runtime.

Known unfixable-by-design (recorded, not silently skipped):
  * cryptography >= 49 ships arm64-only macOS wheels — handled by a
    darwin-only pin to 48.0.0 in requirements.txt (the last universal2
    wheel; its _rust.abi3.so is verified fat), so this script never
    sees it thin. If the pin is ever removed, this script fails here
    naming cryptography.
  * onnxruntime >= 1.24 ships arm64-only macOS wheels (1.23.0 is the
    last with an x86_64 wheel) — handled by a darwin-only pin to
    1.23.0 in requirements.txt (Decision A, owner delegation,
    2026-12-07), so the x86_64-wheel path above fattens it. If the
    pin is ever removed, this script fails here naming onnxruntime.
  * llama-cpp-python ships no wheels at all — handled by the
    --intel-prefix option (Decision B, owner delegation, 2026-12-07):
    the workflow builds the same version for x86_64 under Rosetta
    into a scratch target dir, and this script lipo's each thin
    llama file with its same-path counterpart from that prefix.
    Without --intel-prefix (or when the prefix lacks the dist), this
    script fails at step 5 naming llama-cpp-python, and run #5 stops
    here instead of failing later inside the freeze.

Runs on the macOS runner only (needs ``lipo`` + network + pip).
Stdlib only. Safe to run twice: already-fat files are skipped, and a
reinstalled universal2 wheel is detected as fat on the re-scan.
"""

import json
import os
import shutil
import struct
import subprocess
import sys
import sysconfig
import tempfile
import urllib.request
import zipfile
from pathlib import Path

# Mach-O magic numbers (big-endian, as stored in the file header).
_FAT_MAGIC = 0xCAFEBABE
_FAT_MAGIC_64 = 0xCAFEBABF
_THIN_MAGICS = (0xFEEDFACE, 0xFEEDFACF, 0xCEFAEDFE, 0xCFFAEDFE)

_CPUTYPE = {
    0x0100000C: "arm64",
    0x01000007: "x86_64",
    0x0000000C: "arm64_32",
    0x00000007: "x86",
}

# A wheel's (python tag, abi tag) must match the installed wheel exactly;
# the platform tag is what we vary (arm64 -> x86_64 / universal2).


def macho_archs(data):
    """Architectures in Mach-O bytes, or None if not a Mach-O binary.

    Returns a tuple such as ("arm64",), ("x86_64",) or
    ("arm64", "x86_64") for a fat binary.
    """
    if len(data) < 8:
        return None
    magic = struct.unpack(">I", data[:4])[0]
    if magic in (_FAT_MAGIC, _FAT_MAGIC_64):
        count = struct.unpack(">I", data[4:8])[0]
        archs = []
        offset = 8
        for _ in range(count):
            if offset + 4 > len(data):
                break
            cputype = struct.unpack(">I", data[offset:offset + 4])[0]
            archs.append(_CPUTYPE.get(cputype, "cpu:%#x" % cputype))
            offset += 20
        return tuple(sorted(set(archs)))
    if magic in _THIN_MAGICS:
        cputype = struct.unpack("<I", data[4:8])[0]
        return (_CPUTYPE.get(cputype, "cpu:%#x" % cputype),)
    return None


def file_archs(path):
    """Architectures of the Mach-O file at *path*, or None."""
    try:
        with open(path, "rb") as handle:
            return macho_archs(handle.read(4096))
    except OSError:
        return None


def _normalise_dist_name(name):
    return name.replace("-", "_").replace(".", "_").lower()


def distribution_map(site_packages):
    """Map installed-file path (relative to site-packages) -> (dist, version).

    Built from each distribution's RECORD (importlib.metadata). Files no
    distribution claims map to nothing and are reported as unknown.
    """
    import importlib.metadata

    mapping = {}
    for dist in importlib.metadata.distributions(path=[str(site_packages)]):
        name = dist.metadata["Name"]
        version = dist.version
        try:
            files = dist.files or []
        except Exception:
            files = []
        for entry in files:
            mapping[str(entry)] = (name, version)
    return mapping


def find_thin_files(site_packages):
    """Thin Mach-O files under site-packages, grouped by distribution.

    Returns ({(dist, version): [Path, ...]}, [Path, ...]) — the second
    element is thin files no distribution claims. Symlinks are resolved
    to their real file and reported once.
    """
    site_packages = Path(site_packages)
    mapping = distribution_map(site_packages)
    by_dist = {}
    unknown = []
    seen_real = set()
    for root, _dirs, files in os.walk(site_packages):
        for name in files:
            if not (name.endswith(".so") or name.endswith(".dylib")):
                continue
            path = Path(root) / name
            real = path.resolve()
            if real in seen_real:
                continue
            seen_real.add(real)
            archs = file_archs(real)
            if archs is None or len(archs) > 1:
                continue  # not Mach-O, or already fat
            rel = str(real.relative_to(site_packages))
            key = mapping.get(rel) or mapping.get(
                rel.replace("/", os.sep))
            if key is None:
                unknown.append(real)
            else:
                by_dist.setdefault(key, []).append(real)
    return by_dist, unknown


def installed_wheel_tags(site_packages, dist_name):
    """(python tag, abi tag) of the installed wheel for *dist_name*.

    Read from the distribution's WHEEL metadata (``Tag:`` lines), e.g.
    ``cp312-cp312-macosx_11_0_arm64`` -> ("cp312", "cp312"). Returns
    None when the distribution was not installed from a wheel (e.g. a
    from-source build) or the tags cannot be read.
    """
    import importlib.metadata

    for dist in importlib.metadata.distributions(path=[str(site_packages)]):
        if _normalise_dist_name(dist.metadata["Name"]) != _normalise_dist_name(dist_name):
            continue
        try:
            wheel_text = dist.read_text("WHEEL") or ""
        except Exception:
            return None
        for line in wheel_text.splitlines():
            if line.startswith("Tag:"):
                tag = line.split(":", 1)[1].strip()
                parts = tag.split("-")
                if len(parts) == 3 and "macosx" in parts[2]:
                    return (parts[0], parts[1])
        return None
    return None


def pypi_files(dist_name, version):
    """File list for one release from the PyPI JSON API."""
    url = ("https://pypi.org/pypi/%s/%s/json"
           % (dist_name.replace("_", "-").lower(), version))
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)["urls"]


def _wheel_tags(filename):
    """(python tag, abi tag, platform tag) of a wheel filename, or None."""
    if not filename.endswith(".whl"):
        return None
    parts = filename[:-4].split("-")
    if len(parts) < 5:
        return None
    return (parts[-3], parts[-2], parts[-1])


def select_counterpart(dist_name, version, py_tag, abi_tag, pypi_urls):
    """Pick the fattening wheel for one thin distribution.

    Returns ("universal2", url, filename) or ("x86_64", url, filename),
    preferring a universal2 wheel with the same (python tag, abi tag)
    as the installed wheel, else the x86_64 wheel with the same tags.
    Returns None when the release ships neither — the distribution has
    no Intel slice at this version.
    """
    universal2 = None
    x86_64 = None
    for entry in pypi_urls:
        filename = entry.get("filename", "")
        tags = _wheel_tags(filename)
        if tags is None:
            continue
        py, abi, plat = tags
        if py != py_tag or abi != abi_tag or "macosx" not in plat:
            continue
        if "universal2" in plat:
            universal2 = (entry["url"], filename)
        elif "x86_64" in plat:
            x86_64 = (entry["url"], filename)
    if universal2 is not None:
        return ("universal2", universal2[0], universal2[1])
    if x86_64 is not None:
        return ("x86_64", x86_64[0], x86_64[1])
    return None


def _download(url, dest_path):
    request = urllib.request.Request(url, headers={"User-Agent": "VYUK-mac-fatten/1.0"})
    with urllib.request.urlopen(request, timeout=120) as response, \
            open(dest_path, "wb") as handle:
        shutil.copyfileobj(response, handle)


def _run(command, what):
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(
            "%s failed (exit %d): %s\n%s"
            % (what, result.returncode, " ".join(command),
               (result.stdout or "") + (result.stderr or "")))
    return result.stdout


def _lipo_archs(path):
    out = _run(["lipo", "-archs", str(path)], "lipo -archs")
    return set(out.split())


def _lipo_create(arm64_path, x86_64_path, out_path):
    _run(["lipo", "-create", str(arm64_path), str(x86_64_path),
          "-output", str(out_path)], "lipo -create")
    archs = _lipo_archs(out_path)
    if "arm64" not in archs or "x86_64" not in archs:
        raise RuntimeError(
            "lipo -create produced %s, not arm64 + x86_64: %s"
            % (sorted(archs), out_path))


def _pip_install(wheel_path):
    _run([sys.executable, "-m", "pip", "install", "--force-reinstall",
          "--no-deps", str(wheel_path)], "pip install (fattened wheel)")


def _fatten_from_intel_prefix(site_packages, intel_prefix, dist, version,
                            files):
    """Lipo thin files with counterparts from an x86_64-built prefix.

    The prefix is a ``pip install --target`` tree built for x86_64
    (e.g. llama-cpp-python under Rosetta — sdist-only, no wheel to
    fetch a counterpart from). Returns True when every file was
    fattened, None when the prefix does not contain this distribution
    at this version (the caller then reports it unfixable), and raises
    RuntimeError — loud, naming the file — when the prefix has the
    distribution but a counterpart is missing or is not an x86_64
    slice: a half-built prefix must never silently pass.
    """
    import importlib.metadata

    intel_prefix = Path(intel_prefix)
    found = False
    for other in importlib.metadata.distributions(path=[str(intel_prefix)]):
        if (_normalise_dist_name(other.metadata["Name"])
                != _normalise_dist_name(dist)):
            continue
        if other.version != version:
            raise RuntimeError(
                "Intel prefix has %s %s but site-packages has %s — "
                "build the same version or the lipo would mix versions"
                % (dist, other.version, version))
        found = True
        break
    if not found:
        return None
    for target in files:
        rel = target.relative_to(site_packages)
        counterpart = intel_prefix / rel
        if not counterpart.is_file():
            raise RuntimeError(
                "Intel prefix has %s %s but no counterpart for %s "
                "(looked for %s) — the Intel build is incomplete"
                % (dist, version, rel, counterpart))
        archs = file_archs(counterpart)
        if archs is None or "x86_64" not in archs:
            raise RuntimeError(
                "Intel prefix counterpart for %s is not an x86_64 slice "
                "(%s: %s) — the Intel build produced the wrong arch"
                % (rel, counterpart, archs))
        fat_path = target.with_suffix(target.suffix + ".fat")
        _lipo_create(target, counterpart, fat_path)
        os.replace(fat_path, target)
        print("  lipo OK (Intel prefix): %s" % rel)
    return True


def fatten_site_packages(site_packages, intel_prefix=None, tmp_root=None):
    """Fatten every thin Mach-O file under *site_packages*.

    *intel_prefix* is an optional directory holding an x86_64-built
    install tree (``pip install --target``) used as the counterpart
    source for distributions with no wheel at all (built from source,
    e.g. llama-cpp-python) — see ``_fatten_from_intel_prefix``.

    Returns (merged, reinstalled, unfixable) where merged is a list of
    (dist, version, n_files) fattened by lipo, reinstalled a list of
    (dist, version) swapped for a universal2 wheel, and unfixable a
    list of (dist, version, [files]) with no Intel slice available.
    Raises SystemExit(1) — via main() — when anything is unfixable.
    """
    site_packages = Path(site_packages)
    by_dist, unknown = find_thin_files(site_packages)
    merged = []
    reinstalled = []
    unfixable = []
    if unknown:
        unfixable.append(("<unknown — no distribution claims these files>",
                          "", [str(p) for p in unknown]))
    workdir = Path(tmp_root) if tmp_root else Path(tempfile.mkdtemp(prefix="mac-fatten-"))
    workdir.mkdir(parents=True, exist_ok=True)
    for (dist, version), files in sorted(by_dist.items()):
        tags = installed_wheel_tags(site_packages, dist)
        if tags is not None:
            py_tag, abi_tag = tags
            try:
                urls = pypi_files(dist, version)
            except Exception as exc:  # noqa: BLE001 — PyPI failure is fatal, not skippable
                raise RuntimeError(
                    "could not list PyPI files for %s %s: %s" % (dist, version, exc))
            choice = select_counterpart(dist, version, py_tag, abi_tag, urls)
            if choice is not None:
                kind, url, filename = choice
                wheel_path = workdir / filename
                print("fattening %s %s (%d thin files) via %s wheel %s"
                      % (dist, version, len(files), kind, filename))
                _download(url, wheel_path)
                if kind == "universal2":
                    _pip_install(wheel_path)
                    reinstalled.append((dist, version))
                    continue
                # x86_64 wheel: lipo every thin file with its same-path slice.
                extract_dir = workdir / ("x86_64-" + dist)
                with zipfile.ZipFile(wheel_path) as archive:
                    archive.extractall(extract_dir)
                for target in files:
                    rel = target.relative_to(site_packages)
                    counterpart = extract_dir / rel
                    if not counterpart.is_file():
                        raise RuntimeError(
                            "x86_64 wheel %s has no counterpart for %s"
                            % (filename, rel))
                    fat_path = target.with_suffix(target.suffix + ".fat")
                    _lipo_create(target, counterpart, fat_path)
                    os.replace(fat_path, target)
                    print("  lipo OK: %s" % rel)
                merged.append((dist, version, len(files)))
                continue
        # No PyPI counterpart — built from source (no wheel at all) or
        # no Intel wheel at this version. The Intel prefix is the last
        # chance before this distribution is unfixable.
        if intel_prefix is not None:
            print("fattening %s %s (%d thin files) via Intel prefix %s"
                  % (dist, version, len(files), intel_prefix))
            fattened = _fatten_from_intel_prefix(
                site_packages, intel_prefix, dist, version, files)
            if fattened:
                merged.append((dist, version, len(files)))
                continue
        unfixable.append((dist, version, [str(p) for p in files]))
    return merged, reinstalled, unfixable


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    site_packages = None
    intel_prefix = None
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--intel-prefix":
            if index + 1 >= len(argv):
                print("FAIL: --intel-prefix needs a directory argument")
                return 2
            intel_prefix = argv[index + 1]
            index += 2
        elif arg.startswith("--intel-prefix="):
            intel_prefix = arg.split("=", 1)[1]
            index += 1
        elif site_packages is None:
            site_packages = arg
            index += 1
        else:
            print("FAIL: unexpected argument %r" % arg)
            return 2
    if site_packages is None:
        site_packages = sysconfig.get_path("purelib")
    print("fattening thin Mach-O binaries under %s" % site_packages)
    if intel_prefix is not None:
        print("Intel prefix (from-source counterparts): %s" % intel_prefix)
    merged, reinstalled, unfixable = fatten_site_packages(
        Path(site_packages), intel_prefix=intel_prefix)
    for dist, version, count in merged:
        print("MERGED %s %s: %d files now universal2" % (dist, version, count))
    for dist, version in reinstalled:
        print("REINSTALLED %s %s: universal2 wheel" % (dist, version))
    if unfixable:
        print("FAIL: %d distribution(s) have thin binaries with NO Intel "
              "slice — no x86_64 wheel and no universal2 wheel for the "
              "installed version, or no wheel at all:" % len(unfixable))
        for dist, version, files in unfixable:
            print("  %s %s:" % (dist, version))
            for path in files:
                print("    %s" % path)
        print("Fix by pinning the distribution to a version with a "
              "universal2 / x86_64 macOS wheel, building the Intel slice "
              "from source (pass its install tree with --intel-prefix), "
              "or excluding it from the freeze — then re-run. "
              "Do NOT weaken the universal2 check to get past this.")
        return 1
    # Re-scan: the work above must have left nothing thin behind.
    by_dist, unknown = find_thin_files(site_packages)
    remaining = sum(len(v) for v in by_dist.values()) + len(unknown)
    if remaining:
        print("FAIL: %d thin file(s) remain after fattening — refusing a "
              "half-native freeze:" % remaining)
        for (dist, version), files in sorted(by_dist.items()):
            for path in files:
                print("  %s %s: %s" % (dist, version, path))
        for path in unknown:
            print("  <unknown>: %s" % path)
        return 1
    print("OK: no thin Mach-O binaries remain under %s" % site_packages)
    return 0


if __name__ == "__main__":
    sys.exit(main())
