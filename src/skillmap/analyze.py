"""Turn the inventory and its links into the report: edges, findings with severity, cycles, stats."""
import re
import subprocess
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from functools import lru_cache

from . import __version__, config as lint_config, fixes, similarity

RULES = {
    "broken-skill-ref": ("error", "Calls a skill, agent or command that does not exist"),
    "broken-file-ref": ("error", "Points to a bundled file that is missing"),
    "broken-dependency": ("error", "Declares a dependency on a plugin no marketplace lists"),
    "skill-cycle": ("warning", "Skills call each other in a loop"),
    "near-duplicate": ("warning", "Very similar text to other skills"),
    "trigger-overlap": ("warning", "Competes with other skills for the same requests"),
    "undeclared-plugin-dep": ("warning", "Uses another plugin without declaring it"),
    "possible-broken-ref": ("warning", "Names a skill that may not exist"),
    "ambiguous-bare-ref": ("warning", "Names a skill by a bare name that several plugins have"),
    "possible-broken-file": ("warning", "Names a file that may be missing"),
    "external-ref": ("info", "Refers to a plugin that was not scanned"),
    "isolated": ("info", "Nothing links to it and it links to nothing"),
    "hub": ("info", "Many plugins depend on it"),
}
REFERENCE_TYPES = ("invokes", "handoff", "mentions", "reads-file", "shared-copy")
SIMILAR_TEXT, SIMILAR_TRIGGER, HUB_PLUGINS = 0.55, 0.5, 5


def build(inv, res, config=None, renames=None, check_cmd="skillmap check"):
    config = config or {}
    ignore = config.get("ignore", [])
    nodes = inv.nodes
    edges = _dedupe([_edge(l) for l in res.links])
    findings, seen = [], set()

    @lru_cache(maxsize=None)
    def lines_of(node, path):
        try:
            return (nodes[node].base / path).read_text(encoding="utf-8", errors="replace").splitlines()
        except (OSError, KeyError):
            return []

    def add(rule, node, message, **extra):
        key = (rule, node, extra.get("ref", ""))
        if key in seen or any(p in (extra.get("ref") or "") or p == node for p in ignore):
            return
        if extra.get("line") and lint_config.disabled(lines_of(node, extra["path"]), extra["line"], rule):
            return
        seen.add(key)
        sev = config.get("rules", {}).get(rule, RULES[rule][0])
        if sev != "off":
            findings.append({"rule": rule, "severity": sev, "node": node, "message": message, **extra})

    for m in _promote(inv, res.misses, renames or {}):
        if m.rule == "ambiguous-bare-ref":
            add(m.rule, m.node, f"`{m.ref}` matches {len(m.candidates)} plugins: write the full name, "
                f"one of {', '.join(m.candidates)}", ref=m.ref, path=m.path, line=m.line,
                fix={"candidates": list(m.candidates)})
            continue
        what = "file" if "file" in m.rule else "skill"
        add(m.rule, m.node, f"Refers to {what} {m.ref}, which was not found", ref=m.ref, path=m.path, line=m.line)

    # similarity: body text and trigger text (description + when_to_use)
    skills = {k: n for k, n in nodes.items() if n.kind != "external"}
    copies = {(e["source"], e["target"]) for e in edges if e["type"] == "shared-copy"}
    for etype, rule, texts, threshold in (
        ("similar", "near-duplicate", {k: f"{n.name} {n.description} {n.body[:4000]}" for k, n in skills.items()}, SIMILAR_TEXT),
        ("trigger-overlap", "trigger-overlap",
         {k: f"{n.description} {n.when_to_use}" for k, n in skills.items() if len(n.description) > 40}, SIMILAR_TRIGGER),
    ):
        found = [p for p in similarity.pairs(similarity.vectors(texts), threshold)
                 if (p[0], p[1]) not in copies and (p[1], p[0]) not in copies]
        edges += [{"source": a, "target": b, "type": etype, "settled": True, "score": s} for a, b, s in found]
        for cluster in _clusters(found):
            add(rule, cluster[0], f"{RULES[rule][1]}: {len(cluster)} skills", related=cluster)

    # dependencies between plugins
    listed = {p.name for p in inv.plugins.values()}
    for p in inv.plugins.values():
        for dep in p.dependencies:
            if dep not in listed:
                first = p.nodes[0].id if p.nodes else None
                if first:
                    manifest = p.root / ".claude-plugin" / "plugin.json"
                    add("broken-dependency", first, f"{p.name} declares a dependency on {dep}, which no marketplace lists",
                        ref=dep, path=_rel(manifest, p.nodes[0].base))
    uses = defaultdict(Counter)
    for e in edges:
        if e["type"] in ("invokes", "reads-file") and e["settled"]:
            sp, tp = nodes[e["source"]].plugin, nodes[e["target"]].plugin
            if sp is not tp and not sp.name.startswith("(") and tp.name not in sp.dependencies:
                uses[(sp.id, tp.name)][e["source"]] += 1
    for (pid, dep), by_node in uses.items():
        add("undeclared-plugin-dep", by_node.most_common(1)[0][0],
            f"{inv.plugins[pid].name} uses {dep} without declaring it in plugin.json", ref=dep, related=sorted(by_node))

    for l in res.external:
        add("external-ref", l.source, f"Refers to {l.target}, from a plugin that was not scanned", ref=l.target, path=l.path, line=l.line)

    # cycles over directed links; loops of settled calls are warnings
    cycles = _cycles(edges)
    for c in cycles:
        if c["kind"] == "skill-cycle":
            add("skill-cycle", c["nodes"][0], f"{len(c['nodes'])} skills call each other in a loop", related=c["nodes"])

    degree_in, degree_out, in_plugins = Counter(), Counter(), defaultdict(set)
    for e in edges:
        if e["type"] in REFERENCE_TYPES:
            degree_out[e["source"]] += 1
            degree_in[e["target"]] += 1
            in_plugins[e["target"]].add(nodes[e["source"]].plugin.id)
    for k, n in skills.items():
        if not degree_in[k] and not degree_out[k]:
            add("isolated", k, RULES["isolated"][1])
        elif len(in_plugins[k]) >= HUB_PLUGINS:
            add("hub", k, f"Referenced from {len(in_plugins[k])} plugins: renaming it breaks them", related=sorted(
                {e["source"] for e in edges if e["target"] == k and e["type"] in REFERENCE_TYPES}))

    findings.sort(key=lambda f: (("error", "warning", "info").index(f["severity"]), f["rule"], f["node"]))
    fixes.annotate(inv, findings, renames, check_cmd)
    sev = Counter(f["severity"] for f in findings)
    kinds = Counter(n.kind for n in nodes.values())
    return {
        "schema": 1,
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tool": {"name": "skillmap", "version": __version__},
        "sources": inv.sources,
        "marketplaces": sorted(inv.marketplaces.values(), key=lambda m: m["id"]),
        "plugins": [{"id": p.id, "name": p.name, "marketplace": p.marketplace, "external": p.external,
                     "dependencies": p.dependencies} for p in sorted(inv.plugins.values(), key=lambda p: p.id)
                    if p.nodes or p.external],
        "nodes": [{"id": n.id, "name": n.name, "kind": n.kind, "plugin": n.plugin.id, "description": n.description,
                   "when_to_use": n.when_to_use, "path": n.rel_path, "in": degree_in[n.id], "out": degree_out[n.id]}
                  for n in nodes.values()],
        "edges": edges,
        "findings": findings,
        "prompt": fixes.combined_prompt(findings, check_cmd),
        "cycles": cycles,
        "rules": {k: {"severity": v[0], "summary": v[1]} for k, v in RULES.items()},
        "stats": {"nodes": len(nodes), "skills": kinds["skill"], "agents": kinds["agent"], "commands": kinds["command"],
                  "plugins": sum(1 for p in inv.plugins.values() if p.nodes), "edges": len(edges),
                  "errors": sev["error"], "warnings": sev["warning"], "infos": sev["info"]},
    }


def _promote(inv, misses, renames):
    """Turn a possible break into an error when a deterministic rule proves it, each with a clear fix:
    the skill moved to exactly one other plugin (also in code examples, which then went stale), or was renamed
    to one close name in its plugin; the file is
    under reference/ when the folder is references/ (or the reverse); or a skill-local scripts/ or references/
    file exists nowhere in any scanned plugin. Other examples, placeholders, files the skill writes, and
    gitignored paths are never promoted."""
    all_files = None
    ignored = _gitignored([m.target for m in misses if m.rule == "possible-broken-file" and m.why == "plain"])
    out = []
    for m in misses:
        if m.rule == "possible-broken-ref" and m.why in ("plain", "fenced"):
            to, _ = fixes._skill_target(inv, inv.nodes[m.node], m.ref, renames)
            # in an example, only a certain move counts: the exact name now lives in one other plugin
            if to and (m.why == "plain" or to.lstrip("/").split(":", 1)[1] == m.ref.lstrip("/").split(":", 1)[1]):
                m = _with_rule(m, "broken-skill-ref")
        elif m.rule == "possible-broken-file" and m.why == "plain" and m.target not in ignored:
            target = Path(m.target)
            swapped = _swap_reference_folder(target)
            if swapped and swapped.exists():
                m = _with_rule(m, "broken-file-ref")
            elif _bundle_gap(inv.nodes[m.node], m.ref):
                if all_files is None:
                    all_files = [str(f) for p in inv.plugins.values() if p.root and not p.external
                                 for f in p.root.rglob("*") if f.is_file() and ".git" not in f.parts]
                tail = "/" + m.ref.lstrip("./")
                if not any(f.endswith(tail) for f in all_files):
                    m = _with_rule(m, "broken-file-ref")
        out.append(m)
    return out


def _bundle_gap(node, ref):
    """A skill's own reference document (references/*.md) that is missing from a references/ folder the skill
    ships. Scripts and data files are left as warnings: they often live in the user's or another repository,
    or are written at run time."""
    m = re.match(r"^(?:\./)?references/(.+\.md)$", ref)
    if not m or not node.folder or not (node.folder / "references").is_dir():
        return False
    name = m.group(1).rsplit("/", 1)[-1]
    return not (name.startswith(".") or re.fullmatch(r"(?i)(file(name)?|x|example|foo|name)\.md", name))


def _with_rule(m, rule):
    return replace(m, rule=rule, why="")


def _swap_reference_folder(path):
    parts = list(path.parts)
    for i, part in enumerate(parts):
        if part in ("reference", "references"):
            parts[i] = "references" if part == "reference" else "reference"
            return Path(*parts)
    return None


def _gitignored(paths):
    """The subset of paths that git ignores (one `git check-ignore` call per repository)."""
    by_root, roots = defaultdict(dict), {}
    for p in paths:
        real = Path(p).resolve()  # git reports paths behind symlinks (macOS /var) as outside the repo
        folder = real.parent
        while not folder.exists() and folder != folder.parent:
            folder = folder.parent
        if folder not in roots:
            r = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=folder, capture_output=True, text=True)
            roots[folder] = r.stdout.strip() if r.returncode == 0 else None
        if roots[folder]:
            by_root[roots[folder]][str(real)] = p
    out = set()
    for root, items in by_root.items():
        r = subprocess.run(["git", "check-ignore", "--no-index", "--stdin"], cwd=root, input="\n".join(items),
                           capture_output=True, text=True)
        out.update(items[line] for line in r.stdout.splitlines() if line in items)
    return out


def _rel(path, base):
    try:
        return str(path.relative_to(base))
    except ValueError:
        return str(path)


def _edge(l):
    e = {"source": l.source, "target": l.target, "type": l.type, "settled": l.settled, "evidence": l.evidence}
    if l.path:
        e.update(path=l.path, line=l.line)
    return e


def _dedupe(edges):
    """One edge per pair and type; a guessed mention adds nothing next to a stronger link."""
    strong = {(e["source"], e["target"]) for e in edges if e["type"] != "mentions"}
    out, seen = [], set()
    for e in edges:
        key = (e["source"], e["target"], e["type"])
        if key in seen or (e["type"] == "mentions" and key[:2] in strong):
            continue
        seen.add(key)
        out.append(e)
    return out


def _clusters(pairs):
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b, _ in pairs:
        parent[find(a)] = find(b)
    groups = defaultdict(list)
    for x in list(parent):
        groups[find(x)].append(x)
    return sorted((sorted(g) for g in groups.values()), key=lambda g: (-len(g), g[0]))


def _cycles(edges):
    """Groups of skills that reach each other. Loops made of calls alone are reported as invocation loops."""
    directed = [e for e in edges if e["type"] in ("invokes", "handoff", "reads-file")]
    loops = _scc([(e["source"], e["target"]) for e in directed if e["type"] == "invokes"])
    out = [{"nodes": c, "kind": "skill-cycle"} for c in loops]
    looped = {frozenset(c) for c in loops}
    for comp in _scc([(e["source"], e["target"]) for e in directed]):
        if frozenset(comp) in looped:
            continue
        members = set(comp)
        types = {e["type"] for e in directed if e["source"] in members and e["target"] in members}
        out.append({"nodes": comp, "kind": "handoff-loop" if types == {"handoff"} else "mixed"})
    return out


def _scc(arcs):
    """Strongly connected components with more than one member (iterative Tarjan)."""
    adj = defaultdict(list)
    for a, b in arcs:
        adj[a].append(b)
    index, low, stack, on, comps, counter = {}, {}, [], set(), [], [0]

    def visit(v):
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on.add(v)

    for root in list(adj):
        if root in index:
            continue
        visit(root)
        work = [(root, 0)]
        while work:
            v, i = work[-1]
            if i < len(adj[v]):
                work[-1] = (v, i + 1)
                w = adj[v][i]
                if w not in index:
                    visit(w)
                    work.append((w, 0))
                elif w in on:
                    low[v] = min(low[v], index[w])
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[v])
            if low[v] == index[v]:
                comp = []
                while True:
                    w = stack.pop()
                    on.discard(w)
                    comp.append(w)
                    if w == v:
                        break
                if len(comp) > 1:
                    comps.append(sorted(comp))
    return sorted(comps, key=lambda c: (-len(c), c[0]))
