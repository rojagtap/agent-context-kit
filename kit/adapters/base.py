import json
import math
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from kit.core import read_text
from kit.formats import ABSENT, lookup
from kit.model import Change, NeutralEvent

EVENTS = {NeutralEvent.TURN_END: "Stop", NeutralEvent.PRE_COMPACT: "PreCompact",
          NeutralEvent.PRE_TOOL: "PreToolUse", NeutralEvent.SESSION_START: "SessionStart"}
VISIBILITY = {"on", "name_only", "user_only", "off"}

class Adapter:
    name = ""
    binary = ""

    def __init__(self, home, project=None, options=None):
        self.home = Path(home)
        self.project = Path(project) if project else None
        self.options = options or {}
        self.binary = self.options.get("binary", self.name)
        self.ownership = []
        self.warnings = []
        self.missing_skills = False

    def detect(self):
        timeout = self.options.get("detection_timeout_seconds", 5)
        if (not isinstance(timeout, (int, float)) or isinstance(timeout, bool)
                or not math.isfinite(timeout) or timeout <= 0):
            raise ValueError("detection_timeout_seconds must be finite and positive")
        installed = shutil.which(self.binary) is not None
        version = None
        if installed:
            try:
                result = subprocess.run([self.binary, "--version"], capture_output=True,
                                        text=True, timeout=timeout)
                if result.returncode == 0:
                    version = result.stdout.strip() or None
            except (OSError, subprocess.SubprocessError):
                pass
        return {"installed": installed, "version": version}

    def capabilities(self):
        return set()

    def settings_targets(self):
        return []

    def mcp_servers(self):
        return []

    def set_mcp_default(self, enabled):
        raise NotImplementedError("MCP selection unsupported")

    def launcher(self, mcp):
        raise NotImplementedError("launch overrides unsupported")

    def set_skill_visibility(self, mapping, scope="user", paths=None):
        raise NotImplementedError("skill visibility unsupported")

    def install_user_skill(self, name, content, user_only=False):
        raise NotImplementedError("skill installation unsupported")

    def set_output_style(self, style, project=None):
        raise NotImplementedError("output style unsupported")

    def skill_visibility_states(self):
        return set()

    def skill_roots(self):
        return []

    @property
    def skill_cache_roots(self):
        return [root for scope, root in self.skill_roots() if scope in {"plugin", "bundled"}]

    def _skill_source(self, path):
        if path.is_symlink():
            try:
                target = path.resolve(strict=True)
            except (OSError, RuntimeError):
                self.warnings.append(f"skipping broken symlink skill: {path}")
                return None
            if not target.is_dir():
                self.warnings.append(f"skipping non-directory symlink skill: {path}")
                return None
            if any(target.is_relative_to(root.resolve()) for root in self.skill_cache_roots):
                self.warnings.append(f"skipping symlink skill into plugin/vendor cache: {path}")
                return None
        source = path / "SKILL.md"
        if source.is_symlink():
            self.warnings.append(f"skipping symlink skill file: {source}")
            return None
        return source if source.is_file() else None

    def skill_inventory(self):
        skills = {}
        self.skipped_skill_links = set()
        for scope, root in self.skill_roots():
            if not root.is_dir():
                continue
            for entry in sorted(root.rglob("*")):
                if entry.is_symlink():
                    source = self._skill_source(entry)
                elif entry.name == "SKILL.md":
                    source = entry
                else:
                    continue
                if source is None:
                    if entry.is_symlink():
                        self.skipped_skill_links.add((scope, entry))
                    continue
                text = read_text(source)
                name = source.parent.name
                if text.startswith("---\n"):
                    front = text.split("---", 2)[1]
                    match = re.search(r"(?m)^name:\s*([^\n]+)", front)
                    if match:
                        name = match.group(1).strip().strip("\"'")
                actual_scope = "bundled" if ".system" in source.relative_to(root).parts else scope
                skills[str(source.parent)] = {"name": name, "scope": actual_scope, "path": str(source.parent)}
        return list(skills.values())

    def find_skill(self, name, scope, paths=None):
        if paths and name in paths:
            path = Path(paths[name])
            if self._skill_source(path) is not None:
                return path
        else:
            inventory = self.skill_inventory()
            for wanted in (scope, "plugin", "bundled"):
                match = next((s for s in inventory if s["name"] == name and s["scope"] == wanted), None)
                if wanted != scope and any(
                        skipped_scope == scope and (link.name == name or match and link.is_dir()
                        and link.resolve() == Path(match["path"]).resolve())
                        for skipped_scope, link in self.skipped_skill_links):
                    break
                if match:
                    return Path(match["path"])
        self.warnings.append(f"skill not discovered in {scope} scope: {name}")
        self.missing_skills = True
        return None

    def install_hook(self, event, command, matcher=None):
        raise NotImplementedError("hooks unsupported")

    def instruction_file(self, scope="user"):
        raise NotImplementedError("instructions unsupported")

    def context_size(self, session_payload):
        return None

    def set_auto_compact_ceiling(self, tokens):
        raise NotImplementedError("auto-compact ceiling unsupported")

    def launcher_config(self):
        return {"provider": self.name, "binary": self.binary, "argv": []}

    def skill_session(self):
        """How a launcher hides a skill for one session; None when the provider has no per-session control."""
        return None

    def _hook(self, file, fmt, event, command, matcher, vendor_event=None):
        vendor_event = vendor_event or EVENTS[NeutralEvent(event)]
        key = ("hooks", vendor_event)
        text = read_text(file)
        doc = json.loads(text or "{}") if fmt == "json" else tomllib.loads(text)
        current = lookup(doc, key)
        current = [] if current == ABSENT else current
        # Recognize only commands carrying our generated command marker.
        marker = f"--ack-owner={event.value if isinstance(event, NeutralEvent) else event}"
        groups = []
        for group in current:
            retained = [hook for hook in group.get("hooks", []) if marker not in hook.get("command", "")]
            if retained:
                groups.append({**group, "hooks": retained})
        group = {"hooks": [{"type": "command", "command": command}]}
        if matcher is not None:
            group["matcher"] = matcher
        groups.append(group)
        return [Change(file, fmt, key, groups)]
