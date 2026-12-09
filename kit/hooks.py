#!/usr/bin/env python3
"""Standalone, fail-open hooks. This file is copied without package imports."""
import json
import hashlib
import os
import re
import shlex
import sys
import tempfile
import time
from pathlib import Path

SECTIONS = ("Goal", "Findings/Decisions", "Open questions", "Next step")


def _usage(value):
    if not isinstance(value, dict):
        return None
    keys = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    try:
        values = [value.get(key, 0) for key in keys] if "input_tokens" in value else [value.get("input_token_count")]
        if all(isinstance(count, int) and not isinstance(count, bool) and count >= 0 for count in values):
            return sum(values)
    except (ValueError, TypeError):
        return None
    return None


def latest_lines(path):
    """Read the transcript from its tail; context checks need the latest usage."""
    with Path(path).open("rb") as stream:
        stream.seek(0, 2)
        position = stream.tell()
        pending = b""
        while position:
            size = min(position, 65536)
            position -= size
            stream.seek(position)
            parts = (stream.read(size) + pending).split(b"\n")
            pending = parts[0]
            for line in reversed(parts[1:]):
                if line.strip():
                    yield line.decode("utf-8")
        if pending.strip():
            yield pending.decode("utf-8")


def context_size(provider, payload):
    if provider == "codex":
        # last_token_usage wins over cumulative token_usage in model events.
        if "info" in payload:
            return _usage(payload["info"].get("last_token_usage"))
        for candidate in (payload.get("last_token_usage"), payload.get("token_usage"), payload.get("usage")):
            count = _usage(candidate)
            if count is not None:
                return count
    transcript = payload.get("transcript_path")
    if not transcript:
        return cached_usage(provider, payload)
    if not Path(transcript).is_file() or time.time() - Path(transcript).stat().st_mtime > payload.get("usage_freshness_seconds", 300):
        return cached_usage(provider, payload)
    for line in latest_lines(transcript):
        try:
            item = json.loads(line)
            message = item.get("message", {})
            if provider == "claude" and (item.get("type") == "assistant" or message.get("role") == "assistant"):
                # A newer assistant request without usage makes the sample unknown.
                return _usage(message.get("usage", item.get("usage")))
            elif provider == "codex":
                event = item.get("payload", item)
                count = _usage(event.get("info", {}).get("last_token_usage"))
                if count is None and "info" not in event:
                    count = _usage(event.get("last_token_usage", event.get("token_usage")))
                if "info" in event or "token_usage" in event or "last_token_usage" in event:
                    return count
            else:
                count = None
            if count is not None:
                return count
        except (ValueError, TypeError):
            continue
    return cached_usage(provider, payload)


def session_id(payload):
    session = str(payload.get("session_id", ""))
    if re.fullmatch(r"[A-Za-z0-9_.-]+", session) and session not in {".", ".."}:
        return session
    return None


def cached_usage(provider, payload):
    directory = payload.get("context_usage_dir")
    session = session_id(payload)
    if provider != "codex" or not directory or not session:
        return None
    path = Path(directory) / (session + ".json")
    if path.is_file():
        cached = json.loads(path.read_text(encoding="utf-8"))
        observed = cached.get("observed_at", path.stat().st_mtime)
        if time.time() - observed <= payload.get("usage_freshness_seconds", 300):
            return _usage(cached.get("usage", cached))
    return None


def save_usage(payload, options):
    session = session_id(payload)
    info = payload.get("info", {})
    usage = info.get("last_token_usage") if "info" in payload else payload.get("last_token_usage", payload.get("token_usage", payload.get("usage")))
    if not session:
        return
    directory = Path(options["context_usage_dir"])
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".usage-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"usage": usage, "observed_at": time.time()}, stream)
        os.replace(temporary, directory / (session + ".json"))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def session_record(payload, options):
    """Per-session state: the first cwd seen and the context size at the last handoff write."""
    session = session_id(payload)
    directory = Path(options.get("session_dir", str(Path(os.environ["HOME"]) /
                     ".local/share/agent-context-kit/hooks/context-checkpoint/sessions")))
    path = directory / (session + ".json")
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    return path, record


def save_record(path, record):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".session-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def session_root(payload, options):
    """A later cd must not move the handoff: keep the cwd the session was first seen in."""
    path, record = session_record(payload, options)
    if "root" not in record:
        record["root"] = str(Path(payload.get("cwd", ".")).absolute())
        save_record(path, record)
    return Path(record["root"])


def progress_problem(payload, options, size=None):
    session = session_id(payload)
    if not session:
        return options.get("missing_session_message", "session id is unavailable"), None
    path = session_root(payload, options) / options.get("progress_dir", "progress") / (session + ".md")
    if not path.is_file():
        return options.get("write_message", "write {path}").format(path=path), None
    record_path, record = session_record(payload, options)
    written = path.stat().st_mtime
    window = None
    if size is None:
        # No size sample (compaction): fall back to the file's age.
        if time.time() - written > options.get("freshness_seconds", 300):
            return options.get("refresh_message", "refresh {path}").format(path=path), None
    else:
        if record.get("written_mtime") != written or "written_size" not in record:
            record.update(written_mtime=written, written_size=size)
            save_record(record_path, record)
        growth = options.get("refresh_growth_tokens", 50000)
        if size - record["written_size"] >= growth:
            return options.get("growth_refresh_message", "refresh {path} (context grew {growth} tokens since it was written)").format(
                path=path, growth=size - record["written_size"]), written
    text = path.read_text(encoding="utf-8")
    headings = list(re.finditer(r"(?m)^#{1,6}\s+(.+?)\s*$", text))
    sections = {}
    for index, heading in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        sections[heading.group(1)] = text[heading.end():end].strip()
    missing = [name for name in options.get("required_sections", SECTIONS)
               if not re.sub(r"<!--.*?-->|[\s*_-]", "", sections.get(name, ""), flags=re.S)]
    return (options.get("missing_sections_prefix", "fill sections: ") + ", ".join(missing) if missing else None), window


def emit_block(provider, event, reason):
    # Codex PreCompact blocks via continue:false (common output fields); Stop continues via decision:block.
    result = {"continue": False, "stopReason": reason} if provider == "codex" and event == "pre_compact" else {"decision": "block", "reason": reason}
    print(json.dumps(result))


def native_child(provider, payload):
    if provider == "claude":
        return payload.get("hook_event_name", payload.get("event")) == "SubagentStop" or bool(payload.get("is_subagent"))
    return any(payload.get(key) for key in ("parent_id", "parent_session_id", "parent_thread_id"))


def claim_reason(provider, payload, options, reason, window=None):
    directory = Path(options.get("block_dir", str(Path(os.environ["HOME"]) /
                     f".local/share/agent-context-kit/hooks/context-checkpoint/{provider}/blocks")))
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    # A growth refresh blocks once per written version of the handoff, not once per wording.
    claim = [payload.get("session_id"), "refresh", window] if window is not None else [payload.get("session_id"), reason]
    key = hashlib.sha256(json.dumps(claim).encode()).hexdigest()
    for index in range(options.get("block_limit", 1)):
        # Keep the original first claim so existing sessions still obey the default limit.
        name = key if index == 0 else f"{key}.{index}"
        try:
            descriptor = os.open(directory / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(descriptor)
            return True
        except FileExistsError:
            continue
    return False


def marked(cwd, command, marker, word_limit=40):
    """The marker sits in the session folder, a folder the command names, or one of their parents."""
    try:
        words = shlex.split(command)[:word_limit]
    except ValueError:
        words = command.split()[:word_limit]
    folders = [cwd]
    for word in words:
        if word.startswith("-") or not ("/" in word or word in {".", ".."}):
            continue
        path = Path(os.path.expanduser(word))
        path = path if path.is_absolute() else cwd / path
        if path.exists():
            folders.append(path if path.is_dir() else path.parent)
    for folder in folders:
        folder = folder.resolve()
        if any((parent / marker).is_file() for parent in (folder, *folder.parents)):
            return True
    return False


def run(config, event, payload):
    feature = config["feature"]
    disabled = os.environ.get("ACK_DISABLE", "").split(",")
    if "all" in disabled or feature in disabled:
        return
    provider = config["provider"]
    options = config.get("options", {})
    if feature == "context-checkpoint":
        if native_child(provider, payload):
            return
        if event == "model_usage":
            save_usage(payload, options)
            return
        if event == "session_start":
            if session_id(payload):
                session_root(payload, options)
            return
        # A retry caused by this hook must never become an endless stop loop.
        if payload.get("stop_hook_active"):
            return
        size = None
        if event != "pre_compact":
            size = context_size(provider, {**payload, "context_usage_dir": options.get("context_usage_dir"),
                                          "usage_freshness_seconds": options.get("usage_freshness_seconds", 300)})
            if size is None or size < options.get("threshold_tokens", 300000) - options.get("reserve_tokens", 0):
                return
        problem, window = progress_problem(payload, options, size)
        if problem:
            prefix = (options.get("compaction_prefix", "Before compaction, save a handoff; ") if event == "pre_compact"
                      else options.get("checkpoint_prefix", "Save a checkpoint; "))
            reason = prefix + problem
            if claim_reason(provider, payload, options, reason, window):
                emit_block(provider, event, reason)
    elif feature == "tool-nudge" and event == "pre_tool":
        if payload.get("tool_name") not in {"Bash", "shell", "shell_command", "exec_command"}:
            return
        command = payload.get("tool_input", {}).get("command", payload.get("tool_input", {}).get("cmd", ""))
        if isinstance(command, list):
            command = " ".join(command)
        cwd = Path(payload.get("cwd", "."))
        for rule in options.get("rules", []):
            if (marked(cwd, command, rule["marker"], options.get("command_word_limit", 40))
                    and re.search(rule["command_regex"], command)
                    and not (rule.get("exclude_regex") and re.search(rule["exclude_regex"], command))):
                advice = rule["advice"].replace("\n", " ")
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": advice}}))
                return


def main():
    try:
        config = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
        event = sys.argv[2]
        payload = json.load(sys.stdin)
        run(config, event, payload)
    except BaseException:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
