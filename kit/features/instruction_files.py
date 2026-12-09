from pathlib import Path
from kit.model import Change

from kit.features import register
from .base import Feature


@register
class InstructionFiles(Feature):
    order = 2
    name = "instruction-files"
    capabilities = {"instructions"}

    def changes(self, adapter, profile):
        changes = []
        for scope in ("user", "project"):
            source = profile.get(scope + "_source")
            if source:
                content = Path(source).read_bytes().decode("utf-8")
                addition = profile.get("addition") if scope == "user" else None
                if addition:
                    content = content.rstrip("\r\n") + "\n\n" + Path(addition).read_bytes().decode("utf-8")
                changes.append(Change(adapter.instruction_file(scope), "file", "file", content))
        return changes
