import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from skillmap import analyze, cli, discover, frontmatter, links, report

ACME = Path(__file__).parent / "fixtures" / "acme"


def scan(*sources, home=None):
    inv = discover.discover([str(s) for s in sources], home=home)
    return analyze.build(inv, links.extract(inv))


def rules(rep):
    return {(f["rule"], f["severity"], f.get("ref", "")) for f in rep["findings"]}


class FrontmatterTest(unittest.TestCase):
    def test_folded_quoted_and_nested(self):
        meta, body = frontmatter.split(
            "---\nname: x\ndescription: >-\n  first line\n  second line\nwhen_to_use: \"it's quoted\"\n"
            "metadata:\n  category: tools\nmodel: inherit # a comment\n---\n# Body\n")
        self.assertEqual(meta["description"], "first line second line")
        self.assertEqual(meta["when_to_use"], "it's quoted")
        self.assertEqual(meta["model"], "inherit")
        self.assertNotIn("category", meta)
        self.assertEqual(body, "# Body\n")

    def test_no_frontmatter(self):
        self.assertEqual(frontmatter.split("plain text"), ({}, "plain text"))


class MarketplaceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rep = scan(ACME)
        cls.ids = {n["id"] for n in cls.rep["nodes"]}

    def test_inventory(self):
        self.assertEqual(self.ids, {"acme/billing:invoice-writer", "acme/billing:quote-writer", "acme/core:formatter",
                                    "acme/core:@proofreader", "acme/core:/archive"})
        external = [p for p in self.rep["plugins"] if p["external"]]
        self.assertEqual([p["name"] for p in external], ["crm"])

    def test_settled_calls(self):
        calls = {(e["source"], e["target"]) for e in self.rep["edges"] if e["type"] == "invokes"}
        self.assertIn(("acme/billing:invoice-writer", "acme/core:formatter"), calls)
        self.assertIn(("acme/core:formatter", "acme/core:@proofreader"), calls)

    def test_errors(self):
        found = rules(self.rep)
        self.assertIn(("broken-skill-ref", "error", "core:archive-old"), found)
        self.assertIn(("broken-file-ref", "error", "references/terms.md"), found)
        self.assertIn(("broken-dependency", "error", "ledger"), found)
        self.assertNotIn("references/rates.md", {f.get("ref") for f in self.rep["findings"]})

    def test_warnings_and_info(self):
        found = rules(self.rep)
        self.assertIn(("undeclared-dependency", "warning", "core"), found)
        self.assertIn(("external-ref", "info", "crm:lookup"), found)
        self.assertIn("invocation-loop", {r for r, _, _ in found})
        self.assertIn("near-duplicate", {r for r, _, _ in found})

    def test_examples_in_code_blocks_are_not_errors(self):
        self.assertFalse([f for f in self.rep["findings"] if "example-output" in f.get("ref", "")
                          and f["severity"] == "error"])

    def test_workflows_and_inline_examples_are_not_errors(self):
        refs = {f.get("ref"): f["severity"] for f in self.rep["findings"]}
        self.assertNotIn("core:nightly", refs)
        self.assertNotEqual(refs.get("../customers/acme.md"), "error")

    def test_command_without_frontmatter_gets_first_line(self):
        archive = next(n for n in self.rep["nodes"] if n["id"] == "acme/core:/archive")
        self.assertTrue(archive["description"].startswith("Archive the finished"))

    def test_outputs(self):
        html = report.to_html(self.rep)
        self.assertIn('id="skillmap-data"', html)
        self.assertNotIn("__SKILLMAP_DATA__", html)
        self.assertIn("broken-skill-ref", report.to_markdown(self.rep))
        self.assertIn("::error file=plugins/billing/skills/invoice-writer/SKILL.md,line=",
                      report.to_github(self.rep))


class ClaudeHomeTest(unittest.TestCase):
    def test_installed_plugins_and_personal_skills(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / ".claude"
            installed = home / "plugins" / "cache" / "acme" / "core" / "1.0.0"
            shutil.copytree(ACME / "plugins" / "core", installed)
            shutil.copytree(ACME, home / "plugins" / "marketplaces" / "acme")
            (home / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
                "core@acme": [{"scope": "user", "installPath": str(installed), "lastUpdated": "2026-01-01"}]}}))
            (home / "plugins" / "known_marketplaces.json").write_text(json.dumps({
                "acme": {"installLocation": str(home / "plugins" / "marketplaces" / "acme")}}))
            personal = home / "skills" / "notes"
            personal.mkdir(parents=True)
            (personal / "SKILL.md").write_text("---\nname: notes\ndescription: Keeps notes. Uses `billing:invoice-writer`.\n---\n")
            rep = scan(home=home)
            ids = {n["id"] for n in rep["nodes"]}
            self.assertIn("acme/core:formatter", ids)
            self.assertIn("(personal)/(personal):notes", ids)
            self.assertNotIn("acme/billing:invoice-writer", ids, "listed but not installed: not scanned")
            self.assertEqual(len(ids), len(rep["nodes"]), "no duplicates")
            self.assertIn(("external-ref", "info", "billing:invoice-writer"), rules(rep))


class CheckBaseTest(unittest.TestCase):
    def test_only_new_findings_fail_the_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            shutil.copytree(ACME, repo)
            git = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)
            git("init", "-q", "-b", "main")
            git("-c", "user.email=t@t", "-c", "user.name=t", "add", ".")
            git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
            # the change renames formatter: every caller now points at a name that no longer exists
            skill = repo / "plugins" / "core" / "skills" / "formatter"
            text = (skill / "SKILL.md").read_text().replace("name: formatter", "name: money-formatter")
            (skill / "SKILL.md").write_text(text)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main(["check", str(repo), "--base", "main"])
            self.assertEqual(code, 1)
            self.assertIn("core:formatter", out.getvalue())
            self.assertIn("new findings", out.getvalue())
            self.assertNotIn("ledger", out.getvalue(), "old errors are not reported again")


if __name__ == "__main__":
    unittest.main()
