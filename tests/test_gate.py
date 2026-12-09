import json
import shlex
import subprocess
import sys

from test_kit import HomeTest, REPO


class GateTests(HomeTest):
    def setUp(self):
        super().setUp()
        self.repo = self.home / "repo"
        self.repo.mkdir()
        self.git("init", "--initial-branch=main")
        self.git("config", "user.name", "Example")
        self.git("config", "user.email", "example@example.invalid")
        self.put("repo/output.txt", "before\n")
        self.put("repo/sub/stable.txt", "stable\n")
        self.git("add", ".")
        self.git("commit", "-m", "Baseline")
        self.baseline = self.git("rev-parse", "HEAD")
        self.put("repo/output.txt", "after\n")
        self.git("commit", "-am", "Candidate")
        self.candidate = self.git("rev-parse", "HEAD")
        # Include both tracked dirt and an untracked file in the unchanged-tree assertion.
        self.put("repo/output.txt", "uncommitted\n")
        self.put("repo/untracked.txt", "keep\n")
        self.fixtures = self.home / "fixtures.json"
        self.expected = self.home / "expected.json"
        self.out = self.home / "out"
        self.configure()

    def git(self, *arguments):
        result = subprocess.run(["git", "-C", str(self.repo), *arguments],
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def configure(self, commands=None, changes=None):
        commands = commands if commands is not None else [
            {"id": "output", "run": "cat output.txt", "timeout": 5},
            {"id": "stable", "run": "cat stable.txt", "cwd": "sub"}]
        self.fixtures.write_text(json.dumps({"commands": commands}))
        self.expected.write_text(json.dumps({"changes": changes or []}))

    def snapshot(self):
        files = {str(path.relative_to(self.repo)): path.read_bytes()
                 for path in self.repo.rglob("*") if path.is_file() and
                 not path.is_relative_to(self.repo / ".git")}
        return (self.git("status", "--porcelain"), self.git("rev-parse", "HEAD"),
                self.git("for-each-ref", "--format=%(refname):%(objectname)", "refs/heads"),
                self.git("worktree", "list", "--porcelain"), files)

    def call(self, command, *arguments):
        before = self.snapshot()
        result = subprocess.run([sys.executable, str(REPO / "bin/agent-context-kit"), "gate", command,
                                 "--out", str(self.out), *map(str, arguments)],
                                cwd=self.home, text=True, capture_output=True, timeout=15)
        self.assertEqual(self.snapshot(), before, result.stderr)
        return result

    def freeze(self):
        return self.call("freeze", "--repo", self.repo, "--baseline", self.baseline,
                         "--fixtures", self.fixtures, "--expected", self.expected)

    def check(self, candidate=None):
        return self.call("check", "--repo", self.repo, "--candidate", candidate or self.candidate)

    def artifact(self):
        return json.loads((self.out / f"check-{self.candidate[:7]}.json").read_text())

    def test_bg1_freeze_manifest_is_immutable(self):
        import hashlib
        self.assertEqual(self.freeze().returncode, 0)
        path = self.out / "baseline.json"
        original = path.read_bytes()
        manifest = json.loads(original)
        self.assertEqual(manifest["baseline"], self.baseline)
        self.assertEqual(manifest["fixtures"]["sha256"], hashlib.sha256(self.fixtures.read_bytes()).hexdigest())
        self.assertEqual(manifest["fixtures"]["commands"], json.loads(self.fixtures.read_text())["commands"])
        self.assertEqual(manifest["results"][0]["stdout"], "before\n")
        self.assertEqual(manifest["results"][1]["stdout"], "stable\n")
        self.assertEqual(manifest["expected_changes"], [])
        self.assertEqual(self.freeze().returncode, 2)
        self.assertEqual(path.read_bytes(), original)

    def test_rq036_same_commit_even_through_an_alias_is_refused(self):
        self.assertEqual(self.freeze().returncode, 0)
        result = self.check("HEAD~1")
        self.assertEqual(result.returncode, 2)
        self.assertIn("candidate must differ", result.stderr)
        self.assertEqual(list(self.out.glob("check-*.json")), [])

    def test_bg2_only_expected_change_passes(self):
        changes = [{"id": "output", "reason": "Approved output", "stdout_contains": "after", "exit": 0}]
        self.configure(changes=changes)
        self.assertEqual(self.freeze().returncode, 0)
        original = (self.out / "baseline.json").read_bytes()
        fixture_bytes = self.fixtures.read_bytes()
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)
        artifact = self.artifact()
        self.assertEqual((artifact["baseline"], artifact["candidate"]), (self.baseline, self.candidate))
        self.assertEqual(artifact["approved_changes"], changes)
        self.assertEqual([record["status"] for record in artifact["results"]], ["passed", "passed"])
        self.assertEqual(artifact["observed_differences"][0]["changes"]["stdout"],
                         {"baseline": "before\n", "candidate": "after\n"})
        self.assertEqual(artifact["unexpected_diff"], "")
        self.assertEqual(artifact["incomplete_executions"], [])
        self.assertEqual((self.out / "baseline.json").read_bytes(), original)
        self.assertEqual(self.fixtures.read_bytes(), fixture_bytes)

    def test_bg3_unexpected_stdout_has_command_id_and_unified_diff(self):
        self.assertEqual(self.freeze().returncode, 0)
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stderr)
        artifact = self.artifact()
        self.assertEqual(artifact["results"][0]["status"], "unexpected")
        for text in (result.stdout, artifact["unexpected_diff"]):
            for fragment in ("baseline/output/stdout", "candidate/output/stdout", "-before", "+after", "@@"):
                self.assertIn(fragment, text)

    def test_bg3_stderr_and_exit_changes_are_in_diff(self):
        self.configure(commands=[{"id": "errors", "run": "cat output.txt >&2; test $(cat output.txt) = before"}])
        self.assertEqual(self.freeze().returncode, 0)
        self.assertEqual(self.check().returncode, 1)
        diff = self.artifact()["unexpected_diff"]
        self.assertIn("errors/stderr", diff)
        self.assertIn("errors/exit", diff)
        self.assertIn("-0", diff)
        self.assertIn("+1", diff)

    def test_expected_assertions_must_both_hold(self):
        for assertion in ({"stdout_contains": "missing", "exit": 0}, {"stdout_contains": "after", "exit": 1}):
            with self.subTest(assertion=assertion):
                # Use a separate output directory for each immutable baseline.
                self.out = self.home / f"out-{assertion['exit']}"
                self.configure(changes=[{"id": "output", "reason": "Approved", **assertion}])
                self.assertEqual(self.freeze().returncode, 0)
                self.assertEqual(self.check().returncode, 1)

    def test_bg4_timeout_is_incomplete_never_passed(self):
        sleep = shlex.join([sys.executable, "-c", "import time; print('started', flush=True); time.sleep(5)"])
        command = f"if test $(cat output.txt) = after; then exec {sleep}; else cat output.txt; fi"
        self.configure(commands=[{"id": "slow", "run": command, "timeout": 0.2}],
                       changes=[{"id": "slow", "reason": "Must not excuse a timeout"}])
        self.assertEqual(self.freeze().returncode, 0)
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("0 passed", result.stdout)
        self.assertIn("slow: incomplete", result.stdout)
        artifact = self.artifact()
        self.assertEqual(artifact["results"][0]["status"], "incomplete")
        self.assertEqual(artifact["results"][0]["incomplete"], "timeout")
        self.assertEqual(artifact["incomplete_executions"][0]["id"], "slow")

    def test_bg4_killed_fixture_is_incomplete(self):
        self.configure(commands=[{"id": "killed", "run":
                                  "if test $(cat output.txt) = after; then kill -TERM $$; else cat output.txt; fi"}],
                       changes=[{"id": "killed", "reason": "Does not approve incomplete work"}])
        self.assertEqual(self.freeze().returncode, 0)
        self.assertEqual(self.check().returncode, 1)
        self.assertEqual(self.artifact()["results"][0]["incomplete"], "killed")
        self.assertEqual(self.artifact()["results"][0]["status"], "incomplete")

    def test_incomplete_baseline_never_becomes_a_pass(self):
        self.configure(commands=[{"id": "missing", "run": "true", "cwd": "missing"}])
        self.assertEqual(self.freeze().returncode, 1)
        self.assertEqual(self.check().returncode, 1)
        self.assertEqual(self.artifact()["results"][0]["status"], "incomplete")

    def test_bg5_approve_appends_without_rewriting_baseline_then_check_passes(self):
        self.assertEqual(self.freeze().returncode, 0)
        original = (self.out / "baseline.json").read_bytes()
        self.assertEqual(self.check().returncode, 1)
        for command_id, contains in (("output", "after"), ("stable", "stable")):
            result = self.call("approve", "--id", command_id, "--reason", "Approved new behavior",
                               "--stdout-contains", contains, "--exit", "0")
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.out / "baseline.json").read_bytes(), original)
        changes = json.loads((self.out / "expected-approved.json").read_text())["changes"]
        self.assertEqual([change["id"] for change in changes], ["output", "stable"])
        self.assertEqual(self.check().returncode, 0)
        self.assertEqual(self.artifact()["approved_changes"], changes)

    def test_changed_fixture_hash_is_refused(self):
        self.assertEqual(self.freeze().returncode, 0)
        self.fixtures.write_text(self.fixtures.read_text() + "\n")
        result = self.check()
        self.assertEqual(result.returncode, 2)
        self.assertIn("hash changed", result.stderr)
        self.assertEqual(list(self.out.glob("check-*.json")), [])

    def test_invalid_fixtures_and_expected_changes_refused_before_worktrees(self):
        for commands in ([{"id": "x", "run": "true", "cwd": "../"}],
                         [{"id": "x", "run": "true", "timeout": 0}],
                         [{"id": "x", "run": "true"}, {"id": "x", "run": "false"}]):
            self.configure(commands=commands)
            self.assertEqual(self.freeze().returncode, 2)
            self.assertFalse(self.out.exists())
        self.configure(changes=[{"id": "unknown", "reason": "Invalid"}])
        self.assertEqual(self.freeze().returncode, 2)

    def test_unknown_approval_id_is_refused(self):
        self.assertEqual(self.freeze().returncode, 0)
        self.assertEqual(self.call("approve", "--id", "unknown", "--reason", "Invalid").returncode, 2)
        self.assertFalse((self.out / "expected-approved.json").exists())

    def test_fixture_writes_are_discarded_on_cleanup(self):
        self.configure(commands=[{"id": "write", "run": "printf generated > generated.txt; cat sub/stable.txt"}])
        self.assertEqual(self.freeze().returncode, 0)
        self.assertEqual(self.check().returncode, 0)
        self.assertFalse((self.repo / "generated.txt").exists())


class GateReviewRegressions(GateTests):
    """Each case was a false pass found in independent review."""

    def test_reason_only_approval_is_refused(self):
        self.assertEqual(self.freeze().returncode, 0)
        result = self.call("approve", "--id", "output", "--reason", "wording")
        self.assertEqual(result.returncode, 2)

    def test_exit_change_is_unexpected_under_stdout_only_approval(self):
        self.configure(commands=[{"id": "output", "run": "cat output.txt; grep -q after output.txt && exit 5; exit 0"}])
        self.assertEqual(self.freeze().returncode, 0)
        self.call("approve", "--id", "output", "--reason", "wording", "--stdout-contains", "after")
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("output: unexpected", result.stdout)

    def test_empty_commit_candidate_is_refused(self):
        self.assertEqual(self.freeze().returncode, 0)
        self.git("stash", "-u")
        self.git("checkout", "--detach", self.baseline)
        self.git("commit", "--allow-empty", "-m", "Empty")
        empty = self.git("rev-parse", "HEAD")
        self.git("checkout", "main")
        self.git("stash", "pop")
        result = self.call("check", "--repo", self.repo, "--candidate", empty)
        self.assertEqual(result.returncode, 2)
        self.assertIn("same content", result.stderr)

    def test_edited_baseline_is_refused(self):
        self.assertEqual(self.freeze().returncode, 0)
        path = self.out / "baseline.json"
        path.chmod(0o644)
        data = json.loads(path.read_text())
        data["results"][0]["stdout"] = "after\n"
        path.write_text(json.dumps(data))
        result = self.check()
        self.assertEqual(result.returncode, 2)
        self.assertIn("changed after freeze", result.stderr)

    def test_fixture_file_commands_run_not_the_baseline_copy(self):
        self.assertEqual(self.freeze().returncode, 0)
        self.assertEqual(json.loads((self.out / "baseline.json").read_text())["fixtures"]["path"], str(self.fixtures.resolve()))
        self.assertEqual(self.check().returncode, 1)
