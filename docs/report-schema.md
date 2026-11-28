# Report data contract (schema 1)

`skillmap` writes one JSON document. The HTML report embeds the same document in
`<script id="skillmap-data" type="application/json">` and renders it with no network access.

```jsonc
{
  "schema": 1,
  "generated": "2026-11-28T16:00:00Z",
  "tool": {"name": "skillmap", "version": "0.1.0"},
  "mode": "static",                 // "static" (no model) or "classified" (model labelled unclear links)
  "sources": [{"label": "~/.claude", "kind": "claude-home", "path": "/Users/me/.claude"}],

  "marketplaces": [{"id": "acme", "name": "acme", "external": false}],
  "plugins": [{
    "id": "acme/billing",           // "<marketplace>/<plugin>"; personal items use "(personal)/(personal)"
    "name": "billing",
    "marketplace": "acme",
    "external": false,              // true: listed by a marketplace but hosted elsewhere, so not scanned
    "dependencies": ["acme/core"]   // declared in plugin.json
  }],

  "nodes": [{
    "id": "acme/billing:invoice-writer",
    "name": "invoice-writer",        // what users type: billing:invoice-writer
    "kind": "skill",                 // skill | agent | command | external
    "plugin": "acme/billing",
    "description": "…",
    "when_to_use": "…",              // empty string when absent
    "path": "plugins/billing/skills/invoice-writer/SKILL.md",   // relative to its source root
    "in": 3, "out": 1                // reference edges in / out (excludes similar, trigger-overlap)
  }],

  "edges": [{
    "source": "…", "target": "…",
    "type": "invokes",               // invokes | handoff | mentions | reads-file | shared-copy | similar | trigger-overlap
    "settled": true,                 // false: a guess from text, not a Skill()/subagent call or a file read
    "evidence": "Skill(billing:invoice-writer)",
    "path": "…", "line": 42,         // where the reference sits (absent for similar / trigger-overlap)
    "score": 0.71                    // similar / trigger-overlap only
  }],

  "findings": [{
    "rule": "broken-skill-ref",      // see the table below
    "severity": "error",             // error | warning | info
    "node": "…",                     // the node the finding is about
    "message": "Calls billing:old-writer, which does not exist",
    "ref": "billing:old-writer",     // the broken name or path, when relevant
    "path": "…", "line": 12,
    "related": ["…"]                 // other nodes involved (cycle members, duplicates)
  }],

  "cycles": [{"nodes": ["…"], "kind": "invocation-loop"}],   // invocation-loop | handoff-loop | mixed
  "stats": {"nodes": 0, "skills": 0, "agents": 0, "commands": 0, "plugins": 0, "edges": 0,
            "errors": 0, "warnings": 0, "infos": 0}
}
```

## Rules

| Rule | Severity | Meaning |
|---|---|---|
| `broken-skill-ref` | error | A skill, agent or command is called by a name that exists nowhere in the scanned sources |
| `broken-file-ref` | error | A skill tells the agent to read or run a bundled file that is missing |
| `broken-dependency` | error | `plugin.json` declares a dependency on a plugin no marketplace lists |
| `invocation-loop` | warning | Skills call each other in a loop, so a run may never stop |
| `near-duplicate` | warning | Two skills have very similar text |
| `trigger-overlap` | warning | Two skills have very similar `description` + `when_to_use`, so they compete for the same request |
| `undeclared-dependency` | warning | A plugin calls another plugin without declaring it in `plugin.json` |
| `external-ref` | info | A call to a plugin that a marketplace lists but hosts elsewhere (not scanned) |
| `isolated` | info | Nothing links to the skill and it links to nothing |
| `hub` | info | Many skills depend on this one; renaming it breaks them |
