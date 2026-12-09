from kit.model import NeutralEvent
from pathlib import Path

from kit.features import register
from .base import HookFeature


@register
class ContextCheckpoint(HookFeature):
    order = 3
    name = "context-checkpoint"
    capabilities = {"hooks:Stop", "hooks:PreCompact", "hooks:SessionStart", "context_size"}
    events = (NeutralEvent.TURN_END, NeutralEvent.PRE_COMPACT, NeutralEvent.SESSION_START)

    def changes(self, adapter, profile):
        changes = super().changes(adapter, profile)
        if "auto_compact_ceiling_tokens" in profile and "auto_compact_ceiling" in adapter.capabilities():
            changes += adapter.set_auto_compact_ceiling(profile["auto_compact_ceiling_tokens"])
        return changes

    def validate(self, profile):
        super().validate(profile)
        threshold = profile.get("threshold_tokens", 300000)
        if not isinstance(threshold, int) or isinstance(threshold, bool) or threshold <= 0:
            raise ValueError("threshold_tokens must be a positive integer")
        value = profile.get("freshness_seconds", 300)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ValueError("freshness_seconds must be a positive integer")
        reserve = profile.get("reserve_tokens", 0)
        if not isinstance(reserve, int) or isinstance(reserve, bool) or not 0 <= reserve < threshold:
            raise ValueError("reserve_tokens must be a nonnegative integer below threshold_tokens")
        growth = profile.get("refresh_growth_tokens", 50000)
        if not isinstance(growth, int) or isinstance(growth, bool) or growth <= 0:
            raise ValueError("refresh_growth_tokens must be a positive integer")
        value = profile.get("usage_freshness_seconds", 300)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ValueError("usage_freshness_seconds must be a positive integer")
        ceiling = profile.get("auto_compact_ceiling_tokens")
        if ceiling is not None and (not isinstance(ceiling, int) or isinstance(ceiling, bool) or ceiling < threshold):
            raise ValueError("auto_compact_ceiling_tokens must be an integer at least threshold_tokens")
        limit = profile.get("block_limit", 1)
        if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
            raise ValueError("block_limit must be a positive integer")
        directory = profile.get("progress_dir", "progress")
        if (not isinstance(directory, str) or not directory.strip() or Path(directory).is_absolute()
                or ".." in Path(directory).parts or not Path(directory).parts):
            raise ValueError("progress_dir must be a nonempty relative directory without parent traversal")
        sections = profile.get("required_sections", ["Goal", "Findings/Decisions", "Open questions", "Next step"])
        if (not isinstance(sections, list) or not sections or any(
                not isinstance(section, str) or not section.strip() or "\n" in section or "\r" in section
                for section in sections)):
            raise ValueError("required_sections must be a nonempty list of nonempty single-line headings")
        for name in ("checkpoint_prefix", "compaction_prefix", "missing_sections_prefix", "missing_session_message",
                     "write_message", "refresh_message", "growth_refresh_message"):
            if name not in profile:
                continue
            value = profile[name]
            if not isinstance(value, str) or (name.endswith("message") and not value.strip()):
                raise ValueError(f"{name} must be a string (messages must be nonempty)")
            if name in {"write_message", "refresh_message", "growth_refresh_message"}:
                try:
                    value.format(path=Path("progress/session.md"), **({"growth": 1} if name == "growth_refresh_message" else {}))
                except (KeyError, IndexError, ValueError, TypeError, AttributeError) as error:
                    raise ValueError(f"invalid {name} template: {error}") from error

    def warnings(self, adapter, profile):
        if "auto_compact_ceiling" not in adapter.capabilities():
            return ["auto-compact ceiling unsupported: no verified adapter control; checkpoint threshold only"]
        return []
