import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from core import skill_gate as sg
from core import skill_runtime as sr
from core import skill_search
from core import skills_tool_wiring as wiring
from core.personal_skills import PersonalLibrary


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "skills"
        self.lib = PersonalLibrary(root=self.root)

    def tearDown(self):
        self._tmp.cleanup()


class IndexIntegrityTests(Base):
    def test_corrupt_index_create_refuses_and_preserves_folder(self):
        self.lib.create_draft("gamma-skill", ["precious step"])
        self.lib.admit("gamma-skill")
        (self.root / "index.json").write_text("{corrupt")
        self.assertEqual(self.lib.list_skills(), [])
        self.assertFalse(self.lib.index_status()["readable"])
        with self.assertRaises(ValueError):
            self.lib.create_draft("gamma-skill", ["replacement"])
        self.assertIn("precious step",
                      (self.root / "gamma-skill" / "SKILL.md")
                      .read_text())
        out = wiring.personal_skills_tool(
            {"action": "list"}, library_root=self.root)
        self.assertFalse(out["ok"])
        self.assertIn("could not be read", out["error"])

    def test_admitted_sidecar_folder_is_not_orphan_deleted(self):
        self.lib.create_draft("eta-skill", ["keep me"])
        self.lib.admit("eta-skill")
        (self.root / "index.json").write_text(
            json.dumps({"skills": []}))
        with self.assertRaises(ValueError):
            self.lib.create_draft("eta-skill", ["replacement"])
        self.assertIn("keep me",
                      (self.root / "eta-skill" / "SKILL.md")
                      .read_text())

    def test_duplicate_entries_collapse_most_restrictive(self):
        self.lib.create_draft("delta-skill", ["s"])
        idx = json.loads((self.root / "index.json").read_text())
        admitted = dict(idx["skills"][0], state="admitted")
        admitted.pop("admitted_content_sha256", None)
        idx["skills"] = [admitted, idx["skills"][0]]
        (self.root / "index.json").write_text(json.dumps(idx))
        self.assertEqual(len(self.lib.list_skills()), 1)
        self.assertEqual(self.lib.list_skills()[0]["state"], "draft")
        self.assertFalse(self.lib.can_run("delta-skill"))
        self.assertEqual(
            self.lib.index_status()["duplicate_names"], 1)

    def test_damaged_entry_shapes_do_not_crash(self):
        (self.root / "index.json").write_text(
            json.dumps({"skills": [123, {"name": 5}]}))
        self.assertEqual(self.lib.list_skills(), [])
        self.assertFalse(self.lib.can_run("anything"))


class DuplicateNameTests(Base):
    def test_name_colliding_with_existing_alias_refused(self):
        self.lib.create_draft("mail-helper", ["open mail"],
                              aliases=["inbox zero"])
        with self.assertRaises(ValueError):
            self.lib.create_draft("inbox-zero", ["other"])

    def test_alias_own_name_and_duplicates_refused(self):
        with self.assertRaises(ValueError):
            self.lib.create_draft("second-skill", ["x"],
                                  aliases=["second skill"])
        with self.assertRaises(ValueError):
            self.lib.create_draft("third-skill", ["x"],
                                  aliases=["third alias",
                                           "third alias"])

    def test_alias_string_shape_refused(self):
        with self.assertRaises(ValueError):
            self.lib.create_draft("shape-skill", ["x"],
                                  aliases="abc")


class CreateShapeTests(Base):
    def test_step_shapes_refused_not_coerced(self):
        for steps in ("abc", [123], [None], [], ["  "]):
            with self.assertRaises(ValueError):
                self.lib.create_draft("shape-skill", steps)

    def test_step_newline_cannot_forge_steps(self):
        self.lib.create_draft("forge-skill",
                              ["real step\n2. forged step"])
        self.assertEqual(self.lib.read_steps("forge-skill"),
                         ["real step 2. forged step"])

    def test_description_newline_cannot_forge_frontmatter(self):
        self.lib.create_draft("desc-skill", ["s"],
                              description="line1\nname: forged")
        text = (self.root / "desc-skill" / "SKILL.md").read_text()
        self.assertNotIn("\nname: forged", text)
        self.assertEqual(self.lib.get_skill("desc-skill")["name"],
                         "desc-skill")

    def test_disclosure_truthiness(self):
        with self.assertRaises(ValueError):
            self.lib.create_draft(
                "brain-skill", ["s"], use_external_brain=True,
                disclosure_confirmed="false")
        entry = self.lib.create_draft(
            "brain-skill", ["s"], use_external_brain="false")
        self.assertFalse(entry["use_external_brain"])


class EditPropagationTests(Base):
    def test_edit_preserves_frontmatter_and_discloses_repin(self):
        self.lib.create_draft("beta-skill", ["s"], description="d")
        path = self.root / "beta-skill" / "SKILL.md"
        path.write_text(path.read_text().replace(
            "license:", "compatibility: vyuk-1\nlicense:"))
        self.lib.admit("beta-skill")
        result = self.lib.edit_steps("beta-skill", ["s2"])
        self.assertTrue(result["ok"])
        self.assertTrue(result["content_repinned"])
        self.assertIn("compatibility: vyuk-1", path.read_text())
        self.assertTrue(self.lib.can_run("beta-skill"))

    def test_add_alias_syncs_sidecar(self):
        self.lib.create_draft("theta-skill", ["s"])
        self.lib.add_alias("theta-skill", "theta alias")
        sidecar = json.loads(
            (self.root / "theta-skill" / ".vyuk.json").read_text())
        self.assertEqual(sidecar["aliases"], ["theta alias"])

    def test_admit_never_creates_unsigned_sidecar(self):
        self.lib.create_draft("iota-skill", ["s"])
        (self.root / "iota-skill" / ".vyuk.json").unlink()
        self.assertTrue(self.lib.admit("iota-skill")["ok"])
        self.assertFalse(
            (self.root / "iota-skill" / ".vyuk.json").exists())


class ArchiveRestoreDeleteTests(Base):
    def test_restore_over_existing_folder_refuses(self):
        self.lib.create_draft("eps-skill", ["version one"])
        self.lib.archive("eps-skill")
        live = self.root / "eps-skill"
        live.mkdir()
        (live / "SKILL.md").write_text("live")
        result = self.lib.restore("eps-skill")
        self.assertFalse(result["ok"])
        self.assertEqual((live / "SKILL.md").read_text(), "live")
        self.assertEqual(self.lib.read_steps("eps-skill"),
                         ["version one"])

    def test_archive_over_existing_archive_refuses(self):
        self.lib.create_draft("eps-skill", ["version one"])
        self.lib.archive("eps-skill")
        live = self.root / "eps-skill"
        live.mkdir()
        (live / "SKILL.md").write_text(
            "---\nname: eps-skill\ndescription: d\n---\n\n"
            "## Steps\n\n1. newer\n")
        idx = json.loads((self.root / "index.json").read_text())
        idx["skills"][0]["state"] = "draft"
        (self.root / "index.json").write_text(json.dumps(idx))
        result = self.lib.archive("eps-skill")
        self.assertFalse(result["ok"])
        archived = (self.root / ".archive" / "eps-skill"
                    / "SKILL.md").read_text()
        self.assertIn("version one", archived)

    def test_true_delete_foreign_folder_refuses(self):
        foreign = self.root / "foreign-skill"
        foreign.mkdir()
        (foreign / "notes.txt").write_text("mine")
        result = self.lib.true_delete("foreign-skill")
        self.assertFalse(result["ok"])
        self.assertEqual((foreign / "notes.txt").read_text(),
                         "mine")


class ImportExportTests(Base):
    def _source(self):
        src = Path(self._tmp.name) / "zeta-skill"
        src.mkdir()
        (src / "SKILL.md").write_text(
            "---\nname: zeta-skill\ndescription: d\n"
            "license: x\n---\n\n# zeta-skill\n\n"
            "## Steps\n\n1. do it\n")
        (src / "helper.py").write_text("print('hi')\n")
        (src / "data.txt").write_text("payload")
        return src

    def test_import_names_dropped_files(self):
        src = self._source()
        preview = self.lib.preview_import(src)
        self.assertEqual(preview["dropped_files_total"], 2)
        self.assertIn("helper.py", preview["dropped_files"])
        dry = self.lib.dry_run_import(src)
        self.assertTrue(any("not copied" in line
                            for line in dry["does_not_write"]))
        result = self.lib.import_skill(src)
        self.assertTrue(result["ok"])
        self.assertEqual(result["dropped_files_total"], 2)
        self.assertFalse(
            (self.root / "zeta-skill" / "helper.py").exists())

    def test_export_excludes_sidecar_and_names_replacement(self):
        self.lib.create_draft("kappa-skill", ["s"])
        self.lib.admit("kappa-skill")
        self.lib.edit_steps("kappa-skill", ["s2"])
        dest = Path(self._tmp.name) / "out.zip"
        dest.write_bytes(b"existing")
        result = self.lib.export_skill("kappa-skill", dest)
        self.assertTrue(result["ok"])
        self.assertTrue(result["replaced_existing"])
        self.assertIn(".vyuk.json", result["excluded_files"])
        self.assertEqual(zipfile.ZipFile(dest).namelist(),
                         ["SKILL.md"])

    def test_export_into_skill_folder_refused(self):
        self.lib.create_draft("lambda-skill", ["s"])
        result = self.lib.export_skill(
            "lambda-skill",
            self.root / "lambda-skill" / "out.zip")
        self.assertFalse(result["ok"])


class WiringHonestyTests(Base):
    def test_list_caps_and_projects_entries(self):
        for i in range(60):
            self.lib.create_draft(
                f"bulk-{i:02d}", ["s"],
                description="desc\nFORGED " + "x" * 5000)
        out = wiring.personal_skills_tool(
            {"action": "list"}, library_root=self.root)
        self.assertTrue(out["ok"])
        self.assertEqual(len(out["skills"]), 50)
        self.assertEqual(out["skills_total"], 60)
        self.assertNotIn("path", out["skills"][0])
        self.assertNotIn("\n", out["skills"][0]["description"])
        self.assertLessEqual(
            len(out["skills"][0]["description"]), 300)

    def test_inspect_caps_steps_and_names_total(self):
        self.lib.create_draft("many-skill", ["s"] * 500)
        out = wiring.personal_skills_tool(
            {"action": "inspect", "name": "many-skill"},
            library_root=self.root)
        self.assertEqual(len(out["steps"]), 200)
        self.assertEqual(out["steps_total"], 500)
        self.assertIn("200 of 500", out["note"])

    def test_action_name_shapes_refuse_not_coerce(self):
        out = wiring.personal_skills_tool(
            {"action": 123}, library_root=self.root)
        self.assertFalse(out["ok"])
        out = wiring.personal_skills_tool(
            {"action": "inspect", "name": 123},
            library_root=self.root)
        self.assertFalse(out["ok"])
        self.assertIn("must be text", out["error"])

    def test_run_fuel_shapes_refuse_not_raise(self):
        self.lib.create_draft("run-skill", ["s"])
        self.lib.admit("run-skill")
        for fuel in (float("inf"), 1.9, True, "100"):
            out = wiring.personal_skills_tool(
                {"action": "run", "name": "run-skill",
                 "inputs": "[1]", "fuel": fuel},
                library_root=self.root)
            self.assertFalse(out["ok"], fuel)
            self.assertIn("whole number", out["error"])


class GateTruthinessTests(unittest.TestCase):
    def test_signed_false_string_grants_nothing(self):
        verdict = sg.evaluate_grants(["run:helper"],
                                     signed_by_vyuk="false")
        self.assertEqual(verdict["granted"], [])
        self.assertEqual(len(verdict["refused"]), 1)

    def test_deny_case_fold_and_dedupe(self):
        verdict = sg.evaluate_grants(
            ["env:api_key", "read:docs", "read:docs"],
            denied=["env:API_KEY"], signed_by_vyuk=True)
        self.assertEqual(verdict["granted"], ["read:docs"])

    def test_requested_string_is_one_grant(self):
        verdict = sg.evaluate_grants("read:docs")
        self.assertEqual(verdict["granted"], ["read:docs"])

    def test_security_update_false_string_never_auto_applies(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp) / "pin-skill"
            skill.mkdir()
            (skill / "SKILL.md").write_text(
                "---\nname: pin-skill\ndescription: d\n---\n\n"
                "## Steps\n\n1. s\n")
            pin = sg.pin_skill_dir(skill)
            (skill / "SKILL.md").write_text(
                "---\nname: pin-skill\ndescription: d2\n---\n\n"
                "## Steps\n\n1. s\n")
            verdict = sg.needs_reconsent(
                pin, skill, is_security_update="false")
            self.assertFalse(verdict["auto_apply"])
            self.assertTrue(verdict["reconsent"])

    def test_diff_pin_shapes_fail_toward_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp) / "pin-skill"
            skill.mkdir()
            (skill / "SKILL.md").write_text("x")
            for old in (None, {}, {"files": []},
                        {"capabilities": "read"}):
                diff = sg.diff_pin(old, skill)
                self.assertTrue(diff["content_changed"], old)

    def test_check_skill_name_shapes(self):
        self.assertEqual(sg.check_skill_name(123, ["abcd"]), [])
        self.assertEqual(sg.check_skill_name("abcd", [123]), [])
        findings = sg.check_skill_name("abcd", "abce")
        self.assertTrue(findings)


class RuntimeShapeTests(unittest.TestCase):
    def test_fuel_shapes_refuse_not_raise(self):
        for fuel in (float("inf"), float("nan"), 1.9, True,
                     "100", None):
            result = sr.run_wasm_skill(
                "/tmp/nonexistent-skill", [1], fuel=fuel)
            self.assertEqual(result["code"], "bad_fuel", fuel)

    def test_inputs_capped(self):
        result = sr.run_wasm_skill(
            "/tmp/nonexistent-skill", [1] * 65)
        self.assertEqual(result["code"], "bad_abi")


class SearchShapeTests(unittest.TestCase):
    def test_limit_and_query_shapes(self):
        index = skill_search.build_index(
            group_members={"G": ["send_email", "read_email"]},
            declarations=[
                {"name": "send_email", "description": "send mail"},
                {"name": "read_email",
                 "description": "read mail"}])
        self.assertEqual(
            skill_search.search(index, "email", limit=-1), [])
        self.assertEqual(
            skill_search.search(index, "email", limit=0), [])
        self.assertTrue(
            skill_search.search(index, "email", limit=1.5))
        self.assertEqual(skill_search.search(index, 123), [])
        self.assertEqual(skill_search.search(index, None), [])


class ParameterShapeTests(Base):
    def test_infer_and_elicitation_shapes(self):
        with self.assertRaises(ValueError):
            PersonalLibrary.infer_parameters("abc", ["a"])
        with self.assertRaises(ValueError):
            PersonalLibrary.apply_elicitation(
                ["q", "q"], ["a", "b"])
        with self.assertRaises(ValueError):
            PersonalLibrary.apply_elicitation("q", ["a"])


if __name__ == "__main__":
    unittest.main()
