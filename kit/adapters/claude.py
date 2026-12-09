import json
from pathlib import Path
from kit.core import read_text
from kit.model import Change, Target

from kit.adapters import register
from .base import Adapter, EVENTS, VISIBILITY


@register
class Claude(Adapter):
    name = "claude"

    @property
    def settings(self):
        return self.home / ".claude/settings.json"

    def capabilities(self):
        return {"mcp_select", "skill_visibility", "skill_install", "instructions", "context_size",
                "output_style", "output_style:named", "output_style:project",
                "mcp_native_subagent_scope",
                *(f"hooks:{event}" for event in EVENTS.values())}

    def settings_targets(self):
        targets = [Target(self.settings, "json"), Target(self.home / ".claude.json", "json"),
                   Target(self.instruction_file(), "markdown")]
        if self.project:
            targets += [Target(self.project / ".claude/settings.local.json", "json"),
                        Target(self.instruction_file("project"), "markdown")]
        return targets

    def _mcp(self):
        return json.loads(read_text(self.home / ".claude.json") or "{}").get("mcpServers", {})

    def mcp_servers(self):
        return list(self._mcp())

    def set_mcp_default(self, enabled):
        # The launcher selects servers per session, so the shared server list is left as others keep it.
        return []

    def launcher(self, mcp):
        servers = self._mcp()
        unknown = set(mcp) - servers.keys()
        if unknown:
            raise ValueError(f"unknown MCP servers: {sorted(unknown)}")
        return [self.binary, "--strict-mcp-config",
                "--mcp-config=" + json.dumps({"mcpServers": {name: servers[name] for name in mcp}})]

    def launcher_config(self):
        return {**super().launcher_config(), "argv": ["--strict-mcp-config"],
                "server_source": {"file": str(self.home / ".claude.json"), "key": "mcpServers"},
                "server_definitions": {"argument": "--mcp-config", "key": "mcpServers"},
                "passthrough": ["--strict-mcp-config", "--mcp-config"]}

    def skill_session(self):
        # Verified: --settings skillOverrides merge with settings files and win per skill; user-only stays callable by /name.
        # Account-synced skills live at skills/synced/<id>/<skill>/; each <id> folder is a root of its own.
        # Verified: a skillOverrides entry keyed by the bare folder name hides that synced skill only.
        # A new <id> folder appears in the plan and is swept after the next apply.
        user = self.home / ".claude/skills"
        synced = sorted(str(path) for path in (user / "synced").glob("*")
                        if path.is_dir() and not path.name.startswith("."))
        return {"argument": "--settings", "form": "json", "key": "skillOverrides", "state": "user-invocable-only",
                "roots": {"user": [str(user), *synced], "project": [".claude/skills"]}}

    def set_skill_visibility(self, mapping, scope="user", paths=None):
        for name in mapping:
            self.find_skill(name, scope, paths)
        target = self.settings if scope == "user" else self._project() / ".claude/settings.local.json"
        values = {"on": "on", "name_only": "name-only", "user_only": "user-invocable-only", "off": "off"}
        return [Change(target, "json", ("skillOverrides", name), values[value])
                for name, value in mapping.items()]

    def set_output_style(self, style, project=None):
        target = self.settings if project is None else Path(project) / ".claude/settings.local.json"
        return [Change(target, "json", ("outputStyle",), "default" if style == "plain" else style)]

    def skill_visibility_states(self):
        return VISIBILITY

    def install_user_skill(self, name, content, user_only=False):
        if user_only:
            # Documented Claude Code frontmatter: hidden from the model, still user-invocable.
            content = content.replace("---\n", "---\ndisable-model-invocation: true\n", 1)
        return [Change(self.home / ".claude/skills" / name / "SKILL.md", "file", "file", content)]

    @property
    def skill_cache_roots(self):
        return [self.home / ".codex/plugins/cache", *super().skill_cache_roots]

    def skill_roots(self):
        roots = [("user", self.home / ".claude/skills"),
                 ("plugin", self.home / ".claude/plugins/cache")]
        if self.project:
            roots.append(("project", self.project / ".claude/skills"))
        roots.extend((scope, Path(path)) for scope in ("plugin", "bundled")
                     for path in self.options.get(scope + "_skill_roots", []))
        return roots

    def install_hook(self, event, command, matcher=None):
        return self._hook(self.settings, "json", event, command, matcher)

    def _project(self):
        if self.project is None:
            raise ValueError("project scope requires profile project_dir")
        return self.project

    def instruction_file(self, scope="user"):
        return self.home / ".claude/CLAUDE.md" if scope == "user" else self._project() / "CLAUDE.md"

    def context_size(self, session_payload):
        from kit.hooks import context_size
        return context_size("claude", session_payload)
