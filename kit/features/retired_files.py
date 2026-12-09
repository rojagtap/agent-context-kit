from pathlib import Path

from kit.core import has_symlink
from kit.formats import ABSENT
from kit.model import Change

from kit.features import register
from .base import Feature


@register
class RetiredFiles(Feature):
    order = 4
    name = "retired-files"

    def requires(self):
        return {"binaries": [], "versions": {}, "capabilities": set()}

    def needed(self, adapter, profile):
        return True

    def changes(self, adapter, profile):
        paths = profile.get("paths", [])
        if not isinstance(paths, list) or any(not isinstance(path, str) or not Path(path).is_absolute() for path in paths):
            raise ValueError("retired-files paths must be a list of absolute paths")
        changes = []
        for path in dict.fromkeys(paths):
            path = Path(path)
            owned = any(record["file"] == str(path.absolute()) and record["feature"] == self.name
                        for record in adapter.ownership)
            if has_symlink(path) and not owned:
                adapter.warnings.append(f"retired-files skipped symlink path: {path}")
                continue
            changes.append(Change(path, "binary", "file", ABSENT))
        return changes
