"""Write the report: JSON, the standalone HTML map, and summaries for terminals, GitHub and PR comments."""
import json
from collections import Counter
from importlib import resources

ICON = {"error": "✖", "warning": "▲", "info": "·"}


def to_json(report):
    return json.dumps(report, ensure_ascii=False, separators=(",", ":"))


def to_html(report):
    template = resources.files("skillmap").joinpath("assets/report.html").read_text(encoding="utf-8")
    data = to_json(report).replace("<", "\\u003c")  # no "<" at all, so no text can close or open a tag
    return template.replace("__SKILLMAP_DATA__", data, 1)


def node_label(report, node_id):
    """How a user would type it: plugin:name, /plugin:name for commands."""
    node = next((n for n in report["nodes"] if n["id"] == node_id), None)
    if not node:
        return node_id
    plugin = node["plugin"].split("/", 1)[1]
    prefix = "/" if node["kind"] == "command" else ""
    return node["name"] if plugin.startswith("(") else f"{prefix}{plugin}:{node['name']}"


def to_text(report, limit=200, min_severity="info"):
    s = report["stats"]
    keep = _levels(min_severity)
    lines = [f"skillmap: {s['skills']} skills, {s['agents']} agents, {s['commands']} commands in {s['plugins']} plugins, "
             f"{s['edges']} links ({report['mode']} mode)",
             f"{s['errors']} errors, {s['warnings']} warnings, {s['infos']} info"]
    shown = [f for f in report["findings"] if f["severity"] in keep]
    for f in shown[:limit]:
        where = f" ({f['path']}:{f['line']})" if f.get("line") else ""
        lines.append(f"  {ICON[f['severity']]} {f['severity']:<7} {f['rule']:<22} {node_label(report, f['node'])}: {f['message']}{where}")
    if len(shown) > limit:
        lines.append(f"  … {len(shown) - limit} more (see the JSON or HTML report)")
    return "\n".join(lines)


def to_github(report, prefix=""):
    """Workflow commands, so findings show inline on the pull request diff."""
    out = []
    level = {"error": "error", "warning": "warning", "info": "notice"}
    for f in report["findings"]:
        if f["severity"] == "info":
            continue
        loc = f"file={prefix}{f['path']},line={f['line']}," if f.get("line") else ""
        msg = f"{node_label(report, f['node'])}: {f['message']}".replace("%", "%25").replace("\n", "%0A")
        out.append(f"::{level[f['severity']]} {loc}title=skillmap {f['rule']}::{msg}")
    return "\n".join(out)


def to_markdown(report, new=None, fixed=0, limit=50):
    """Pull request comment. `new` restricts the list to findings this change introduces."""
    s = report["stats"]
    items = report["findings"] if new is None else new
    items = [f for f in items if f["severity"] != "info"]
    counts = Counter(f["severity"] for f in items)
    head = "### skillmap"
    if new is not None:
        head += f": {counts['error']} new errors, {counts['warning']} new warnings" + (f", {fixed} fixed" if fixed else "")
    lines = [head, "",
             f"{s['skills']} skills, {s['agents']} agents, {s['commands']} commands in {s['plugins']} plugins; "
             f"{s['errors']} errors and {s['warnings']} warnings in total ({report['mode']} mode).", ""]
    if items:
        lines += ["| | Rule | Where | Finding | Fix |", "|---|---|---|---|---|"]
        for f in items[:limit]:
            where = f"`{f['path']}:{f['line']}`" if f.get("line") else ""
            lines.append(f"| {ICON[f['severity']]} | `{f['rule']}` | `{node_label(report, f['node'])}` {where} "
                         f"| {_md(f['message'])} | {_fix_cell(f)} |")
        if len(items) > limit:
            lines.append(f"\n… and {len(items) - limit} more in the report artifact.")
        if any((f.get("fix") or {}).get("to") for f in items):
            lines += ["", "Apply every fix marked ✔ with `skillmap fix --write`, or commit the suggestions on the diff."]
    else:
        lines.append("No new errors or warnings." if new is not None else "No errors or warnings.")
    return "\n".join(lines)


def to_sarif(report, findings, prefix=""):
    """SARIF 2.1.0, for GitHub code scanning. Findings without a file location are attached to the plugin root."""
    level = {"error": "error", "warning": "warning", "info": "note"}
    rules = report.get("rules", {})
    results = []
    for f in findings:
        loc = {"artifactLocation": {"uri": f"{prefix}{f.get('path') or ''}" or "."}}
        if f.get("line"):
            loc["region"] = {"startLine": f["line"]}
        results.append({
            "ruleId": f["rule"], "level": level[f["severity"]],
            "message": {"text": f"{node_label(report, f['node'])}: {f['message']}"},
            "locations": [{"physicalLocation": loc}],
            "partialFingerprints": {"skillmap/v1": "|".join((f["rule"], f["node"], f.get("ref", "")))},
        })
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json", "version": "2.1.0",
        "runs": [{"tool": {"driver": {
            "name": "skillmap", "version": report["tool"]["version"],
            "informationUri": "https://github.com/albertnahas/skillmap",
            "rules": [{"id": rid, "shortDescription": {"text": r["summary"]},
                       "defaultConfiguration": {"level": level[r["severity"]]}} for rid, r in sorted(rules.items())],
        }}, "results": results}],
    }


def suggestions(findings, prefix=""):
    """GitHub review comments with a one-click suggested change, for errors that have a single clear fix."""
    out = []
    for f in findings:
        fix = f.get("fix") or {}
        if fix.get("line_after") is None or not f.get("line"):
            continue
        body = (f"<!-- skillmap-fix {f['rule']} {f['ref']} -->\n**skillmap** `{f['rule']}`: {f['message']}. "
                f"Suggested fix: `{fix['to']}`.\n\n```suggestion\n{fix['line_after']}\n```")
        out.append({"path": f"{prefix}{f['path']}", "line": f["line"], "body": body})
    return out


def _fix_cell(f):
    fix = f.get("fix") or {}
    if fix.get("to"):
        return f"✔ `{fix['to']}`"
    if fix.get("candidates"):
        return "one of " + ", ".join(f"`{c}`" for c in fix["candidates"][:3])
    return ""


def _levels(min_severity):
    order = ["error", "warning", "info"]
    return set(order[: order.index(min_severity) + 1])


def _md(text):
    return text.replace("|", "\\|").replace("\n", " ")
