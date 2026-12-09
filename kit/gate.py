"""Compare command behavior in detached worktrees against an immutable baseline."""
import argparse
import difflib
import hashlib
import json
import math
import os
import signal
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path


def git(repo, *arguments):
    result = subprocess.run(["git", "-C", str(repo), *arguments], capture_output=True, text=True)
    if result.returncode:
        raise ValueError(result.stderr.strip())
    return result.stdout.strip()


def revision(repo, ref):
    return git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")


@contextmanager
def worktree(repo, commit):
    with tempfile.TemporaryDirectory(prefix="ack-gate-") as directory:
        path = Path(directory) / "repo"
        try:
            git(repo, "worktree", "add", "--detach", str(path), commit)
            yield path
        finally:
            if path.exists():
                git(repo, "worktree", "remove", "--force", str(path))


def fixtures(path):
    raw = path.read_bytes()
    data = json.loads(raw)
    commands = data.get("commands") if isinstance(data, dict) else None
    if not isinstance(commands, list) or not commands:
        raise ValueError("fixtures require a nonempty commands list")
    ids = set()
    for command in commands:
        if (not isinstance(command, dict) or not isinstance(command.get("id"), str)
                or not command["id"].strip() or command["id"] in ids
                or not isinstance(command.get("run"), str) or not command["run"].strip()):
            raise ValueError("fixture commands require unique nonempty id and run strings")
        cwd = command.get("cwd", ".")
        timeout = command.get("timeout", 120)
        if not isinstance(cwd, str) or Path(cwd).is_absolute() or ".." in Path(cwd).parts:
            raise ValueError("fixture cwd must stay inside the worktree")
        if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                or not math.isfinite(timeout) or timeout <= 0):
            raise ValueError("fixture timeout must be a finite positive number")
        ids.add(command["id"])
    return {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest(), "commands": commands}


def expected_changes(data, commands):
    changes = data.get("changes") if isinstance(data, dict) else None
    if not isinstance(changes, list):
        raise ValueError("expected changes require a changes list")
    ids = {command["id"] for command in commands}
    for change in changes:
        if (not isinstance(change, dict) or change.get("id") not in ids
                or not isinstance(change.get("reason"), str) or not change["reason"].strip()
                or ("stdout_contains" in change and not isinstance(change["stdout_contains"], str))
                or ("exit" in change and (not isinstance(change["exit"], int) or isinstance(change["exit"], bool)))):
            raise ValueError("expected changes require a fixture id, reason and valid optional assertions")
    return changes


def execute(repo, commit, commands):
    results = []
    with worktree(repo, commit) as root:
        for command in commands:
            result = {"id": command["id"], "stdout": "", "stderr": "", "exit": None,
                      "incomplete": None}
            try:
                cwd = (root / command.get("cwd", ".")).resolve()
                if not cwd.is_relative_to(root.resolve()):
                    raise ValueError("fixture cwd resolves outside the worktree")
                process = subprocess.Popen(command["run"], shell=True, cwd=cwd,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           start_new_session=True)
                try:
                    stdout, stderr = process.communicate(timeout=command.get("timeout", 120))
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    stdout, stderr = process.communicate()
                    result["incomplete"] = "timeout"
                except BaseException:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.communicate()
                    raise
                result.update(stdout=stdout.decode("utf-8", errors="surrogateescape"),
                              stderr=stderr.decode("utf-8", errors="surrogateescape"), exit=process.returncode)
                if process.returncode < 0 or 128 < process.returncode <= 128 + signal.NSIG:
                    result["incomplete"] = result["incomplete"] or "killed"
            except (OSError, ValueError) as error:
                result["incomplete"] = str(error)
            results.append(result)
    return results


def write_json(path, data, mode="w"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open(mode, encoding="utf-8") as stream:
        stream.write(json.dumps(data, indent=2, allow_nan=False) + "\n")


def freeze(args):
    path = args.out / "baseline.json"
    if path.exists() or path.is_symlink():
        raise ValueError(f"immutable baseline already exists: {path}")
    manifest = fixtures(args.fixtures.resolve())
    changes = expected_changes(json.loads(args.expected.read_text()), manifest["commands"])
    commit = revision(args.repo, args.baseline)
    results = execute(args.repo, commit, manifest["commands"])
    write_json(path, {"baseline": commit, "baseline_ref": args.baseline,
                      "fixtures": manifest, "results": results, "expected_changes": changes}, "x")
    (args.out / "baseline.sha256").write_text(hashlib.sha256(path.read_bytes()).hexdigest() + "\n")
    os.chmod(path, 0o444)
    incomplete = sum(bool(result["incomplete"]) for result in results)
    print(f"Frozen {len(results)} commands ({incomplete} incomplete): {path}")
    return int(bool(incomplete))


def unexpected_diff(command_id, before, after):
    parts = []
    for field in ("stdout", "stderr", "exit"):
        if before[field] == after[field]:
            continue
        def lines(value):
            text = str(value) if field == "exit" else value
            return [line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
                    for line in text.splitlines(keepends=True)]
        parts.extend(difflib.unified_diff(lines(before[field]), lines(after[field]),
                                         fromfile=f"baseline/{command_id}/{field}",
                                         tofile=f"candidate/{command_id}/{field}"))
    return "".join(parts)


def approved_fields(expectation, changed, after):
    """An approval covers only the fields it asserts; any other changed field stays unexpected."""
    covered = {"stdout"} if "stdout_contains" in expectation else set()
    covered |= {"exit"} if "exit" in expectation else set()
    return (bool(covered) and set(changed) <= covered
            and ("stdout_contains" not in expectation or expectation["stdout_contains"] in after["stdout"])
            and ("exit" not in expectation or expectation["exit"] == after["exit"]))


def sealed_baseline(out):
    path = out / "baseline.json"
    seal = out / "baseline.sha256"
    if not seal.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != seal.read_text().strip():
        raise ValueError("baseline.json was changed after freeze; freeze a new baseline")
    baseline = json.loads(path.read_text())
    if [r["id"] for r in baseline["results"]] != [c["id"] for c in baseline["fixtures"]["commands"]]:
        raise ValueError("baseline results do not match its fixture commands")
    return baseline


def check(args):
    baseline = sealed_baseline(args.out)
    candidate = revision(args.repo, args.candidate)
    if candidate == baseline["baseline"]:
        raise ValueError("candidate must differ from the frozen baseline commit")
    if git(args.repo, "rev-parse", candidate + "^{tree}") == git(args.repo, "rev-parse", baseline["baseline"] + "^{tree}"):
        raise ValueError("candidate has the same content as the baseline; commit the change to compare")
    manifest = fixtures(Path(baseline["fixtures"]["path"]))
    if manifest["sha256"] != baseline["fixtures"]["sha256"]:
        raise ValueError("fixture file hash changed since freeze")
    commands = manifest["commands"]
    approved = expected_changes({"changes": baseline["expected_changes"]}, commands)
    approval_path = args.out / "expected-approved.json"
    if approval_path.exists():
        approved += expected_changes(json.loads(approval_path.read_text()), commands)
    expectations = {change["id"]: change for change in approved}
    observed = execute(args.repo, candidate, commands)
    results, differences, incomplete, diffs = [], [], [], []
    for before, after in zip(baseline["results"], observed):
        changed = {field: {"baseline": before[field], "candidate": after[field]}
                   for field in ("stdout", "stderr", "exit") if before[field] != after[field]}
        expectation = expectations.get(after["id"])
        if before["incomplete"] or after["incomplete"]:
            status = "incomplete"
            incomplete.append({"id": after["id"], "baseline": before["incomplete"],
                               "candidate": after["incomplete"]})
        elif not changed:
            status = "passed"
        elif expectation is not None and approved_fields(expectation, changed, after):
            status = "passed"
        else:
            status = "unexpected"
        if changed:
            differences.append({"id": after["id"], "status": status, "changes": changed})
            if status != "passed":
                diffs.append(unexpected_diff(after["id"], before, after))
        results.append({**after, "status": status})
    artifact = args.out / f"check-{candidate[:7]}.json"
    write_json(artifact, {"baseline": baseline["baseline"], "candidate": candidate,
                          "fixtures": baseline["fixtures"], "results": results,
                          "approved_changes": approved, "observed_differences": differences,
                          "incomplete_executions": incomplete, "unexpected_diff": "".join(diffs)})
    counts = {status: sum(result["status"] == status for result in results)
              for status in ("passed", "unexpected", "incomplete")}
    print(f"Gate: {counts['passed']} passed, {counts['unexpected']} unexpected, "
          f"{counts['incomplete']} incomplete; {artifact}")
    for result in results:
        if result["status"] != "passed":
            print(f"{result['id']}: {result['status']}")
    if diffs:
        print("".join(diffs), end="")
    return int(bool(counts["unexpected"] or counts["incomplete"]))


def approve(args):
    baseline = sealed_baseline(args.out)
    change = {"id": args.id, "reason": args.reason}
    if args.stdout_contains is not None:
        change["stdout_contains"] = args.stdout_contains
    if args.exit is not None:
        change["exit"] = args.exit
    if len(change) == 2:
        raise ValueError("an approval must assert --stdout-contains and/or --exit")
    expected_changes({"changes": [change]}, baseline["fixtures"]["commands"])
    path = args.out / "expected-approved.json"
    data = json.loads(path.read_text()) if path.exists() else {"changes": []}
    expected_changes(data, baseline["fixtures"]["commands"])
    data["changes"].append(change)
    write_json(path, data)
    print(f"Approved {args.id}: {path}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("freeze", "check", "approve"):
        command = commands.add_parser(name)
        command.add_argument("--out", type=Path, required=True)
        if name != "approve":
            command.add_argument("--repo", type=Path, required=True)
        if name == "freeze":
            command.add_argument("--baseline", required=True)
            command.add_argument("--fixtures", type=Path, required=True)
            command.add_argument("--expected", type=Path, required=True)
        elif name == "check":
            command.add_argument("--candidate", required=True)
        else:
            command.add_argument("--id", required=True)
            command.add_argument("--reason", required=True)
            command.add_argument("--stdout-contains")
            command.add_argument("--exit", type=int)
    args = parser.parse_args(argv)
    try:
        return {"freeze": freeze, "check": check, "approve": approve}[args.command](args)
    except (OSError, ValueError) as error:
        print(f"agent-context-kit gate: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
