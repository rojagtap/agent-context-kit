import json
from pathlib import Path

from kit.features import register
from kit.model import Change
from .base import Feature


@register
class SkillVisibility(Feature):
    order = 1
    name = "skill-visibility"
    capabilities = {"skill_visibility"}

    def changes(self, adapter, profile):
        changes = []
        for scope in ("user", "project"):
            mapping = profile.get(scope, {})
            invalid = set(mapping.values()) - {"on", "name_only", "user_only", "off"}
            if invalid:
                raise ValueError(f"invalid skill visibility: {sorted(invalid)}")
            if mapping:
                changes += adapter.set_skill_visibility(mapping, scope, profile.get("paths", {}))
        # Later scope updates may supersede an earlier change to the same config array.
        dedup = {json.dumps(change.identity): change for change in changes}
        return list(dedup.values()) + self.session_file(adapter, profile)

    def session_file(self, adapter, profile):
        """With new_skills = "hidden", launchers hide every user or project skill the profile doesn't name."""
        mode = profile.get("new_skills", "visible")
        if mode not in {"visible", "hidden"}:
            raise ValueError('new_skills must be "visible" or "hidden"')
        keep = profile.get("keep", [])
        if not isinstance(keep, list) or not all(isinstance(name, str) for name in keep):
            raise ValueError("keep must be a list of skill names")
        session = adapter.skill_session()
        if mode == "visible" or session is None:
            return []
        # Skills the kit installs itself (such as orchestrate) are already set up and stay as installed.
        owned = {Path(record["file"]).parent.name for record in adapter.ownership
                 if record["provider"] == adapter.name and record["file"].endswith("/SKILL.md")}
        listed = sorted({*profile.get("user", {}), *profile.get("project", {}), *keep, *owned})
        path = adapter.home / f".local/share/agent-context-kit/launchers/skills-{adapter.name}.json"
        return [Change(path, "file", "file", json.dumps({**session, "listed": listed}, indent=2) + "\n")]
