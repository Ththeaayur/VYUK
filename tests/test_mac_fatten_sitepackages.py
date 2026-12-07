"""Tests for installer/fatten_mac_sitepackages.py (Mac installer Phase 1,
run #4 fix): the universal2 freeze refuses thin extension modules, so the
workflow fattens the installed site-packages before freezing.

All tests run on Linux: Mach-O parsing and wheel selection are pure
Python; the ``lipo`` / ``pip`` / network calls are stubbed. The real
``lipo -create`` on the runner is what run #5 proves.
"""

import importlib.util
import struct
import sys
from pathlib import Path

import pytest

TREE_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TREE_ROOT / "installer"))

import fatten_mac_sitepackages as fatten  # noqa: E402


# ---------------------------------------------------------------------------
# Mach-O fixtures (same magic convention as test_mac_phase7_spec.py's
# _fake_macho: CAFEBABE fat, CFFAEDFE thin 64-bit)
# ---------------------------------------------------------------------------

def _thin_arm64_bytes():
    return bytes.fromhex("CFFAEDFE") + struct.pack("<I", 0x0100000C) + b"\x00" * 24


def _thin_x86_64_bytes():
    return bytes.fromhex("CFFAEDFE") + struct.pack("<I", 0x01000007) + b"\x00" * 24


def _fat_bytes():
    out = bytearray(bytes.fromhex("CAFEBABE") + struct.pack(">I", 2))
    for cputype in (0x01000007, 0x0100000C):  # x86_64, arm64
        out += struct.pack(">I", cputype) + b"\x00" * 16
    return bytes(out)


def test_macho_archs_thin_and_fat_and_not_macho():
    assert fatten.macho_archs(_thin_arm64_bytes()) == ("arm64",)
    assert fatten.macho_archs(_thin_x86_64_bytes()) == ("x86_64",)
    assert fatten.macho_archs(_fat_bytes()) == ("arm64", "x86_64")
    assert fatten.macho_archs(b"not a mach-o file at all") is None
    assert fatten.macho_archs(b"") is None


# ---------------------------------------------------------------------------
# Wheel selection — canned PyPI data, filenames taken from the real
# 2026-12-07 audit (no network in these tests)
# ---------------------------------------------------------------------------

def _pypi_entry(filename):
    return {"filename": filename,
            "url": "https://files.pythonhosted.org/packages/xx/" + filename}


WEBSOCKETS_17_4 = [
    _pypi_entry("websockets-17.4-cp311-cp311-macosx_10_9_universal2.whl"),
    _pypi_entry("websockets-17.4-cp311-cp311-macosx_10_9_x86_64.whl"),
    _pypi_entry("websockets-17.4-cp311-cp311-macosx_11_0_arm64.whl"),
    _pypi_entry("websockets-17.4-cp311-cp311-macosx_10_9_universal2.whl"),
]

PILLOW_13_0 = [
    _pypi_entry("pillow-13.0.0-cp312-cp312-macosx_10_13_x86_64.whl"),
    _pypi_entry("pillow-13.0.0-cp312-cp312-macosx_11_0_arm64.whl"),
    _pypi_entry("pillow-13.0.0-cp311-cp311-macosx_10_10_x86_64.whl"),
]

CRYPTOGRAPHY_51_0_1 = [
    _pypi_entry("cryptography-51.0.1-cp311-abi3-macosx_11_0_arm64.whl"),
    _pypi_entry("cryptography-51.0.1-cp39-abi3-macosx_11_0_arm64.whl"),
]

ONNXRUNTIME_1_23_0 = [
    _pypi_entry("onnxruntime-1.23.0-cp312-cp312-macosx_13_0_arm64.whl"),
    _pypi_entry("onnxruntime-1.23.0-cp312-cp312-macosx_13_0_x86_64.whl"),
    _pypi_entry("onnxruntime-1.23.0-cp311-cp311-macosx_13_0_x86_64.whl"),
]

ONNXRUNTIME_1_32_0 = [
    _pypi_entry("onnxruntime-1.32.0-cp312-cp312-macosx_14_0_arm64.whl"),
    _pypi_entry("onnxruntime-1.32.0-cp313-cp313-macosx_14_0_arm64.whl"),
]


def test_select_counterpart_onnxruntime_1_23_0_has_x86_64():
    # Decision A (owner delegation, 2026-12-07): the darwin pin to
    # 1.23.0 is the last version with an x86_64 macOS wheel — the
    # fatten step must be able to lipo-merge it. Filenames are the
    # real ones from the PyPI JSON for 1.23.0.
    kind, _url, filename = fatten.select_counterpart(
        "onnxruntime", "1.23.0", "cp312", "cp312", ONNXRUNTIME_1_23_0)
    assert kind == "x86_64"
    assert filename == "onnxruntime-1.23.0-cp312-cp312-macosx_13_0_x86_64.whl"


def test_select_counterpart_prefers_universal2():
    kind, _url, filename = fatten.select_counterpart(
        "websockets", "17.4", "cp311", "cp311", WEBSOCKETS_17_4)
    assert kind == "universal2"
    assert "universal2" in filename


def test_select_counterpart_x86_64_matches_installed_tags():
    kind, _url, filename = fatten.select_counterpart(
        "pillow", "13.0.0", "cp312", "cp312", PILLOW_13_0)
    assert kind == "x86_64"
    # Same (python tag, abi tag) as the installed wheel — NOT the cp311 one.
    assert filename == "pillow-13.0.0-cp312-cp312-macosx_10_13_x86_64.whl"


def test_select_counterpart_none_when_no_intel_slice():
    # cryptography 51.0.1: arm64-only wheels (49+ dropped the Intel wheel).
    assert fatten.select_counterpart(
        "cryptography", "51.0.1", "cp311", "abi3",
        CRYPTOGRAPHY_51_0_1) is None
    # onnxruntime 1.32.0: arm64-only wheels (1.23.0 was the last with one).
    assert fatten.select_counterpart(
        "onnxruntime", "1.32.0", "cp312", "cp312",
        ONNXRUNTIME_1_32_0) is None


# ---------------------------------------------------------------------------
# Fake site-packages trees
# ---------------------------------------------------------------------------

def _make_dist(site_packages, dist_name, version, files, wheel_tag=None):
    """Create a fake installed distribution: dist-info + RECORD + files."""
    dist_dir = site_packages / ("%s-%s.dist-info"
                                % (dist_name.replace("-", "_"), version))
    dist_dir.mkdir(parents=True)
    (dist_dir / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: %s\nVersion: %s\n" % (dist_name, version),
        encoding="utf-8")
    if wheel_tag is not None:
        (dist_dir / "WHEEL").write_text(
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: false\n"
            "Tag: %s\n" % wheel_tag, encoding="utf-8")
    record_lines = []
    for rel, content in files.items():
        target = site_packages / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        record_lines.append("%s,," % rel)
    (dist_dir / "RECORD").write_text("\n".join(record_lines) + "\n",
                                     encoding="utf-8")


def test_find_thin_files_groups_by_distribution(tmp_path):
    site_packages = tmp_path / "site-packages"
    _make_dist(site_packages, "pillow", "13.0.0", {
        "PIL/_imaging.cpython-312-darwin.so": _thin_arm64_bytes(),
        "PIL/_avif.cpython-312-darwin.so": _thin_arm64_bytes(),
        "PIL/_already_fat.so": _fat_bytes(),
    })
    _make_dist(site_packages, "lxml", "6.2.1", {
        "lxml/etree.cpython-312-darwin.so": _fat_bytes(),
    })
    # A thin file no distribution claims (stray build output).
    stray = site_packages / "stray.cpython-312-darwin.so"
    stray.write_bytes(_thin_arm64_bytes())
    by_dist, unknown = fatten.find_thin_files(site_packages)
    assert sorted(str(p.name) for p in by_dist[("pillow", "13.0.0")]) == [
        "_avif.cpython-312-darwin.so", "_imaging.cpython-312-darwin.so"]
    assert ("lxml", "6.2.1") not in by_dist  # already fat: nothing to do
    assert unknown == [stray]


def test_installed_wheel_tags_from_wheel_metadata(tmp_path):
    site_packages = tmp_path / "site-packages"
    _make_dist(site_packages, "pillow", "13.0.0", {},
               wheel_tag="cp312-cp312-macosx_11_0_arm64")
    assert fatten.installed_wheel_tags(site_packages, "pillow") == (
        "cp312", "cp312")
    _make_dist(site_packages, "llama_cpp_python", "0.3.38", {})
    # Built from source: no WHEEL metadata, so no tags to match on.
    assert fatten.installed_wheel_tags(site_packages, "llama_cpp_python") is None


# ---------------------------------------------------------------------------
# End-to-end fattening with stubbed lipo / pip / PyPI
# ---------------------------------------------------------------------------

def _stub_fatten(monkeypatch, pypi_map, downloads):
    """Stub out network + lipo + pip so fattening runs on Linux."""
    def fake_pypi(dist, version):
        return pypi_map[(dist, version)]

    def fake_download(url, dest):
        downloads.append(url)
        # The "downloaded" wheel is a zip holding the x86_64 slice at the
        # same relative path as the installed thin file.
        import zipfile
        with zipfile.ZipFile(dest, "w") as archive:
            archive.writestr("PIL/_imaging.cpython-312-darwin.so",
                             _thin_x86_64_bytes())

    def fake_lipo_create(arm64_path, x86_64_path, out_path):
        Path(out_path).write_bytes(_fat_bytes())

    def fake_lipo_archs(path):
        return {"arm64", "x86_64"}

    def fake_pip_install(wheel_path):
        downloads.append("pip-install:%s" % Path(wheel_path).name)

    monkeypatch.setattr(fatten, "pypi_files", fake_pypi)
    monkeypatch.setattr(fatten, "_download", fake_download)
    monkeypatch.setattr(fatten, "_lipo_create", fake_lipo_create)
    monkeypatch.setattr(fatten, "_lipo_archs", fake_lipo_archs)
    monkeypatch.setattr(fatten, "_pip_install", fake_pip_install)


def test_fatten_merges_and_fails_loudly_on_unfixable(tmp_path, monkeypatch):
    site_packages = tmp_path / "site-packages"
    _make_dist(site_packages, "pillow", "13.0.0", {
        "PIL/_imaging.cpython-312-darwin.so": _thin_arm64_bytes(),
    }, wheel_tag="cp312-cp312-macosx_11_0_arm64")
    _make_dist(site_packages, "cryptography", "51.0.1", {
        "cryptography/hazmat/bindings/_rust.abi3.so": _thin_arm64_bytes(),
    }, wheel_tag="cp311-abi3-macosx_11_0_arm64")
    downloads = []
    _stub_fatten(monkeypatch, {
        ("pillow", "13.0.0"): PILLOW_13_0,
        ("cryptography", "51.0.1"): CRYPTOGRAPHY_51_0_1,
    }, downloads)
    merged, reinstalled, unfixable = fatten.fatten_site_packages(
        site_packages, tmp_root=str(tmp_path / "work"))
    assert merged == [("pillow", "13.0.0", 1)]
    assert reinstalled == []
    assert [u[0] for u in unfixable] == ["cryptography"]
    assert "pillow-13.0.0-cp312-cp312-macosx_10_13_x86_64.whl" in downloads[0]
    # The merged file is fat now (the stub wrote fat bytes).
    assert fatten.file_archs(
        site_packages / "PIL/_imaging.cpython-312-darwin.so") == (
            "arm64", "x86_64")
    # main() refuses to exit 0 while anything is unfixable.
    assert fatten.main([str(site_packages)]) == 1


def test_main_exits_zero_when_everything_fattens(tmp_path, monkeypatch):
    site_packages = tmp_path / "site-packages"
    _make_dist(site_packages, "pillow", "13.0.0", {
        "PIL/_imaging.cpython-312-darwin.so": _thin_arm64_bytes(),
    }, wheel_tag="cp312-cp312-macosx_11_0_arm64")
    downloads = []
    _stub_fatten(monkeypatch, {("pillow", "13.0.0"): PILLOW_13_0}, downloads)
    assert fatten.main([str(site_packages)]) == 0


def test_main_exits_zero_when_nothing_is_thin(tmp_path):
    site_packages = tmp_path / "site-packages"
    _make_dist(site_packages, "lxml", "6.2.1", {
        "lxml/etree.cpython-312-darwin.so": _fat_bytes(),
    })
    assert fatten.main([str(site_packages)]) == 0


# ---------------------------------------------------------------------------
# Intel-prefix fattening (Decision B): from-source distributions such
# as llama-cpp-python have no wheel to fetch a counterpart from, so
# the workflow builds the same version for x86_64 under Rosetta into
# a scratch target dir and the helper lipo's from there.
# ---------------------------------------------------------------------------

_LLAMA_LIBS = {
    "llama_cpp/lib/libllama.dylib": _thin_arm64_bytes(),
    "llama_cpp/lib/libggml.dylib": _thin_arm64_bytes(),
    "llama_cpp/lib/libmtmd.dylib": _thin_arm64_bytes(),
}

_LLAMA_LIBS_INTEL = {
    "llama_cpp/lib/libllama.dylib": _thin_x86_64_bytes(),
    "llama_cpp/lib/libggml.dylib": _thin_x86_64_bytes(),
    "llama_cpp/lib/libmtmd.dylib": _thin_x86_64_bytes(),
}


def _stub_intel(monkeypatch):
    """Stub lipo only; PyPI must never be consulted for sdist dists."""
    def fake_pypi(dist, version):
        raise AssertionError(
            "pypi_files must not be called for %s %s (sdist-only)"
            % (dist, version))

    def fake_lipo_create(arm64_path, x86_64_path, out_path):
        Path(out_path).write_bytes(_fat_bytes())

    def fake_lipo_archs(path):
        return {"arm64", "x86_64"}

    monkeypatch.setattr(fatten, "pypi_files", fake_pypi)
    monkeypatch.setattr(fatten, "_lipo_create", fake_lipo_create)
    monkeypatch.setattr(fatten, "_lipo_archs", fake_lipo_archs)


def test_fatten_from_intel_prefix_for_sdist_dist(tmp_path, monkeypatch):
    site_packages = tmp_path / "site-packages"
    # Built from source on the runner: RECORD but no WHEEL file.
    _make_dist(site_packages, "llama_cpp_python", "0.3.38", _LLAMA_LIBS)
    intel_prefix = tmp_path / ".intel-llama"
    _make_dist(intel_prefix, "llama_cpp_python", "0.3.38",
               _LLAMA_LIBS_INTEL)
    _stub_intel(monkeypatch)
    merged, reinstalled, unfixable = fatten.fatten_site_packages(
        site_packages, intel_prefix=str(intel_prefix),
        tmp_root=str(tmp_path / "work"))
    assert merged == [("llama_cpp_python", "0.3.38", 3)]
    assert reinstalled == []
    assert unfixable == []
    for rel in _LLAMA_LIBS:
        assert fatten.file_archs(site_packages / rel) == ("arm64", "x86_64")


def test_intel_prefix_missing_counterpart_fails_loudly(tmp_path, monkeypatch):
    site_packages = tmp_path / "site-packages"
    _make_dist(site_packages, "llama_cpp_python", "0.3.38", _LLAMA_LIBS)
    intel_prefix = tmp_path / ".intel-llama"
    partial = dict(_LLAMA_LIBS_INTEL)
    del partial["llama_cpp/lib/libmtmd.dylib"]  # incomplete Intel build
    _make_dist(intel_prefix, "llama_cpp_python", "0.3.38", partial)
    _stub_intel(monkeypatch)
    with pytest.raises(RuntimeError, match="no counterpart for"):
        fatten.fatten_site_packages(
            site_packages, intel_prefix=str(intel_prefix),
            tmp_root=str(tmp_path / "work"))


def test_intel_prefix_version_mismatch_fails_loudly(tmp_path, monkeypatch):
    site_packages = tmp_path / "site-packages"
    _make_dist(site_packages, "llama_cpp_python", "0.3.38", _LLAMA_LIBS)
    intel_prefix = tmp_path / ".intel-llama"
    _make_dist(intel_prefix, "llama_cpp_python", "0.3.37",
               _LLAMA_LIBS_INTEL)
    _stub_intel(monkeypatch)
    with pytest.raises(RuntimeError, match="same version"):
        fatten.fatten_site_packages(
            site_packages, intel_prefix=str(intel_prefix),
            tmp_root=str(tmp_path / "work"))


def test_intel_prefix_absent_dist_stays_unfixable(tmp_path, monkeypatch):
    site_packages = tmp_path / "site-packages"
    _make_dist(site_packages, "llama_cpp_python", "0.3.38", _LLAMA_LIBS)
    intel_prefix = tmp_path / ".intel-llama"
    intel_prefix.mkdir()  # empty prefix: no llama build at all
    _stub_intel(monkeypatch)
    merged, _reinstalled, unfixable = fatten.fatten_site_packages(
        site_packages, intel_prefix=str(intel_prefix),
        tmp_root=str(tmp_path / "work"))
    assert merged == []
    assert [u[0] for u in unfixable] == ["llama_cpp_python"]


def test_main_accepts_intel_prefix_flag(tmp_path, monkeypatch):
    site_packages = tmp_path / "site-packages"
    _make_dist(site_packages, "llama_cpp_python", "0.3.38", _LLAMA_LIBS)
    intel_prefix = tmp_path / ".intel-llama"
    _make_dist(intel_prefix, "llama_cpp_python", "0.3.38",
               _LLAMA_LIBS_INTEL)
    _stub_intel(monkeypatch)
    assert fatten.main([str(site_packages),
                        "--intel-prefix", str(intel_prefix)]) == 0
    # And the = form, with the flag before the positional argument.
    site_packages2 = tmp_path / "site-packages2"
    _make_dist(site_packages2, "llama_cpp_python", "0.3.38", _LLAMA_LIBS)
    assert fatten.main(["--intel-prefix=%s" % intel_prefix,
                        str(site_packages2)]) == 0
