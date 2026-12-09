"""Surgical JSON edits, comment-preserving TOML, and fenced Markdown."""
import copy
import json
import re

from kit._vendor import tomlkit

ABSENT = {"$agent-context-kit": "ABSENT"}


def lookup(doc, keys):
    for key in keys:
        if not isinstance(doc, dict) or key not in doc:
            return copy.deepcopy(ABSENT)
        doc = doc[key]
    return doc


def _json_members(text, start=0):
    """Locate object members without normalizing any existing bytes."""
    decoder = json.JSONDecoder()
    pos = start + 1
    members = []
    while True:
        pos = _space(text, pos)
        if text[pos] == "}":
            return members, pos
        key_start = pos
        key, end = decoder.raw_decode(text, pos)
        pos = _space(text, end)
        if text[pos] != ":":
            raise ValueError("expected JSON colon")
        value_start = _space(text, pos + 1)
        _, value_end = decoder.raw_decode(text, value_start)
        members.append((key, key_start, value_start, value_end))
        pos = _space(text, value_end)
        if text[pos] == "}":
            return members, pos
        if text[pos] != ",":
            raise ValueError("expected JSON comma")
        pos += 1


def _space(text, pos):
    while pos < len(text) and text[pos].isspace():
        pos += 1
    return pos


def json_edit(text, keys, value, raw=None):
    text = text or "{}\n"
    doc = json.loads(text)
    if not isinstance(doc, dict):
        raise ValueError("settings root must be an object")
    members, close = _json_members(text, _space(text, 0))
    for index, (name, begin, start, end) in enumerate(members):
        if name != keys[0]:
            continue
        if len(keys) > 1:
            replacement = json_edit(text[start:end], keys[1:], value, raw)
        elif value == ABSENT:
            if len(members) == 1:
                return text[:begin] + text[end:]
            if index < len(members) - 1:
                return text[:begin] + text[members[index + 1][1]:]
            previous_end = members[index - 1][3]
            return text[:previous_end] + text[end:]
        else:
            replacement = raw if raw is not None else json.dumps(value, ensure_ascii=False)
        return text[:start] + replacement + text[end:]
    if value == ABSENT:
        return text
    rendered = raw if raw is not None else json.dumps(value, ensure_ascii=False)
    for key in reversed(keys[1:]):
        rendered = "{" + json.dumps(key) + ": " + rendered + "}"
    addition = json.dumps(keys[0]) + ": " + rendered
    if members:
        last_end = members[-1][3]
        return text[:last_end] + ", " + addition + text[last_end:]
    return text[:close] + addition + text[close:]


def json_raw(text, keys):
    if not text:
        return None
    members, _ = _json_members(text, _space(text, 0))
    for name, _, start, end in members:
        if name == keys[0]:
            return json_raw(text[start:end], keys[1:]) if len(keys) > 1 else text[start:end]
    return None


def previous_raw(text, fmt, key):
    if fmt == "json":
        return json_raw(text, key)
    if fmt == "toml":
        item = tomlkit.parse(text)
        for component in key:
            if component not in item:
                return None
            item = item[component]
        snapshot = tomlkit.document()
        snapshot["owned"] = copy.deepcopy(item)
        return tomlkit.dumps(snapshot)
    return None


def markers(name, fmt="markdown"):
    if fmt == "shell":
        return f"# agent-context-kit:begin {name}", f"# agent-context-kit:end {name}"
    return f"<!-- agent-context-kit:begin {name} -->", f"<!-- agent-context-kit:end {name} -->"


def block_span(text, name, fmt="markdown"):
    begin, end = markers(name, fmt)
    if text.count(begin) != text.count(end) or text.count(begin) > 1:
        raise ValueError("malformed or duplicate managed block")
    if begin not in text:
        return None
    start = text.index(begin)
    finish = text.index(end, start) + len(end)
    if finish < len(text) and text[finish] == "\n":
        finish += 1
    return start, finish


def yaml_policy_span(text):
    """Only the documented Codex policy leaf; all other YAML is opaque."""
    lines = text.splitlines(keepends=True)
    offset = 0
    in_policy = False
    for line in lines:
        if re.match(r"^policy:\s*(?:#.*)?$", line.rstrip()):
            in_policy = True
        elif line.strip() and not line.startswith((" ", "#")):
            in_policy = False
        if in_policy and re.match(r"^\s+allow_implicit_invocation:", line):
            return offset, offset + len(line)
        offset += len(line)
    return None


def read_value(text, fmt, key):
    if fmt == "json":
        return lookup(json.loads(text or "{}"), key)
    if fmt == "toml":
        return lookup(tomlkit.parse(text).unwrap(), key)
    if fmt in {"markdown", "shell"}:
        span = block_span(text, key, fmt)
        return text[slice(*span)] if span else copy.deepcopy(ABSENT)
    if fmt == "yaml-policy":
        span = yaml_policy_span(text)
        return text[slice(*span)] if span else copy.deepcopy(ABSENT)
    if fmt in {"file", "binary", "symlink"}:
        return text
    raise ValueError(f"unknown format {fmt}")


def edit(text, fmt, key, value, raw=None):
    if fmt == "json":
        return json_edit(text, key, value, raw)
    if fmt == "toml":
        doc = tomlkit.parse(text)
        parent = doc
        for component in key[:-1]:
            if component not in parent:
                if value == ABSENT:
                    return text
                parent[component] = tomlkit.table()
            parent = parent[component]
        if value == ABSENT:
            parent.pop(key[-1], None)
        else:
            parent[key[-1]] = tomlkit.parse(raw)["owned"] if raw is not None else value
        return tomlkit.dumps(doc)
    if fmt in {"markdown", "shell", "yaml-policy"}:
        span = yaml_policy_span(text) if fmt == "yaml-policy" else block_span(text, key, fmt)
        replacement = "" if value == ABSENT else value
        if span:
            return text[:span[0]] + replacement + text[span[1]:]
        if value == ABSENT:
            return text
        if fmt == "yaml-policy":
            policy = re.search(r"(?m)^policy:\s*(?:#.*)?\n", text)
            if policy:
                return text[:policy.end()] + replacement + text[policy.end():]
            return text + ("\n" if text and not text.endswith("\n") else "") + "policy:\n" + replacement
        return text + ("\n" if text and not text.endswith("\n") else "") + replacement
    if fmt in {"file", "binary", "symlink"}:
        return "" if value == ABSENT else value
    raise ValueError(f"unknown format {fmt}")


def block(name, content, fmt="markdown"):
    begin, end = markers(name, fmt)
    return f"{begin}\n{content.rstrip()}\n{end}\n"
