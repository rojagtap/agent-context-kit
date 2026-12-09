
from kit.adapters import register
from .base import Adapter


@register
class Copilot(Adapter):
    name = "copilot"

    def capabilities(self):
        return {"instructions"}

    def instruction_file(self, scope="user"):
        # Copilot reads CLAUDE.md and AGENTS.md only in a repository or the working folder; this is its user file.
        if scope != "user":
            raise ValueError("copilot instructions support only user scope")
        return self.home / ".copilot/copilot-instructions.md"
