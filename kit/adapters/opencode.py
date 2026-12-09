
from kit.adapters import register
from .base import Adapter


@register
class OpenCode(Adapter):
    name = "opencode"
