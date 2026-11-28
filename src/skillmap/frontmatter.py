"""Read the YAML frontmatter of skill, agent and command files.

Only the subset skill files use: top-level `key: value` pairs, quoted strings, and folded (`>`) or
literal (`|`) block scalars. Nested mappings are skipped. Keeps the tool dependency-free.
"""
import re

_FENCE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)
_KEY = re.compile(r"^([A-Za-z_][\w-]*):[ \t]*(.*)$")


def split(text):
    """Return (frontmatter dict, body)."""
    m = _FENCE.match(text)
    if not m:
        return {}, text
    return parse(m.group(1)), text[m.end():]


def parse(block):
    data, lines, i = {}, block.splitlines(), 0
    while i < len(lines):
        m = _KEY.match(lines[i])
        i += 1
        if not m:
            continue
        key, raw = m.group(1), _strip_comment(m.group(2)).strip()
        if raw[:1] in (">", "|"):
            chunk = []
            while i < len(lines) and (not lines[i].strip() or lines[i][:1] in (" ", "\t")):
                chunk.append(lines[i].strip())
                i += 1
            sep = "\n" if raw[0] == "|" else " "
            data[key] = sep.join(chunk).strip()
        elif raw == "":
            # nested mapping or list: skip its indented lines
            while i < len(lines) and (not lines[i].strip() or lines[i][:1] in (" ", "\t", "-")):
                i += 1
        else:
            data[key] = _unquote(raw)
    return data


def _strip_comment(value):
    if value[:1] in ("'", '"'):
        return value
    return re.sub(r"\s+#.*$", "", value)


def _unquote(value):
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        inner = value[1:-1]
        return inner.replace("''", "'") if value[0] == "'" else inner.replace('\\"', '"')
    return value
