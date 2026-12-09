"""Load the bundled, unmodified tomlkit distribution."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import tomlkit  # noqa: E402
sys.path.pop(0)
