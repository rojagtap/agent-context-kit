import importlib
import contextlib
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

from test_kit import HomeTest, REPO
from kit.adapters import ADAPTERS, Claude, Codex
from kit.core import Planner, read_text
from kit.features import FEATURES
from kit.model import Change
from kit.registry import discover
from kit.runner import Runner
from kit.cli import main
from kit.runner import load_profile

from kit.hooks import context_size


class RecoveryTests(HomeTest):
    def test_first_original_survives_repeated_updates(self):
        for fmt, text, key in [("json", '{ "value": "X", "keep": 7 }\n', ("value",)),
                               ("toml", '# preserved\nvalue = "X"\n', ("value",)),
                               ("file", "X", "file")]:
            with self.subTest(fmt=fmt):
                path = self.put("original." + fmt, text)
                for value in ("v1", "v2"):
                    Planner(self.home, False).apply("test", "generic", Change(path, fmt, key, value))
                Planner(self.home, False).remove("test")
                self.assertEqual(path.read_bytes(), text.encode())

    def test_write_failure_recovers_before_target_write(self):
        path = self.put("config.json", '{"value":"X"}')
        planner = Planner(self.home, False)
        with patch.object(planner, "_write", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                planner.apply("test", "generic", Change(path, "json", ("value",), "v1"))
        self.assertEqual(json.loads(read_text(path))["value"], "X")
        self.assertEqual(len(json.loads(read_text(planner.path))["pending"]), 1)
        recovered = Planner(self.home, False)
        self.assertEqual(json.loads(read_text(path))["value"], "v1")
        self.assertEqual(recovered.state["pending"], [])
        recovered.remove("test")
        self.assertEqual(json.loads(read_text(path))["value"], "X")

    def test_crash_after_target_write_recovers_original(self):
        path = self.put("config.json", '{"value":"X"}')
        for value in ("v1", "v2"):
            planner = Planner(self.home, False)
            with patch.object(planner, "_finish", side_effect=RuntimeError("crash")):
                with self.assertRaises(RuntimeError):
                    planner.apply("test", "generic", Change(path, "json", ("value",), value))
            self.assertEqual(json.loads(read_text(path))["value"], value)
        recovered = Planner(self.home, False)
        self.assertEqual(recovered.state["changes"][0]["previous_value"], "X")
        recovered.remove("test")
        self.assertEqual(json.loads(read_text(path))["value"], "X")

    def test_intent_save_failure_never_writes_target(self):
        path = self.put("config.json", '{"value":"X"}')
        planner = Planner(self.home, False)
        with patch.object(planner, "save", side_effect=OSError("state unavailable")):
            with self.assertRaises(OSError):
                planner.apply("test", "generic", Change(path, "json", ("value",), "v1"))
        self.assertEqual(json.loads(read_text(path))["value"], "X")

    def test_completion_save_failure_is_recoverable(self):
        path = self.put("config.json", '{"value":"X"}')
        planner = Planner(self.home, False)
        original_save = planner.save
        calls = []
        def fail_second_save():
            calls.append(True)
            if len(calls) == 2:
                raise OSError("state interrupted")
            original_save()
        with patch.object(planner, "save", side_effect=fail_second_save):
            with self.assertRaises(OSError):
                planner.apply("test", "generic", Change(path, "json", ("value",), "v1"))
        recovered = Planner(self.home, False)
        self.assertEqual(len(recovered.state["changes"]), 1)
        recovered.remove("test")
        self.assertEqual(json.loads(read_text(path))["value"], "X")

    def test_remove_recovers_at_both_boundaries(self):
        for method in ("_write", "_finish"):
            with self.subTest(method=method):
                path = self.put("config.json", '{"value":"X"}')
                planner = Planner(self.home, False)
                planner.apply("test", "generic", Change(path, "json", ("value",), "v1"))
                with patch.object(planner, method, side_effect=OSError("interrupted")):
                    self.assertEqual(planner.remove("test"), {"generic": "error"})
                recovered = Planner(self.home, False)
                self.assertEqual(recovered.state["changes"], [])
                self.assertEqual(recovered.state["pending"], [])
                self.assertEqual(json.loads(read_text(path))["value"], "X")

    def test_recovery_plan_is_read_only(self):
        path = self.put("config.json", '{"value":"X"}')
        planner = Planner(self.home, False)
        with patch.object(planner, "_write", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                planner.apply("test", "generic", Change(path, "json", ("value",), "v1"))
        original = planner.path.read_bytes()
        dry = Planner(self.home)
        self.assertTrue(dry.recovery)
        self.assertEqual(json.loads(read_text(path))["value"], "X")
        self.assertEqual(planner.path.read_bytes(), original)
        self.assertTrue(dry.diffs)

    def test_recovery_preserves_conflicting_edits(self):
        path = self.put("config.json", '{"value":"X"}')
        planner = Planner(self.home, False)
        with patch.object(planner, "_finish", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                planner.apply("test", "generic", Change(path, "json", ("value",), "v1"))
        path.write_text('{"value":"user"}')
        recovered = Planner(self.home, False)
        self.assertIn("drifted", recovered.recovery[0])
        self.assertEqual(recovered.inspect(Change(path, "json", ("value",), "v2")), "drifted")
        self.assertEqual(json.loads(read_text(path))["value"], "user")
        self.assertEqual(len(recovered.state["pending"]), 1)


class RegistryTests(HomeTest):
    def test_provider_and_feature_discovery_needs_no_core_edit(self):
        for package, registry, base, body in [
                ("kit.adapters", ADAPTERS, "Adapter", "pass"),
                ("kit.features", FEATURES, "Feature", "order = 99")]:
            with self.subTest(package=package):
                folder = self.home / package.replace(".", "_")
                folder.mkdir()
                (folder / "extension.py").write_text(
                    f"from {package} import register, {base}\n"
                    f"@register\nclass Extension({base}):\n    name = 'extension'\n    {body}\n")
                module = importlib.import_module(package)
                with patch.object(module, "__path__", [str(folder)]), patch.dict(registry):
                    discover(package, module.__path__)
                    self.assertIn("extension", registry)
                sys.modules.pop(package + ".extension", None)


class PolicyTests(HomeTest):
    def test_profile_omission_plans_then_restores(self):
        profile = self.profile("instruction-files", providers=("claude",))
        path = self.put(".claude/CLAUDE.md", "original\n")
        self.run_profile(profile)
        profile["features"] = {}
        plan = self.run_profile(profile, "plan")
        self.assertGreater(plan.planner.count, 0)
        self.assertIn("Keep it short.", read_text(path))
        self.run_profile(profile)
        self.assertEqual(read_text(path), "original\n")
        self.assertEqual(Planner(self.home).state["changes"], [])

    def test_profile_omission_respects_drift_and_force(self):
        profile = self.profile("instruction-files", providers=("claude",))
        self.run_profile(profile)
        path = self.home / ".claude/CLAUDE.md"
        path.write_text(read_text(path).replace("Keep it short.", "user"))
        profile["features"] = {}
        self.assertStatuses(self.run_profile(profile), ["drifted"])
        self.assertIn("user", read_text(path))
        self.run_profile(profile, force=True)
        self.assertFalse(path.exists())

    def test_provider_retirement_restores_only_its_keys(self):
        profile = self.profile("instruction-files")
        self.run_profile(profile)
        profile["providers"]["claude"]["enabled"] = False
        self.run_profile(profile)
        self.assertFalse((self.home / ".claude/CLAUDE.md").exists())
        self.assertTrue((self.home / ".codex/AGENTS.md").exists())

    def test_capabilities_report_honest_native_scope_and_visibility(self):
        report = {r["provider"]: r for r in Runner(self.home, self.profile()).doctor()}
        self.assertTrue(report["claude"]["mcp_native_subagent_scope"])
        self.assertFalse(report["codex"]["mcp_native_subagent_scope"])
        self.assertIn("name_only", report["claude"]["skill_visibility_states"])
        self.assertNotIn("name_only", report["codex"]["skill_visibility_states"])
        self.assertFalse(report["codex"]["auto_compact_ceiling"])

    def test_launcher_specification_extends_without_provider_branch(self):
        from kit.launcher import argv
        command = argv({"provider": "extension", "binary": "example", "servers": {"a": {}},
                        "argv": ["start"], "server_args": ["--server", "{name}:{enabled}"]}, ["a"], ["task"])
        self.assertEqual(command, ["example", "start", "--server", "a:true", "task"])
        with self.assertRaises(ValueError):
            argv({"provider": "extension", "binary": "example", "servers": {"{enabled}": {}},
                  "server_args": ["{name}:{enabled}"]}, ["{enabled}"], [])

    def test_inventory_reports_requested_missing_names_as_warnings(self):
        profile = self.profile("skill-visibility", providers=("codex",))
        profile["features"]["skill-visibility"]["user"] = {"missing": "off"}
        report = Runner(self.home, profile).inventory()[0]
        self.assertIn("missing", report["warnings"][0])
        self.assertFalse((self.home / ".local/state").exists())

    def test_mixed_inventory_and_scope_precedence(self):
        for path in [".agents/skills/local/SKILL.md", "project/.agents/skills/local/SKILL.md",
                     ".codex/plugins/cache/sample/skills/plugin/SKILL.md", ".codex/skills/.system/builtin/SKILL.md"]:
            self.put(path, "# example\n")
        adapter = Codex(self.home, self.home / "project")
        inventory = adapter.skill_inventory()
        self.assertEqual({s["scope"] for s in inventory}, {"user", "project", "plugin", "bundled"})
        self.assertEqual(adapter.find_skill("local", "project"), self.home / "project/.agents/skills/local")
        self.assertEqual(adapter.find_skill("builtin", "user"), self.home / ".codex/skills/.system/builtin")

    def test_missing_skill_warns_and_present_skill_applies(self):
        profile = self.profile("skill-visibility", providers=("codex",))
        self.put(".agents/skills/present/SKILL.md", "# example\n")
        profile["features"]["skill-visibility"]["user"] = {"missing": "off", "present": "name_only"}
        runner = self.run_profile(profile)
        self.assertStatuses(runner, ["pending"])
        warnings = next(r["warnings"] for r in runner.results if r["feature"] == "skill-visibility")
        self.assertTrue(any("missing" in w for w in warnings))
        self.assertTrue(any("unsupported" in w and "user_only" in w for w in warnings))
        self.assertIn("allow_implicit_invocation: false", read_text(self.home / ".agents/skills/present/agents/openai.yaml"))

    def test_claude_inventory_named_skill_and_missing_warning(self):
        self.put(".claude/skills/folder/SKILL.md", "---\nname: visible-name\n---\n# example\n")
        adapter = Claude(self.home)
        self.assertEqual(adapter.skill_inventory()[0]["name"], "visible-name")
        adapter.set_skill_visibility({"absent": "off"})
        self.assertTrue(adapter.missing_skills)
        self.assertIn("absent", adapter.warnings[0])


class CheckpointTests(HomeTest):
    def invoke(self, provider="codex", event="turn_end", payload=None, options=None):
        config = self.put("checkpoint/config.json", json.dumps({"feature": "context-checkpoint", "provider": provider,
                          "options": {"threshold_tokens": 100, "reserve_tokens": 10, "block_dir": str(self.home / "blocks" / provider),
                                      **(options or {})}}))
        self.put("checkpoint/hook.py", (REPO / "kit/hooks.py").read_text())
        return subprocess.run([sys.executable, str(REPO / "kit/hook_wrapper.py"), str(config), event],
                              input=json.dumps({"session_id": "session", "cwd": str(self.home), **(payload or {})}),
                              text=True, capture_output=True, timeout=7)

    def test_latest_usage_beats_cumulative_and_ignores_output(self):
        payload = {"token_usage": {"input_tokens": 900000},
                   "info": {"total_token_usage": {"input_tokens": 800000},
                            "last_token_usage": {"input_tokens": 89, "output_tokens": 700000}}}
        self.assertEqual(context_size("codex", payload), 89)
        self.assertEqual(self.invoke(payload=payload).stdout, "")
        self.assertIsNone(context_size("codex", {"info": {"total_token_usage": {"input_tokens": 800000}}}))

    def test_reserve_boundary(self):
        self.assertEqual(self.invoke(payload={"token_usage": {"input_tokens": 89}}).stdout, "")
        self.assertEqual(json.loads(self.invoke(payload={"token_usage": {"input_tokens": 90}}).stdout)["decision"], "block")

    def test_unknown_usage_never_blocks_turn_but_requires_precompact_handoff(self):
        self.assertEqual(self.invoke().stdout, "")
        self.assertFalse(json.loads(self.invoke(event="pre_compact").stdout)["continue"])

    def test_stale_transcript_is_unknown(self):
        transcript = self.put("stale.jsonl", json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 999999}}}) + "\n")
        os.utime(transcript, (time.time() - 1000, time.time() - 1000))
        self.assertEqual(self.invoke("claude", payload={"transcript_path": str(transcript)}).stdout, "")
        self.assertEqual(json.loads(self.invoke("claude", "pre_compact", {"transcript_path": str(transcript)}).stdout)["decision"], "block")

    def test_stale_cached_usage_is_unknown(self):
        self.put("usage/session.json", json.dumps({"usage": {"input_tokens": 200}, "observed_at": time.time() - 1000}))
        options = {"context_usage_dir": str(self.home / "usage")}
        self.assertEqual(self.invoke(options=options).stdout, "")
        self.assertFalse(json.loads(self.invoke(event="pre_compact", options=options).stdout)["continue"])

    def test_new_unknown_model_request_invalidates_cached_usage(self):
        options = {"context_usage_dir": str(self.home / "usage")}
        self.invoke(event="model_usage", payload={"info": {"last_token_usage": {"input_tokens": 200}}}, options=options)
        self.invoke(event="model_usage", payload={"info": {"total_token_usage": {"input_tokens": 999999}}}, options=options)
        self.assertEqual(self.invoke(options=options).stdout, "")

    def test_new_claude_request_without_usage_does_not_reuse_older_usage(self):
        transcript = self.put("new.jsonl", '\n'.join(json.dumps(v) for v in [
            {"type": "assistant", "message": {"usage": {"input_tokens": 999999}}},
            {"type": "assistant", "message": {"content": []}}]) + "\n")
        self.assertEqual(self.invoke("claude", payload={"transcript_path": str(transcript)}).stdout, "")

    def test_native_children_excluded_from_stop_and_compaction(self):
        cases = [("claude", {"hook_event_name": "SubagentStop"}),
                 ("codex", {"parent_session_id": "parent"}),
                 ("codex", {"parent_thread_id": "parent"}), ("codex", {"parent_id": "parent"})]
        for provider, child in cases:
            for event in ("turn_end", "pre_compact"):
                with self.subTest(provider=provider, child=child, event=event):
                    self.assertEqual(self.invoke(provider, event, {"token_usage": {"input_tokens": 200}, **child}).stdout, "")
        self.assertFalse((self.home / "blocks").exists())

    def test_each_reason_blocks_once_without_vendor_retry_flag(self):
        for provider in ("claude", "codex"):
            for event in ("turn_end", "pre_compact"):
                payload = {"token_usage": {"input_tokens": 200}}
                if provider == "claude":
                    payload["transcript_path"] = str(self.put("large.jsonl", '{"type":"assistant","message":{"usage":{"input_tokens":200}}}\n'))
                first = self.invoke(provider, event, payload)
                self.assertTrue(first.stdout)
                self.assertEqual(self.invoke(provider, event, payload).stdout, "")
                self.assertTrue(self.invoke(provider, event, {**payload, "session_id": "other"}).stdout)

    def test_concurrent_stop_blocks_only_once(self):
        config = self.put("checkpoint/config.json", json.dumps({"feature": "context-checkpoint", "provider": "codex",
                          "options": {"threshold_tokens": 100, "block_dir": str(self.home / "blocks")}}))
        self.put("checkpoint/hook.py", (REPO / "kit/hooks.py").read_text())
        processes = [subprocess.Popen([sys.executable, str(REPO / "kit/hook_wrapper.py"), str(config), "turn_end"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(4)]
        results = [p.communicate(json.dumps({"session_id": "session", "cwd": str(self.home), "token_usage": {"input_tokens": 200}}), timeout=7) for p in processes]
        self.assertEqual(sum(bool(out) for out, err in results), 1)

    def test_handoff_location_defaults_to_progress_and_accepts_relative_setting(self):
        self.put("elsewhere/session.md", "# Goal\nX\n# Findings/Decisions\nX\n# Open questions\nNone\n# Next step\nX\n")
        result = self.invoke(event="pre_compact")
        self.assertIn(str(self.home / "progress/session.md"), json.loads(result.stdout)["stopReason"])
        self.assertEqual(self.invoke(event="pre_compact", options={"progress_dir": "elsewhere"}).stdout, "")

    def test_default_threshold_and_unsupported_ceiling(self):
        profile = self.profile("context-checkpoint", providers=("codex",))
        profile["features"]["context-checkpoint"] = {"enabled": True}
        runner = self.run_profile(profile)
        self.assertStatuses(runner, ["applied"])
        config = json.loads(read_text(self.home / ".local/share/agent-context-kit/hooks/context-checkpoint/codex/config.json"))
        self.assertEqual(config["options"]["threshold_tokens"], 300000)
        self.assertTrue(any("ceiling unsupported" in w for r in runner.results for w in r.get("warnings", [])))
        self.assertStatuses(self.run_profile(profile, "verify"), ["applied"])

    def test_optional_ceiling_only_calls_a_capable_adapter(self):
        adapter = Codex(self.home)
        feature = FEATURES["context-checkpoint"]
        options = {"auto_compact_ceiling_tokens": 400000}
        with patch.object(adapter, "set_auto_compact_ceiling", return_value=[]) as configure:
            feature.changes(adapter, options)
            configure.assert_not_called()
            with patch.object(adapter, "capabilities", return_value={"auto_compact_ceiling"}):
                feature.changes(adapter, options)
                configure.assert_called_once_with(400000)

    def test_invalid_request_usage_is_unknown(self):
        for usage in ({"input_tokens": -1}, {"input_tokens": "bad"}, {"input_tokens": True},
                      {"cache_read_input_tokens": 999999}):
            self.assertIsNone(context_size("codex", {"token_usage": usage}))


class WrapperTests(HomeTest):
    def invoke(self, code, timeout=0.15, disabled=""):
        config = self.put("hook/config.json", json.dumps({"feature": "tool-nudge", "provider": "codex",
                          "options": {"timeout_seconds": timeout}}))
        self.put("hook/hook.py", code)
        with patch.dict(os.environ, {"ACK_DISABLE": disabled}):
            return subprocess.run([sys.executable, str(REPO / "kit/hook_wrapper.py"), str(config), "pre_tool"],
                                  input="{}", text=True, capture_output=True, timeout=3)

    def test_hang_timeout_suppresses_buffered_output(self):
        started = time.monotonic()
        result = self.invoke('import time\nprint("partial", flush=True)\ntime.sleep(60)\n')
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_crash_or_signal_after_output_is_silent(self):
        for code in ['print("partial", flush=True)\nraise RuntimeError("crash")\n',
                     'import os, signal\nprint("partial", flush=True)\nos.kill(os.getpid(), signal.SIGKILL)\n']:
            result = self.invoke(code)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))


    def test_timeout_kills_child_processes(self):
        marker = self.home / "child-survived"
        child_code = f'import time; from pathlib import Path; time.sleep(0.8); Path({str(marker)!r}).touch()'
        code = ('import subprocess, sys, time\n'
                f'child = subprocess.Popen([sys.executable, "-c", {child_code!r}])\n'
                'time.sleep(60)\n')
        result = self.invoke(code, timeout=0.3)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        time.sleep(1)
        self.assertFalse(marker.exists())

    def test_success_and_both_disable_forms(self):
        result = self.invoke('print("advice")\n')
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "advice\n", ""))
        for disabled in ("all", "tool-nudge"):
            result = self.invoke('print("advice")\n', disabled=disabled)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))


class ProfileTests(HomeTest):
    def call(self, arguments):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = main(arguments)
        return code, output.getvalue()

    def test_legacy_install_command_is_rejected_by_schema(self):
        profile = self.put("profile.toml", '[features.fleet]\nenabled=true\ninstall_command=["unused"]\n')
        with self.assertRaisesRegex(ValueError, "no longer supported"):
            load_profile(profile, self.home)

    def test_inventory_cli_is_read_only_and_includes_discovered_scopes(self):
        self.put(".agents/skills/local/SKILL.md", "# local\n")
        profile = self.put("profile.toml", '[providers.codex]\nenabled=true\n')
        code, output = self.call(["inventory", "--profile", str(profile)])
        self.assertEqual(code, 0, output)
        self.assertEqual(json.loads(output)[0]["skills"][0]["name"], "local")
        self.assertFalse((self.home / ".local/state").exists())
