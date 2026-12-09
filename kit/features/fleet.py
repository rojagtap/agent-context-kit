import shutil

from kit.features import register
from .base import Feature


@register
class Fleet(Feature):
    order = 5
    name = "fleet"
    obsolete_detail = "already installed; nothing to install or remove"

    def requires(self):
        return {"binaries": [], "versions": {}, "capabilities": set()}

    def needed(self, adapter, profile):
        return not bool(shutil.which(profile.get("binary", "fleet")))

    def pending(self, adapter, profile):
        if not shutil.which(profile.get("binary", "fleet")):
            return "optional integration enabled but missing; continuing without installation"

    def verify(self, adapter, profile, planner, changes):
        return bool(shutil.which(profile.get("binary", "fleet")))
