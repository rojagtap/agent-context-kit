from pathlib import Path

from kit.features import register
from .base import Feature


@register
class OutputStyle(Feature):
    order = 3
    name = "output-style"
    capabilities = {"output_style"}

    def changes(self, adapter, profile):
        default = profile.get("default", "plain")
        projects = profile.get("projects", {})
        if not isinstance(projects, dict):
            raise ValueError("output-style projects must be a table")
        if any(not isinstance(style, str) or not style.strip() for style in [default, *projects.values()]):
            raise ValueError("output-style values must be nonempty strings")
        overrides = []
        for path, style in projects.items():
            path = path.replace("${HOME}", str(adapter.home))
            if path.startswith("~/"):
                path = str(adapter.home / path[2:])
            project = Path(path)
            if not project.is_absolute():
                raise ValueError("output-style project paths must be absolute")
            overrides.append((project, style))
        changes = adapter.set_output_style(default)
        for project, style in overrides:
            changes += adapter.set_output_style(style, project)
        return changes
