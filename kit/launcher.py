#!/usr/bin/env python3
"""Standalone session launcher. A server_source or server_command makes it read servers live at each start;
a skills section hides skills the profile doesn't list, for this session only."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path


def listed(command):
    """Ask the provider for its current servers as {name: entry}; None when it can't answer."""
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
        entries = json.loads(result.stdout) if result.returncode == 0 else None
        if not isinstance(entries, list) or not all(isinstance(entry, dict) and isinstance(entry.get("name"), str)
                                                    for entry in entries):
            return None
        return {entry["name"]: entry for entry in entries}
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def servers(config):
    source = config.get("server_source")
    if not source:
        # Servers added or removed after apply are seen live; the apply-time list is the fallback.
        command = config.get("server_command")
        live = listed([config["binary"], *command]) if command else None
        return {name: {} for name in config["servers"]} if live is None else live
    path = Path(source["file"])
    return json.loads(path.read_text(encoding="utf-8") if path.exists() else "{}").get(source["key"], {})


def argv(config, requested, extra, available=None):
    available = servers(config) if available is None else available
    unknown = set(requested) - set(available)
    if unknown:
        raise ValueError(f"unknown MCP servers: {', '.join(sorted(unknown))}")
    result = [config["binary"], *config.get("argv", [])]
    definitions = config.get("server_definitions")
    if definitions:
        # The joined form keeps a variadic option from swallowing a following subcommand.
        result.append(definitions["argument"] + "=" + json.dumps(
            {definitions["key"]: {name: available[name] for name in requested}}))
    for name, entry in available.items():
        # Dotted config paths take bare names; a quoted name would address a different, empty entry.
        if config.get("server_args") and not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise ValueError(f"MCP server name cannot be passed as a config path: {name!r}")
        result += server_args(config, name, name in requested, entry if isinstance(entry, dict) else {})
    return result + extra


def server_args(config, name, enabled, entry):
    """The adapter's arguments for one server; a listed state and transport select a live rule."""
    live = config.get("server_live")
    # Without the listed state and transport there is nothing to go on: keep the plain flag.
    if not live or not isinstance(entry.get("enabled"), bool) or not entry.get("transport"):
        return [argument.format(name=name, enabled=str(enabled).lower()) for argument in config.get("server_args", [])]
    # A server already in the wanted state needs no argument.
    if entry["enabled"] == enabled:
        return []
    if enabled:
        return [argument.format(name=name) for argument in live["on"]]
    kind = (entry.get("transport") or {}).get("type")
    # An unknown transport keeps the plain flag, as before placeholders: it works for config servers.
    off = live["off"].get(kind, config.get("server_args", []))
    return [argument.format(name=name, enabled="false") for argument in off]


def skill_name(path):
    """The name: field of a SKILL.md, which the profile may use instead of the folder name."""
    match = re.search(r"(?m)^name:\s*(.+?)\s*$", path.read_text(encoding="utf-8", errors="replace").split("---")[1]
                      if path.read_text(encoding="utf-8", errors="replace").startswith("---") else "")
    return match.group(1).strip("\"'") if match else path.parent.name


def found_skills(roots, cwd):
    """SKILL.md files in the user roots and in project roots at the session folder or above it."""
    folders = [Path(os.path.expanduser(root)) for root in roots["user"]]
    for folder in (cwd, *cwd.parents):
        folders += [folder / root for root in roots["project"]]
    found, seen = {}, set()
    for folder in folders:
        if folder.is_dir() and folder.resolve() not in seen:
            seen.add(folder.resolve())
            for skill in sorted(folder.iterdir()):
                # A name can exist in several folders; each copy is a separate skill to hide.
                if (skill / "SKILL.md").is_file() and not skill.name.startswith("."):
                    found.setdefault(skill.name, []).append(skill / "SKILL.md")
    return found


def skill_args(skills, extra, cwd):
    """Arguments that hide unlisted skills, minus those `--skills a,b` keeps on for this session."""
    keep = []
    if "--skills" in extra:
        index = extra.index("--skills")
        keep = extra[index + 1].split(",") if index + 1 < len(extra) else []
        del extra[index:index + 2]
    # A caller passing its own settings argument keeps full control of it.
    if any(arg == skills["argument"] or arg.startswith(skills["argument"] + "=") for arg in extra):
        return []
    named = {*skills["listed"], *keep}
    hidden = {name: paths for name, paths in found_skills(skills["roots"], cwd).items()
              if name not in named and skill_name(paths[0]) not in named}
    if not hidden:
        return []
    if skills["form"] == "json":
        return [skills["argument"] + "=" + json.dumps({skills["key"]: {name: skills["state"] for name in sorted(hidden)}})]
    entries = ",".join(f'{{path={json.dumps(str(path))},enabled=false}}'
                       for _, paths in sorted(hidden.items()) for path in paths)
    return [skills["argument"], f"{skills['key']}=[{entries}]"]


def passthrough(config, extra):
    """The caller already chose servers explicitly; do not add a second selection."""
    flags = config.get("passthrough", [])
    return any(arg == flag or arg.startswith(flag + "=") for arg in extra for flag in flags)


def main():
    try:
        config = json.loads(Path(__file__).resolve().with_suffix(".json").read_text())
        extra = sys.argv[1:]
        if passthrough(config, extra):
            os.execvp(config["binary"], [config["binary"], *extra])
        requested = []
        if "--mcp" in extra:
            index = extra.index("--mcp")
            # A bare trailing --mcp or --mcp list prints the selectable servers.
            if index + 1 == len(extra) or extra[index + 1] == "list":
                print("\n".join(sorted(servers(config))))
                return 0
            # `none` selects no servers, as fleet's --mcp none does.
            requested = [name for name in extra[index + 1].split(",") if name and name != "none"]
            del extra[index:index + 2]
        # The skill-visibility feature owns this file; without it, skills are left as the provider shows them.
        skills_file = Path(__file__).resolve().with_name(f"skills-{config['provider']}.json")
        hide = skill_args(json.loads(skills_file.read_text()), extra, Path.cwd()) if skills_file.is_file() else []
        command = argv(config, requested, extra)
        # Session flags go before the caller's own arguments, so a following subcommand still parses.
        os.execvp(config["binary"], command[:len(command) - len(extra)] + hide + extra)
    except (OSError, ValueError, IndexError) as error:
        print(f"agent-context-kit: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
