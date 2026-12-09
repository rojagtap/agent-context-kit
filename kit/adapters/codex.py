import json
import shlex
import tomllib
from pathlib import Path
from kit.core import has_symlink, read_text
from kit.model import Change, NeutralEvent, Target

from kit.adapters import register
from .base import Adapter, EVENTS, VISIBILITY


@register
class Codex(Adapter):
    name = "codex"

    @property
    def settings(self):
        return self.home / ".codex/config.toml"

    def capabilities(self):
        return {"mcp_select", "skill_visibility", "skill_install", "instructions", "context_size",
                "output_style",
                *(f"hooks:{event}" for event in EVENTS.values())}

    def settings_targets(self):
        targets = [Target(self.settings, "toml"), Target(self.home / ".codex/hooks.json", "json"),
                   Target(self.instruction_file(), "markdown")]
        if self.project:
            targets.append(Target(self.instruction_file("project"), "markdown"))
        return targets

    def _mcp(self):
        return tomllib.loads(read_text(self.settings)).get("mcp_servers", {})

    def mcp_servers(self):
        return list(self._mcp())

    def set_mcp_default(self, enabled):
        return [Change(self.settings, "toml", ("mcp_servers", name, "enabled"), name in enabled)
                for name in self.mcp_servers()]

    def launcher(self, mcp):
        servers = self.mcp_servers()
        unknown = set(mcp) - set(servers)
        if unknown:
            raise ValueError(f"unknown MCP servers: {sorted(unknown)}")
        from kit.launcher import argv
        return argv(self.launcher_config(), mcp, [])

    def launcher_config(self):
        return {**super().launcher_config(), "servers": self.mcp_servers(),
                "server_command": ["mcp", "list", "--json"],
                "server_args": ["-c", "mcp_servers.{name}.enabled={enabled}"],
                # Plugin servers are listed but have no config entry, and `enabled` alone on such an entry makes
                # Codex refuse to start. A placeholder of the same transport, turned off, works for any server.
                "server_live": {"on": ["-c", "mcp_servers.{name}.enabled=true"], "off": {
                    "stdio": ["-c", 'mcp_servers.{name}.command="true"', "-c", "mcp_servers.{name}.enabled=false"],
                    "streamable_http": ["-c", 'mcp_servers.{name}.url="http://127.0.0.1:9"',
                                        "-c", "mcp_servers.{name}.enabled=false"]}}}

    def skill_session(self):
        # Verified: -c skills.config entries merge with config.toml and need the SKILL.md path. Codex has no
        # per-session user-only state (that lives in agents/openai.yaml), so new skills are turned off.
        # Account-synced skills live at .agents/skills/synced/<id>/<skill>/; each <id> folder is a root of its own.
        # Verified: a path entry with enabled=false turns off that synced skill only.
        # A new <id> folder appears in the plan and is swept after the next apply.
        user = self.home / ".agents/skills"
        synced = sorted(str(path) for path in (user / "synced").glob("*")
                        if path.is_dir() and not path.name.startswith("."))
        return {"argument": "-c", "form": "toml", "key": "skills.config", "state": "off",
                "roots": {"user": [str(user), *synced, str(self.home / ".codex/skills")],
                          "project": [".agents/skills"]}}

    def skill_visibility_states(self):
        return {"on", "user_only", "off"}

    def install_user_skill(self, name, content, user_only=False):
        root = self.home / ".agents/skills" / name
        changes = [Change(root / "SKILL.md", "file", "file", content)]
        if user_only:
            # Documented Codex invocation policy: explicit invocation remains available.
            changes.append(Change(root / "agents/openai.yaml", "file", "file",
                                  "policy:\n  allow_implicit_invocation: false\n"))
        return changes

    def set_output_style(self, style, project=None):
        if project is not None:
            self.warnings.append(f"Codex output_style:project unsupported for {project}; no verified per-project override")
            return []
        if style != "plain":
            self.warnings.append(f"Codex output_style:named unsupported for {style!r}; only plain is supported")
            return []
        return [Change(self.settings, "toml", ("personality",), "none")]

    @property
    def skill_cache_roots(self):
        return [self.home / ".claude/plugins/cache", *super().skill_cache_roots]

    def skill_roots(self):
        roots = [("user", self.home / ".agents/skills"), ("user", self.home / ".codex/skills"),
                 ("plugin", self.home / ".codex/plugins/cache")]
        if self.project:
            roots.append(("project", self.project / ".agents/skills"))
        roots.extend((scope, Path(path)) for scope in ("plugin", "bundled")
                     for path in self.options.get(scope + "_skill_roots", []))
        return roots

    def set_skill_visibility(self, mapping, scope="user", paths=None):
        config = getattr(self, "planned_skills", None)
        if config is None:
            config = tomllib.loads(read_text(self.settings)).get("skills", {}).get("config", [])
        resolved = {name: self.find_skill(name, scope, paths) for name in mapping}
        links = {}
        for name, skill in resolved.items():
            if skill is not None and skill.is_symlink():
                target = skill.resolve(strict=True)
                if has_symlink(target / "agents/openai.yaml"):
                    self.warnings.append(f"skipping nested symlink skill policy: {skill}")
                    self.missing_skills = True
                    resolved[name] = None
                else:
                    links[name] = (skill.parent.resolve() / skill.name, target)
        owned = {str(path) for path in resolved.values() if path is not None}
        entries = [entry for entry in config if entry.get("path") not in owned]
        changes = []
        for name, value in mapping.items():
            if value not in VISIBILITY:
                raise ValueError(f"invalid visibility {value}")
            skill = resolved[name]
            if skill is None:
                continue
            if value == "name_only":
                self.warnings.append(f"Codex name_only unsupported for {name}; using user_only")
                value = "user_only"
            entries.append({"path": str(skill), "enabled": value != "off"})
            if value != "off":
                link = links.get(name)
                target = link[1] if link else skill
                changes.append(Change(target / "agents/openai.yaml", "yaml-policy", "policy.allow_implicit_invocation",
                                      f"  allow_implicit_invocation: {str(value == 'on').lower()}\n", skill_link=link))
        if owned:
            self.planned_skills = entries
            changes.insert(0, Change(self.settings, "toml", ("skills", "config"), entries))
        return changes

    def install_hook(self, event, command, matcher=None):
        doc = tomllib.loads(read_text(self.settings))
        # Codex records hook trust under hooks.state; only event tables mean hooks are defined inline.
        if any(key != "state" for key in doc.get("hooks", {})):
            target, fmt = self.settings, "toml"
        else:
            target, fmt = self.home / ".codex/hooks.json", "json"
        changes = self._hook(target, fmt, event, command, matcher)
        if event == NeutralEvent.TURN_END:
            # Stop need not carry usage. Capture the provider's usage event too.
            capture = shlex.split(command)
            if len(capture) >= 5 and capture[-2] == "turn_end":
                capture[-2:] = ["model_usage", "--ack-owner=model_usage"]
                changes += self._hook(target, fmt, "model_usage", shlex.join(capture), None, "PostModelRequest")
        return changes

    def instruction_file(self, scope="user"):
        if scope == "project" and self.project is None:
            raise ValueError("project scope requires profile project_dir")
        return self.home / ".codex/AGENTS.md" if scope == "user" else self.project / "AGENTS.md"

    def context_size(self, session_payload):
        from kit.hooks import context_size
        return context_size("codex", {**session_payload, "context_usage_dir": str(
            self.home / ".local/share/agent-context-kit/hooks/context-checkpoint/codex/usage")})
