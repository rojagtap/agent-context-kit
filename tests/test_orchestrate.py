import json
import re
import shutil
import stat
import subprocess
import sys
import tomllib
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from test_kit import HomeTest, REPO
from kit.adapters import Claude, Codex
from kit.core import Planner
from kit.features import FEATURES
from kit.runner import load_profile

NODE = shutil.which("node")


class OrchestrateTests(HomeTest):
    def orchestrate_profile(self, providers=("claude", "codex"), servers=False):
        profile = self.profile("orchestrate", providers=providers)
        profile["features"]["orchestrate"].update(
            routing={"general": {"vendor": "codex", "model": "model-a", "effort": "medium"},
                     "design": {"vendor": "claude", "model": "model-b", "effort": "high"}})
        if servers:
            source = self.put("definitions.json", '{ "mcpServers": {"a":{"command":"example"}} }\r\n')
            profile["features"]["orchestrate"]["mcp_definitions"] = str(source)
        return profile

    def installed_paths(self, servers=False):
        paths = [self.home / name for name in (
            ".claude/skills/orchestrate/SKILL.md", ".agents/skills/orchestrate/SKILL.md",
            ".agents/skills/orchestrate/agents/openai.yaml")]
        if servers:
            paths.append(self.home / ".local/share/agent-context-kit/mcp/servers.json")
        return paths

    def test_apply_twice_and_remove_restores_absent_files(self):
        profile = self.orchestrate_profile(servers=True)
        first = self.run_profile(profile)
        self.assertStatuses(first, ["applied", "applied"])
        self.assertEqual(first.planner.count, 4)
        self.assertTrue(all(path.is_file() for path in self.installed_paths(True)))
        self.assertTrue(all(r["format"] == "file" for r in first.planner.state["changes"]))
        backups = list((first.planner.root / "backups").rglob("*"))
        second = self.run_profile(profile)
        self.assertEqual((second.planner.count, second.planner.diffs), (0, []))
        self.assertEqual(backups, list((first.planner.root / "backups").rglob("*")))
        self.assertStatuses(self.run_profile(profile, "verify"), ["applied", "applied"])
        Planner(self.home, False).remove("orchestrate")
        self.assertTrue(all(not path.exists() for path in self.installed_paths(True)))
        self.assertEqual(Planner(self.home).state["changes"], [])
        self.assertFalse((self.home / ".orchestrate").exists())
        self.assertFalse((self.home / "project/.orchestrate").exists())

    def test_remove_all_restores_original_bytes_and_modes(self):
        profile = self.orchestrate_profile(servers=True)
        paths = self.installed_paths(True)
        for path in paths:
            self.put(str(path.relative_to(self.home)), "Original content\r\n", 0o640)
        self.put("unrelated.txt", "Keep this\n")
        original = {p: (p.read_bytes(), stat.S_IMODE(p.stat().st_mode))
                    for p in self.home.rglob("*") if p.is_file()}
        first = self.run_profile(profile)
        backups = {p: p.read_bytes() for p in (first.planner.root / "backups").rglob("*") if p.is_file()}
        second = self.run_profile(profile)
        self.assertEqual((second.planner.count, second.planner.diffs), (0, []))
        self.assertEqual(backups, {p: p.read_bytes() for p in (first.planner.root / "backups").rglob("*") if p.is_file()})
        profile["features"]["orchestrate"]["routing"]["general"]["model"] = "model-b"
        self.assertStatuses(self.run_profile(profile), ["applied", "applied"])
        self.assertEqual(Planner(self.home, False).remove_all(),
                         {("orchestrate", "claude"): "applied", ("orchestrate", "codex"): "applied"})
        after = {p: (p.read_bytes(), stat.S_IMODE(p.stat().st_mode))
                 for p in self.home.rglob("*") if p.is_file() and
                 not p.is_relative_to(self.home / ".local/state/agent-context-kit")}
        self.assertEqual(original, after)

    def test_disabled_by_default_including_example_profile(self):
        for options in (None, {}, {"enabled": False, "mcp_definitions": "/missing/source"}):
            profile = self.profile()
            if options is not None:
                profile["features"]["orchestrate"] = options
            with patch.object(FEATURES["orchestrate"], "changes", side_effect=AssertionError("disabled")):
                runner = self.run_profile(profile)
            results = [r for r in runner.results if r["feature"] == "orchestrate"]
            self.assertEqual([r["status"] for r in results], ["disabled", "disabled"])
            self.assertEqual(runner.planner.count, 0)
        example = load_profile(REPO / "profiles/example.toml", self.home)
        self.assertFalse(example.get("features", {}).get("orchestrate", {}).get("enabled", False))

    def test_each_provider_installs_explicit_only_short_skill_from_neutral_source(self):
        neutral = (REPO / "kit/assets/orchestrate/SKILL.md").read_text()
        for provider, adapter, root in (("claude", Claude, ".claude"), ("codex", Codex, ".agents")):
            with self.subTest(provider=provider):
                self.assertStatuses(self.run_profile(self.orchestrate_profile((provider,))), ["applied"])
                skill = self.home / root / "skills/orchestrate/SKILL.md"
                text = skill.read_text()
                routine = text.split("\n## Routing")[0]
                self.assertLess(len(routine.splitlines()), 20)
                self.assertEqual(re.findall(r"(?m)^(\d+)\. ", routine), list("1234567"))
                self.assertIn("name: orchestrate\n", text)
                self.assertRegex(text, r"(?m)^description: .+$")
                self.assertNotIn(".config/agent-context-kit", text)
                self.assertIn("## Routing\n\n- general: codex / model-a / medium", text)
                self.assertIn("## Context pack", text)
                self.assertIn("do not spawn, delegate or orchestrate", text)
                self.assertIn("run `agent-context-kit gate check` against a frozen baseline", text)
                self.assertIn("show unexpected diffs to the user; research uses evidence checks", text)
                self.assertIn("always pass `--mcp none`", text)
                self.assertNotIn("only; otherwise", text)
                self.assertNotIn("--mcp-config", text)
                self.assertEqual(adapter(self.home).skill_inventory()[0]["name"], "orchestrate")
                if provider == "claude":
                    self.assertIn("disable-model-invocation: true\n", text)
                    self.assertNotIn("user-invocable: false", text)
                    text = text.replace("disable-model-invocation: true\n", "")
                else:
                    policy = skill.parent / "agents/openai.yaml"
                    self.assertEqual(policy.read_text(), "policy:\n  allow_implicit_invocation: false\n")
                self.assertTrue(text.startswith(neutral.split("{{")[0]))
                Planner(self.home, False).remove("orchestrate")

    def test_context_pack_fields_lessons_routing_and_log_contract(self):
        self.run_profile(self.orchestrate_profile())
        text = (self.home / ".claude/skills/orchestrate/SKILL.md").read_text()
        for removed in ("router", "log-decision", "audit", "wf.js"):
            self.assertNotIn(removed, text)
        for field in ("goal", "canonical repo", "revision", "working dir", "approved decisions, verbatim",
                      "exact file pointers", "forbidden changes", "done / pending / deferred", "MCP servers",
                      "read-only `.git`", "auth timeouts", "no keychain", "temp HOME", "result format",
                      "20 lines", "unknown", "vendor docs", "reviewer who didn't write the tests",
                      "plausibility-check", "tool exists", "couldn't verify", "more than one rule",
                      "ask the user", "Never guess", "gate freeze", "gate check", "only the fields it asserts"):
            self.assertIn(field, text)

    def test_routing_table_in_skill_matches_profile_and_updates_on_reapply(self):
        profile = self.orchestrate_profile()
        options = profile["features"]["orchestrate"]
        options["routing"]["coding from approved design"] = options["routing"]["general"].copy()
        self.assertStatuses(self.run_profile(profile), ["applied", "applied"])
        for root in (".claude", ".agents"):
            text = (self.home / root / "skills/orchestrate/SKILL.md").read_text()
            for kind, route in options["routing"].items():
                self.assertIn(f"- {kind}: {route['vendor']} / {route['model']} / {route['effort']}\n", text)
        options["routing"]["general"]["model"] = "model-b"
        self.run_profile(profile)
        self.assertIn("- general: codex / model-b / medium", (self.home / ".claude/skills/orchestrate/SKILL.md").read_text())

    def test_server_file_is_exact_explicit_source_never_vendor_config(self):
        profile = self.orchestrate_profile(servers=True)
        self.put(".claude.json", "invalid vendor config; must not be read")
        self.put(".codex/config.toml", "invalid vendor config; must not be read")
        original_open = Path.open
        def guarded_open(path, *args, **kwargs):
            self.assertNotIn(path, (self.home / ".claude.json", self.home / ".codex/config.toml"))
            return original_open(path, *args, **kwargs)
        with patch.object(Path, "open", guarded_open):
            self.assertStatuses(self.run_profile(profile), ["applied", "applied"])
            self.assertStatuses(self.run_profile(profile, "verify"), ["applied", "applied"])
        target = self.home / ".local/share/agent-context-kit/mcp/servers.json"
        self.assertEqual(target.read_bytes(), Path(profile["features"]["orchestrate"]["mcp_definitions"]).read_bytes())
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        for path in (self.installed_paths()[0], self.installed_paths()[1]):
            text = path.read_text()
            self.assertIn("--mcp-config ~/.local/share/agent-context-kit/mcp/servers.json --mcp a,b` for required servers, otherwise `--mcp none`", text)
            self.assertNotIn("otherwise `--mcp none`; otherwise", text)

    def test_unset_server_file_and_unsetting_restores_first_original(self):
        profile = self.orchestrate_profile()
        target = self.home / ".local/share/agent-context-kit/mcp/servers.json"
        self.run_profile(profile)
        self.assertFalse(target.exists())
        original = "Existing file\r\n"
        self.put(str(target.relative_to(self.home)), original)
        source = self.put("definitions.json", '{"mcpServers":{}}\n')
        profile["features"]["orchestrate"]["mcp_definitions"] = str(source)
        self.assertStatuses(self.run_profile(profile), ["applied", "applied"])
        del profile["features"]["orchestrate"]["mcp_definitions"]
        self.assertStatuses(self.run_profile(profile), ["applied", "applied"])
        self.assertEqual(target.read_bytes(), original.encode())
        self.assertEqual(self.run_profile(profile).planner.count, 0)

    def test_shared_file_ownership_survives_provider_retirement(self):
        profile = self.orchestrate_profile(servers=True)
        self.run_profile(profile)
        profile["providers"]["claude"]["enabled"] = False
        self.run_profile(profile)
        self.assertFalse(self.installed_paths()[0].exists())
        self.assertTrue(all(p.exists() for p in self.installed_paths(True)[1:]))
        profile["features"]["orchestrate"]["routing"]["general"]["model"] = "model-b"
        self.assertStatuses(self.run_profile(profile), ["applied"])
        self.assertEqual(self.run_profile(profile).planner.count, 0)
        Planner(self.home, False).remove("orchestrate")
        self.assertTrue(all(not p.exists() for p in self.installed_paths(True)))

    def test_invalid_routing_fails_before_any_feature_files_are_written(self):
        for override in ({"routing": []}, {"routing": {"general": {"vendor": "codex"}}},
                         {"routing": {"general": {"vendor": "codex", "model": " ", "effort": "low"}}},
                         {"routing": {"": {"vendor": "codex", "model": "model-a", "effort": "low"}}}):
            with self.subTest(override=override):
                profile = self.orchestrate_profile()
                profile["features"]["orchestrate"].update(override)
                self.assertStatuses(self.run_profile(profile), ["error", "error"])
                self.assertTrue(all(not p.exists() for p in self.installed_paths()))

    def test_bad_or_missing_server_definitions_do_not_partially_install(self):
        for content in ("invalid JSON", "[]", "{}", '{"mcpServers":[]}', '{"mcpServers":{"a":null}}'):
            with self.subTest(content=content):
                profile = self.orchestrate_profile(servers=True)
                Path(profile["features"]["orchestrate"]["mcp_definitions"]).write_text(content)
                self.assertStatuses(self.run_profile(profile), ["error", "error"])
                self.assertTrue(all(not p.exists() for p in self.installed_paths(True)))
        profile["features"]["orchestrate"]["mcp_definitions"] = str(self.home / "missing.json")
        self.assertStatuses(self.run_profile(profile), ["pending", "pending"])

    def test_plan_is_read_only_and_native_probe_is_explicit(self):
        profile = self.orchestrate_profile(servers=True)
        runner = self.run_profile(profile, "plan")
        self.assertStatuses(runner, ["applied", "applied"])
        self.assertEqual(runner.planner.count, 4)
        self.assertTrue(all(not p.exists() for p in self.installed_paths(True)))
        self.assertFalse((self.home / ".local/state").exists())
        self.assertTrue(FEATURES["orchestrate"].needed(Claude(self.home), {}))
        self.assertTrue(FEATURES["orchestrate"].needed(Codex(self.home), {}))

    def test_drift_is_kept_until_forced_remove(self):
        profile = self.orchestrate_profile()
        self.run_profile(profile)
        target = self.installed_paths()[1]
        target.write_text("Hand edit\n")
        for action in ("apply", "verify"):
            self.assertIn("drifted", [r["status"] for r in self.run_profile(profile, action).results])
        self.assertIn("drifted", Planner(self.home, False).remove("orchestrate").values())
        self.assertEqual(target.read_text(), "Hand edit\n")
        Planner(self.home, False, True).remove("orchestrate")
        self.assertFalse(target.exists())

    def test_detection_only_providers_are_unsupported(self):
        self.assertStatuses(self.run_profile(self.orchestrate_profile(("copilot", "opencode"))),
                            ["unsupported", "unsupported"])
