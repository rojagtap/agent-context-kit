import json
import re
import shlex
import shutil
from pathlib import Path
from kit.core import read_text
from kit.formats import block
from kit.model import Change

from kit.features import register
from .base import Feature


@register
class MCPDefaultOff(Feature):
    order = 0
    name = "mcp-default-off"
    capabilities = {"mcp_select"}
    # Earlier versions edited the shared server list; those owned keys are restored when no longer planned.
    retire_unplanned = True

    def changes(self, adapter, profile):
        config = adapter.launcher_config()
        name = profile.get("launcher")
        if not name or not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name in {".", ".."}:
            raise ValueError("profile must supply a simple launcher name for each provider")
        share = adapter.home / ".local/share/agent-context-kit/launchers"
        script = share / (name + ".py")
        binary = shutil.which(adapter.binary)
        config["binary"] = binary or adapter.binary
        target = Path(profile["bin_dir"]) / name
        if binary and target.absolute() == Path(binary).absolute():
            raise ValueError("launcher would shadow its provider binary")
        existing = shutil.which(name)
        if existing and not (Path(existing).is_symlink() and Path(existing).resolve() == script.resolve()):
            raise ValueError(f"launcher name {name!r} is already on PATH: {existing}")
        changes = [*adapter.set_mcp_default(set()),
                   Change(script, "file", "file", read_text(Path(__file__).parents[1] / "launcher.py"), 0o755),
                   Change(script.with_suffix(".json"), "file", "file", json.dumps(config, indent=2) + "\n"),
                   Change(target, "symlink", "file", str(script))]
        aliases = profile.get("aliases", [])
        if aliases:
            if not profile.get("rc_file"):
                raise ValueError("aliases require rc_file")
            for alias in aliases:
                if not re.fullmatch(r"[A-Za-z0-9_.-]+", alias):
                    raise ValueError(f"invalid alias name: {alias!r}")
            lines = "\n".join(f"alias {alias}={shlex.quote(str(target))}" for alias in aliases)
            key = f"{self.name} {adapter.name}"
            changes.append(Change(Path(profile["rc_file"]), "shell", key, block(key, lines, "shell")))
        return changes

    def warnings(self, adapter, profile):
        if not profile.get("rc_file") or not profile.get("aliases"):
            return []
        text = read_text(Path(profile["rc_file"]))
        others = [line.strip() for line in text.splitlines() if not line.lstrip().startswith("#")
                  for alias in profile["aliases"] if re.match(rf"\s*alias\s+{re.escape(alias)}=", line)
                  and line.strip() not in {f"alias {alias}={shlex.quote(str(Path(profile['bin_dir']) / profile['launcher']))}"}]
        return [f"another alias definition in {profile['rc_file']}; the later one wins: {line}" for line in others]

    def verify(self, adapter, profile, planner, changes):
        if not super().verify(adapter, profile, planner, changes):
            return False
        from kit.launcher import argv
        config = json.loads(read_text(next(c.file for c in changes if c.file.suffix == ".json" and c.format == "file")))
        resolved = shutil.which(profile["launcher"])
        script = next(c.file for c in changes if c.file.suffix == ".py")
        return bool(argv(config, [], [])) and bool(resolved) and Path(resolved).resolve() == script.resolve()
