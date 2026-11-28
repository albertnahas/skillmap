"""Find the references between skills, agents and commands, and the references that lead nowhere.

Only plain text rules, no model. A link is "settled" when its form leaves no doubt (a Skill() or
subagent call, a declared tool, a file the skill reads). Everything else is a "mentions" guess that the
text cannot settle. Broken references are errors when their form is unambiguous or a deterministic rule
proves them (see analyze.promote); other misses stay "possible" warnings.
"""
import hashlib
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Link:
    source: str
    target: str
    type: str  # invokes | handoff | mentions | reads-file | shared-copy
    settled: bool
    evidence: str
    path: str = ""
    line: int = 0
    context: str = ""


@dataclass
class Miss:
    rule: str  # broken-skill-ref | broken-file-ref | possible-broken-ref | possible-broken-file
    node: str
    ref: str
    path: str
    line: int
    context: str = ""
    candidates: tuple = ()  # ambiguous-bare-ref: the full names it could mean
    why: str = ""  # why a miss is only possible: fenced | placeholder | writes | outside | plain
    target: str = ""  # possible-broken-file: where the file was expected


@dataclass
class Result:
    links: list = field(default_factory=list)
    misses: list = field(default_factory=list)
    external: list = field(default_factory=list)  # Link to plugins listed but not scanned


_SKILL_CALL = re.compile(r"""Skill\(\s*['"]?([\w:./@-]+?)['"]?\s*[,)]|["']?\bskill["']?\s*[:=]\s*["']([\w:/-]+)["']""")
_LABELLED_CALL = re.compile(r"\b(?:Skill|Agent|Subagent)(?: tool)?:\s*`?/?([\w:-]+?)`?(?=[\s.,;)]|$)")
_WIKI = re.compile(r"\[\[([a-z][\w:-]*)\]\]")
_NAMED = re.compile(r"`/?([a-z][a-z0-9-]{2,})`\s+(?:skill|agent|subagent|command)s?\b"
                    r"|\b(?:skill|agent|subagent|command)s?\s+`/?([a-z][a-z0-9-]{2,})`")
_SUBAGENT = re.compile(r"""subagent_type["']?\s*[:=]\s*["']([\w:-]+)["']""")
_PLUGIN_ROOT = re.compile(r"\$\{?CLAUDE_PLUGIN_ROOT\}?/([\w./-]+)")
_MD_LINK = re.compile(r"\]\(([^)\s#]+)(?:#[^)]*)?\)")
_BUNDLED = re.compile(r"`((?:\./|\.\./)*(?:references?|scripts|templates|assets|examples)/[\w./-]+)`")
_CROSS_SKILL = re.compile(r"`((?:\.\./)+[\w.-]+/[\w./-]+|skills/[\w.-]+/[\w./-]+)`")
_BARE = re.compile(r"(?:`/?|(?<![\w/.-])/)([a-z][a-z0-9-]{3,}[a-z0-9])(?=`|[^\w/.-]|$)")
_TEMPLATE_VAR = re.compile(r"<[\w ./:-]*>|\{\{?[\w ./:-]*\}?\}|\$\{?[A-Z_]+")
_PLACEHOLDER = re.compile(r"[<>{}*$]|XXX|YYYY|\.\.\.|example|your-|my-|foo|slug")
_WRITES = re.compile(r"\b(writes?|create[sd]?|save[sd]?|generate[sd]?|output|produce[sd]?|export(?:s|ed)?)\b", re.I)
_FILE_EXT = re.compile(r"\.(md|sh|py|json|ya?ml|js|mjs|ts|txt|toml|sql|rb)$")


class Resolver:
    """Turns a written name into a node id, the way a user or the Skill tool would."""

    def __init__(self, inv):
        self.inv = inv
        self.by_plugin = defaultdict(dict)  # plugin name -> {name -> [node ids]}
        self.by_bare = defaultdict(list)  # bare name -> node ids
        self.scanned = defaultdict(list)  # plugin name -> [Plugin] with files
        self.listed = set()  # plugin names a marketplace lists but we did not scan
        for p in inv.plugins.values():
            (self.listed.add(p.name) if p.external else self.scanned[p.name].append(p))
        for n in inv.nodes.values():  # Claude Code knows a skill by its declared name, not its folder
            self.by_plugin[n.plugin.name].setdefault(n.name, []).append(n.id)
            self.by_bare[n.name].append(n.id)
        self.listed -= set(self.scanned)
        names = sorted(set(self.scanned) | self.listed, key=len, reverse=True)
        alt = "|".join(re.escape(p) for p in names) or r"(?!x)x"
        self.plugin_token = re.compile(
            rf"(?<![\w./@-])/?((?:{alt}):[a-z0-9][\w-]*(?::[a-z0-9][\w-]*)?)(?![\w-])")
        colon = [n for n in self.by_bare if ":" in n]
        self.colon_token = re.compile(
            r"(?<![\w-])(" + "|".join(re.escape(n) for n in sorted(colon, key=len, reverse=True)) + r")(?![\w-])"
        ) if colon else None

    def resolve(self, token, src):
        """-> (status, node id or plugin name). status: ok | ambiguous | missing | external | workflow | unknown.
        "ambiguous": a bare name that several other plugins have; the id is the likeliest one."""
        token = token.strip("`'\"/ ")
        left, sep, right = token.partition(":")
        if sep and left in self.scanned:
            right = right.lstrip("/@")
            for name in (right, right.split(":")[0], token):
                ids = self.by_plugin[left].get(name)
                if ids:
                    return "ok", self._prefer(ids, src)
            if any(right in p.workflows for p in self.scanned[left]):
                return "workflow", token
            return "missing", token
        if token in self.by_bare:
            ids = self.by_bare[token]
            plugins = {self.inv.nodes[i].plugin.id for i in ids}
            mine = src.plugin.id in plugins
            return ("ok" if mine or len(plugins) == 1 else "ambiguous"), self._prefer(ids, src)
        if sep and left in self.listed:
            return "external", left
        return "unknown", token

    def _prefer(self, ids, src):
        """Same plugin, then same marketplace, then the first."""
        nodes = [self.inv.nodes[i] for i in ids]
        for test in (lambda n: n.plugin is src.plugin, lambda n: n.plugin.marketplace == src.plugin.marketplace):
            hit = [n.id for n in nodes if test(n)]
            if hit:
                return hit[0]
        return ids[0]


def extract(inv):
    res, resolver = Result(), Resolver(inv)
    owners = {n.folder.resolve(): n.id for n in inv.nodes.values() if n.folder}
    seen = set()

    def link(src, tgt, type_, settled, evidence, path, line, context):
        key = (src.id, tgt, type_)
        if tgt == src.id or key in seen:
            return
        seen.add(key)
        res.links.append(Link(src.id, tgt, type_, settled, evidence[:160], path, line, context))

    def miss(rule, src, ref, path, line, context, why="", target=""):
        res.misses.append(Miss(rule, src.id, ref, path, line, context, why=why, target=target))

    for node in list(inv.nodes.values()):
        for f, text in _files_of(node):
            rel = _rel(f, node.base)
            lines, fenced = text.splitlines(), False
            for i, line in enumerate(lines):
                if line.lstrip().startswith(("```", "~~~")):
                    fenced = not fenced
                    continue
                ctx = "\n".join(lines[max(0, i - 1):i + 2])[:600]
                _scan_line(node, line, i + 1, rel, ctx, f, fenced, resolver, owners, link, miss, res)
    _shared_copies(inv, link)
    return res


def _scan_line(node, line, lineno, rel, ctx, f, fenced, resolver, owners, link, miss, res):
    """One line of a skill file. Inside fenced code blocks, misses are only possible: they are often examples."""
    calls = []
    for m in _SKILL_CALL.finditer(line):
        calls.append(m.group(1) or m.group(2))
    calls += [m.group(1) for m in _SUBAGENT.finditer(line)]
    calls += [m.group(1) for m in _LABELLED_CALL.finditer(line)]  # "invoke `Skill: x`", "Agent: x"
    in_tools = line.lstrip().startswith("allowed-tools")
    for tok in calls:
        if tok in ("name", "skill"):
            continue
        status, tgt = resolver.resolve(tok, node)
        if status == "ambiguous":
            options = tuple(sorted({f"{resolver.inv.nodes[i].plugin.name}:{tok}" for i in resolver.by_bare[tok]}))
            res.misses.append(Miss("ambiguous-bare-ref", node.id, tok, rel, lineno, ctx, candidates=options))
            status = "ok"
        if status == "ok":
            link(node, tgt, "invokes", True, tok, rel, lineno, ctx)
        elif status == "missing" or (status == "unknown" and in_tools):
            miss("possible-broken-ref" if fenced else "broken-skill-ref", node, tok, rel, lineno, ctx)
        elif status in ("external", "unknown") and ":" in tok:
            res.external.append(Link(node.id, tok, "invokes", True, tok, rel, lineno, ctx))
    if "<!--" in line or "mcp__" in line:  # HTML markers and MCP tool ids reuse plugin:name shapes
        tokens = []
    else:
        tokens = [m.group(1) for m in resolver.plugin_token.finditer(line)]
        if resolver.colon_token:
            tokens += [m.group(1) for m in resolver.colon_token.finditer(line)]
    for tok in tokens:
        if tok in calls or re.search(r"plugin:" + re.escape(tok), line) or len(tok.split(":")[-1]) < 2:
            continue
        status, tgt = resolver.resolve(tok, node)
        if status == "ok":
            link(node, tgt, "mentions", False, tok, rel, lineno, ctx)
        elif status == "missing":
            strong = f"/{tok}" in line or f"`{tok}`" in line
            placeholder = _PLACEHOLDER.search(tok) or _TEMPLATE_VAR.search(line)
            why = "fenced" if fenced else "placeholder" if placeholder else "" if strong else "plain"
            miss("possible-broken-ref" if why else "broken-skill-ref", node, tok, rel, lineno, ctx, why=why)
        elif status == "external":
            res.external.append(Link(node.id, tok, "mentions", False, tok, rel, lineno, ctx))
    named = {m.group(1) or m.group(2) for m in _NAMED.finditer(line)}  # "the `commit` skill"
    bare = [m.group(1) for m in _BARE.finditer(line)] + [m.group(1) for m in _WIKI.finditer(line)] + sorted(named)
    for tok in dict.fromkeys(bare):
        if ("-" not in tok and tok not in named) or tok in calls or tok not in resolver.by_bare:
            continue
        status, tgt = resolver.resolve(tok, node)
        if status == "ok":
            link(node, tgt, "mentions", False, tok, rel, lineno, ctx)
        elif status == "ambiguous" and not fenced:
            options = tuple(sorted({f"{resolver.inv.nodes[i].plugin.name}:{tok}" for i in resolver.by_bare[tok]}))
            if len(options) > 1:
                res.misses.append(Miss("ambiguous-bare-ref", node.id, tok, rel, lineno, ctx, candidates=options))
    _scan_paths(node, line, lineno, ctx, f, fenced, owners, link, miss)


def resolver_token(text):
    """A plugin:name reference in the text (any plugin), so a path after it belongs to that skill."""
    return re.search(r"[a-z][\w-]*:[a-z][\w-]+`", text)


def _scan_paths(node, line, lineno, ctx, f, fenced, owners, link, miss):
    if f.name.lower().startswith("changelog"):  # history, not instructions
        return
    root = node.plugin.root
    found = []  # (ref, candidate absolute path, strong, position in the line)
    for m in _PLUGIN_ROOT.finditer(line):
        if root:
            found.append((m.group(0), root / m.group(1), True, m.start()))
    code_spans = [m.span() for m in re.finditer(r"`[^`]*`", line)]
    for m in _MD_LINK.finditer(line):
        ref = m.group(1)
        if not re.match(r"^[a-z]+:", ref) and not ref.startswith(("/", "~")) and _FILE_EXT.search(ref):
            in_code = any(a <= m.start() < b for a, b in code_spans)  # a link written as an example
            found.append((ref, f.parent / ref, not in_code, m.start()))
    for m in _BUNDLED.finditer(line):
        ref = m.group(1)
        found.append((ref, (node.folder or f.parent) / ref, False, m.start()))
    for m in _CROSS_SKILL.finditer(line):  # `../other-skill/references/x.md`, `skills/x/scripts/y.sh`
        ref = m.group(1)
        if _FILE_EXT.search(ref) and not any(ref == r for r, *_ in found):
            base = root if ref.startswith("skills/") and root else f.parent
            found.append((ref, base / ref, False, m.start()))
    for ref, target, strong, pos in found:
        clean = ref.rstrip(".,:;)")
        if _PLACEHOLDER.search(clean):
            continue
        hit = _locate(Path(str(target).rstrip(".,:;)")), clean, node, f)
        if hit is None:
            before = line[:pos]
            writes = _WRITES.search(before[-60:])  # "writes `x`", "creates the `x` file"
            other = _NAMED.search(before) or resolver_token(before)  # "the `x` skill (`references/y.md`)"
            why = ("fenced" if fenced else "writes" if writes else "other-skill" if other else
                   "outside" if not _ships_with(node, target, f) else "" if strong else "plain")
            miss("possible-broken-file" if why else "broken-file-ref", node, clean, _rel(f, node.base), lineno, ctx,
                 why=why, target=str(target))
            continue
        owner = _owner(hit, owners)
        if owner and owner != node.id:
            link(node, owner, "reads-file", True, clean, _rel(f, node.base), lineno, ctx)


def _ships_with(node, target, f):
    """A missing file is surely broken only when it would sit inside the skill or plugin that ships it.
    Commands and agents have no bundle, templates are copied into the user's project, and paths that
    leave the plugin usually point into the user's repository."""
    root = node.plugin.root
    if node.kind != "skill" or "templates" in f.parts or not root:
        return False
    try:
        Path(os.path.normpath(target)).relative_to(root)
        return True
    except ValueError:
        return False


def _locate(target, ref, node, f):
    """The file a reference points to, trying the bases a skill author may have meant."""
    rel = re.sub(r"^(\.\./|\./)+", "", ref.split("${CLAUDE_PLUGIN_ROOT}/")[-1].split("CLAUDE_PLUGIN_ROOT/")[-1])
    bases = [node.folder, f.parent, node.plugin.root, node.plugin.root / "skills" if node.plugin.root else None, node.base]
    for cand in [target] + [b / rel for b in bases if b]:
        try:
            if cand.exists():
                return cand.resolve()
        except OSError:
            continue
    return _in_sibling_skill(node.plugin.root, rel)


def _in_sibling_skill(root, rel):
    """Agents and commands often name a file that lives in one of their plugin's skill folders
    (`references/x.md` meaning skills/<some-skill>/references/x.md). Accept it when exactly one file fits."""
    if not root or not rel or "/" not in rel and not _FILE_EXT.search(rel):
        return None
    tail = "/" + rel.lstrip("./")
    hits = [p for p in root.rglob(Path(rel).name) if str(p).endswith(tail) and ".git" not in p.parts]
    return hits[0].resolve() if len(hits) == 1 else None


def _owner(path, owners):
    for parent in [path, *path.parents]:
        if parent in owners:
            return owners[parent]
    return None


def _files_of(node):
    """The node's own file plus the markdown files bundled with a skill (they carry links too)."""
    yield node.file, _read(node.file)
    if node.folder:
        for f in sorted(node.folder.rglob("*.md")):
            if f != node.file and not any(p in f.parts for p in (".git", "node_modules")):
                yield f, _read(f)


def _shared_copies(inv, link):
    """Identical bundled files in different skills: copies kept in sync, or drifting duplicates."""
    by_hash = defaultdict(set)
    for n in inv.nodes.values():
        if not n.folder:
            continue
        for f in n.folder.rglob("*"):
            if f.is_file() and f.name != "SKILL.md" and _FILE_EXT.search(f.name) and f.stat().st_size > 400:
                body = "\n".join(l for l in _read(f).splitlines() if not re.search(r"auto-?copied|do not edit", l, re.I))
                by_hash[hashlib.sha1(body.encode()).hexdigest()].add((n.id, f.name))
    for group in by_hash.values():
        ids = sorted({i for i, _ in group})
        for a in range(len(ids)):
            for b in range(a + 1, len(ids)):
                name = next(fn for i, fn in group if i == ids[b])
                link(inv.nodes[ids[a]], ids[b], "shared-copy", True, name, "", 0, "")


def _rel(f, base):
    try:
        return str(f.relative_to(base))
    except ValueError:
        return str(f)


def _read(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
