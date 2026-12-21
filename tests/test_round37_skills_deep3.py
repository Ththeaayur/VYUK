import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from core import skill_gate as sg
from core import skill_search
from core import skill_signing as ss
from core import skills_tool_wiring as wiring
from core.personal_skills import PersonalLibrary


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "skills"
        self.lib = PersonalLibrary(root=self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def write_index(self, entries):
        (self.root / "index.json").write_text(
            json.dumps({"skills": entries}))

    def read_index(self):
        return json.loads(
            (self.root / "index.json").read_text())["skills"]


class PinExactnessTests(Base):
    def test_file_set_swap_cannot_match_pin(self):
        self.lib.create_draft("alpha-skill", ["step one"])
        folder = self.root / "alpha-skill"
        (folder / "x").write_bytes(b"1\x00y\x002")
        self.assertTrue(self.lib.admit("alpha-skill")["ok"])
        (folder / "x").write_bytes(b"1")
        (folder / "y").write_bytes(b"2")
        self.assertFalse(self.lib.can_run("alpha-skill"))

    def test_symlinked_skill_dir_never_admits_or_runs(self):
        self.lib.create_draft("beta-skill", ["beta step"])
        self.lib.create_draft("gamma-skill", ["gamma step"])
        shutil.rmtree(self.root / "gamma-skill")
        os.symlink(self.root / "beta-skill",
                   self.root / "gamma-skill")
        result = self.lib.admit("gamma-skill")
        self.assertFalse(result["ok"])
        self.assertFalse(self.lib.can_run("gamma-skill"))
        with self.assertRaises(ValueError):
            self.lib.read_steps("gamma-skill")

    def test_symlinked_asset_target_bytes_are_pinned(self):
        self.lib.create_draft("delta-skill", ["s"])
        outside = Path(self._tmp.name) / "asset.bin"
        outside.write_bytes(b"one")
        os.symlink(outside, self.root / "delta-skill" / "asset.bin")
        self.assertTrue(self.lib.admit("delta-skill")["ok"])
        self.assertTrue(self.lib.can_run("delta-skill"))
        outside.write_bytes(b"two")
        self.assertFalse(self.lib.can_run("delta-skill"))

    def test_empty_dir_and_special_file_change_pin(self):
        self.lib.create_draft("eps-skill", ["s"])
        self.assertTrue(self.lib.admit("eps-skill")["ok"])
        (self.root / "eps-skill" / "empty-dir").mkdir()
        self.assertFalse(self.lib.can_run("eps-skill"))
        self.lib.create_draft("zeta-skill", ["s"])
        os.mkfifo(self.root / "zeta-skill" / "pipe")
        result = self.lib.admit("zeta-skill")
        self.assertFalse(result["ok"])
        self.assertIn("pinned exactly", result["error"])

    def test_legacy_pin_runs_then_readmit_upgrades(self):
        self.lib.create_draft("eta-skill", ["s"])
        folder = self.root / "eta-skill"
        digest = hashlib.sha256()
        for path in sorted(folder.rglob("*")):
            rel = path.relative_to(folder).as_posix()
            if rel in (".vyuk.json", "SKILL.md.bak"):
                continue
            if path.is_file():
                digest.update(rel.encode("utf-8"))
                digest.update(b"\0")
                digest.update(path.read_bytes())
                digest.update(b"\0")
        legacy = digest.hexdigest()
        entries = self.read_index()
        entries[0]["state"] = "admitted"
        entries[0]["admitted_content_sha256"] = legacy
        self.write_index(entries)
        self.assertTrue(self.lib.can_run("eta-skill"))
        self.assertTrue(self.lib.admit("eta-skill")["ok"])
        upgraded = self.lib.get_skill(
            "eta-skill")["admitted_content_sha256"]
        self.assertNotEqual(upgraded, legacy)
        self.assertTrue(self.lib.can_run("eta-skill"))


class DuplicateNameTests(Base):
    def test_case_duplicate_collapses_most_restrictive(self):
        self.lib.create_draft("theta-skill", ["s"])
        entries = self.read_index()
        dupe = dict(entries[0], name="THETA-SKILL",
                    state="admitted")
        dupe.pop("admitted_content_sha256", None)
        self.write_index(entries + [dupe])
        listed = self.lib.list_skills()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["state"], "draft")
        self.assertFalse(self.lib.can_run("THETA-SKILL"))
        self.assertEqual(
            self.lib.index_status()["duplicate_names"], 1)

    def test_duplicate_admitted_pin_conflict_cannot_run(self):
        self.lib.create_draft("iota-skill", ["s"])
        self.lib.admit("iota-skill")
        entries = self.read_index()
        dupe = dict(entries[0],
                    admitted_content_sha256="0" * 64)
        self.write_index(entries + [dupe])
        self.assertFalse(self.lib.can_run("iota-skill"))

    def test_wiring_projects_damaged_entry_shapes(self):
        self.lib.create_draft("kappa-skill", ["s"])
        entries = self.read_index()
        entries[0]["aliases"] = "hello"
        entries[0]["description"] = {"x": 1}
        entries[0]["state"] = 123
        self.write_index(entries)
        out = wiring.personal_skills_tool(
            {"action": "list"}, library_root=self.root)
        skill = out["skills"][0]
        self.assertEqual(skill["aliases"], [])
        self.assertEqual(skill["aliases_total"], 0)
        self.assertEqual(skill["description"], "")
        self.assertEqual(skill["state"], "unknown")

    def test_alias_length_cap_and_exact_duplicate_screen(self):
        self.lib.create_draft("lambda-skill", ["s"])
        result = self.lib.add_alias("lambda-skill", "x" * 101)
        self.assertFalse(result["ok"])
        findings = sg.check_skill_name("abc", ["abc"])
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["code"], "duplicate-name")


class RunClaimTests(Base):
    def test_admit_without_skill_md_refuses(self):
        self.lib.create_draft("mu-skill", ["s"])
        (self.root / "mu-skill" / "SKILL.md").unlink()
        result = self.lib.admit("mu-skill")
        self.assertFalse(result["ok"])
        self.assertFalse(self.lib.can_run("mu-skill"))

    def test_legacy_admitted_deleted_folder_claims_nothing(self):
        self.lib.create_draft("nu-skill", ["s"])
        self.lib.admit("nu-skill")
        entries = self.read_index()
        entries[0].pop("admitted_content_sha256", None)
        self.write_index(entries)
        shutil.rmtree(self.root / "nu-skill")
        self.assertFalse(self.lib.can_run("nu-skill"))
        out = wiring.personal_skills_tool(
            {"action": "inspect", "name": "nu-skill"},
            library_root=self.root)
        self.assertFalse(out["ok"])
        self.assertFalse(out["can_run"])
        run = wiring.personal_skills_tool(
            {"action": "run", "name": "nu-skill", "inputs": [1]},
            library_root=self.root)
        self.assertFalse(run["ok"])
        self.assertIn("changed or is missing", run["error"])

    def test_export_archived_and_empty_refuse(self):
        self.lib.create_draft("xi-skill", ["s"])
        self.lib.archive("xi-skill")
        out = self.lib.export_skill(
            "xi-skill", self.root / "out.zip")
        self.assertFalse(out["ok"])
        self.assertIn("archived", out["error"])
        self.lib.create_draft("omicron-skill", ["s"])
        (self.root / "omicron-skill" / "SKILL.md").unlink()
        out = self.lib.export_skill(
            "omicron-skill", self.root / "out2.zip")
        self.assertFalse(out["ok"])

    def test_true_delete_corrupt_index_and_missing_skill(self):
        self.lib.create_draft("pi-skill", ["s"])
        self.lib.create_draft("rho-skill", ["s"])
        missing = self.lib.true_delete("never-skill")
        self.assertFalse(missing["ok"])
        self.assertFalse(missing["deleted"])
        (self.root / "index.json").write_text("{corrupt")
        result = self.lib.true_delete("pi-skill")
        self.assertFalse(result["ok"])
        self.assertEqual(
            (self.root / "index.json").read_text(), "{corrupt")
        self.assertTrue((self.root / "pi-skill").is_dir())
        self.assertTrue((self.root / "rho-skill").is_dir())


class EditPropagationTests(Base):
    def test_edit_archived_foreign_folder_refuses(self):
        self.lib.create_draft("sigma-skill", ["orig"])
        self.lib.admit("sigma-skill")
        self.lib.archive("sigma-skill")
        foreign = self.root / "sigma-skill"
        foreign.mkdir()
        text = ("---\nname: sigma-skill\ndescription: foreign\n"
                "---\n\n## Steps\n\n1. foreign step\n")
        (foreign / "SKILL.md").write_text(text)
        result = self.lib.edit_steps("sigma-skill", ["new step"])
        self.assertFalse(result["ok"])
        self.assertEqual((foreign / "SKILL.md").read_text(), text)
        again = self.lib.archive("sigma-skill")
        self.assertFalse(again["ok"])

    def test_edit_syncs_description_to_index_and_list(self):
        self.lib.create_draft(
            "tau-skill", ["s"], description="old desc")
        self.lib.admit("tau-skill")
        path = self.root / "tau-skill" / "SKILL.md"
        path.write_text(path.read_text().replace(
            "old desc", "new desc"))
        result = self.lib.edit_steps("tau-skill", ["s2"])
        self.assertTrue(result["ok"])
        self.assertEqual(
            self.lib.get_skill("tau-skill")["description"],
            "new desc")
        out = wiring.personal_skills_tool(
            {"action": "list"}, library_root=self.root)
        self.assertEqual(out["skills"][0]["description"],
                         "new desc")

    def test_edit_frontmatter_name_mismatch_refuses(self):
        self.lib.create_draft("upsilon-skill", ["s"])
        path = self.root / "upsilon-skill" / "SKILL.md"
        path.write_text(path.read_text().replace(
            "name: upsilon-skill", "name: other-skill"))
        before = path.read_text()
        result = self.lib.edit_steps("upsilon-skill", ["s2"])
        self.assertFalse(result["ok"])
        self.assertEqual(path.read_text(), before)

    def test_restore_damaged_record_refuses(self):
        self.lib.create_draft("phi-skill", ["s"])
        self.lib.archive("phi-skill")
        entries = self.read_index()
        entries[0]["archived_on"] = "2999-01-01"
        entries[0]["prior_state"] = "banana"
        self.write_index(entries)
        result = self.lib.restore("phi-skill")
        self.assertFalse(result["ok"])
        self.assertTrue(
            (self.root / ".archive" / "phi-skill").is_dir())
        entries[0]["prior_state"] = "draft"
        self.write_index(entries)
        result = self.lib.restore("phi-skill")
        self.assertFalse(result["ok"])
        self.assertIn("future", result["error"])

    def test_preview_bounds_and_traversal_name(self):
        source = Path(self._tmp.name) / "src"
        source.mkdir()
        steps = "\n".join(
            f"{i}. step {i}" for i in range(1, 501))
        (source / "SKILL.md").write_text(
            "---\nname: ../../evil\ndescription: "
            + "x" * 5000 + "\n---\n\n## Steps\n\n" + steps)
        preview = self.lib.preview_import(source)
        self.assertEqual(preview["would_write"], "")
        self.assertIsNone(preview["would_state"])
        self.assertEqual(len(preview["steps"]), 200)
        self.assertEqual(preview["steps_total"], 500)
        self.assertLessEqual(len(preview["description"]), 1000)
        dry = self.lib.dry_run_import(source)
        self.assertEqual(dry["writes"], [])


class SearchHonestyTests(unittest.TestCase):
    def test_ghost_and_orphan_tools_never_rank(self):
        index = skill_search.build_index(
            group_members={"G": ["send_email", "ghost_tool"]},
            declarations=[
                {"name": "send_email",
                 "description": "send mail"},
                {"name": "orphan_tool",
                 "description": "orphan thing"}])
        self.assertEqual(skill_search.search(index, "ghost"), [])
        self.assertEqual(skill_search.search(index, "orphan"), [])
        self.assertEqual(
            skill_search.search(index, "send email"),
            ["send_email"])

    def test_duplicate_group_and_declaration_first_wins(self):
        index = skill_search.build_index(
            group_members={"First": ["dup_tool"],
                           "Second": ["dup_tool"]},
            declarations=[
                {"name": "dup_tool", "description": "zebra"},
                {"name": "dup_tool", "description": "giraffe"}])
        self.assertEqual(index["entries"][0]["group"], "First")
        self.assertEqual(
            skill_search.search(index, "zebra"), ["dup_tool"])
        self.assertEqual(skill_search.search(index, "giraffe"), [])

    def test_cache_cannot_be_polluted_by_caller(self):
        groups = {"G": ["alpha_tool", "beta_tool"]}
        declarations = [
            {"name": "alpha_tool", "description": "zebra stripes"},
            {"name": "beta_tool", "description": "plain"}]
        index = skill_search.build_index(
            group_members=groups, declarations=declarations)
        index["entries"][0]["tokens"].clear()
        index["inverted"].clear()
        rebuilt = skill_search.build_index(
            group_members=groups, declarations=declarations)
        self.assertEqual(
            skill_search.search(rebuilt, "zebra"), ["alpha_tool"])

    def test_exact_phrase_keeps_word_order(self):
        index = skill_search.build_index(
            group_members={"G": ["send_email", "read_email"]},
            declarations=[
                {"name": "send_email",
                 "description": "send mail"},
                {"name": "read_email",
                 "description": "read mail"}])
        phrases = index["entries"][1]["phrases"] \
            if index["entries"][1]["name"] == "send_email" \
            else index["entries"][0]["phrases"]
        self.assertIn("send an email", phrases)
        self.assertEqual(
            skill_search.search(index, "send an email")[0],
            "send_email")

    def test_build_and_search_shapes_do_not_raise(self):
        index = skill_search.build_index(
            group_members={"G": "send_email"},
            declarations=["junk",
                          {"name": "send_email",
                           "description": 456},
                          {"name": 123, "description": "x"}])
        self.assertEqual(
            [entry["name"] for entry in index["entries"]],
            ["send_email"])
        for malformed in (
                {"entries": "junk"},
                {"entries": [{"name": "x"}]},
                {"entries": [{"name": "x", "group": "G",
                              "tokens": "junk"}]},
                {"entries": [], "inverted": {"send": [(99, 12)]},
                 "sorted_tokens": ["send"]},
                "junk", None):
            self.assertEqual(
                skill_search.search(malformed, "send"), [])


class GatePinTests(unittest.TestCase):
    def make_skill(self, tmp):
        folder = Path(tmp) / "skill"
        folder.mkdir()
        (folder / "SKILL.md").write_text(
            "---\nname: skill\ndescription: d\n---\n\n"
            "## Steps\n\n1. x\n")
        return folder

    def test_pin_diff_notices_dir_special_and_outside_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self.make_skill(tmp)
            pin = sg.pin_skill_dir(folder)
            (folder / "empty").mkdir()
            os.mkfifo(folder / "pipe")
            os.symlink("/etc/hostname", folder / "outside-link")
            diff = sg.diff_pin(pin, folder)
            self.assertTrue(diff["content_changed"])
            self.assertIn("empty/", diff["files_added"])
            self.assertIn("pipe", diff["files_added"])
            self.assertIn("outside-link", diff["files_added"])

    def test_scan_special_file_and_dir_symlink_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self.make_skill(tmp)
            os.mkfifo(folder / "pipe")
            os.symlink(Path(tmp), folder / "dir-link")
            scan = sg.scan_skill_dir(folder)
            kinds = {finding["code"]
                     for finding in scan["findings"]}
            self.assertIn("special-file", kinds)
            self.assertIn("symlink-escape", kinds)
            self.assertFalse(scan["admitted"])

    def test_verify_manifest_shapes_and_exactness(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self.make_skill(tmp)
            manifest = ss.build_manifest(folder)
            ok, _reasons = ss.verify_manifest(folder, manifest)
            self.assertTrue(ok)
            for bad in ([], "junk", None, {"a": 1, 2: "x"}):
                ok, reasons = ss.verify_manifest(folder, bad)
                self.assertFalse(ok)
                self.assertTrue(reasons)
            ok, reasons = ss.verify_manifest(
                folder, {"A.txt": "0" * 64, "a.txt": "1" * 64})
            self.assertFalse(ok)
            self.assertTrue(any(
                "case-colliding" in reason for reason in reasons))
            (folder / "empty").mkdir()
            os.mkfifo(folder / "pipe")
            ok, reasons = ss.verify_manifest(folder, manifest)
            self.assertFalse(ok)
            self.assertTrue(any(
                "empty directory" in reason for reason in reasons))
            self.assertTrue(any(
                "special file" in reason for reason in reasons))

    def test_grant_and_admit_shapes_do_not_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self.make_skill(tmp)
            verdict = sg.evaluate_grants(123, denied=456)
            self.assertEqual(verdict["granted"], [])
            self.assertTrue(verdict["refused"])
            result = sg.admit_skill(
                folder, requested_grants=123,
                signed_by_vyuk=True, signing_key_id="key",
                trusted_key_ids=123, revoked_key_ids=456)
            self.assertFalse(result["admitted"])
            card = sg.build_skill_card(
                {"declared_capabilities": "read:docs",
                 "derived_capabilities": "read",
                 "findings": "junk"},
                declared_grants="read:docs")
            self.assertIn("text", card)


if __name__ == "__main__":
    unittest.main()
