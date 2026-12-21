from pathlib import Path

from .plain_error import clean_display_text, plain_error_text
from .design_system.dialogs import HudDialog
from voice_assistant.core.gui_facade import VERSION, settings_portability


class ShellSettingsIOMixin:

    def _settings_exportable(self) -> dict:
        out, _skipped = settings_portability.exportable_settings(
            self.settings)
        return out

    def _settings_file_note(self, text: str):
        label = getattr(self, "settings_file_label", None)
        if label is None:
            return
        try:
            label.setText(clean_display_text(text, limit=600))
            label.setVisible(True)
        except Exception:
            pass

    def _export_settings(self):
        from datetime import datetime as _dt

        path = HudDialog.pick_file(
            self, "Export settings",
            "Choose where to save your settings as a JSON file. "
            "Keys and secrets are never included.",
            "JSON files (*.json)", save=True,
            initial="vyuk-settings.json")
        if not path:
            return
        try:
            exported, skipped = settings_portability.exportable_settings(
                self.settings)
            if not isinstance(exported, dict) or not isinstance(
                    skipped, dict):
                raise ValueError("settings export unavailable")
        except Exception as e:
            self._settings_file_note(
                f"Couldn't read your settings. {plain_error_text(e)}")
            return
        payload = {
            "app": "VYUK",
            "version": VERSION,
            "exported_at": _dt.now().isoformat(timespec="seconds"),
            "settings": exported,
        }
        try:
            if settings_portability.write_export_file(
                    str(path), payload) is False:
                raise ValueError("export file not written")
        except Exception as e:
            self._settings_file_note(
                f"Couldn't write the file. {plain_error_text(e)}")
            return
        held = sum(
            len(v) for name, v in skipped.items()
            if name != "clamped" and isinstance(
                v, (list, tuple, set, dict)))
        note = (
            f"Saved {len(exported)} settings to "
            f"{clean_display_text(Path(path).name, limit=120)}. "
            "Keys and secrets were not included — "
            "those never leave this PC in a file.")
        if held:
            note += (
                f" {held} entries stayed behind: drafts, history, "
                "this PC's layout and devices, and choices like "
                "auto-act and telemetry that must be made again "
                "on the other PC.")
        clamped = skipped.get("clamped")
        if isinstance(clamped, (list, tuple, set)) and clamped:
            names = [clean_display_text(name, limit=60)
                     for name in clamped
                     if clean_display_text(name, limit=60)]
            note += (
                f" {len(clamped)} values outside the "
                "allowed range were written at the nearest "
                "allowed value ("
                + ", ".join(sorted(names)[:5]) + ").")
        self._settings_file_note(note)

    def _import_settings(self):
        path = HudDialog.pick_file(
            self, "Import settings",
            "Choose a settings file to import. Keys and secrets "
            "are never included in a settings file.",
            "JSON files (*.json);;All files (*)")
        if not path:
            return
        try:
            with open(path, "rb") as handle:
                raw = handle.read(
                    settings_portability.MAX_IMPORT_BYTES + 1)
            incoming = settings_portability.parse_import_payload(
                raw, VERSION)
            planned, skipped = settings_portability.plan_import(
                incoming)
            if not isinstance(planned, dict) or not isinstance(
                    skipped, dict):
                raise ValueError("settings import unavailable")
            changed, unchanged = settings_portability.import_changes(
                self.settings, planned)
            if not isinstance(changed, (list, tuple, set, dict)) \
                    or not isinstance(
                        unchanged, (list, tuple, set, dict)):
                raise ValueError("settings import unavailable")
        except Exception as e:
            self._settings_file_note(
                "That file couldn't be read as a settings file. "
                f"{plain_error_text(e)}")
            return
        try:
            if settings_portability.apply_import(
                    self.settings, planned) is False:
                raise ValueError("settings import not applied")
        except Exception as e:
            self._settings_file_note(
                "Importing failed. "
                f"{plain_error_text(e)}")
            return
        refresh_failed = False
        for _refresh in ("_apply_saved_settings",
                         "_apply_appearance",
                         "_refresh_settings_summary"):
            try:
                getattr(self, _refresh)()
            except Exception:
                refresh_failed = True
        if changed:
            note = (
                f"Imported {len(planned)} settings; "
                f"{len(changed)} changed on this PC"
                + (f" and {len(unchanged)} already matched"
                   if unchanged else "")
                + ". Choices that apply instantly are live now; "
                "brain, voice and language choices apply the "
                "next time you connect or restart VYUK. "
                "Switches on this page refresh when Settings "
                "is reopened.")
        else:
            note = (
                f"Nothing changed: all {len(planned)} settings "
                "in the file already match this PC.")
        if refresh_failed:
            note += (" Some choices could not be applied until "
                     "VYUK restarts.")
        parts = []

        def _skipped(key):
            value = skipped.get(key)
            return value if isinstance(
                value, (list, tuple, set)) else []
        if _skipped("state_or_consent"):
            parts.append(
                f"{len(_skipped("state_or_consent"))} choices that "
                "must be made on this PC (auto-act, telemetry, "
                "watching, setup progress) were not imported")
        if _skipped("secret"):
            parts.append(
                f"{len(_skipped("secret"))} secret-shaped entries "
                "were refused")
        if _skipped("unknown"):
            parts.append(
                f"{len(_skipped("unknown"))} settings this VYUK "
                "does not know were skipped")
        if _skipped("invalid"):
            parts.append(
                f"{len(_skipped("invalid"))} values in the wrong "
                "shape were skipped ("
                + ", ".join(sorted(clean_display_text(name, limit=60) for name in _skipped("invalid") if clean_display_text(name, limit=60))[:5]) + ")")
        if _skipped("clamped"):
            parts.append(
                f"{len(_skipped("clamped"))} values outside the "
                "allowed range were brought to the nearest "
                "allowed value ("
                + ", ".join(sorted(clean_display_text(name, limit=60) for name in _skipped("clamped") if clean_display_text(name, limit=60))[:5]) + ")")
        if parts:
            note += " " + "; ".join(parts) + "."
        self._settings_file_note(note)
