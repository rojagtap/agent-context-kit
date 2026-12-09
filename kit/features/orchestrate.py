import json
from pathlib import Path

from kit.core import read_text
from kit.features import register
from kit.model import Change
from .base import Feature


@register
class Orchestrate(Feature):
    order = 6
    name = "orchestrate"
    capabilities = {"skill_install"}
    retire_unplanned = True

    def needed(self, adapter, profile):
        # Neither provider has a native equivalent of this session routine.
        return True

    def changes(self, adapter, profile):
        routing = profile.get("routing", {})
        if not isinstance(routing, dict) or any(not isinstance(kind, str) or not kind.strip() for kind in routing):
            raise ValueError("orchestrate routing must be a table of nonempty task kinds")
        for target in routing.values():
            if (not isinstance(target, dict) or set(target) != {"vendor", "model", "effort"}
                    or any(not isinstance(value, str) or not value.strip() for value in target.values())):
                raise ValueError("orchestrate routes require nonempty vendor, model and effort strings")

        source = profile.get("mcp_definitions")
        servers = None
        if source is not None:
            if not isinstance(source, str) or not Path(source).is_absolute():
                raise ValueError("orchestrate mcp_definitions must be an absolute source path")
            servers = Path(source).read_bytes().decode("utf-8")
            definitions = json.loads(servers)
            if (not isinstance(definitions, dict) or not isinstance(definitions.get("mcpServers"), dict)
                    or any(not isinstance(server, dict) for server in definitions["mcpServers"].values())):
                raise ValueError("orchestrate mcp_definitions must contain a mcpServers object of server objects")

        spawn = ("use `--mcp-config ~/.local/share/agent-context-kit/mcp/servers.json --mcp a,b` for required servers, otherwise `--mcp none`"
                 if servers is not None else "always pass `--mcp none`")
        assets = Path(__file__).parents[1] / "assets/orchestrate"
        # Everything the routine needs is inside the skill, so a session reads nothing outside its project.
        table = "\n".join(f"- {kind}: {route['vendor']} / {route['model']} / {route['effort']}"
                          for kind, route in routing.items()) or "- none configured: ask the user for every route"
        context = read_text(assets / "context-pack.md").replace("{{mcp_spawn}}", spawn)
        skill = (read_text(assets / "SKILL.md").replace("{{context_pack}}", context.rstrip("\n"))
                 .replace("{{routing}}", table).replace("{{mcp_spawn}}", spawn))
        changes = adapter.install_user_skill(self.name, skill, user_only=True)
        shared = []
        if servers is not None:
            shared.append(Change(adapter.home / ".local/share/agent-context-kit/mcp/servers.json",
                                 "file", "file", servers, 0o600))
        # Common files have one owner; the owning provider handles updates and removal.
        other_owned = {record["file"] for record in adapter.ownership
                       if record["feature"] == self.name and record["provider"] != adapter.name}
        return changes + [change for change in shared if str(change.file.absolute()) not in other_owned]
