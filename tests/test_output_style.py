import json
import tomllib
from unittest.mock import patch

from test_kit import HomeTest
from kit.adapters import Claude, Codex
from kit.core import Planner, atomic_write, read_text
from kit.features import FEATURES
from kit.formats import ABSENT
from kit.runner import load_profile


class OutputStyleTests(HomeTest):
    def test_apply_twice_and_restore_existing_defaults(self):
        originals = {
            ".claude/settings.json": '{ "outputStyle": "Learning", "keep":  7 }\n',
            ".codex/config.toml": '# keep\npersonality = "pragmatic" # original\nmodel = "example"\n',
        }
        for name, text in originals.items():
            self.put(name, text)
        profile = self.profile("output-style")
        first = self.run_profile(profile)
        self.assertStatuses(first, ["applied", "applied"])
        self.assertEqual(first.planner.count, 2)
        self.assertEqual(json.loads(read_text(self.home / ".claude/settings.json"))["outputStyle"], "default")
        self.assertEqual(tomllib.loads(read_text(self.home / ".codex/config.toml"))["personality"], "none")
        backups = {p: p.read_bytes() for p in (first.planner.root / "backups").rglob("*") if p.is_file()}
        second = self.run_profile(profile)
        self.assertStatuses(second, ["applied", "applied"])
        self.assertEqual(second.planner.count, 0)
        self.assertEqual(second.planner.diffs, [])
        self.assertEqual(backups, {p: p.read_bytes() for p in (first.planner.root / "backups").rglob("*") if p.is_file()})
        self.assertStatuses(self.run_profile(profile, "verify"), ["applied", "applied"])
        self.assertEqual(Planner(self.home, False).remove("output-style"), {"claude": "applied", "codex": "applied"})
        for name, text in originals.items():
            self.assertEqual((self.home / name).read_bytes(), text.encode())

    def test_remove_restores_absent_files(self):
        profile = self.profile("output-style")
        self.assertStatuses(self.run_profile(profile), ["applied", "applied"])
        records = Planner(self.home).state["changes"]
        self.assertEqual(len(records), 2)
        self.assertTrue(all(record["previous_value"] == ABSENT for record in records))
        Planner(self.home, False).remove("output-style")
        self.assertFalse((self.home / ".claude/settings.json").exists())
        self.assertFalse((self.home / ".codex/config.toml").exists())

    def test_remove_restores_absent_keys_in_existing_files(self):
        originals = {".claude/settings.json": '{ "keep":  7 }\n',
                     ".codex/config.toml": '# keep\nmodel = "example"\n'}
        for name, text in originals.items():
            self.put(name, text)
        self.run_profile(self.profile("output-style"))
        Planner(self.home, False).remove("output-style")
        for name, text in originals.items():
            self.assertEqual((self.home / name).read_bytes(), text.encode())

    def test_named_styles_pass_through_and_updates_restore_first_original(self):
        original = '{"outputStyle":"Explanatory"}\n'
        path = self.put(".claude/settings.json", original)
        profile = self.profile("output-style", providers=("claude",))
        for style in ("plain", "Learning", "custom-style", "learning"):
            profile["features"]["output-style"]["default"] = style
            self.assertStatuses(self.run_profile(profile), ["applied"])
            self.assertEqual(json.loads(read_text(path))["outputStyle"], "default" if style == "plain" else style)
        Planner(self.home, False).remove("output-style")
        self.assertEqual(path.read_bytes(), original.encode())

    def test_drift_kept_on_apply_verify_and_remove_until_forced(self):
        originals = {".claude/settings.json": '{"outputStyle":"Learning"}\n',
                     ".codex/config.toml": 'personality = "pragmatic"\n'}
        for name, text in originals.items():
            self.put(name, text)
        profile = self.profile("output-style")
        self.run_profile(profile)
        edited = {".claude/settings.json": '{"outputStyle":"Concise"}\n',
                  ".codex/config.toml": 'personality = "friendly"\n'}
        for name, text in edited.items():
            self.put(name, text)
        for action in ("apply", "status", "verify"):
            self.assertStatuses(self.run_profile(profile, action), ["drifted", "drifted"])
        self.assertEqual(Planner(self.home, False).remove("output-style"), {"claude": "drifted", "codex": "drifted"})
        for name, text in edited.items():
            self.assertEqual(read_text(self.home / name), text)
        self.assertEqual(Planner(self.home, False, True).remove("output-style"), {"claude": "applied", "codex": "applied"})
        for name, text in originals.items():
            self.assertEqual(read_text(self.home / name), text)

    def test_remove_preserves_unrelated_edits(self):
        self.put(".claude/settings.json", '{"outputStyle":"Learning","keep":1}\n')
        self.put(".codex/config.toml", 'personality = "pragmatic"\nkeep = 1\n')
        self.run_profile(self.profile("output-style"))
        for name in (".claude/settings.json", ".codex/config.toml"):
            path = self.home / name
            path.write_text(read_text(path).replace('"keep":1', '"keep":2').replace("keep = 1", "keep = 2"))
        Planner(self.home, False).remove("output-style")
        self.assertEqual(json.loads(read_text(self.home / ".claude/settings.json")), {"outputStyle": "Learning", "keep": 2})
        self.assertEqual(tomllib.loads(read_text(self.home / ".codex/config.toml")), {"personality": "pragmatic", "keep": 2})

    def test_project_paths_expand_without_project_dir_and_plain_overrides_named_default(self):
        self.binary("fake-claude")
        source = self.put("profile.toml", '''[providers.claude]
binary = "fake-claude"
[features.output-style]
enabled = true
default = "Learning"
[features.output-style.projects]
"${HOME}/projects/one" = "plain"
"~/projects/two" = "Explanatory"
''')
        profile = load_profile(source, self.home)
        self.assertStatuses(self.run_profile(profile), ["applied"])
        for name, expected in (("one", "default"), ("two", "Explanatory")):
            path = self.home / "projects" / name / ".claude/settings.local.json"
            self.assertEqual(json.loads(read_text(path))["outputStyle"], expected)
            self.assertFalse(path.with_name("settings.json").exists())
        second = self.run_profile(profile)
        self.assertEqual((second.planner.count, second.planner.diffs), (0, []))
        Planner(self.home, False).remove("output-style")
        for name in ("one", "two"):
            self.assertFalse((self.home / "projects" / name / ".claude/settings.local.json").exists())

    def test_project_style_updates_and_drift_restore_first_local_original(self):
        original = '{ "outputStyle": "Concise", "keep":  7 }\n'
        path = self.put("project/.claude/settings.local.json", original)
        profile = self.profile("output-style", providers=("claude",))
        for style in ("Learning", "plain"):
            profile["features"]["output-style"]["projects"] = {str(self.home / "project"): style}
            self.assertStatuses(self.run_profile(profile), ["applied"])
        path.write_text(read_text(path).replace('"default"', '"custom"'))
        self.assertStatuses(self.run_profile(profile), ["drifted"])
        self.assertEqual(Planner(self.home, False).remove("output-style"), {"claude": "drifted"})
        self.assertEqual(json.loads(read_text(path))["outputStyle"], "custom")
        Planner(self.home, False, True).remove("output-style")
        self.assertEqual(path.read_bytes(), original.encode())

    def test_project_skill_and_style_writes_never_touch_shared_settings_or_instructions(self):
        for existing in (False, True):
            with self.subTest(shared_exists=existing):
                project = self.home / ("existing" if existing else "new")
                shared = project / ".claude/settings.json"
                original = '{ "outputStyle": "Explanatory", "skillOverrides": {"example":"on"} }\n'
                if existing:
                    self.put(str(shared.relative_to(self.home)), original)
                guide = self.put(str((project / "CLAUDE.md").relative_to(self.home)), "# Project instructions\nKeep this intact.\n")
                self.put(str((project / ".claude/skills/example/SKILL.md").relative_to(self.home)), "# Example\n")
                profile = self.profile("skill-visibility", "output-style", providers=("claude",))
                profile["project_dir"] = str(project)
                profile["features"]["skill-visibility"]["project"] = {"example": "off"}
                profile["features"]["output-style"]["projects"] = {str(project): "Learning"}
                adapter = Claude(self.home, project)
                targets = {target.file for target in adapter.settings_targets()}
                local = project / ".claude/settings.local.json"
                self.assertIn(local, targets)
                self.assertNotIn(shared, targets)
                self.assertEqual(adapter.instruction_file("project"), guide)
                with patch("kit.core.atomic_write", wraps=atomic_write) as writes:
                    self.assertStatuses(self.run_profile(profile), ["applied", "applied"])
                    self.assertEqual(self.run_profile(profile).planner.diffs, [])
                    self.assertEqual(json.loads(read_text(local)), {"skillOverrides": {"example": "off"}, "outputStyle": "Learning"})
                    Planner(self.home, False).remove("output-style")
                    self.assertEqual(json.loads(read_text(local)), {"skillOverrides": {"example": "off"}})
                    Planner(self.home, False).remove("skill-visibility")
                    self.assertNotIn(shared, [call.args[0] for call in writes.call_args_list])
                    self.assertNotIn(guide, [call.args[0] for call in writes.call_args_list])
                self.assertFalse(local.exists())
                self.assertEqual(shared.exists(), existing)
                if existing:
                    self.assertEqual(read_text(shared), original)
                self.assertEqual(read_text(guide), "# Project instructions\nKeep this intact.\n")

    def test_codex_named_styles_warn_and_other_features_continue(self):
        path = self.put(".codex/config.toml", 'personality = "pragmatic"\n')
        profile = self.profile("output-style", "instruction-files", providers=("codex",))
        for style in ("Learning", "friendly", "pragmatic"):
            with self.subTest(style=style):
                profile["features"]["output-style"]["default"] = style
                runner = self.run_profile(profile)
                self.assertStatuses(runner, ["applied", "applied"])
                result = next(r for r in runner.results if r["feature"] == "output-style")
                self.assertEqual(result["changes"], 0)
                self.assertIn("output_style:named unsupported", result["warnings"][0])
                self.assertIn(style, result["warnings"][0])
                self.assertEqual(read_text(path), 'personality = "pragmatic"\n')
                self.assertTrue((self.home / ".codex/AGENTS.md").exists())
                self.assertFalse(any(r["feature"] == "output-style" for r in runner.planner.state["changes"]))

    def test_codex_project_overrides_warn_and_plain_default_still_applies(self):
        profile = self.profile("output-style")
        project = self.home / "project"
        profile["features"]["output-style"]["projects"] = {str(project): "Learning", str(self.home / "other"): "plain"}
        runner = self.run_profile(profile)
        self.assertStatuses(runner, ["applied", "applied"])
        result = next(r for r in runner.results if r["provider"] == "codex" and r["feature"] == "output-style")
        self.assertEqual(result["changes"], 1)
        self.assertEqual(len(result["warnings"]), 2)
        self.assertTrue(all("output_style:project unsupported" in warning for warning in result["warnings"]))
        self.assertEqual(tomllib.loads(read_text(self.home / ".codex/config.toml"))["personality"], "none")
        self.assertEqual(json.loads(read_text(project / ".claude/settings.local.json"))["outputStyle"], "Learning")
        self.assertFalse((project / ".codex").exists())
        self.assertFalse((self.home / "other/.codex").exists())

    def test_capabilities_and_detection_only_providers(self):
        self.assertTrue(FEATURES["output-style"].needed(Claude(self.home), {}))
        for capability in ("output_style", "output_style:named", "output_style:project"):
            self.assertIn(capability, Claude(self.home).capabilities())
        self.assertIn("output_style", Codex(self.home).capabilities())
        self.assertNotIn("output_style:named", Codex(self.home).capabilities())
        self.assertNotIn("output_style:project", Codex(self.home).capabilities())
        self.assertStatuses(self.run_profile(self.profile("output-style", providers=("copilot", "opencode"))), ["unsupported", "unsupported"])

    def test_plan_is_read_only(self):
        profile = self.profile("output-style")
        profile["features"]["output-style"]["projects"] = {str(self.home / "project"): "Learning"}
        runner = self.run_profile(profile, "plan")
        self.assertStatuses(runner, ["applied", "applied"])
        self.assertEqual(runner.planner.count, 3)
        self.assertTrue(runner.planner.diffs)
        self.assertFalse((self.home / ".local/state").exists())
        self.assertFalse((self.home / ".claude").exists())
        self.assertFalse((self.home / ".codex").exists())
        self.assertFalse((self.home / "project").exists())

    def test_invalid_profile_errors_before_writing_settings(self):
        for options in ({"default": ""}, {"default": False}, {"projects": []},
                        {"projects": {"relative/project": "Learning"}},
                        {"projects": {str(self.home / "project"): 7}}):
            with self.subTest(options=options):
                profile = self.profile("output-style", "instruction-files", providers=("claude",))
                profile["features"]["output-style"].update(options)
                self.assertStatuses(self.run_profile(profile), ["applied", "error"])
                self.assertFalse((self.home / ".claude/settings.json").exists())
