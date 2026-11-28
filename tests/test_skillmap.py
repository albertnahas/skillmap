import contextlib
import io
import json
import os
import shutil
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path

from skillmap import analyze, cli, discover, fixes, frontmatter, links, report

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
        self.assertIn(("undeclared-plugin-dep", "warning", "core"), found)
        self.assertIn(("external-ref", "info", "crm:lookup"), found)
        self.assertIn("skill-cycle", {r for r, _, _ in found})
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



def renamed_repo(tmp):
    """The acme marketplace in git, then `core:formatter` renamed to `money-formatter` (uncommitted)."""
    repo = Path(tmp) / "repo"
    shutil.copytree(ACME, repo)
    git = lambda *a: subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a], cwd=repo, check=True,
                                    capture_output=True)
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-qm", "base")
    skill = repo / "plugins" / "core" / "skills" / "formatter" / "SKILL.md"
    skill.write_text(skill.read_text().replace("name: formatter", "name: money-formatter"))
    return repo


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli.main(list(argv))
    return code, out.getvalue()


class FixTest(unittest.TestCase):
    def test_dry_run_shows_diff_and_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = renamed_repo(tmp)
            caller = repo / "plugins" / "billing" / "skills" / "invoice-writer" / "SKILL.md"
            before = caller.read_text()
            code, out = run("fix", str(repo))
            self.assertEqual(code, 0)
            self.assertIn("+allowed-tools: Read, Skill(core:money-formatter)", out)
            self.assertIn("Would apply 2 fixes", out)
            self.assertEqual(caller.read_text(), before)

    def test_write_applies_and_the_check_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = renamed_repo(tmp)
            run("fix", str(repo), "--write")
            self.assertIn("Skill(core:money-formatter)", (repo / "plugins" / "core" / "agents" / "proofreader.md").read_text())
            code, out = run("check", str(repo), "--base", "main")
            self.assertEqual(code, 0, out)

    def test_never_guesses_between_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = renamed_repo(tmp)
            twin = repo / "plugins" / "core" / "skills" / "date-formatter"
            twin.mkdir()
            (twin / "SKILL.md").write_text("---\nname: date-formatter\ndescription: Formats dates.\n---\n")
            code, out = run("fix", str(repo))
            self.assertIn("Would apply 0 fixes", out)
            self.assertIn("core:date-formatter", out)
            self.assertIn("core:money-formatter", out)

    def test_rename_from_base_is_certain(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = renamed_repo(tmp)
            twin = repo / "plugins" / "core" / "skills" / "date-formatter"
            twin.mkdir()
            (twin / "SKILL.md").write_text("---\nname: date-formatter\ndescription: Formats dates.\n---\n")
            code, out = run("fix", str(repo), "--base", "main")
            self.assertIn("Would apply 2 fixes", out)

    def test_close_name_is_only_a_candidate(self):
        rep = scan(ACME)
        archive = next(f for f in rep["findings"] if f.get("ref") == "core:archive-old")
        self.assertNotIn("to", archive["fix"])
        self.assertEqual(archive["fix"]["candidates"], ["core:archive"])


class SuggestionTest(unittest.TestCase):
    def test_one_click_suggestion_for_a_single_clear_fix(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = renamed_repo(tmp)
            out = Path(tmp) / "s.json"
            run("check", str(repo), "--base", "main", "--suggestions", str(out))
            items = json.loads(out.read_text())
            self.assertEqual(len(items), 2)
            first = next(i for i in items if i["path"].endswith("invoice-writer/SKILL.md"))
            self.assertEqual(first["line"], 7)
            self.assertIn("```suggestion\nallowed-tools: Read, Skill(core:money-formatter)\n```", first["body"])
            self.assertTrue(first["body"].startswith("<!-- skillmap-fix "))

    def test_summary_comment_shows_the_fix(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = renamed_repo(tmp)
            code, out = run("check", str(repo), "--base", "main", "--format", "markdown")
            self.assertIn("✔ `core:money-formatter`", out)
            self.assertIn("skillmap fix --write", out)


class PromptTest(unittest.TestCase):
    def test_each_error_has_a_prompt(self):
        rep = scan(ACME)
        broken = next(f for f in rep["findings"] if f.get("ref") == "references/terms.md")
        self.assertIn("plugins/billing/skills/invoice-writer/SKILL.md, line 17", broken["prompt"])
        self.assertIn("skillmap check", broken["prompt"])
        self.assertTrue(all("prompt" not in f for f in rep["findings"] if f["severity"] != "error"))

    def test_combined_prompt_for_claude(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = renamed_repo(tmp)
            code, out = run("check", str(repo), "--base", "main", "--format", "prompt")
            self.assertTrue(out.startswith("Fix these 2 broken references"))
            self.assertIn("Likely fix: replace `core:formatter` with `core:money-formatter`.", out)

    def test_map_carries_the_prompts(self):
        html = report.to_html(scan(ACME))
        self.assertIn("data-copy-all-prompts", html)
        self.assertIn("Fix these", html)



class LintTest(unittest.TestCase):
    def test_config_file_changes_severity_and_turns_rules_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "m"
            shutil.copytree(ACME, repo)
            (repo / ".skillmap.yml").write_text("rules:\n  broken-file-ref: warning  # docs are generated\n"
                                                "  isolated: off\nignore:\n  - core:archive-old\n")
            code, out = run("check", str(repo), "--format", "json")
            rep = json.loads(out)
            sev = {f["rule"]: f["severity"] for f in rep["findings"]}
            self.assertEqual(sev["broken-file-ref"], "warning")
            self.assertNotIn("isolated", sev)
            self.assertNotIn("core:archive-old", {f.get("ref") for f in rep["findings"]})

    def test_bad_config_is_a_usage_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "m"
            shutil.copytree(ACME, repo)
            (repo / ".skillmap.yml").write_text("rules:\n  no-such-rule: error\n")
            code, _ = run("check", str(repo))
            self.assertEqual(code, 2)

    def test_inline_disable_comment(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "m"
            shutil.copytree(ACME, repo)
            skill = repo / "plugins" / "billing" / "skills" / "invoice-writer" / "SKILL.md"
            skill.write_text(skill.read_text().replace(
                "4. Archive with", "<!-- skillmap-disable-next-line broken-skill-ref -->\n4. Archive with"))
            rep = scan(repo)
            self.assertNotIn("core:archive-old", {f.get("ref") for f in rep["findings"]})
            self.assertIn("references/terms.md", {f.get("ref") for f in rep["findings"]})

    def test_baseline_accepts_known_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, baseline = renamed_repo(tmp), Path(tmp) / "baseline.json"
            subprocess.run(["git", "-C", str(repo), "stash", "-q"], check=True)  # back to the clean base
            self.assertEqual(run("check", str(repo), "--baseline", str(baseline), "--update-baseline")[0], 0)
            self.assertEqual(run("check", str(repo), "--baseline", str(baseline))[0], 0)
            subprocess.run(["git", "-C", str(repo), "stash", "pop", "-q"], check=True)  # the rename again
            code, out = run("check", str(repo), "--baseline", str(baseline))
            self.assertEqual(code, 1)
            self.assertIn("core:formatter", out)
            self.assertNotIn("ledger", out)

    def test_changed_reports_what_uncommitted_edits_break_anywhere(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = renamed_repo(tmp)
            code, out = run("check", str(repo), "--changed")
            self.assertEqual(code, 1)
            self.assertIn("invoice-writer/SKILL.md:7", out)  # the caller, a file nobody edited
            self.assertNotIn("ledger", out)

    def test_sarif(self):
        code, out = run("check", str(ACME), "--format", "sarif")
        sarif = json.loads(out)
        self.assertEqual(sarif["version"], "2.1.0")
        results = sarif["runs"][0]["results"]
        broken = next(r for r in results if "archive-old" in r["message"]["text"])
        self.assertEqual(broken["ruleId"], "broken-skill-ref")
        self.assertEqual(broken["level"], "error")
        self.assertEqual(broken["locations"][0]["physicalLocation"]["region"]["startLine"], 15)
        self.assertIn("skill-cycle", {r["id"] for r in sarif["runs"][0]["tool"]["driver"]["rules"]})

    def test_exit_codes(self):
        self.assertEqual(run("check", "/no/such/folder")[0], 2)
        self.assertEqual(run("check", str(ACME))[0], 1)
        self.assertEqual(run("check", str(ACME), "--fail-on", "never")[0], 0)

    def test_ambiguous_bare_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "m"
            shutil.copytree(ACME, repo)
            for plugin in ("billing", "core"):
                d = repo / "plugins" / plugin / "skills" / "pdf-export"
                d.mkdir(parents=True)
                (d / "SKILL.md").write_text(f"---\nname: pdf-export\ndescription: Exports {plugin} PDFs.\n---\n")
            crm = repo / "plugins" / "crm" / "skills" / "notes"
            crm.mkdir(parents=True)
            (crm / "SKILL.md").write_text("---\nname: notes\ndescription: Notes.\n---\nThen run `pdf-export`.\n")
            mk = json.loads((repo / ".claude-plugin" / "marketplace.json").read_text())
            mk["plugins"][2] = {"name": "crm", "source": "./plugins/crm"}
            (repo / ".claude-plugin" / "marketplace.json").write_text(json.dumps(mk))
            found = next(f for f in scan(repo)["findings"] if f["rule"] == "ambiguous-bare-ref")
            self.assertEqual(found["fix"]["candidates"], ["billing:pdf-export", "core:pdf-export"])


class PromotionTest(unittest.TestCase):
    """Possible breaks become errors only when a deterministic rule proves them."""

    def scan_with(self, files):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        repo = Path(tmp) / "m"
        shutil.copytree(ACME, repo)
        for rel, text in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        return {f.get("ref"): f for f in scan(repo)["findings"]}

    def test_moved_and_renamed_skills_are_errors_with_a_fix(self):
        found = self.scan_with({
            "plugins/core/skills/tax-check-v2/SKILL.md": "---\nname: tax-check-v2\ndescription: Checks taxes.\n---\n",
            "plugins/billing/skills/notes/SKILL.md": "---\nname: notes\ndescription: Notes.\n---\n"
                "Ask core:tax-check before sending. Format with billing:formatter first.\n"})
        renamed, moved = found["core:tax-check"], found["billing:formatter"]
        self.assertEqual((renamed["rule"], renamed["fix"]["to"]), ("broken-skill-ref", "core:tax-check-v2"))
        self.assertEqual((moved["rule"], moved["fix"]["to"]), ("broken-skill-ref", "core:formatter"))

    def test_reference_folder_typo_is_an_error_with_a_fix(self):
        found = self.scan_with({"plugins/core/skills/formatter/references/locales.md": "# Locales\n",
                                "plugins/core/skills/formatter/SKILL.md":
                                    "---\nname: formatter\ndescription: Formats money.\n---\nRead `reference/locales.md`.\n"})
        typo = found["reference/locales.md"]
        self.assertEqual((typo["rule"], typo["fix"]["to"]), ("broken-file-ref", "references/locales.md"))

    def test_missing_reference_document_in_a_shipped_folder(self):
        found = self.scan_with({"plugins/core/skills/formatter/references/locales.md": "# Locales\n",
                                "plugins/core/skills/formatter/SKILL.md": "---\nname: formatter\ndescription: Formats.\n---\n"
                                    "Read `references/currencies.md`. Run `scripts/convert.py`. Load `references/state.json`.\n"
                                    "For dates, see the `calendar` skill (`references/dates.md`).\n"})
        self.assertEqual(found["references/currencies.md"]["severity"], "error")
        self.assertEqual(found["scripts/convert.py"]["severity"], "warning")    # may live in the user's repo
        self.assertEqual(found["references/state.json"]["severity"], "warning")  # data, often written at run time
        self.assertEqual(found["references/dates.md"]["severity"], "warning")    # belongs to another skill

    def test_changelog_and_gitignored_paths_are_never_errors(self):
        found = self.scan_with({"plugins/core/skills/formatter/references/locales.md": "# Locales\n",
                                "plugins/core/skills/formatter/CHANGELOG.md": "- Removed `references/old.md`.\n",
                                "plugins/core/skills/formatter/SKILL.md": "---\nname: formatter\ndescription: Formats.\n---\n"
                                    "Read `references/private-notes.md` if you have it.\n",
                                ".gitignore": "**/references/private-notes.md\n"})
        self.assertNotIn("references/old.md", found)
        self.assertEqual(found["references/private-notes.md"]["severity"], "warning")

    def test_examples_with_a_moved_skill_are_stale(self):
        found = self.scan_with({
            "plugins/core/skills/tax-check-v2/SKILL.md": "---\nname: tax-check-v2\ndescription: Checks taxes.\n---\n",
            "plugins/billing/skills/notes/SKILL.md": "---\nname: notes\ndescription: Notes.\n---\n"
                "```\n/billing:formatter 12.50 EUR\n/core:tax-check FR\n/core:no-such-thing\n```\n"})
        moved = found["billing:formatter"]
        self.assertEqual((moved["rule"], moved["fix"]["to"]), ("broken-skill-ref", "core:formatter"))
        self.assertEqual(found["core:tax-check"]["severity"], "warning")      # a close name is a guess in an example
        self.assertEqual(found["core:no-such-thing"]["severity"], "warning")

    def test_bold_text_is_not_a_placeholder(self):
        found = self.scan_with({"plugins/billing/skills/notes/SKILL.md": "---\nname: notes\ndescription: Notes.\n---\n"
                                    "1. **Setup.** Run `/core:archive-old` first.\n"})
        self.assertEqual(found["core:archive-old"]["severity"], "error")


class HookTest(unittest.TestCase):
    HOOK = Path(__file__).parent.parent / "plugin" / "hooks" / "check-skill-edit.sh"

    def hook(self, payload, *args):
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}")
        return subprocess.run([str(self.HOOK), *args], input=json.dumps(payload), capture_output=True, text=True,
                              env=env)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bin = Path(self.tmp.name) / "bin"
        self.bin.mkdir()
        shim = self.bin / "skillmap"
        src = Path(__file__).parent.parent / "src"
        shim.write_text(f"#!/bin/sh\nPYTHONPATH={src} exec {sys.executable} -m skillmap \"$@\"\n")
        shim.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def test_post_tool_use_hands_breakage_back_to_claude(self):
        repo = renamed_repo(self.tmp.name)
        edited = str(repo / "plugins" / "core" / "skills" / "formatter" / "SKILL.md")
        out = self.hook({"tool_input": {"file_path": edited}})
        self.assertEqual(out.returncode, 2)
        self.assertIn("core:formatter", out.stderr)
        self.assertEqual(self.hook({"tool_input": {"file_path": str(repo / "README.md")}}).returncode, 0)

    def test_stop_hook_blocks_once(self):
        repo = renamed_repo(self.tmp.name)
        self.assertEqual(self.hook({"cwd": str(repo), "stop_hook_active": False}, "--stop").returncode, 2)
        self.assertEqual(self.hook({"cwd": str(repo), "stop_hook_active": True}, "--stop").returncode, 0)


if __name__ == "__main__":
    unittest.main()
