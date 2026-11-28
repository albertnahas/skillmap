<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo/logo-dark.svg">
    <img alt="skillmap" src="docs/logo/logo-light.svg" width="320">
  </picture>
</h1>

<p><strong>See through your skill stack.</strong></p>

<p><a href="https://skillmap-site.vercel.app">Website</a></p>

See how your Claude Code skills, agents and commands depend on each other, and catch what breaks before it ships.

Skills call other skills (`Skill(core:formatter)`), send users elsewhere ("for quotes, use `billing:quote-writer`"),
read bundled files (`references/rates.md`), and quietly overlap. Nothing checks those links today: rename a skill and
every caller breaks silently. `skillmap` reads every `SKILL.md`, agent and command, builds the dependency graph, and
reports:

| Severity | Rule | What it means |
|---|---|---|
| error | `broken-skill-ref` | Calls a skill, agent or command that does not exist |
| error | `broken-file-ref` | Points to a bundled file that is missing |
| error | `broken-dependency` | `plugin.json` depends on a plugin no marketplace lists |
| warning | `invocation-loop` | Skills call each other in a loop |
| warning | `near-duplicate` | Very similar text to other skills |
| warning | `trigger-overlap` | Similar `description` + `when_to_use`: the skills compete for the same requests |
| warning | `undeclared-dependency` | Calls another plugin without declaring it in `plugin.json` |
| warning | `possible-broken-ref` / `possible-broken-file` | A miss the text rules cannot confirm (examples, outputs); `--classify` settles them |
| info | `external-ref` | Refers to a plugin that was not scanned |
| info | `isolated` | Nothing links to it and it links to nothing |
| info | `hub` | Many plugins depend on it, so renaming it breaks them |

It also writes an interactive map: one HTML file, no server, works offline.

![The skillmap report: 644 skills, agents and commands from five public marketplaces, one disc per plugin, with filters on the left and findings on the right](docs/screenshot.png)

[![skillmap demo: the map, a renamed skill breaking its callers, and the pull request check (70 seconds)](docs/demo-poster.jpg)](docs/demo.mp4)

*70-second demo with captions: click the image to play it.*

## Run it

No install, no dependencies (Python 3.10+):

```bash
uvx --from git+https://github.com/albertnahas/skillmap skillmap
```

With no arguments it scans your Claude home: every plugin you installed, your personal skills, agents and commands,
and the current project's `.claude` folder. It opens `skillmap.html` when done.

Point it at marketplaces instead (folders, GitHub `owner/repo`, or git URLs; private repos use your git login):

```bash
skillmap ./my-marketplace acme/claude-plugins       # scan these
skillmap acme/claude-plugins --home                 # these plus your Claude home
skillmap find "write a jira ticket"                 # which existing skills already do this?
skillmap check . --base origin/main                 # CI gate: only findings this change introduces
```

`pipx install git+https://github.com/albertnahas/skillmap` gives you a permanent `skillmap` command.

## Fix what it finds

Three ways, safest first:

```bash
skillmap fix .                    # dry run: prints the diff of every fix with exactly one clear target
skillmap fix . --write            # applies it
skillmap fix . --base origin/main # also maps skills renamed since main to their new names, for certain
skillmap check . --format prompt | claude -p   # hand the rest to Claude, one combined prompt
```

`fix` only edits when one target fits: the skill renamed in this change, the same name now in exactly one other
plugin, one close name in the same plugin (`formatter` to `money-formatter`), or one file with the same name in the
plugin. With two or more candidates it edits nothing and lists them.

In the map, every error has a **Copy fix prompt** button (file, line, problem, likely target or candidates, and the
command to confirm), and the findings panel has one for all errors at once. In a pull request, each new error with a
single clear fix gets a one-click **suggested change** on the diff, when the broken line is part of the change.

## In CI

Add the check to every pull request of a repository that holds skills:

```yaml
# .github/workflows/skillmap.yml
on: pull_request
permissions:
  contents: read
  pull-requests: write
jobs:
  skillmap:
    uses: albertnahas/skillmap/.github/workflows/check.yml@main
    secrets: inherit   # only needed for classify
```

Or use the action inside your own job: `- uses: albertnahas/skillmap@main` after `actions/checkout`. It compares the
pull request with its base, fails only on new errors, annotates the diff, posts one summary comment (updated on each
push), and uploads the map as a build artifact. Inputs: `path`, `base`, `fail-on` (`error`, `warning`, `never`),
`classify`, `anthropic-api-key`, `claude-code-oauth-token`, `comment`, `suggest`.

## Classify (optional)

Text rules settle the certain cases: `Skill()` and sub-agent calls, declared tools, file reads. Other references are
"mentions", and some misses are only "possible". `--classify` asks Claude Haiku to label them (runs it, hands off to
it, only names it; really broken or just an example). Each item is keyed by a hash of its own lines, so a run only sends
what changed and reuses everything else from `~/.cache/skillmap/labels.json`. It uses `ANTHROPIC_API_KEY` when set,
otherwise the `claude` command line with your existing login.

Measured on a marketplace of about 1,000 skills: a first full run labels about 2,000 items, roughly 5 cents through
the API. A typical pull request touches a few files and costs well under a cent.

## Configure

`.skillmap.json` in the scanned folder (or `--config`):

```json
{
  "ignore": ["core:legacy-name", "references/generated/"],
  "severity": {"isolated": "off", "trigger-overlap": "error"}
}
```

`ignore` drops findings whose reference contains one of the strings, or whose node id matches. `severity` changes a
rule's level, or turns it `off`.

## How it reads a marketplace

- `.claude-plugin/marketplace.json`: every plugin it hosts is scanned; plugins it lists but hosts elsewhere are
  recorded, so references to them are reported as external rather than broken.
- `.claude-plugin/plugin.json`: `skills`, `commands` and `agents` paths (string or list) plus the default folders, and
  `dependencies`.
- A skill is known by its `name` in frontmatter, as Claude Code does; commands and agents by file name or `name`.
- Links inside fenced code blocks are treated as examples: their misses are warnings, never errors.

The report format is documented in [docs/report-schema.md](docs/report-schema.md).

## Develop

```bash
python3 -m unittest discover -s tests      # from the repo root, after `pip install -e .`
```

MIT licence.
