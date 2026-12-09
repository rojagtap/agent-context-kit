import io
import json
import subprocess
import sys
import time
from unittest.mock import patch

from test_kit import HomeTest, HookTests
from kit.adapters import Claude
from kit.features import FEATURES
from kit.hooks import marked


class TunableTests(HomeTest):
    def config(self, feature, provider):
        return self.home / ".local/share/agent-context-kit/hooks" / feature / provider / "config.json"

    def invoke(self, provider="claude", event="turn_end", session="session", tokens=11):
        config = self.config("context-checkpoint", provider)
        transcript = self.put("usage.jsonl", json.dumps({"type": "assistant", "message": {
            "usage": {"input_tokens": tokens}}}) + "\n")
        payload = {"session_id": session, "cwd": str(self.home), "token_usage": {"input_tokens": tokens},
                   "transcript_path": str(transcript)}
        result = subprocess.run([sys.executable, str(config.with_name("wrapper.py")), str(config), event],
                                input=json.dumps(payload), text=True, capture_output=True, timeout=7)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        return json.loads(result.stdout) if result.stdout else None

    def test_threshold_profile_reapply_changes_installed_hook_behavior(self):
        profile_path = self.put("profile.toml", '''
[providers.claude]
binary = "fake-claude"
[providers.codex]
binary = "fake-codex"
[features.context-checkpoint]
enabled = true
threshold_tokens = 10
''')
        self.binary("fake-claude")
        self.binary("fake-codex")
        from kit.runner import load_profile
        self.assertStatuses(self.run_profile(load_profile(profile_path, self.home)), ["applied", "applied"])
        for provider in ("claude", "codex"):
            self.assertEqual(self.invoke(provider)["decision"], "block")
        profile_path.write_text(profile_path.read_text().replace("threshold_tokens = 10", "threshold_tokens = 20"))
        profile = load_profile(profile_path, self.home)
        second = self.run_profile(profile)
        self.assertStatuses(second, ["applied", "applied"])
        self.assertEqual(second.planner.count, 2)  # Only the two config files change.
        for provider in ("claude", "codex"):
            # Use an unclaimed session so the block limit cannot hide a stale threshold.
            self.assertIsNone(self.invoke(provider, session="below-new"))
            # A fresh reason above the new threshold still blocks.
            self.assertEqual(self.invoke(provider, session="above", tokens=21)["decision"], "block")
        self.assertEqual(self.run_profile(profile).planner.count, 0)

    def test_default_generated_configs_keep_original_bytes_and_second_apply_is_empty(self):
        profile = self.profile("context-checkpoint", "tool-nudge")
        self.run_profile(profile)
        snapshots = {}
        for feature in ("context-checkpoint", "tool-nudge"):
            for provider in ("claude", "codex"):
                config = self.config(feature, provider)
                share = config.parent
                options = {"threshold_tokens": 300000, "reserve_tokens": 0, "timeout_seconds": 5,
                           **profile["features"][feature], "bin_dir": str(self.bin),
                           "context_usage_dir": str(share / "usage"), "block_dir": str(share / "blocks"),
                           "session_dir": str(share / "sessions")}
                expected = json.dumps({"feature": feature, "provider": provider, "options": options}, indent=2) + "\n"
                self.assertEqual(config.read_bytes(), expected.encode())
                snapshots[config] = config.read_bytes()
        backups = list((self.home / ".local/state/agent-context-kit/backups").rglob("*"))
        second = self.run_profile(profile)
        self.assertEqual((second.planner.count, second.planner.diffs), (0, []))
        self.assertEqual({path: path.read_bytes() for path in snapshots}, snapshots)
        self.assertEqual(list((self.home / ".local/state/agent-context-kit/backups").rglob("*")), backups)

    def test_checkpoint_settings_reapply_and_preserve_existing_claims(self):
        profile = self.profile("context-checkpoint", providers=("claude",))
        self.run_profile(profile)
        self.assertTrue(self.invoke())
        self.assertIsNone(self.invoke())
        options = profile["features"]["context-checkpoint"]
        options["block_limit"] = 2
        self.run_profile(profile)
        self.assertTrue(self.invoke())  # Existing first claim counts toward the new limit.
        self.assertIsNone(self.invoke())
        options.update(progress_dir="handoffs", required_sections=["Summary"], checkpoint_prefix="Checkpoint: ",
                       compaction_prefix="Compact: ", write_message="Create {path}", refresh_message="Update {path}",
                       growth_refresh_message="Update {path}: {growth} tokens", missing_sections_prefix="Missing: ",
                       missing_session_message="No session")
        self.run_profile(profile)
        path = self.home / "handoffs/custom.md"
        self.assertEqual(self.invoke(session="custom")["reason"], f"Checkpoint: Create {path}")
        self.put("handoffs/custom.md", "# Summary\n\n")
        self.assertEqual(self.invoke(session="custom")["reason"], "Checkpoint: Missing: Summary")
        self.put("handoffs/custom.md", "# Summary\nComplete\n")
        self.assertIsNone(self.invoke(session="custom"))
        self.assertEqual(self.invoke(session="custom", tokens=50011)["reason"], f"Checkpoint: Update {path}: 50000 tokens")
        import os
        os.utime(path, (time.time() - 1000, time.time() - 1000))
        self.assertEqual(self.invoke(event="pre_compact", session="custom")["reason"], f"Compact: Update {path}")
        self.assertEqual(self.invoke(session="../unsafe")["reason"], "Checkpoint: No session")
        self.assertStatuses(self.run_profile(profile, "verify"), ["applied"])
        self.assertEqual(self.run_profile(profile).planner.count, 0)

    def test_tool_nudge_word_limit_changes_installed_hook(self):
        profile = self.profile("tool-nudge", providers=("claude",))
        directory = self.home / "target"
        self.put("target/project.marker", "")
        command = "grep " + " ".join(["word"] * 39) + " " + str(directory / "file")
        self.put("target/file", "Symbol")
        self.assertFalse(marked(self.home, command, "project.marker"))
        self.assertTrue(marked(self.home, command, "project.marker", 41))
        def invoke():
            config = self.config("tool-nudge", "claude")
            return subprocess.run([sys.executable, str(config.with_name("wrapper.py")), str(config), "pre_tool"],
                                  input=json.dumps({"cwd": str(self.home), "tool_name": "Bash",
                                                    "tool_input": {"command": command}}),
                                  text=True, capture_output=True, timeout=7)
        self.run_profile(profile)
        self.assertEqual(invoke().stdout, "")
        profile["features"]["tool-nudge"]["command_word_limit"] = 41
        self.run_profile(profile)
        result = invoke()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertIn("Navigate symbols.", result.stdout)

    def test_new_settings_reject_invalid_types_and_ranges(self):
        checkpoint = FEATURES["context-checkpoint"]
        for name, values in {
                "block_limit": [True, 0, -1, 1.5, "2"],
                "progress_dir": [True, "", ".", "../outside", "/absolute"],
                "required_sections": ["Goal", [], [""], [True], ["two\nlines"]],
                "checkpoint_prefix": [False, 1], "compaction_prefix": [False],
                "missing_sections_prefix": [None], "missing_session_message": ["", 1],
                "write_message": ["", "{unknown}", "{", "{path:bad}"], "refresh_message": [True, "{growth}"],
                "growth_refresh_message": ["{unknown}"],
                "cleanup_timeout_seconds": [False, 0, -1, "1", float("inf"), float("nan")],
                "verification_grace_seconds": [False, 0, "2", float("inf")],
        }.items():
            for value in values:
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    checkpoint.validate({name: value})
        for value in (True, 0, -1, "40", 1.5):
            with self.subTest(word_limit=value), self.assertRaises(ValueError):
                FEATURES["tool-nudge"].validate({"command_word_limit": value})
        for name in ("cleanup_timeout_seconds", "verification_grace_seconds"):
            with self.assertRaises(ValueError):
                FEATURES["tool-nudge"].validate({name: 0})

    def test_probe_and_detection_timeouts_are_used_and_validated(self):
        with patch("urllib.request.urlopen", return_value=io.BytesIO(b'{"native_support":false}')) as request:
            self.assertTrue(FEATURES["mcp-default-off"].needed(Claude(self.home), {
                "probe_endpoint": "https://example.invalid/probe", "probe_timeout_seconds": 8}))
            self.assertEqual(request.call_args.kwargs["timeout"], 8)
        self.binary("fake-provider")
        adapter = Claude(self.home, options={"binary": "fake-provider", "detection_timeout_seconds": 9})
        with patch("kit.adapters.base.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "1.0")) as run:
            self.assertTrue(adapter.detect()["installed"])
            self.assertEqual(run.call_args.kwargs["timeout"], 9)
        for value in (False, 0, -1, "5", float("inf"), float("nan")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                FEATURES["mcp-default-off"].needed(adapter, {"probe_endpoint": "https://example.invalid/probe",
                                                          "probe_timeout_seconds": value})
            with self.subTest(value=value), self.assertRaises(ValueError):
                Claude(self.home, options={"detection_timeout_seconds": value}).detect()

    def test_hook_cleanup_and_verification_waits_use_profile_values(self):
        from kit import hook_wrapper
        config = self.put("wrapper/config.json", json.dumps({"feature": "context-checkpoint",
                         "options": {"timeout_seconds": 6, "cleanup_timeout_seconds": 3}}))
        with patch.object(sys, "argv", ["wrapper.py", str(config), "turn_end"]), \
                patch("kit.hook_wrapper.subprocess.Popen") as spawn, patch("kit.hook_wrapper.os.killpg"):
            spawn.return_value.communicate.side_effect = subprocess.TimeoutExpired("hook", 6)
            self.assertEqual(hook_wrapper.main(), 0)
            spawn.return_value.communicate.assert_called_once_with(timeout=6)
            spawn.return_value.wait.assert_called_once_with(timeout=3)
        profile = self.profile("context-checkpoint", providers=("claude",))
        profile["features"]["context-checkpoint"].update(timeout_seconds=6, verification_grace_seconds=4)
        self.run_profile(profile)
        real_run = subprocess.run
        timeouts = []
        def capture(*args, **kwargs):
            if "wrapper.py" in args[0][1]:
                timeouts.append(kwargs["timeout"])
            return real_run(*args, **kwargs)
        with patch("kit.features.base.subprocess.run", side_effect=capture):
            self.assertStatuses(self.run_profile(profile, "verify"), ["applied"])
        self.assertEqual(timeouts, [10])


class CheckpointEdgeValues(HookTests):
    """Boundary values for the checkpoint numbers, through the real hook script."""

    def block(self, tokens, options, session="edge"):
        # The Codex shape carries the size as-is, so small sizes need no transcript arithmetic.
        payload = {**self.payload("codex", tokens), "session_id": session}
        return bool(self.invoke("codex", payload=payload, options={"freshness_seconds": 60, **options}).stdout)

    def test_threshold_and_reserve_boundaries(self):
        cases = [  # (threshold, reserve, size, fires)
            (100, 0, 100, True), (100, 0, 99, False),
            (100, 99, 1, True), (100, 99, 0, False),
            (100, 30, 70, True), (100, 30, 69, False),
            (10 ** 9, 0, 10 ** 12, True), (10 ** 9, 0, 10 ** 9 - 1, False)]
        for index, (threshold, reserve, size, fires) in enumerate(cases):
            with self.subTest(threshold=threshold, reserve=reserve, size=size):
                options = {"threshold_tokens": threshold, "reserve_tokens": reserve}
                self.assertEqual(self.block(size, options, f"edge-{index}"), fires)

    def test_growth_boundary_and_shrink_keeps_the_write_baseline(self):
        self.put("progress/grow.md", "# Goal\nX\n# Findings/Decisions\nX\n# Open questions\nNone\n# Next step\nX\n")
        options = {"threshold_tokens": 10, "refresh_growth_tokens": 500}
        steps = [(1000, False), (1499, False), (1500, True)]
        for size, fires in steps:
            with self.subTest(size=size):
                self.assertEqual(self.block(size, options, "grow"), fires)
        self.put("progress/shrink.md", "# Goal\nX\n# Findings/Decisions\nX\n# Open questions\nNone\n# Next step\nX\n")
        # Growth is measured from the size at the last handoff write, even after a shrink.
        for size, fires in [(4000, False), (2000, False), (2500, False), (4499, False), (4500, True)]:
            with self.subTest(shrink=size):
                self.assertEqual(self.block(size, options, "shrink"), fires)

    def test_every_numeric_setting_rejects_bad_values(self):
        feature = FEATURES["context-checkpoint"]
        positive = ("threshold_tokens", "refresh_growth_tokens", "freshness_seconds",
                    "usage_freshness_seconds", "block_limit")
        for name in positive:
            for bad in (0, -1, 1.5, True, "10"):
                with self.subTest(setting=name, value=bad):
                    with self.assertRaises(ValueError):
                        feature.validate({name: bad})
        for bad in (-1, 1.5, True, "10", 300000):
            with self.subTest(setting="reserve_tokens", value=bad):
                with self.assertRaises(ValueError):
                    feature.validate({"reserve_tokens": bad})
        for bad in (0, -1, True, "5"):
            with self.subTest(setting="timeout_seconds", value=bad):
                with self.assertRaises(ValueError):
                    feature.validate({"timeout_seconds": bad})
        feature.validate({"threshold_tokens": 100, "reserve_tokens": 99})
