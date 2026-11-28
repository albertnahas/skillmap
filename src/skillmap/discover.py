"""Find marketplaces, plugins and their skills, agents and commands.

A source is one of:
- a marketplace folder (has .claude-plugin/marketplace.json): every plugin it hosts is scanned; plugins it
  lists but hosts elsewhere are recorded as external so references to them are not reported as broken;
- a plugin folder (has .claude-plugin/plugin.json);
- a GitHub "owner/repo" or a git URL: shallow-cloned into the cache, then treated as above;
- any other folder: every SKILL.md under it, grouped as one plugin.
With no source, the Claude home is used: the plugins installed in ~/.claude, your personal skills,
agents and commands, and the current project's .claude folder.
"""
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import frontmatter

PERSONAL = "(personal)"
PROJECT = "(project)"
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}


@dataclass
class Plugin:
    id: str
    name: str
    marketplace: str
    root: Path = None
    external: bool = False
    dependencies: list = field(default_factory=list)
    nodes: list = field(default_factory=list)
    workflows: set = field(default_factory=set)  # names callable as plugin:name, not mapped as nodes


@dataclass
class Node:
    id: str
    name: str
    kind: str  # skill | agent | command | external
    plugin: Plugin
    file: Path = None
    base: Path = None  # source root, for relative paths in the report
    description: str = ""
    when_to_use: str = ""
    body: str = ""

    @property
    def folder(self):
        return self.file.parent if self.kind == "skill" else None

    @property
    def rel_path(self):
        if not self.file:
            return ""
        try:
            return str(self.file.relative_to(self.base))
        except ValueError:
            return str(self.file)


@dataclass
class Inventory:
    sources: list = field(default_factory=list)
    marketplaces: dict = field(default_factory=dict)  # id -> {"id", "name", "external"}
    plugins: dict = field(default_factory=dict)  # id -> Plugin
    nodes: dict = field(default_factory=dict)  # id -> Node
    catalog: dict = field(default_factory=dict)  # (marketplace, plugin name) -> marketplace.json entry
    _seen_files: set = field(default_factory=set)

    def marketplace(self, name, external=False):
        return self.marketplaces.setdefault(name, {"id": name, "name": name, "external": external})

    def plugin(self, name, marketplace, root=None, external=False, dependencies=()):
        pid = f"{marketplace}/{name}"
        if pid not in self.plugins:
            self.marketplace(marketplace)
            self.plugins[pid] = Plugin(pid, name, marketplace, root, external, list(dependencies))
        return self.plugins[pid]

    def add_node(self, plugin, kind, file, base, name=None):
        real = file.resolve()
        if real in self._seen_files:
            return None
        self._seen_files.add(real)
        text = _read(file)
        meta, body = frontmatter.split(text)
        folder_name = file.parent.name if kind == "skill" else file.stem
        name = name or meta.get("name") or folder_name
        prefix = {"skill": "", "command": "/", "agent": "@"}[kind]
        nid = f"{plugin.id}:{prefix}{name}"
        if nid in self.nodes:  # two files claim one name: keep both, key the second by its folder
            nid = f"{nid}#{folder_name}"
        description = meta.get("description", "")
        if not description and kind != "skill":
            description = _first_paragraph(body)
        node = Node(nid, name, kind, plugin, file, base, description,
                    meta.get("when_to_use", ""), body)
        self.nodes[nid] = node
        plugin.nodes.append(node)
        return node


def discover(sources, home=None, project=None, cache_dir=None):
    inv = Inventory()
    for src in sources:
        _add_source(inv, src, cache_dir)
    if home:
        _add_claude_home(inv, Path(home))
    if project and (Path(project) / ".claude").is_dir():
        _add_loose(inv, Path(project) / ".claude", PROJECT, PROJECT, Path(project))
        inv.sources.append({"label": str(Path(project) / ".claude"), "kind": "project", "path": str(project)})
    return inv


# ---------------------------------------------------------------- sources

def _add_source(inv, src, cache_dir):
    path = Path(src).expanduser()
    kind = "folder"
    if not path.exists() and _is_remote(src):
        path, kind = _clone(src, cache_dir), "git"
    if not path.is_dir():
        raise SystemExit(f"skillmap: source not found: {src}")
    path = path.resolve()
    if (path / ".claude-plugin" / "marketplace.json").is_file():
        name = _add_marketplace(inv, path)
        kind = "marketplace" if kind == "folder" else kind
    elif (path / ".claude-plugin" / "plugin.json").is_file():
        name = _add_plugin(inv, path, "(local)", base=path).name
        kind = "plugin" if kind == "folder" else kind
    else:
        name = path.name
        plugin = inv.plugin(name, "(local)", path)
        for f in _walk(path, "SKILL.md"):
            inv.add_node(plugin, "skill", f, path)
    inv.sources.append({"label": src, "kind": kind, "path": str(path), "name": name})


def _is_remote(src):
    return bool(re.match(r"^[\w.-]+/[\w.-]+$", src) or re.match(r"^(https?://|git@|ssh://)", src))


def _clone(src, cache_dir):
    url = src if re.match(r"^(https?://|git@|ssh://)", src) else f"https://github.com/{src}.git"
    slug = re.sub(r"[^\w.-]+", "_", re.sub(r"^\w+://|\.git$", "", url))
    dest = Path(cache_dir).expanduser() / "repos" / slug
    if (dest / ".git").is_dir():
        _git(["fetch", "--depth", "1", "origin", "HEAD"], dest)
        _git(["reset", "--hard", "FETCH_HEAD"], dest)
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        _git(["clone", "--depth", "1", "--quiet", url, str(dest)], None)
    return dest


def _git(args, cwd):
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if result.returncode:
        raise SystemExit(f"skillmap: git {' '.join(args[:2])} failed: {result.stderr.strip()}")


# ---------------------------------------------------------------- marketplaces and plugins

def _add_marketplace(inv, root, name=None, scan=True):
    manifest = _json(root / ".claude-plugin" / "marketplace.json")
    name = name or manifest.get("name") or root.name
    inv.marketplace(name)
    plugin_root = (manifest.get("metadata") or {}).get("pluginRoot", "")
    for entry in manifest.get("plugins", []):
        inv.catalog[(name, entry["name"])] = entry
        source = entry.get("source")
        if isinstance(source, dict) and source.get("source") in (None, "relative") and source.get("path"):
            source = source["path"]
        if isinstance(source, str) and scan:
            base = root if source.startswith(("./", "../")) or not plugin_root else root / plugin_root
            _add_plugin(inv, (base / source).resolve(), name, entry=entry, base=root)
        else:  # hosted elsewhere, or a catalogue we only read names from
            inv.plugin(entry["name"], name, external=True)
    if scan and (root / ".claude").is_dir():  # the repo's own development skills
        _add_loose(inv, root / ".claude", "(repo)", name, root)
    return name


def _add_plugin(inv, root, marketplace, entry=None, base=None):
    manifest = _json(root / ".claude-plugin" / "plugin.json")
    entry = entry or {}
    name = entry.get("name") or manifest.get("name") or root.name
    deps = [d["name"] if isinstance(d, dict) else d for d in manifest.get("dependencies", [])]
    plugin = inv.plugin(name, marketplace, root, dependencies=deps)
    plugin.root, plugin.dependencies = root, deps
    for kind, folder, pattern in (("skill", "skills", "SKILL.md"), ("command", "commands", "*.md"),
                                  ("agent", "agents", "*.md")):
        declared = entry.get(folder, manifest.get(folder)) or []
        declared = [root / p for p in ([declared] if isinstance(declared, str) else declared)]
        # plugin.json paths add to the default folder; a marketplace entry's paths define the plugin on their own
        paths = declared if folder in entry else [root / folder] + declared
        for p in paths:
            for f in ([p] if p.is_file() else _walk(p, pattern)):
                inv.add_node(plugin, kind, f, base or root)
    plugin.workflows = {f.stem for f in (root / "workflows").glob("*") if f.suffix in (".js", ".mjs", ".ts", ".md")} \
        if (root / "workflows").is_dir() else set()
    if not plugin.nodes:  # unusual layout: fall back to every SKILL.md in the plugin
        for f in _walk(root, "SKILL.md"):
            inv.add_node(plugin, "skill", f, base or root)
    return plugin


def _add_loose(inv, folder, plugin_name, marketplace, base):
    """Personal, project or repo-level .claude folder: skills/, agents/, commands/."""
    plugin = inv.plugin(plugin_name, marketplace, folder)
    skills = folder / "skills"
    if skills.is_dir():
        for entry in sorted(skills.iterdir()):
            f = entry / "SKILL.md"
            if f.is_file():
                inv.add_node(plugin, "skill", f, base)
    for kind, sub in (("agent", "agents"), ("command", "commands")):
        for f in _walk(folder / sub, "*.md"):
            inv.add_node(plugin, kind, f, base)


# ---------------------------------------------------------------- Claude home

def _add_claude_home(inv, home):
    plugins_dir = home / "plugins"
    known = _json(plugins_dir / "known_marketplaces.json")
    for mname, info in known.items():  # catalogues: plugin names only, so uninstalled ones resolve as external
        loc = Path(info.get("installLocation", ""))
        if (loc / ".claude-plugin" / "marketplace.json").is_file():
            _add_marketplace(inv, loc, mname, scan=False)
    installed = _json(plugins_dir / "installed_plugins.json").get("plugins", {})
    for key, entries in installed.items():
        pname, _, mname = key.partition("@")
        entry = max(entries, key=lambda e: e.get("lastUpdated", ""))
        root = Path(entry.get("installPath", ""))
        if root.is_dir():
            inv.plugins.pop(f"{mname or '(local)'}/{pname}", None)  # replace the catalogue stub
            mname = mname or "(local)"
            entry = dict(inv.catalog.get((mname, pname), {}), name=pname)  # may declare skill paths (strict: false)
            _add_plugin(inv, root, mname, entry=entry, base=root)
    _add_loose(inv, home, PERSONAL, PERSONAL, home)
    inv.sources.append({"label": "~/.claude", "kind": "claude-home", "path": str(home)})


# ---------------------------------------------------------------- helpers

def _walk(root, pattern):
    if not root.is_dir():
        return []
    out = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for f in sorted(filenames):
            if (f == pattern) if pattern == "SKILL.md" else (f.endswith(".md") and f.lower() != "readme.md"):
                out.append(Path(dirpath) / f)
    return out


def _first_paragraph(body):
    """Commands and agents without frontmatter: Claude shows their first line of prose."""
    for line in body.splitlines():
        line = line.strip()
        if line and not line.startswith(("#", "```", "---", "<")):
            return line[:300]
    return ""


def _json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _read(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
