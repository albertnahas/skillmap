<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo/logo-dark.svg">
    <img alt="skillmap" src="docs/logo/logo-light.svg" width="320">
  </picture>
</h1>

<p><strong>See through your skill stack.</strong></p>

<p><a href="https://skillmap-site.vercel.app">Website</a></p>

A linter and a map for the references between Claude Code skills, agents, commands and plugins.

Skills call other skills (`Skill(core:formatter)`, `/billing:quote`), hand users to each other ("for quotes, use
`billing:quote-writer`"), read files bundled in other skills, and depend on other plugins. Rename one skill and every
caller breaks without a sound. `skillmap` resolves those references across every plugin you point it at, the way
Claude Code does, and reports what is broken, ambiguous, looping or undeclared.

- **Lint.** Deterministic and free: no model, seconds per run. It resolves skill names across plugins
  (`plugin:skill`, `/command`, `Skill(...)` calls, sub-agents) and paths written in code spans, including scripts,
  which file-link linters miss. Stable rule IDs, a config file, inline disables, a baseline, and text, JSON, SARIF
  and GitHub outputs with exit codes. Runs in pre-commit, CI and Claude Code hooks.
- **Fix.** `skillmap fix` applies the fixes that have exactly one clear target; the rest come with a ready prompt for
  Claude.
- **Map.** One offline HTML file: every skill, agent and command, one disc per plugin, arrows from caller to callee.

![The skillmap report: 644 skills, agents and commands from five public marketplaces, one disc per plugin, with filters on the left and findings on the right](docs/screenshot.png)

[![skillmap demo: the map, a renamed skill breaking its callers, and the pull request check (70 seconds)](docs/demo-poster.jpg)](docs/demo.mp4)

*70-second demo with captions: click the image to play it.*

## Run it

No install, no dependencies (Python 3.10+):

```bash
uvx --from git+https://github.com/albertnahas/skillmap skillmap
```

With no arguments it maps your Claude home (every plugin you installed, your personal skills, agents and commands,
and the current project's `.claude` folder) and opens `skillmap.html`. Point it at marketplaces instead: folders,
GitHub `owner/repo`, or git URLs (private repos use your git login).

```bash
skillmap check .                       # lint this repository
skillmap check . --base origin/main    # only what this branch introduces
skillmap fix .                         # dry run of the safe fixes; add --write to apply
skillmap map acme/claude-plugins       # the interactive map
skillmap find "write a jira ticket"    # which existing skills already do this?
```

`pipx install git+https://github.com/albertnahas/skillmap` gives you a permanent `skillmap` command.

## Rules

| Rule | Default | What it means |
|---|---|---|
| `broken-skill-ref` | error | Calls a skill, agent or command that does not exist |
| `broken-file-ref` | error | Points to a file that would ship with the skill, and it is missing |
| `broken-dependency` | error | `plugin.json` depends on a plugin no marketplace lists |
| `skill-cycle` | warning | Skills call each other in a loop |
| `undeclared-plugin-dep` | warning | Calls another plugin without declaring it in `plugin.json` |
| `ambiguous-bare-ref` | warning | A bare name (`jira`) that several plugins have: write `plugin:skill` |
| `near-duplicate` | warning | Very similar text to other skills |
| `trigger-overlap` | warning | Similar `description` and `when_to_use`: the skills compete for the same requests |
| `possible-broken-ref` / `possible-broken-file` | warning | A miss the rules cannot prove: an example, a file in the user's own repository, or one written at run time |
| `external-ref` | info | Refers to a plugin that was not scanned |
| `isolated` | info | Nothing links to it and it links to nothing |
| `hub` | info | Many plugins depend on it, so renaming it breaks them |

Exit codes: `0` clean, `1` findings at or above `--fail-on` (default `error`), `2` usage or configuration error.

skillmap checks references *between* skills and plugins. For each file's own shape (frontmatter, schemas, manifest
fields, file paths inside one skill) run it alongside
[claude-skill-lint](https://www.npmjs.com/package/claude-skill-lint) and `claude plugin validate`.

## Why link checkers miss these

- **Files are cited in code, not links.** Markdown link checkers follow `[text](path)` links and HTML hrefs. Skills
  cite their files in inline code or prose: ``Read `references/rates.md` for the tax rates`` is invisible to them.
- **Skills are called by name.** `plugin:skill` and `/command` are names, not links: ``Archive with
  `/core:archive-old` `` broke silently when the command became `/core:archive`, and resolving it needs the
  marketplace's list of plugins.
- **Paths resolve from the skill, not the file.** A note deep inside a skill (`skills/invoice-writer/notes/eu.md`)
  that cites `references/rates.md` means the skill's own `references/` folder (or `${CLAUDE_PLUGIN_ROOT}`), not a
  folder next to the note.

## Configure

`.skillmap.yml` in the scanned folder (or `--config FILE`; `.yaml` and `.json` work too):

```yaml
rules:
  isolated: off              # off | error | warning | info
  trigger-overlap: error
ignore:                      # drop findings whose reference contains one of these
  - core:legacy-name
  - references/generated/
```

Silence one reference on the line above it: `<!-- skillmap-disable-next-line broken-skill-ref -->` (no rule name
silences every rule for that line).

Switch it on in a large repository today, failing only on new problems:

```bash
skillmap check . --baseline .skillmap-baseline.json --update-baseline   # once; commit the file
skillmap check . --baseline .skillmap-baseline.json                      # in CI: only findings not in the baseline
```

## Use it everywhere

**pre-commit** (`.pre-commit-config.yaml`):

```yaml
repos:
  - repo: https://github.com/albertnahas/skillmap
    rev: v0.2.1
    hooks:
      - id: skillmap
```

**Plain git hook** (`.git/hooks/pre-commit`, executable):

```sh
#!/bin/sh
skillmap check . --changed
```

`--changed` reports only what your uncommitted changes break, anywhere in the repository: rename a skill and its
callers in untouched files are caught.

**GitHub Actions** (pull request comment, inline annotations, one-click suggested fixes, SARIF for code scanning):

```yaml
# .github/workflows/skillmap.yml
on: pull_request
permissions:
  contents: read
  pull-requests: write
  security-events: write   # for sarif: true
jobs:
  skillmap:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: albertnahas/skillmap@v0.2.1
        with:
          sarif: true
          # baseline: .skillmap-baseline.json
```

It compares the pull request with its base and fails only on new errors. Inputs: `path`, `base`, `baseline`,
`fail-on`, `sarif`, `comment` and `suggest`. A reusable workflow is also available:
`uses: albertnahas/skillmap/.github/workflows/check.yml@v0.2.1`.

**GitLab CI** (`.gitlab-ci.yml`):

```yaml
skillmap:
  image: python:3.12-slim
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
  script:
    - apt-get update -qq && apt-get install -yqq git > /dev/null
    - pip install -q git+https://github.com/albertnahas/skillmap@v0.2.1
    - git fetch -q origin "$CI_MERGE_REQUEST_TARGET_BRANCH_NAME"
    - skillmap check . --base "origin/$CI_MERGE_REQUEST_TARGET_BRANCH_NAME"
```

**Claude Code plugin**: a `/skillmap` skill (check, explain, fix, map, find) and a hook that lints every skill,
agent or command Claude edits and hands breakage back to it, so it fixes its own mistakes.

```
/plugin marketplace add albertnahas/skillmap
/plugin install skillmap@skillmap
```

**Claude Code hook without the plugin** (`.claude/settings.json`; save
[`plugin/hooks/check-skill-edit.sh`](plugin/hooks/check-skill-edit.sh) in your repo first):

```json
{
  "hooks": {
    "PostToolUse": [{"matcher": "Edit|MultiEdit|Write",
                     "hooks": [{"type": "command", "command": "./check-skill-edit.sh"}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "./check-skill-edit.sh --stop"}]}]
  }
}
```

**For agents and scripts**: `--format json` (the full report), `--format sarif`, and `--format prompt`, one combined
fix prompt: `skillmap check . --format prompt | claude -p`. Rule IDs are stable.

## Fix what it finds

```bash
skillmap fix .                    # dry run: the diff of every fix with exactly one clear target
skillmap fix . --write            # apply it
skillmap fix . --base origin/main # also map skills renamed since main to their new names
```

`fix` only edits when one target fits: the skill renamed in this change, the same name now in exactly one other
plugin, one close name in the same plugin (`formatter` to `money-formatter`), or one file with that name in the
plugin. With two or more candidates it edits nothing and lists them. In the map, every error has a **Copy fix
prompt** button, and the findings panel has one for all errors.

## What it finds on a real marketplace

On a private marketplace of about 1,000 skills, agents and commands in 140 plugins, one run took 12 seconds and
reported 10 errors, each confirmed by hand: 8 calls to skills or commands that no longer exist under that name (4
with the fix ready: 3 moved to another plugin, 1 renamed), a `reference/` folder that is `references/`, and a
missing reference document. It also flagged 13 bare names that several plugins share, 12 undeclared cross-plugin
calls and one call loop.

Misses become errors only when a rule proves them: the skill moved to exactly one other plugin (also in code examples, which then went stale), it was renamed to
one close name in its plugin, the file is under `reference/` while the folder is `references/`, or a reference
document is missing from a `references/` folder the skill ships. Everything else (examples, paths into the user's
repository, files written at run time, CHANGELOG entries, gitignored paths) stays a warning or is skipped.

## How it reads a marketplace

- `.claude-plugin/marketplace.json`: every plugin it hosts is scanned; plugins it lists but hosts elsewhere are
  recorded, so references to them are external rather than broken.
- `.claude-plugin/plugin.json`: `skills`, `commands` and `agents` paths plus the default folders, `dependencies`, and
  `workflows/`.
- A skill is known by its `name` in frontmatter, as Claude Code does; commands and agents by file name or `name`.
- References inside fenced code blocks, inline code and templates are treated as examples: their misses are warnings,
  never errors.

The report format is documented in [docs/report-schema.md](docs/report-schema.md).

## Develop

```bash
python3 -m unittest discover -s tests      # from the repo root, after `pip install -e .`
```

MIT licence.
