from pathlib import Path

from .plain_error import plain_error_text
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
            label.setText(text)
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
        exported, skipped = settings_portability.exportable_settings(
            self.settings)
        payload = {
            "app": "VYUK",
            "version": VERSION,
            "exported_at": _dt.now().isoformat(timespec="seconds"),
            "settings": exported,
        }
        try:
            settings_portability.write_export_file(str(path), payload)
        except Exception as e:
            self._settings_file_note(
                f"Couldn't write the file. {plain_error_text(e)}")
            return
        held = sum(len(v) for v in skipped.values())
        note = (
            f"Saved {len(exported)} settings to {Path(path).name}. "
            "Keys and secrets were not included — "
            "those never leave this PC in a file.")
        if held:
            note += (
                f" {held} entries stayed behind: drafts, history, "
                "this PC's layout and devices, and choices like "
                "auto-act and telemetry that must be made again "
                "on the other PC.")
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
            raw = Path(path).read_bytes()
            incoming = settings_portability.parse_import_payload(
                raw, VERSION)
        except Exception as e:
            self._settings_file_note(
                "That file couldn't be read as a settings file. "
                f"{plain_error_text(e)}")
            return
        planned, skipped = settings_portability.plan_import(incoming)
        changed, unchanged = settings_portability.import_changes(
            self.settings, planned)
        try:
            settings_portability.apply_import(self.settings, planned)
        except Exception as e:
            self._settings_file_note(
                "Importing failed partway, so your settings were "
                f"put back as they were. {plain_error_text(e)}")
            return
        for _refresh in ("_apply_saved_settings",
                         "_apply_appearance",
                         "_refresh_settings_summary"):
            try:
                getattr(self, _refresh)()
            except Exception:
                pass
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
        parts = []
        if skipped["state_or_consent"]:
            parts.append(
                f"{len(skipped['state_or_consent'])} choices that "
                "must be made on this PC (auto-act, telemetry, "
                "watching, setup progress) were not imported")
        if skipped["secret"]:
            parts.append(
                f"{len(skipped['secret'])} secret-shaped entries "
                "were refused")
        if skipped["unknown"]:
            parts.append(
                f"{len(skipped['unknown'])} settings this VYUK "
                "does not know were skipped")
        if skipped["invalid"]:
            parts.append(
                f"{len(skipped['invalid'])} values in the wrong "
                "shape were skipped ("
                + ", ".join(sorted(skipped["invalid"])[:5]) + ")")
        if skipped.get("clamped"):
            parts.append(
                f"{len(skipped['clamped'])} values outside the "
                "allowed range were brought to the nearest "
                "allowed value ("
                + ", ".join(sorted(skipped["clamped"])[:5]) + ")")
        if parts:
            note += " " + "; ".join(parts) + "."
        self._settings_file_note(note)
