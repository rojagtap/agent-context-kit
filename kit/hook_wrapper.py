#!/usr/bin/env python3
"""Buffer hook output; a timeout, signal, or crash is a silent success."""
import json
import os
import signal
import subprocess
import sys
from pathlib import Path


def main():
    process = None
    try:
        config_path = Path(sys.argv[1])
        config = json.loads(config_path.read_text(encoding="utf-8"))
        disabled = os.environ.get("ACK_DISABLE", "").split(",")
        if "all" in disabled or config["feature"] in disabled:
            return 0
        timeout = config.get("options", {}).get("timeout_seconds", 5)
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
            return 0
        process = subprocess.Popen(
            [sys.executable, str(config_path.with_name("hook.py")), *sys.argv[1:]],
            stdin=sys.stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True)
        output, errors = process.communicate(timeout=timeout)
        if process.returncode == 0 and not errors:
            sys.stdout.buffer.write(output)
    except BaseException:
        if process is not None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                process.wait(timeout=config.get("options", {}).get("cleanup_timeout_seconds", 1))
            except BaseException:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
