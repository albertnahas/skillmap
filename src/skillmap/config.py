"""Lint configuration: `.skillmap.yml` (or .yaml / .json) and inline disable comments.

```yaml
rules:
  isolated: off              # off | error | warning | info
  trigger-overlap: error
ignore:                      # drop findings whose reference contains one of these, or whose node id matches
  - core:legacy-name
  - references/generated/
```

Inline, on the line above a reference (any comment style, an HTML comment in Markdown):
`<!-- skillmap-disable-next-line broken-skill-ref -->`, or with no rule to silence every rule for that line.
"""
import json
import re
from pathlib import Path

NAMES = (".skillmap.yml", ".skillmap.yaml", ".skillmap.json")
SEVERITIES = ("off", "error", "warning", "info")
_DISABLE = re.compile(r"skillmap-disable-next-line\b([^\n>]*)")


class ConfigError(ValueError):
    pass


def find(explicit, folders):
    if explicit:
        return Path(explicit)
    for folder in [*folders, Path(".")]:
        for name in NAMES:
            if (Path(folder) / name).is_file():
                return Path(folder) / name
    return None


def load(path, known_rules):
    if not path:
        return {}
    text = path.read_text(encoding="utf-8")
    data = json.loads(text) if path.suffix == ".json" else _yaml(text)
    rules = data.get("rules") or {}
    for rule, severity in rules.items():
        if rule not in known_rules:
            raise ConfigError(f"{path}: unknown rule {rule!r} (known: {', '.join(sorted(known_rules))})")
        if severity not in SEVERITIES:
            raise ConfigError(f"{path}: rule {rule!r} has severity {severity!r}; use one of {', '.join(SEVERITIES)}")
    return {"rules": rules, "ignore": [str(i) for i in data.get("ignore") or []]}


def disabled(lines, line, rule):
    """True when the line above holds `skillmap-disable-next-line` for this rule (or for every rule)."""
    if not lines or line < 2 or line - 2 >= len(lines):
        return False
    m = _DISABLE.search(lines[line - 2])
    if not m:
        return False
    named = re.findall(r"[a-z][a-z0-9-]+", m.group(1))
    return not named or rule in named


def _yaml(text):
    """The two shapes the config uses: a mapping of scalars, and a list of scalars, under top-level keys."""
    data, key = {}, None
    for raw in text.splitlines():
        line = re.sub(r"\s+#.*$", "", raw).rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith((" ", "\t")):
            key, _, rest = line.partition(":")
            key = key.strip()
            data[key] = _scalar(rest) if rest.strip() else None
            continue
        item = line.strip()
        if item.startswith("- "):
            data[key] = (data[key] or []) + [_scalar(item[2:])]
        else:
            k, _, v = item.partition(":")
            data[key] = {**(data[key] or {}), k.strip(): _scalar(v)}
    return data


def _scalar(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return {"false": "off", "no": "off"}.get(value, value)
