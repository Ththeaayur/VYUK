# Refactor Phase 1 step 5: ShellMixin panel mixin, moved verbatim from gui/window_shell.py.
from pathlib import Path
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QSplitter,
    QSplitterHandle,
    QStackedLayout,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from .plain_error import plain_error_text
from .design_system.dialogs import HudDialog
from voice_assistant.core.gui_facade import VERSION


class ShellSettingsIOMixin:

    _SETTINGS_SECRET_MARKERS = ("key", "token", "secret",
                                "password", "credential")


    def _settings_exportable(self) -> dict:
        """Every QSettings value EXCEPT anything secret-shaped:
        a settings file is for carrying choices between PCs,
        never for moving keys or credentials."""
        out = {}
        for key in self.settings.allKeys():
            lowered = key.lower()
            if any(m in lowered for m in self._SETTINGS_SECRET_MARKERS):
                continue
            value = self.settings.value(key)
            if isinstance(value, (str, int, float, bool, list, dict)):
                out[key] = value
            else:
                out[key] = str(value)
        return out


    def _settings_file_note(self, text: str):
        # A-19: the label only exists after the Settings page is
        # built — a call before that must not raise.
        label = getattr(self, "settings_file_label", None)
        if label is None:
            return
        try:
            label.setText(text)
            label.setVisible(True)
        except Exception:  # noqa: BLE001 — a note never breaks export
            pass


    def _export_settings(self):
        import json as _json
        from datetime import datetime as _dt

        # P9: the export picker is an in-theme preamble now.
        path = HudDialog.pick_file(
            self, "Export settings",
            "Choose where to save your settings as a JSON file. "
            "Keys and secrets are never included.",
            "JSON files (*.json)", save=True,
            initial="visor-settings.json")
        if not path:
            return
        payload = {
            "app": "VYUK",
            "version": VERSION,
            "exported_at": _dt.now().isoformat(timespec="seconds"),
            "settings": self._settings_exportable(),
        }
        try:
            Path(path).write_text(
                _json.dumps(payload, indent=1), encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            self._settings_file_note(f"Couldn't write the file. {plain_error_text(e)}")
            return
        self._settings_file_note(
            f"Saved {len(payload['settings'])} settings to "
            f"{Path(path).name}. Keys and secrets were "
            "not included — those never leave this PC in a file.")


    def _import_settings(self):
        import json as _json

        # P9: the import picker is an in-theme preamble now.
        path = HudDialog.pick_file(
            self, "Import settings",
            "Choose a settings file to import. Keys and secrets "
            "are never included in a settings file.",
            "JSON files (*.json);;All files (*)")
        if not path:
            return
        try:
            payload = _json.loads(
                Path(path).read_text(encoding="utf-8"))
            incoming = payload["settings"]
            if not isinstance(incoming, dict):
                raise ValueError("no settings in the file")
        except Exception as e:  # noqa: BLE001
            self._settings_file_note(
                f"That file couldn't be read as a settings file. {plain_error_text(e)}")
            return
        applied = 0
        for key, value in incoming.items():
            lowered = str(key).lower()
            if any(m in lowered for m in self._SETTINGS_SECRET_MARKERS):
                continue
            self.settings.setValue(str(key), value)
            applied += 1
        self.settings.sync()
        self._settings_file_note(
            f"Imported {applied} settings. Some choices apply "
            "the next time you connect or restart VYUK")
