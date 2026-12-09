"""Plan, persist ownership, detect drift, and restore only owned changes."""
import base64
import difflib
import hashlib
import json
import os
import shutil
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from kit.formats import ABSENT, block_span, edit, lookup, previous_raw, read_value


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def atomic_write(path, text, mode=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    fd, temporary = tempfile.mkstemp(prefix=".ack-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(text if isinstance(text, bytes) else text.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, existing_mode if mode is None else mode)
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def read_text(path):
    return path.read_bytes().decode("utf-8") if path.exists() else ""


def has_symlink(path):
    return any(part.is_symlink() for part in (path, *path.parents))


def skill_link_drifted(change):
    if change.skill_link is None:
        return False
    link, target = change.skill_link
    try:
        return (not link.is_symlink() or link.resolve(strict=True) != target
                or not target.is_dir() or has_symlink(change.file))
    except (OSError, RuntimeError):
        return True


def recorded_change(record):
    from kit.model import Change
    key = record["key_or_block"]
    link = record.get("skill_link")
    return Change(Path(record["file"]), record["format"],
                  tuple(key) if isinstance(key, list) else key, None,
                  skill_link=tuple(Path(part) for part in link) if link else None)


class Planner:
    def __init__(self, home, dry_run=True, force=False):
        self.root = Path(home) / ".local/state/agent-context-kit"
        self.path = self.root / "state.json"
        self.state = json.loads(read_text(self.path) or '{"version":1,"changes":[],"statuses":{}}')
        if self.state.get("version") != 1:
            raise ValueError("unsupported state version")
        self.dry_run = dry_run
        self.force = force
        self.diffs = []
        self.count = 0
        self._texts = {}
        self._absent = {}
        self.recovery = []
        self.state.setdefault("pending", [])
        self.reconcile()

    def reconcile(self):
        """Finish journaled writes, or preserve conflicting edits for review."""
        for intent in list(self.state["pending"]):
            record = intent["record"]
            change = recorded_change(record)
            try:
                if skill_link_drifted(change):
                    self.recovery.append(f"drifted recovery: {change.file}")
                    continue
                current = self._text(change)
                absent = self.current(change, current) == ABSENT
                whole_file = change.format in {"file", "binary", "symlink"}
                before_matches = current == intent["before"] and (
                    not whole_file or absent == intent.get("before_absent", not record["file_existed"]))
                after_matches = current == intent["after"] and (not whole_file or absent == intent["absent"])
                if not before_matches and not after_matches:
                    self.recovery.append(f"drifted recovery: {change.file}")
                    continue
                if not after_matches:
                    if current != intent["after"] or whole_file and absent != intent["absent"]:
                        self._diff(change, current, intent["after"], intent["absent"])
                        self.count += 1
                    if self.dry_run:
                        self._texts[str(change.file.absolute())] = intent["after"]
                        self._absent[str(change.file.absolute())] = intent["absent"]
                    else:
                        self._write(change, intent["after"], intent["absent"], intent["mode"])
                self._finish(intent)
                self.recovery.append(f"reconciled {intent['action']}: {change.file}")
            except Exception as error:
                self.recovery.append(f"pending recovery: {change.file}: {error}")

    def _finish(self, intent):
        identity = intent["record"]["identity"]
        records = self.state["changes"]
        records[:] = [r for r in records if r["identity"] != identity]
        if intent["action"] == "apply":
            records.append(intent["record"])
        self.state["pending"].remove(intent)
        self.save()

    def _commit(self, action, change, before, after, record, absent=False, mode=None):
        intent = {"action": action, "record": record, "before": before,
                  "after": after, "absent": absent, "mode": mode,
                  "before_absent": self.current(change, before) == ABSENT}
        self.state["pending"].append(intent)
        self.save()  # Intent must be durable before touching the target.
        self._write(change, after, absent, mode)
        self._finish(intent)

    def save(self):
        if not self.dry_run:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            atomic_write(self.path, json.dumps(self.state, indent=2) + "\n")

    def _text(self, change):
        if skill_link_drifted(change):
            raise ValueError(f"refusing changed skill symlink: {change.file}")
        path = change.file
        identity = str(path.absolute())
        if self.dry_run and identity in self._texts:
            return self._texts[identity]
        if change.format == "binary":
            if has_symlink(path):
                raise ValueError(f"refusing to retire or restore through symlink: {path}")
            return base64.b64encode(path.read_bytes()).decode("ascii") if path.exists() else ""
        if change.format == "symlink":
            if path.is_symlink():
                return os.readlink(path)
            if path.exists():
                raise ValueError(f"refusing to replace regular file with symlink: {path}")
            return ""
        if path.is_symlink():
            raise ValueError(f"refusing to edit through symlink: {path}")
        return read_text(path)

    def current(self, change, text=None):
        text = self._text(change) if text is None else text
        if change.format in {"file", "binary", "symlink"}:
            identity = str(change.file.absolute())
            absent = self._absent.get(identity) if self.dry_run and identity in self._absent else (
                not change.file.exists() and not change.file.is_symlink())
            if absent:
                return ABSENT
        return read_value(text, change.format, change.key_or_block)

    def record(self, change):
        return next((r for r in self.state["changes"] if r["identity"] == change.identity), None)

    def inspect(self, change):
        if skill_link_drifted(change):
            return "drifted"
        if change.skill_link:
            link = str(change.skill_link[0])
            records = [*self.state["changes"], *(i["record"] for i in self.state["pending"])]
            if any(r.get("skill_link", [None])[0] == link and skill_link_drifted(recorded_change(r))
                   for r in records):
                return "drifted"
        if any(i["record"]["file"] == str(change.file.absolute()) for i in self.state["pending"]):
            return "drifted"
        record = self.record(change)
        if record and skill_link_drifted(recorded_change(record)):
            return "drifted"
        if record and change.format == "binary" and has_symlink(change.file):
            return "drifted"
        actual = self.current(change)
        if record and digest(actual) != record["written_hash"] and not self.force:
            return "drifted"
        return "same" if actual == change.value and self._mode_matches(change) else "change"

    def _mode_matches(self, change):
        return (change.mode is None or not change.file.exists() or
                stat.S_IMODE(change.file.stat().st_mode) == change.mode)

    def _backup(self, path):
        if any(r["file"] == str(path.absolute()) for r in self.state["changes"]):
            return
        if not path.exists() and not path.is_symlink():
            return
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        destination = self.root / "backups" / stamp / path.absolute().as_posix().lstrip("/")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination, follow_symlinks=False)

    def _write(self, change, text, absent=False, mode=None):
        if skill_link_drifted(change):
            raise ValueError(f"refusing changed skill symlink: {change.file}")
        if change.format == "binary" and has_symlink(change.file):
            raise ValueError(f"refusing to retire or restore through symlink: {change.file}")
        if absent:
            if change.file.exists() or change.file.is_symlink():
                change.file.unlink()
                sync_directory(change.file.parent)
        elif change.format == "symlink":
            change.file.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(prefix=".ack-link-", dir=change.file.parent)
            os.close(descriptor)
            os.unlink(temporary)
            temp = Path(temporary)
            try:
                temp.symlink_to(text)
                os.replace(temp, change.file)
                sync_directory(change.file.parent)
            finally:
                if temp.is_symlink():
                    temp.unlink()
        else:
            atomic_write(change.file, base64.b64decode(text) if change.format == "binary" else text, mode)

    def _diff(self, change, before, after, absent=False):
        if change.format == "binary":
            self.diffs.append(f"{'delete' if absent else 'restore'} file: {change.file}\n")
        else:
            self.diffs.extend(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                                 fromfile=str(change.file), tofile=str(change.file)))

    def apply(self, feature, provider, change):
        status = self.inspect(change)
        if status != "change":
            return status
        before = self._text(change)
        previous = self.current(change, before)
        after = edit(before, change.format, change.key_or_block, change.value)
        absent = change.format in {"file", "binary", "symlink"} and change.value == ABSENT
        self._diff(change, before, after, absent)
        self.count += 1
        old = self.record(change)
        if not self.dry_run:
            self._backup(change.file)
            record = old or {
                "identity": change.identity, "feature": feature, "provider": provider,
                "file": str(change.file.absolute()), "format": change.format,
                "key_or_block": change.identity[2], "previous_value": previous,
                "previous_raw": previous_raw(before, change.format, change.key_or_block),
                "before_text": before, "file_existed": change.file.exists() or change.file.is_symlink(),
                "previous_mode": stat.S_IMODE(change.file.stat().st_mode) if change.file.exists() else None,
                "created_parents": self._missing_parents(before, change),
            }
            if old and (old["feature"], old["provider"]) != (feature, provider):
                raise ValueError("owned key conflicts with another feature")
            # Keep the original restore baseline free of later unrelated edits.
            restore_after = edit(old["after_text"], change.format, change.key_or_block, change.value) if old else after
            record = {**record, "written_hash": digest(change.value), "after_text": restore_after}
            if change.skill_link and not record.get("skill_link"):
                record["skill_link"] = [str(part) for part in change.skill_link]
            self._commit("apply", change, before, after, record, absent, change.mode)
        self._texts[str(change.file.absolute())] = after
        self._absent[str(change.file.absolute())] = absent
        return "change"

    def _missing_parents(self, text, change):
        if change.format not in {"json", "toml"}:
            return []
        from kit._vendor import tomlkit
        doc = json.loads(text or "{}") if change.format == "json" else tomlkit.parse(text).unwrap()
        return [list(change.key_or_block[:n]) for n in range(1, len(change.key_or_block))
                if lookup(doc, change.key_or_block[:n]) == ABSENT]

    def remove(self, feature, provider=None):
        statuses = {}
        for record in reversed(list(self.state["changes"])):
            if record["feature"] != feature or provider is not None and record["provider"] != provider:
                continue
            self._remove_record(record, statuses)
        return statuses

    def retire_stale(self, feature, provider, identities):
        """Restore owned keys a feature no longer plans; release those changed since."""
        released = []
        for record in reversed(list(self.state["changes"])):
            if (record["feature"], record["provider"]) != (feature, provider) or record["identity"] in identities:
                continue
            statuses = {}
            self._remove_record(record, statuses)
            if statuses.get(provider) == "drifted" and not self.dry_run:
                self.state["changes"].remove(record)
                self.save()
            if statuses.get(provider) == "drifted":
                released.append(f"released changed key: {record['file']} {record['key_or_block']}")
        return released

    def _remove_record(self, record, statuses):
        record_provider = record["provider"]
        change = recorded_change(record)
        try:
            if skill_link_drifted(change):
                statuses[record_provider] = "drifted"
                self.diffs.append(f"{record_provider}: skipped changed skill symlink: {change.file}\n")
                return
            if change.format == "binary" and has_symlink(change.file):
                statuses[record_provider] = "drifted"
                self.diffs.append(f"{record_provider}: skipped symlink path: {change.file}\n")
                return
            before = self._text(change)
            pending = any(i["record"]["file"] == record["file"] for i in self.state["pending"])
            if pending or digest(self.current(change, before)) != record["written_hash"] and not self.force:
                statuses[record_provider] = "drifted"
                return
            if before == record["after_text"]:
                after = record["before_text"]
            else:
                after = edit(before, change.format, change.key_or_block,
                             record["previous_value"], record["previous_raw"])
                if (change.format in {"markdown", "shell"} and record["previous_value"] == ABSENT
                        and record["before_text"] and not record["before_text"].endswith("\n")):
                    # The separating newline was inserted together with our block.
                    span = block_span(before, change.key_or_block, change.format)
                    if span and span[0] and before[span[0] - 1] == "\n":
                        after = after[:span[0] - 1] + after[span[0]:]
                if change.format == "yaml-policy" and record["previous_value"] == ABSENT:
                    import re
                    if not re.search(r"(?m)^policy:", record["before_text"]):
                        after = re.sub(r"(?m)^policy:\s*\n(?=\S|\Z)", "", after)
                for parent in reversed(record["created_parents"]):
                    if read_value(after, change.format, parent) == {}:
                        after = edit(after, change.format, parent, ABSENT)
            self.count += 1
            absent = not record["file_existed"] and not after
            self._diff(change, before, after, absent)
            if not self.dry_run:
                self._commit("remove", change, before, after, record, absent, record["previous_mode"])
            self._texts[str(change.file.absolute())] = after
            self._absent[str(change.file.absolute())] = absent
            statuses.setdefault(record_provider, "applied")
        except Exception as error:
            statuses[record_provider] = "error"
            self.diffs.append(f"{record_provider}: {error}\n")

    def remove_all(self):
        pairs = dict.fromkeys((record["feature"], record["provider"])
                              for record in reversed(self.state["changes"]))
        statuses = {}
        for feature, provider in pairs:
            statuses.update({(feature, name): status for name, status in self.remove(feature, provider).items()})
        return statuses
