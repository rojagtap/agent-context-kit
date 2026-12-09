import json
import math
import shlex
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from kit.core import read_text
from kit.model import Change, NeutralEvent

class Feature:
    name = ""
    order = 100
    capabilities = set()
    retire_unplanned = False
    # Detail shown when needed() is False; a feature can explain its own probe.
    obsolete_detail = "native support or installed binary; consider remove"

    def requires(self):
        return {"binaries": ["provider"], "versions": {}, "capabilities": self.capabilities}

    def needed(self, adapter, profile):
        endpoint = profile.get("probe_endpoint")
        if endpoint:
            timeout = profile.get("probe_timeout_seconds", 5)
            if (not isinstance(timeout, (int, float)) or isinstance(timeout, bool)
                    or not math.isfinite(timeout) or timeout <= 0):
                raise ValueError("probe_timeout_seconds must be finite and positive")
            with urllib.request.urlopen(endpoint, timeout=timeout) as response:
                result = json.load(response)
            if "native_support" in result:
                return not result["native_support"]
            if self.name == "mcp-default-off" and "baseline_tokens" in result and "deferred_tokens" in result:
                return result["deferred_tokens"] >= result["baseline_tokens"]
            raise ValueError("probe must report native_support or baseline_tokens/deferred_tokens")
        return "unknown" if self.name == "mcp-default-off" else True

    def changes(self, adapter, profile):
        return []

    def pending(self, adapter, profile):
        return None

    def warnings(self, adapter, profile):
        return []

    def verify(self, adapter, profile, planner, changes):
        for change in changes:
            if planner.inspect(change) != "same":
                return False
        return True


class HookFeature(Feature):
    events = ()

    def changes(self, adapter, profile):
        self.validate(profile)
        share = adapter.home / ".local/share/agent-context-kit/hooks" / self.name / adapter.name
        script = share / "hook.py"
        wrapper = share / "wrapper.py"
        config = share / "config.json"
        changes = [Change(script, "file", "file", read_text(Path(__file__).parents[1] / "hooks.py"), 0o755),
                   Change(wrapper, "file", "file", read_text(Path(__file__).parents[1] / "hook_wrapper.py"), 0o755),
                   Change(config, "file", "file", json.dumps({"feature": self.name, "provider": adapter.name,
                                                              "options": {"threshold_tokens": 300000, "reserve_tokens": 0,
                                                                          "timeout_seconds": 5, **profile,
                                                                          "context_usage_dir": str(share / "usage"),
                                                                          "block_dir": str(share / "blocks"),
                                                                          "session_dir": str(share / "sessions")}}, indent=2) + "\n")]
        for event in self.events:
            # python3 from PATH, not this interpreter's path: an upgrade can remove that path and break every hook.
            command = shlex.join(["python3", str(wrapper), str(config), event.value, "--ack-owner=" + event.value])
            matcher = "Bash|shell|shell_command|exec_command" if event == NeutralEvent.PRE_TOOL else None
            changes += adapter.install_hook(event, command, matcher)
        return changes

    def validate(self, profile):
        for name, default in (("timeout_seconds", 5), ("cleanup_timeout_seconds", 1),
                              ("verification_grace_seconds", 2)):
            value = profile.get(name, default)
            if (not isinstance(value, (int, float)) or isinstance(value, bool)
                    or not math.isfinite(value) or value <= 0):
                raise ValueError(f"{name} must be finite and positive")

    def verify(self, adapter, profile, planner, changes):
        if not super().verify(adapter, profile, planner, changes):
            return False
        script = next(c.file for c in changes if c.file.name == "hook.py")
        config = script.with_name("config.json")
        with tempfile.TemporaryDirectory(prefix="ack-verify-") as directory:
            root = Path(directory)
            payload = {"session_id": "verify", "cwd": str(root)}
            if self.name == "context-checkpoint":
                usage = {"input_tokens": profile.get("threshold_tokens", 300000) + 1}
                transcript = root / "transcript.jsonl"
                transcript.write_text(json.dumps({"type": "assistant", "message": {"usage": usage}}) + "\n")
                payload.update(transcript_path=str(transcript), token_usage=usage)
                # Use isolated config so verification never reads the user's progress directory.
                isolated = root / "config.json"
                data = json.loads(read_text(config))
                data["options"]["context_usage_dir"] = str(root / "usage")
                data["options"]["block_dir"] = str(root / "blocks")
                data["options"]["session_dir"] = str(root / "sessions")
                isolated.write_text(json.dumps(data))
                # The wrapper resolves the worker beside its configuration.
                (root / "hook.py").write_text(read_text(script))
                config = isolated
            else:
                if not profile.get("rules"):
                    return True
                rule = profile["rules"][0]
                marker = root / rule["marker"]
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch()
                payload.update(tool_name="Bash", tool_input={"command": ""})
            result = subprocess.run([sys.executable, str(script.with_name("wrapper.py")), str(config), self.events[0].value],
                                    input=json.dumps(payload), text=True, capture_output=True,
                                    timeout=profile.get("timeout_seconds", 5) + profile.get("verification_grace_seconds", 2))
            if result.returncode or result.stderr:
                return False
            if self.name == "context-checkpoint":
                response = json.loads(result.stdout)
                return response.get("decision") == "block" or response.get("continue") is False
            return True
