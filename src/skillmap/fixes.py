"""Turn errors into fixes: a unique, safe replacement when there is one, candidates when there are several,
and a ready-to-paste prompt for Claude either way.

A fix is only offered when exactly one target fits: the skill renamed in this change (from --base), the
same name now living in exactly one other plugin, one close name in the same plugin, or one file with the
same name in the plugin. Anything less certain lists candidates and never edits.
"""
import difflib
import os
import re
from pathlib import Path

ERROR_RULES = ("broken-skill-ref", "broken-file-ref", "broken-dependency")


def annotate(inv, findings, renames=None, check_cmd="skillmap check", cwd=None):
    """Adds `fix` and `prompt` to every error finding, in place."""
    renames = renames or {}
    cwd = Path(cwd or os.getcwd())
    for f in findings:
        if f["rule"] not in ERROR_RULES:
            continue
        node = inv.nodes.get(f["node"])
        if not node:
            continue
        file = (node.base / f["path"]) if f.get("path") else None
        line_text = _line(file, f.get("line"))
        if f["rule"] == "broken-skill-ref":
            to, candidates = _skill_target(inv, node, f["ref"], renames)
        elif f["rule"] == "broken-file-ref":
            to, candidates = _file_target(node, file, f["ref"], line_text)
        else:
            to, candidates = None, []
        fix = {"candidates": candidates}
        if to and line_text is not None and f["ref"] in line_text:
            fix.update(to=to, line_after=line_text.replace(f["ref"], to, 1))
        f["fix"] = fix
        f["file"] = _shown_path(file, cwd) if file else ""
        f["prompt"] = prompt(f, line_text, check_cmd)


def renames_between(base_report, head_inv):
    """(plugin name, old name) -> new node id, for files whose declared name changed between base and head."""
    head_by_path = {n.rel_path: n for n in head_inv.nodes.values()}
    out = {}
    for n in base_report.get("nodes", []):
        new = head_by_path.get(n["path"])
        if new and new.name != n["name"]:
            out[(new.plugin.name, n["name"])] = new.id
    return out


def prompt(f, line_text, check_cmd):
    fix = f.get("fix") or {}
    where = f"{f['file']}, line {f['line']}" if f.get("line") else f["file"] or "the plugin manifest"
    lines = [f"Fix a broken reference in a Claude Code plugin.", "",
             f"File: {where}", f"Problem: {f['message']}"]
    if line_text is not None and f.get("line"):
        lines.append(f"Current line: {line_text.strip()}")
    if f.get("reason"):
        lines.append(f"Reviewer note: {f['reason']}")
    if fix.get("to"):
        lines.append(f"Likely fix: replace `{f['ref']}` with `{fix['to']}`.")
    elif fix.get("candidates"):
        lines.append("Possible targets (pick the right one, or ask me): " + ", ".join(f"`{c}`" for c in fix["candidates"]) + ".")
    else:
        lines.append("No close match exists. Point it to the right skill or file, or remove the reference if it is obsolete.")
    lines += ["", "Change only this reference.", f"Then confirm it is gone with: {check_cmd}"]
    return "\n".join(lines)


def combined_prompt(findings, check_cmd):
    errors = [f for f in findings if f.get("prompt")]
    if not errors:
        return "skillmap found no errors to fix."
    head = [f"Fix these {len(errors)} broken references in Claude Code plugins. Handle each one, change nothing else, "
            f"and run `{check_cmd}` at the end to confirm.", ""]
    body = []
    for i, f in enumerate(errors, 1):
        body.append(f"## {i}. {f['rule']}")
        body += [l for l in f["prompt"].splitlines()[2:] if l and not l.startswith(("Change only", "Then confirm"))]
        body.append("")
    return "\n".join(head + body).rstrip() + "\n"


def apply(inv, findings, write=False):
    """Apply unique fixes. Returns (unified diff text, applied count, unresolved findings)."""
    by_file, unresolved = {}, []
    for f in findings:
        fix = f.get("fix") or {}
        node = inv.nodes.get(f["node"])
        if fix.get("line_after") is None or not node or not f.get("line"):
            if "fix" in f:
                unresolved.append(f)
            continue
        by_file.setdefault(node.base / f["path"], []).append(f)
    diff, applied = [], 0
    for file, items in sorted(by_file.items()):
        before = file.read_text(encoding="utf-8").splitlines(keepends=True)
        after = list(before)
        for f in items:
            if f["ref"] not in after[f["line"] - 1]:  # the file changed since the scan: leave it to a human
                unresolved.append(f)
                continue
            token = re.compile(r"(?<![\w-])" + re.escape(f["ref"]) + r"(?![\w-])")
            after = [token.sub(f["fix"]["to"], line) for line in after]  # every occurrence in this file
            applied += 1
        diff += difflib.unified_diff(before, after, f"a/{items[0]['file']}", f"b/{items[0]['file']}")
        if write and after != before:
            file.write_text("".join(after), encoding="utf-8")
    return "".join(diff), applied, unresolved


# ---------------------------------------------------------------- candidates

def _skill_target(inv, node, ref, renames):
    left, sep, right = ref.lstrip("/").partition(":")
    if not sep:
        return None, []
    slash = "/" if ref.startswith("/") else ""
    name = right.lstrip("/@")
    if (left, name) in renames:
        new = inv.nodes[renames[(left, name)]]
        return f"{slash}{new.plugin.name}:{new.name}", []
    same_name = sorted({f"{n.plugin.name}:{n.name}" for n in inv.nodes.values()
                        if n.name == name and n.plugin.name != left})
    if len(same_name) == 1:
        return slash + same_name[0], []
    siblings = sorted({n.name for n in inv.nodes.values() if n.plugin.name == left})
    close = [s for s in siblings if _close(name, s)]
    if len(close) == 1 and not same_name:
        return f"{slash}{left}:{close[0]}", []
    loose = close or [s for s in siblings if _close(s, name) or difflib.SequenceMatcher(None, name, s).ratio() >= 0.7]
    return None, [f"{left}:{c}" for c in loose] + same_name


def _close(old, new):
    """A rename keeps the old name as a whole hyphenated part, or changes it only slightly."""
    old_parts, new_parts = old.split("-"), new.split("-")
    contains = len(old_parts) <= len(new_parts) and any(
        new_parts[i:i + len(old_parts)] == old_parts for i in range(len(new_parts) - len(old_parts) + 1))
    return contains or difflib.SequenceMatcher(None, old, new).ratio() >= 0.85


def _file_target(node, file, ref, line_text):
    root = node.plugin.root
    if not root or not file:
        return None, []
    base_name = Path(ref).name
    found = sorted(p for p in root.rglob(base_name) if p.is_file() and ".git" not in p.parts)
    if len(found) != 1:
        return None, [str(p.relative_to(root)) for p in found[:8]]
    target = found[0]
    if "CLAUDE_PLUGIN_ROOT" in ref:
        prefix = ref.split("CLAUDE_PLUGIN_ROOT", 1)[0] + "CLAUDE_PLUGIN_ROOT" + ("}" if "${" in ref else "") + "/"
        return prefix + str(target.relative_to(root)), []
    md_link = line_text is not None and f"]({ref}" in line_text
    base = file.parent if md_link or not node.folder else node.folder
    return os.path.relpath(target, base), []


def _line(file, line):
    if not file or not line:
        return None
    try:
        lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    return lines[line - 1] if 0 < line <= len(lines) else None


def _shown_path(file, cwd):
    try:
        rel = os.path.relpath(file, cwd)
    except ValueError:
        return str(file)
    return str(file) if rel.startswith("../..") else rel
