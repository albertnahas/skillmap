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
        lines += ["| | Rule | Where | Finding |", "|---|---|---|---|"]
        for f in items[:limit]:
            where = f"`{f['path']}:{f['line']}`" if f.get("line") else ""
            lines.append(f"| {ICON[f['severity']]} | `{f['rule']}` | `{node_label(report, f['node'])}` {where} | {_md(f['message'])} |")
        if len(items) > limit:
            lines.append(f"\n… and {len(items) - limit} more in the report artifact.")
    else:
        lines.append("No new errors or warnings." if new is not None else "No errors or warnings.")
    return "\n".join(lines)


def _levels(min_severity):
    order = ["error", "warning", "info"]
    return set(order[: order.index(min_severity) + 1])


def _md(text):
    return text.replace("|", "\\|").replace("\n", " ")
