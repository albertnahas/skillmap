"""Command line: `skillmap` (map), `skillmap check` (CI gate), `skillmap find` (search the index)."""
import argparse
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import webbrowser
from pathlib import Path

from . import __version__, analyze, classify, discover, links, report, similarity

CACHE = Path(os.environ.get("SKILLMAP_CACHE", Path.home() / ".cache" / "skillmap"))


COMMANDS = ("map", "check", "find")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in (*COMMANDS, "-h", "--help", "--version"):
        argv.insert(0, "map")  # `skillmap [sources]` means `skillmap map [sources]`
    args = _parser().parse_args(argv)
    return args.func(args)


def _parser():
    p = argparse.ArgumentParser(prog="skillmap", description="Map and check how Claude Code skills, agents and "
                                                             "commands depend on each other.")
    p.add_argument("--version", action="version", version=f"skillmap {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp):
        sp.add_argument("sources", nargs="*", help="marketplace or plugin folders, GitHub owner/repo, or git URLs "
                                                  "(default: your Claude home and this project)")
        sp.add_argument("--home", action="store_true", help="also scan ~/.claude when sources are given")
        sp.add_argument("--config", type=Path, help="JSON config (default: .skillmap.json in the first source or here)")
        sp.add_argument("--classify", action="store_true",
                        help="ask Claude Haiku to label unclear links and possible breaks (cached by file content)")
        sp.add_argument("--json", type=Path, metavar="FILE", help="also write the report as JSON")

    m = sub.add_parser("map", help="build the interactive map (default)")
    common(m)
    m.add_argument("-o", "--output", type=Path, default=Path("skillmap.html"), help="HTML file (default: skillmap.html)")
    m.add_argument("--no-open", action="store_true", help="do not open the map in a browser")
    m.set_defaults(func=cmd_map)

    c = sub.add_parser("check", help="report errors and warnings; exit 1 when the gate fails (for CI)")
    common(c)
    c.add_argument("--base", help="git ref to compare with: only findings this change introduces count")
    c.add_argument("--fail-on", choices=("error", "warning", "never"), default="error")
    c.add_argument("--format", choices=("text", "github", "markdown"), default="text")
    c.add_argument("--html", type=Path, metavar="FILE", help="also write the map")
    c.add_argument("--markdown", type=Path, metavar="FILE", help="also write a PR comment body")
    c.set_defaults(func=cmd_check)

    f = sub.add_parser("find", help="which existing skills match this text (before you write a new one)")
    f.add_argument("query")
    f.add_argument("sources", nargs="*")
    f.add_argument("--home", action="store_true")
    f.add_argument("-n", type=int, default=10)
    f.set_defaults(func=cmd_find)

    return p


# ---------------------------------------------------------------- commands

def build(args, sources=None):
    sources = args.sources if sources is None else sources
    inv = discover.discover(sources, home=_home(args, sources), project=None if sources else Path.cwd(),
                            cache_dir=CACHE)
    if not inv.nodes:
        raise SystemExit("skillmap: no skills, agents or commands found")
    res = links.extract(inv)
    mode = "static"
    if args.classify:
        res = classify.refine(inv, res, CACHE / "labels.json")
        mode = "classified"
    return analyze.build(inv, res, mode, _config(args, sources))


def cmd_map(args):
    rep = build(args)
    args.output.write_text(report.to_html(rep), encoding="utf-8")
    _write_json(args, rep)
    print(report.to_text(rep, limit=15, min_severity="warning"))
    print(f"\nMap: {args.output.resolve()}")
    if not args.no_open:
        webbrowser.open(args.output.resolve().as_uri())
    return 0


def cmd_check(args):
    rep = build(args)
    new, fixed = None, 0
    if args.base:
        base = _build_at(args, args.base)
        before = {_key(f) for f in base["findings"]}
        after = {_key(f) for f in rep["findings"]}
        new = [f for f in rep["findings"] if _key(f) not in before]
        fixed = len(before - after)
    gated = rep["findings"] if new is None else new
    _write_json(args, rep)
    if args.html:
        args.html.write_text(report.to_html(rep), encoding="utf-8")
    if args.markdown:
        args.markdown.write_text(report.to_markdown(rep, new, fixed), encoding="utf-8")
    if args.format == "github":
        print(report.to_github(dict(rep, findings=gated), _repo_prefix(args.sources)))
    elif args.format == "markdown":
        print(report.to_markdown(rep, new, fixed))
    else:
        shown = dict(rep, findings=gated)
        print(report.to_text(shown, min_severity="warning"))
        if new is not None:
            print(f"Compared with {args.base}: {len(new)} new findings, {fixed} fixed.")
    levels = {"error": {"error"}, "warning": {"error", "warning"}, "never": set()}[args.fail_on]
    return 1 if any(f["severity"] in levels for f in gated) else 0


def cmd_find(args):
    inv = discover.discover(args.sources, home=_home(args, args.sources), project=None if args.sources else Path.cwd(),
                            cache_dir=CACHE)
    texts = {k: f"{n.name.replace('-', ' ')} {n.description} {n.when_to_use}" for k, n in inv.nodes.items()}
    vecs = similarity.vectors(texts, min_df=1, max_df=1.0)
    for nid, score in similarity.search(vecs, args.query, args.n):
        n = inv.nodes[nid]
        print(f"{score:5.2f}  {n.plugin.name}:{n.name}  {n.description[:110]}")
    return 0


# ---------------------------------------------------------------- helpers

def _home(args, sources):
    return Path.home() / ".claude" if (not sources or args.home) else None


def _config(args, sources):
    path = args.config or next((Path(s) / ".skillmap.json" for s in sources if (Path(s) / ".skillmap.json").is_file()),
                               Path(".skillmap.json"))
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _write_json(args, rep):
    if args.json:
        args.json.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")


def _key(f):
    return (f["rule"], f["node"], f.get("ref", ""))


def _git_root(path):
    out = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=path, capture_output=True, text=True)
    if out.returncode:
        raise SystemExit(f"skillmap: --base needs a git checkout: {path}")
    return Path(out.stdout.strip())


def _repo_prefix(sources):
    """Path of the scanned folder inside the repository, for inline annotations."""
    src = Path(sources[0] if sources else ".").resolve()
    rel = os.path.relpath(src, _git_root(src))
    return "" if rel == "." else rel.rstrip("/") + "/"


def _build_at(args, ref):
    """The same scan on an older commit, extracted to a temporary folder."""
    sources = args.sources or ["."]
    root = _git_root(Path(sources[0]).resolve())
    with tempfile.TemporaryDirectory(prefix="skillmap-base-") as tmp:
        archive = subprocess.run(["git", "archive", "--format=tar", ref], cwd=root, capture_output=True)
        if archive.returncode:
            raise SystemExit(f"skillmap: cannot read {ref}: {archive.stderr.decode().strip()}")
        tar = Path(tmp) / "base.tar"
        tar.write_bytes(archive.stdout)
        with tarfile.open(tar) as t:
            safe = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
            t.extractall(Path(tmp) / "tree", **safe)
        moved = [Path(tmp) / "tree" / os.path.relpath(Path(s).resolve(), root) for s in sources]
        if not all(p.is_dir() for p in moved):  # the folder is new in this change: nothing to compare with
            return {"findings": []}
        return build(args, [str(p) for p in moved])
