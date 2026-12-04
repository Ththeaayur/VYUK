"""Mac Phase 1 — GUI smoke (headless / offscreen, Linux-verified only).

Proves, as far as a headless Linux run can:
  * the bundled Sora fonts load and are visible to Qt;
  * DWM backdrops are an honest no-op off Windows;
  * the Home window (MainWindow) constructs, shows, resizes and
    closes under VYUK_PLATFORM=darwin;
  * the macOS Python 3.12 launcher gate refuses a non-3.12
    interpreter on darwin with the version found (and only on
    darwin — Windows/Linux source runs are untouched).

UNVERIFIED here by design (no Mac exists — D-MAC-6): the real
macOS dock icon, real Retina rendering, real window
compositing, and the actual first launch on a Mac. Those are
Phase 8 / final-field-check items, never claimed by this file.
"""

import os
import sys
from unittest import mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module", autouse=True)
def _darwin_platform():
    """VYUK_PLATFORM=darwin only while THIS file's tests run.

    The module-level assignment this replaces leaked into every
    test file collected after this one — pytest imports all
    modules before running any test, and teardown_module only
    undoes the leak after this file's own tests finish. Any
    tool that honours the override (skills_mac._is_macos,
    core.platform._requested_platform) then took darwin
    branches inside Windows-behaviour tests that run earlier
    in the session (Mac Phase 6 Group D exposed this: 10
    test_tools_loopholes failures for print_file / speak_text
    / focus_assist / eject_drive). Same coverage, no leak:
    the env is set before this file's first test and restored
    after its last, and the backend cache is reset too, as
    teardown_module did — get_backend() caches the MacBackend
    the moment any test here asks for it, and restoring the
    env alone would not drop it."""
    old = os.environ.get("VYUK_PLATFORM")
    os.environ["VYUK_PLATFORM"] = "darwin"
    yield
    if old is None:
        os.environ.pop("VYUK_PLATFORM", None)
    else:
        os.environ["VYUK_PLATFORM"] = old
    from core.platform import reset_backend_cache

    reset_backend_cache()

from PySide6.QtGui import QFontDatabase  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


def _qt_app():
    return QApplication.instance() or QApplication([])


def test_bundled_sora_fonts_load():
    import main  # noqa: F401 — registers voice_assistant
    _qt_app()
    from voice_assistant.gui.style import load_bundled_fonts
    assert load_bundled_fonts() is True
    assert "Sora" in QFontDatabase.families()


def test_dwm_backdrop_is_noop_off_windows():
    import main  # noqa: F401
    from PySide6.QtWidgets import QWidget
    from voice_assistant.gui.dwm_backdrops import apply_backdrop
    _qt_app()
    w = QWidget()
    try:
        result = apply_backdrop(w, "base")
    finally:
        w.close()
    assert result.applied is False
    assert "Windows" in result.reason
    assert result.material == "mica"


def test_platform_backend_is_darwin():
    import main  # noqa: F401
    from voice_assistant.core.platform import get_backend
    assert get_backend().name == "darwin"


def test_main_window_constructs_shows_resizes_closes():
    import main  # noqa: F401
    from PySide6.QtCore import QSettings as _QSettings
    _QSettings("NovaAI", "Nova").setValue("onboarded", True)
    from voice_assistant.gui import main_window as mw
    app = _qt_app()
    window = mw.MainWindow()
    try:
        for timer_name in ("audio_timer",):
            timer = getattr(window, "audio_timer", None)
            if timer is not None:
                timer.stop()
        mini = getattr(window, "mini_orb", None)
        if mini is not None:
            mini_timer = getattr(mini, "_timer", None)
            if mini_timer is not None:
                mini_timer.stop()
        window.show()
        app.processEvents()
        assert window.isVisible()
        assert window.windowTitle() == "VYUK"
        window.resize(1280, 800)
        app.processEvents()
        assert window.size().width() == 1280
        assert window.size().height() == 800
    finally:
        window.close()
        app.processEvents()


def test_launcher_refuses_non_312_python_on_darwin():
    """main() on darwin + Python 3.11 refuses with exit code 2.

    The gate fires before any import inside main(), so patching
    sys.platform/version_info around the call is safe here (the
    stdlib _scproxy trap only bites when modules are imported
    while the platform is faked — nothing is imported on this
    path)."""
    import main as _main
    fake_version = (3, 11, 0, "final", 0)
    with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(
            sys, "version_info", fake_version):
        assert _main.main() == 2


def test_launcher_gate_is_darwin_only_by_construction():
    """The 3.12 refusal lives behind `sys.platform == "darwin"`.

    A source run on Windows/Linux must keep its existing
    behaviour (no refusal for a non-3.12 interpreter)."""
    import inspect
    import main as _main
    source = inspect.getsource(_main.main)
    assert 'sys.platform == "darwin"' in source
    assert "sys.version_info[:2] != (3, 12)" in source
