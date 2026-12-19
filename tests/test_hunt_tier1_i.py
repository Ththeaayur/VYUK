import os
import pathlib
import sys
import types
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest

try:
    from PySide6.QtWidgets import QApplication
    from PySide6.QtWidgets import QHBoxLayout
    from PySide6.QtWidgets import QLabel
    from PySide6.QtWidgets import QVBoxLayout
    from PySide6.QtWidgets import QWidget
    _QT = True
except ImportError:
    _QT = False

pytestmark = pytest.mark.skipif(not _QT, reason="PySide6 required")


_STUB_MODULES = {}


def _install_facade_stub():
    if "voice_assistant.core.gui_facade" in sys.modules:
        return
    pkg = types.ModuleType("voice_assistant")
    pkg.__path__ = []
    core_pkg = types.ModuleType("voice_assistant.core")
    core_pkg.__path__ = []
    facade = types.ModuleType("voice_assistant.core.gui_facade")
    facade.config = SimpleNamespace(assistant_name="VYUK")
    facade.memory_store = SimpleNamespace(
        get_recent_history=lambda limit=30: [])
    facade.qsettings_get = lambda *args, **kwargs: None
    facade.qsettings_set = lambda *args, **kwargs: None
    facade.qsettings_set_noted = lambda *args, **kwargs: None
    facade.qsettings_remove = lambda *args, **kwargs: None
    facade.live_session = SimpleNamespace(is_connected=False)
    for _name, _mod in (("voice_assistant", pkg),
                        ("voice_assistant.core", core_pkg),
                        ("voice_assistant.core.gui_facade", facade)):
        sys.modules[_name] = _mod
        _STUB_MODULES[_name] = _mod


_install_facade_stub()


@pytest.fixture(scope="module", autouse=True)
def _remove_facade_stub():
    yield
    for _name, _mod in _STUB_MODULES.items():
        if sys.modules.get(_name) is _mod:
            del sys.modules[_name]

from core.chat_thread import ChatThread
from gui.window_chat_history import ChatHistoryMixin
from gui.window_chat_thread import ChatThreadMixin


@pytest.fixture(scope="module")
def _app():
    app = QApplication.instance() or QApplication([])
    yield app


class _StubWindow(ChatHistoryMixin, ChatThreadMixin):
    def __init__(self, layout):
        self.chat_layout = layout
        self._chat_thread_obj = ChatThread()
        self._chat_undo_row = None
        self._btn_load_older = None
        self._chat_history_has_older = False
        self._chat_has_messages = False
        self._last_nova_bubble = None
        self._last_bubble = None
        self._last_bubble_user = None
        self._group_break = True
        self._last_chat_day = None
        self._thinking_row = None
        self._thinking_bubble = None
        self._suggest_row = None
        self._quick_row = None
        self._live_reply = None
        self._pending_version_target = None
        self._chat_queue = []
        self._chat_new_since_lbl = None

    def _chat_thread(self):
        return self._chat_thread_obj

    def _clear_find_glow(self):
        return None


def _add_row(layout, text):
    row = QHBoxLayout()
    label = QLabel(text)
    row.addWidget(label)
    layout.addLayout(row)
    return label


def _populate(window, layout):
    first = _add_row(layout, "first message")
    _add_row(layout, "second message")
    _add_row(layout, "third message")
    thread = window._chat_thread()
    thread.add_user("first message")
    thread.add_assistant("second message")
    return first


def test_new_chat_clear_removes_first_message(_app):
    host = QWidget()
    layout = QVBoxLayout(host)
    window = _StubWindow(layout)
    _populate(window, layout)
    assert layout.count() == 3
    window._clear_chat_view()
    assert layout.count() == 0
    assert window._chat_thread().visible_thread() == []
    assert window._chat_has_messages is False


def test_view_only_clear_removes_first_message(_app):
    host = QWidget()
    layout = QVBoxLayout(host)
    window = _StubWindow(layout)
    _populate(window, layout)
    assert layout.count() == 3
    window._clear_chat_view_only()
    assert layout.count() == 0
    assert len(window._chat_thread().visible_thread()) == 2


def test_clear_empty_layout_is_noop(_app):
    host = QWidget()
    layout = QVBoxLayout(host)
    window = _StubWindow(layout)
    window._clear_chat_view()
    assert layout.count() == 0
    window._clear_chat_view_only()
    assert layout.count() == 0


def test_load_older_button_sits_at_top(_app):
    host = QWidget()
    layout = QVBoxLayout(host)
    window = _StubWindow(layout)
    _populate(window, layout)
    window._chat_history_has_older = True
    window._ensure_load_older_button()
    assert layout.count() == 4
    assert layout.itemAt(0).widget() is window._btn_load_older
    assert window._btn_load_older.text() == "Load older"


def test_load_older_button_removed_when_no_older_history(_app):
    host = QWidget()
    layout = QVBoxLayout(host)
    window = _StubWindow(layout)
    _populate(window, layout)
    window._chat_history_has_older = True
    window._ensure_load_older_button()
    assert layout.count() == 4
    window._chat_history_has_older = False
    window._ensure_load_older_button()
    assert layout.count() == 3
    assert window._btn_load_older is None
