---
name: skillmap
description: Checks the references between Claude Code skills, agents, commands and plugins, explains each finding, and fixes the ones with a single clear target. Also maps them as an interactive graph and finds existing skills before you write a new one.
when_to_use: Checking or linting skills or a plugin marketplace, broken skill references after a rename, "which skills call this one", "is there already a skill for X", reviewing a change to SKILL.md, agents or commands, or "/skillmap".
argument-hint: "[check|fix|map|find <text>] [path]"
allowed-tools: Bash(skillmap:*), Bash(uvx:*), Read, Edit
---

# skillmap

Run `skillmap` if it is on PATH, else `uvx --from git+https://github.com/albertnahas/skillmap skillmap`.
The path defaults to the current repository (`.`); with no path at all, skillmap scans the user's Claude home.

## Check (the default)

1. Run `skillmap check <path> --format json`. Exit code 0 means clean, 1 means findings, 2 means a usage error.
2. Explain each error and warning in one plain line: what is broken, where (file and line), and the likely fix
   from its `fix` field (`to` is a single clear target, `candidates` are options).
3. Offer to fix. Never edit before the user agrees.

## Fix

1. Run `skillmap fix <path>` and show the diff. It only changes references with exactly one clear target.
2. On the user's OK, run `skillmap fix <path> --write`.
3. For the rest ("needs a human"), read the file around the line, propose a change, and apply it with Edit
   only after the user picks a target.
4. Run `skillmap check <path>` again to confirm.

## Map

`skillmap map <path>` writes `skillmap.html` and opens it: one disc per plugin, arrows from caller to callee.

## Find

`skillmap find "<what the new skill would do>" <path>` ranks existing skills that already cover it. Run it before
writing a new skill and mention the top matches.

## Rules

Errors: `broken-skill-ref`, `broken-file-ref`, `broken-dependency`. Warnings: `skill-cycle`,
`undeclared-plugin-dep`, `ambiguous-bare-ref`, `near-duplicate`, `trigger-overlap`, `possible-broken-ref`,
`possible-broken-file`. Turn rules off or change their level in `.skillmap.yml`; silence one line with
`<!-- skillmap-disable-next-line <rule> -->` on the line above it.
