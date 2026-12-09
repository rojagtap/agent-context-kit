"""The provider-neutral change contract."""
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any


class NeutralEvent(str, Enum):
    TURN_END = "turn_end"
    PRE_COMPACT = "pre_compact"
    PRE_TOOL = "pre_tool"
    SESSION_START = "session_start"


@dataclass(frozen=True)
class Target:
    file: Path
    format: str


@dataclass(frozen=True)
class Change:
    file: Path
    format: str
    key_or_block: tuple[str, ...] | str
    value: Any
    mode: int | None = None
    skill_link: tuple[Path, Path] | None = None

    @property
    def identity(self):
        key = list(self.key_or_block) if isinstance(self.key_or_block, tuple) else self.key_or_block
        return [str(self.file.absolute()), self.format, key]
