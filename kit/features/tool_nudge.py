import re
from pathlib import Path
from kit.model import NeutralEvent

from kit.features import register
from .base import HookFeature


@register
class ToolNudge(HookFeature):
    order = 4
    name = "tool-nudge"
    capabilities = {"hooks:PreToolUse"}
    events = (NeutralEvent.PRE_TOOL,)

    def validate(self, profile):
        super().validate(profile)
        limit = profile.get("command_word_limit", 40)
        if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
            raise ValueError("command_word_limit must be a positive integer")
        for rule in profile.get("rules", []):
            re.compile(rule["command_regex"])
            re.compile(rule.get("exclude_regex", ""))
            marker = Path(rule["marker"])
            if marker.is_absolute() or ".." in marker.parts:
                raise ValueError("marker must be relative to the repository")
            if not rule["advice"].strip():
                raise ValueError("advice must be nonempty")
