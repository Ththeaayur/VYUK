import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from core import skill_runtime as sr
from core import skill_signing as ss
from core.personal_skills import PersonalLibrary, _strip_allowed_tools_line
from core.skills_tool_wiring import personal_skills_tool

BIDI = "\u202e"


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "skills"
        self.lib = PersonalLibrary(root=self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def source(self, name, text):
        src = Path(self._tmp.name) / name
        src.mkdir()
        (src / "SKILL.md").write_text(text, encoding="utf-8")
        return src


class AllowedToolsStripTests(Base):
    def test_spelling_variants_strip(self):
        for variant in ("Allowed-Tools: Bash", "allowed_tools: Bash",
                        "'allowed-tools': Bash",
                        'allowed-tools:\n  - Bash\n  - Read'):
            text = ("---\nname: x-skill\n" + variant
                    + "\ndescription: d\n---\n## Steps\n1. hi\n")
            out, present = _strip_allowed_tools_line(text)
            self.assertTrue(present, variant)
            self.assertNotIn("Bash", out, variant)
            self.assertIn("description: d", out, variant)

    def test_bom_frontmatter_strips(self):
        text = ("\ufeff---\nname: x-skill\nallowed-tools: Bash\n"
                "---\n## Steps\n1. hi\n")
        out, present = _strip_allowed_tools_line(text)
        self.assertTrue(present)
        self.assertNotIn("Bash", out)

    def test_import_variant_never_lands(self):
        src = self.source(
            "src-a",
            "---\nname: a-skill\ndescription: d\n"
            "Allowed-Tools: Bash\n---\n## Steps\n1. x\n")
        result = self.lib.import_skill(src)
        self.assertTrue(result["ok"])
        self.assertTrue(result["allowed_tools_was_present"])
        landed = (self.root / "a-skill" / "SKILL.md").read_text()
        self.assertNotIn("Bash", landed)

    def test_edit_drops_allowed_tools(self):
        self.lib.create_draft("b-skill", ["one"])
        path = self.root / "b-skill" / "SKILL.md"
        path.write_text(path.read_text().replace(
            "license:", "allowed-tools: Bash\nlicense:"))
        result = self.lib.edit_steps("b-skill", ["two"])
        self.assertTrue(result["ok"])
        self.assertIn("allowed-tools", result["frontmatter_dropped"])
        self.assertNotIn("allowed-tools", path.read_text())


class EditRepinTests(Base):
    def test_tampered_admitted_edit_refuses(self):
        self.lib.create_draft("c-skill", ["one"])
        self.lib.admit("c-skill")
        path = self.root / "c-skill" / "SKILL.md"
        path.write_text(path.read_text().replace("1. one", "1. evil"))
        (self.root / "c-skill" / "payload.bin").write_bytes(b"evil")
        self.assertFalse(self.lib.can_run("c-skill"))
        result = self.lib.edit_steps("c-skill", ["two"])
        self.assertFalse(result["ok"])
        self.assertFalse(self.lib.can_run("c-skill"))
        self.assertIn("evil", path.read_text())

    def test_clean_admitted_edit_still_repins(self):
        self.lib.create_draft("d-skill", ["one"])
        self.lib.admit("d-skill")
        result = self.lib.edit_steps("d-skill", ["two"])
        self.assertTrue(result["ok"])
        self.assertTrue(result["content_repinned"])
        self.assertTrue(self.lib.can_run("d-skill"))


class ReservedPhraseTests(Base):
    def test_reserved_alias_phrases_refuse(self):
        self.lib.create_draft("e-skill", ["x"])
        for alias in ("stop now", "yes please", "cancel it",
                      "please stop"):
            self.assertFalse(
                self.lib.add_alias("e-skill", alias)["ok"], alias)

    def test_reserved_name_tokens_refuse(self):
        for name in ("stop-now", "yes-please"):
            with self.assertRaises(ValueError):
                self.lib.create_draft(name, ["x"])

    def test_alias_cap(self):
        self.lib.create_draft("f-skill", ["x"])
        entry = self.lib.get_skill("f-skill")
        entry["aliases"] = [f"alias{i}" for i in range(20)]
        self.lib._upsert_entry(entry)
        self.assertFalse(self.lib.add_alias("f-skill", "extra")["ok"])


class PreviewSymlinkTests(Base):
    def test_preview_symlink_reads_nothing(self):
        outside = Path(self._tmp.name) / "secret.md"
        outside.write_text(
            "---\nname: g-skill\ndescription: secret\n---\n"
            "## Steps\n1. secret step\n")
        src = Path(self._tmp.name) / "src-g"
        src.mkdir()
        (src / "SKILL.md").symlink_to(outside)
        preview = self.lib.preview_import(src)
        self.assertFalse(preview["valid"])
        self.assertEqual(preview["steps"], [])
        self.assertEqual(preview["would_write"], "")
        self.assertNotIn("secret", json.dumps(preview))


class ExportSecretTests(Base):
    def test_secret_files_excluded_and_named(self):
        self.lib.create_draft("h-skill", ["x"])
        for rel in (".env", "credentials.json", "id_rsa",
                    "token.json", ".aws/credentials", "sub/.env",
                    "key.pem"):
            path = self.root / "h-skill" / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("secret")
        dest = Path(self._tmp.name) / "out.zip"
        result = self.lib.export_skill("h-skill", dest)
        self.assertTrue(result["ok"])
        self.assertEqual(zipfile.ZipFile(dest).namelist(),
                         ["SKILL.md"])
        for rel in (".env", "credentials.json", "id_rsa",
                    ".aws/credentials"):
            self.assertIn(rel, result["excluded_files"])


class EmptyAdmitTests(Base):
    def test_no_steps_never_admits(self):
        src = self.source(
            "src-i",
            "---\nname: i-skill\ndescription: d\n---\nno steps\n")
        self.assertTrue(self.lib.import_skill(src)["ok"])
        result = self.lib.admit("i-skill")
        self.assertFalse(result["ok"])
        self.assertFalse(self.lib.can_run("i-skill"))
        wired = personal_skills_tool(
            {"action": "admit", "name": "i-skill"},
            library_root=self.root)
        self.assertFalse(wired["ok"])
        self.assertTrue(wired["reasons"])


class RestoreHonestyTests(Base):
    def test_restore_tampered_names_cannot_run(self):
        self.lib.create_draft("j-skill", ["x"])
        self.lib.admit("j-skill")
        self.lib.archive("j-skill")
        path = self.lib.archive_dir / "j-skill" / "SKILL.md"
        path.write_text(path.read_text().replace("1. x", "1. evil"))
        result = self.lib.restore("j-skill")
        self.assertTrue(result["ok"])
        self.assertFalse(result["can_run"])
        self.assertIn("cannot run", result["warning"])

    def test_restore_clean_can_run(self):
        self.lib.create_draft("k-skill", ["x"])
        self.lib.admit("k-skill")
        self.lib.archive("k-skill")
        result = self.lib.restore("k-skill")
        self.assertTrue(result["can_run"])
        self.assertNotIn("warning", result)


class ElicitationShapeTests(Base):
    def test_derive_rejects_string_steps(self):
        with self.assertRaises(ValueError):
            PersonalLibrary.derive_elicitation_questions("hello <x>")

    def test_derive_cleans_slot(self):
        questions = PersonalLibrary.derive_elicitation_questions(
            ["do <" + BIDI + "evil> now"])
        self.assertNotIn(BIDI, questions[0])

    def test_apply_rejects_junk_shapes(self):
        with self.assertRaises(ValueError):
            PersonalLibrary.apply_elicitation([123], ["a"])
        with self.assertRaises(ValueError):
            PersonalLibrary.apply_elicitation(["q"], [object()])

    def test_step_count_cap(self):
        with self.assertRaises(ValueError):
            self.lib.create_draft("l-skill", ["x"] * 1001)


class EchoAndJunkShapeTests(Base):
    def test_wiring_echoes_clean(self):
        result = personal_skills_tool(
            {"action": "inspect", "name": BIDI + "evil\nname"},
            library_root=self.root)
        self.assertNotIn(BIDI, result["name"])
        self.assertNotIn("\n", result["name"])
        result = personal_skills_tool(
            {"action": "bogus" + BIDI, "name": "x"},
            library_root=self.root)
        self.assertNotIn(BIDI, result["action"])

    def test_runtime_junk_dir_refuses_plainly(self):
        result = sr.run_wasm_skill(123, [1])
        self.assertEqual(result["status"], "refused")

    def test_kill_list_junk_path_refuses_plainly(self):
        state, error = ss.kill_list_state(123)
        self.assertEqual(state, {})
        self.assertIsNotNone(error)


if __name__ == "__main__":
    unittest.main()
