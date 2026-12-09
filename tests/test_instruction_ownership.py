import contextlib
import io
import os
import stat
from pathlib import Path
from unittest.mock import patch

from test_kit import HomeTest
from kit.cli import main
from kit.core import Planner, read_text
from kit.features import FEATURES
from kit.formats import ABSENT
from kit.model import Change
from kit.runner import load_profile


class OwnershipHome(HomeTest):
    def setUp(self):
        super().setUp()
        # Temporary-directory roots may themselves be reached through a symlink.
        self.home = self.home.resolve()
        self.bin = self.home / "bin"
        os.environ["HOME"] = str(self.home)

    def call(self, arguments):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = main(arguments)
        return code, output.getvalue()

    def backups(self):
        root = self.home / ".local/state/agent-context-kit/backups"
        return sorted(path for path in root.rglob("*") if path.is_file())


class InstructionOwnershipTests(OwnershipHome):
    def test_whole_file_replacement_backup_idempotence_and_exact_restore(self):
        profile = self.profile("instruction-files")
        originals = {}
        for relative in (".claude/CLAUDE.md", ".codex/AGENTS.md"):
            path = self.put(relative, "# Unmanaged\r\nOld rules.  \r\nUnicode: café", 0o640)
            originals[path] = path.read_bytes()
        first = self.run_profile(profile)
        self.assertStatuses(first, ["applied", "applied"])
        for path in originals:
            self.assertEqual(path.read_bytes(), b"Keep it short.\n")
        self.assertEqual(sorted(p.read_bytes() for p in self.backups()), sorted(originals.values()))
        backups = self.backups()
        second = self.run_profile(profile)
        self.assertEqual((second.planner.count, second.planner.diffs), (0, []))
        self.assertEqual(self.backups(), backups)
        for record in second.planner.state["changes"]:
            self.assertEqual(record["format"], "file")
            self.assertEqual(record["previous_value"].encode(), originals[Path(record["file"])])
        self.assertEqual(Planner(self.home, False).remove("instruction-files"), {"codex": "applied", "claude": "applied"})
        for path, original in originals.items():
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)

    def test_copilot_gets_the_user_file_with_its_addition_and_restores_it(self):
        profile = self.profile("instruction-files", providers=("copilot",))
        addition = self.put("copilot-addition.md", "Copilot only.\n")
        profile["providers"]["copilot"]["instruction-files"] = {"addition": str(addition)}
        self.assertStatuses(self.run_profile(profile), ["applied"])
        target = self.home / ".copilot/copilot-instructions.md"
        self.assertEqual(target.read_text(), "Keep it short.\n\nCopilot only.\n")
        self.assertEqual(Planner(self.home, False).remove("instruction-files"), {"copilot": "applied"})
        self.assertFalse(target.exists())

    def test_absent_and_empty_originals_remain_distinct(self):
        profile = self.profile("instruction-files")
        empty = self.put(".claude/CLAUDE.md", "")
        absent = self.home / ".codex/AGENTS.md"
        self.run_profile(profile)
        Planner(self.home, False).remove("instruction-files")
        self.assertTrue(empty.exists())
        self.assertEqual(empty.read_bytes(), b"")
        self.assertFalse(absent.exists())

    def test_updates_restore_the_first_original_without_new_backups(self):
        profile = self.profile("instruction-files", providers=("claude",))
        path = self.put(".claude/CLAUDE.md", "first original")
        self.run_profile(profile)
        backups = self.backups()
        Path(profile["features"]["instruction-files"]["user_source"]).write_text("new policy\n")
        self.run_profile(profile)
        self.assertEqual(read_text(path), "new policy\n")
        self.assertEqual(self.backups(), backups)
        Planner(self.home, False).remove("instruction-files")
        self.assertEqual(read_text(path), "first original")

    def test_any_hand_edit_is_drift_for_apply_status_verify_and_remove(self):
        profile = self.profile("instruction-files", providers=("claude",))
        path = self.put(".claude/CLAUDE.md", "original")
        self.run_profile(profile)
        path.write_text(read_text(path) + "Hand-added note.\n")
        edited = path.read_bytes()
        for action in ("apply", "status", "verify"):
            self.assertStatuses(self.run_profile(profile, action), ["drifted"])
            self.assertEqual(path.read_bytes(), edited)
        self.assertEqual(Planner(self.home, False).remove("instruction-files"), {"claude": "drifted"})
        self.assertEqual(path.read_bytes(), edited)
        self.assertEqual(Planner(self.home, False, True).remove("instruction-files"), {"claude": "applied"})
        self.assertEqual(read_text(path), "original")

    def test_force_apply_replaces_drift_and_keeps_original_restore_value(self):
        profile = self.profile("instruction-files", providers=("claude",))
        path = self.put(".claude/CLAUDE.md", "original")
        self.run_profile(profile)
        path.write_text("manual replacement")
        self.assertStatuses(self.run_profile(profile, force=True), ["applied"])
        self.assertEqual(read_text(path), "Keep it short.\n")
        Planner(self.home, False).remove("instruction-files")
        self.assertEqual(read_text(path), "original")

    def test_shared_source_provider_additions_and_project_sources(self):
        self.binary("fake-claude")
        self.binary("fake-codex")
        self.put("profile/shared.md", "# Shared\nCommon policy.\n")
        self.put("profile/claude.md", "Claude addition.\n")
        self.put("profile/codex.md", "Codex addition.\n")
        self.put("profile/project.md", "# Project\nProject policy.\n")
        profile_path = self.put("profile/profile.toml", '''project_dir="${HOME}/project"
[providers.claude]
binary="fake-claude"
[providers.claude.instruction-files]
addition="claude.md"
[providers.codex]
binary="fake-codex"
[providers.codex.instruction-files]
addition="codex.md"
[features.instruction-files]
enabled=true
user_source="shared.md"
project_source="project.md"
''')
        originals = {self.put("project/CLAUDE.md", "Old Claude project\r\n"): b"Old Claude project\r\n",
                     self.put("project/AGENTS.md", "Old Codex project"): b"Old Codex project"}
        profile = load_profile(profile_path, self.home)
        self.assertStatuses(self.run_profile(profile), ["applied", "applied"])
        self.assertEqual(read_text(self.home / ".claude/CLAUDE.md"), "# Shared\nCommon policy.\n\nClaude addition.\n")
        self.assertEqual(read_text(self.home / ".codex/AGENTS.md"), "# Shared\nCommon policy.\n\nCodex addition.\n")
        for path in originals:
            self.assertEqual(read_text(path), "# Project\nProject policy.\n")
        self.assertEqual(self.run_profile(profile).planner.count, 0)
        Planner(self.home, False).remove("instruction-files")
        for path, original in originals.items():
            self.assertEqual(path.read_bytes(), original)

    def test_plan_previews_whole_replacement_without_writes(self):
        profile = self.profile("instruction-files", providers=("claude",))
        path = self.put(".claude/CLAUDE.md", "Old unmanaged rules.\n")
        runner = self.run_profile(profile, "plan")
        diff = "".join(runner.planner.diffs)
        self.assertIn("-Old unmanaged rules.", diff)
        self.assertIn("+Keep it short.", diff)
        self.assertNotIn("agent-context-kit:begin", diff)
        self.assertEqual(read_text(path), "Old unmanaged rules.\n")
        self.assertFalse(runner.planner.root.exists())


class RetiredFilesTests(OwnershipHome):
    def retired_profile(self, *paths):
        profile = self.profile("retired-files")
        profile["features"]["retired-files"]["paths"] = [str(path) for path in paths]
        return profile

    def test_retire_binary_and_empty_files_backup_restore_bytes_and_mode(self):
        paths = [self.put("rules/old.md", "old\r\nrules\n", 0o640),
                 self.put("rules/empty", "", 0o644), self.put("rules/binary", "", 0o750)]
        paths[-1].write_bytes(b"\x00\xff\xfe\r\n")
        originals = {p: (p.read_bytes(), stat.S_IMODE(p.stat().st_mode)) for p in paths}
        profile = self.retired_profile(*paths)
        first = self.run_profile(profile)
        self.assertStatuses(first, ["applied", "applied"])
        self.assertEqual(first.planner.count, 3)
        self.assertTrue(all(not path.exists() for path in paths))
        self.assertEqual(len(first.planner.state["changes"]), 3)
        self.assertEqual(sorted(p.read_bytes() for p in self.backups()), sorted(value[0] for value in originals.values()))
        backups = self.backups()
        second = self.run_profile(profile)
        self.assertEqual((second.planner.count, second.planner.diffs), (0, []))
        self.assertEqual(self.backups(), backups)
        self.assertStatuses(self.run_profile(profile, "verify"), ["applied", "applied"])
        Planner(self.home, False).remove("retired-files")
        for path, (original, mode) in originals.items():
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)

    def test_missing_path_has_no_ownership_or_backup(self):
        missing = self.home / "missing"
        runner = self.run_profile(self.retired_profile(missing))
        self.assertEqual(runner.planner.count, 0)
        self.assertEqual(runner.planner.state["changes"], [])
        self.assertEqual(self.backups(), [])

    def test_recreated_files_are_drift_including_empty_files(self):
        for content in ("hand recreated", ""):
            with self.subTest(content=content):
                path = self.put("old", "original", 0o640)
                profile = self.retired_profile(path)
                self.run_profile(profile)
                path.write_text(content)
                for action in ("apply", "status", "verify"):
                    self.assertStatuses(self.run_profile(profile, action), ["drifted", "drifted"])
                    self.assertEqual(read_text(path), content)
                code, output = self.call(["remove", "retired-files"])
                self.assertEqual(code, 0, output)
                self.assertIn("drifted", output)
                self.assertEqual(read_text(path), content)
                self.assertEqual(self.call(["remove", "retired-files", "--force"])[0], 0)
                self.assertEqual(read_text(path), "original")
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)

    def test_plan_and_remove_dry_run_do_not_write(self):
        path = self.put("old", "original")
        profile = self.retired_profile(path)
        plan = self.run_profile(profile, "plan")
        self.assertEqual(plan.planner.count, 1)
        self.assertIn(str(path), "".join(plan.planner.diffs))
        self.assertEqual(read_text(path), "original")
        self.assertFalse(plan.planner.root.exists())
        self.run_profile(profile)
        state = Planner(self.home).path
        before = state.read_bytes()
        code, output = self.call(["remove", "retired-files", "--dry-run"])
        self.assertEqual(code, 0, output)
        self.assertIn("restore file:", output)
        self.assertFalse(path.exists())
        self.assertEqual(state.read_bytes(), before)

    def test_force_apply_retires_recreated_file_and_restores_first_original(self):
        path = self.put("old", "first original", 0o640)
        profile = self.retired_profile(path)
        self.run_profile(profile)
        backups = self.backups()
        path.write_text("recreated")
        self.assertStatuses(self.run_profile(profile, force=True), ["applied", "applied"])
        self.assertFalse(path.exists())
        self.assertEqual(self.backups(), backups)
        Planner(self.home, False).remove("retired-files")
        self.assertEqual(read_text(path), "first original")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)

    def test_profile_paths_expand_home_and_reject_relative_paths(self):
        profile_file = self.put("profile.toml", '[providers.claude]\n[features.retired-files]\nenabled=true\npaths=["${HOME}/old", "~/other"]\n')
        path = self.put("old", "old")
        profile = load_profile(profile_file, self.home)
        self.assertEqual(profile["features"]["retired-files"]["paths"], [str(path), str(self.home / "other")])
        self.assertStatuses(self.run_profile(profile), ["applied"])
        self.assertFalse(path.exists())
        for paths in (["relative.md"], "file.md", [False]):
            with self.subTest(paths=paths):
                profile["features"]["retired-files"]["paths"] = paths
                self.assertStatuses(self.run_profile(profile), ["error"])

    def test_symlink_leaf_broken_link_and_parent_are_skipped(self):
        original = self.put("target/file", "keep")
        link = self.home / "link"
        link.symlink_to(original)
        broken = self.home / "broken"
        broken.symlink_to(self.home / "missing")
        parent = self.home / "linked-parent"
        parent.symlink_to(original.parent, target_is_directory=True)
        runner = self.run_profile(self.retired_profile(link, broken, parent / "file"))
        self.assertEqual(runner.planner.count, 0)
        self.assertEqual(runner.planner.state["changes"], [])
        warnings = [warning for result in runner.results for warning in result.get("warnings", [])]
        self.assertTrue(any("symlink" in warning for warning in warnings))
        self.assertTrue(link.is_symlink())
        self.assertTrue(broken.is_symlink())
        self.assertEqual(read_text(original), "keep")

    def test_recreated_symlink_never_restores_through_it_even_with_force(self):
        path = self.put("old", "original")
        profile = self.retired_profile(path)
        self.run_profile(profile)
        target = self.put("target", "user file")
        path.symlink_to(target)
        self.assertStatuses(self.run_profile(profile, force=True), ["drifted", "drifted"])
        code, output = self.call(["remove", "retired-files", "--force"])
        self.assertEqual(code, 0, output)
        self.assertIn("drifted", output)
        self.assertTrue(path.is_symlink())
        self.assertEqual(read_text(target), "user file")

    def test_parent_replaced_by_symlink_prevents_restore(self):
        path = self.put("rules/old", "original")
        self.run_profile(self.retired_profile(path))
        path.parent.rmdir()
        target = self.home / "other"
        target.mkdir()
        path.parent.symlink_to(target, target_is_directory=True)
        self.assertEqual(Planner(self.home, False, True).remove("retired-files"), {"claude": "drifted"})
        self.assertFalse((target / "old").exists())

    def test_empty_file_deletion_and_restore_recover_at_write_boundaries(self):
        for action in ("apply", "remove"):
            for method in ("_write", "_finish"):
                with self.subTest(action=action, method=method):
                    path = self.put("empty", "", 0o640)
                    change = Change(path, "binary", "file", ABSENT)
                    planner = Planner(self.home, False)
                    if action == "remove":
                        planner.apply("retired-files", "generic", change)
                    with patch.object(planner, method, side_effect=OSError("interrupted")):
                        if action == "apply":
                            with self.assertRaises(OSError):
                                planner.apply("retired-files", "generic", change)
                        else:
                            self.assertEqual(planner.remove("retired-files"), {"generic": "error"})
                    recovered = Planner(self.home, False)
                    self.assertEqual(recovered.state["pending"], [])
                    self.assertEqual(path.exists(), action == "remove")
                    recovered.remove("retired-files")
                    self.assertEqual(path.read_bytes(), b"")
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)


class RemoveAllTests(OwnershipHome):
    def apply_fixture(self):
        self.put(".claude/settings.json", '{ "keep":  2, "outputStyle": "Learning" }\r\n', 0o640)
        self.put(".claude.json", '{ "mcpServers": {"a":{"command":"example"}}, "keep":  1 }\n')
        self.put(".codex/config.toml", '# preserve\npersonality="friendly"\n[mcp_servers.a]\ncommand="example"\n')
        self.put(".claude/CLAUDE.md", "Old Claude instructions\r\n")
        self.put(".codex/AGENTS.md", "Old Codex instructions")
        old = self.put("rules/old.md", "Old rules\r\n", 0o640)
        profile = self.profile("mcp-default-off", "instruction-files", "output-style", "context-checkpoint", "retired-files")
        profile["features"]["retired-files"]["paths"] = [str(old)]
        originals = {p: (p.read_bytes(), stat.S_IMODE(p.stat().st_mode)) for p in self.home.rglob("*") if p.is_file()}
        runner = self.run_profile(profile)
        self.assertStatuses(runner, ["applied"] * 10)
        created = [Path(record["file"]) for record in runner.planner.state["changes"] if not record["file_existed"]]
        return originals, created

    def test_remove_all_with_missing_or_present_profile_restores_everything(self):
        for profile_text in (None, "invalid profile, intentionally unused"):
            with self.subTest(profile=profile_text):
                originals, created = self.apply_fixture()
                profile = self.home / ".config/agent-context-kit/profile.toml"
                if profile_text is not None:
                    self.put(".config/agent-context-kit/profile.toml", profile_text)
                arguments = ["remove", "--all"]
                if profile_text is not None:
                    arguments += ["--profile", str(profile)]
                code, output = self.call(arguments)
                self.assertEqual(code, 0, output)
                for path, (content, mode) in originals.items():
                    self.assertEqual(path.read_bytes(), content)
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)
                self.assertTrue(all(not path.exists() and not path.is_symlink() for path in created))
                self.assertEqual(Planner(self.home).state["changes"], [])
                self.assertIn("no changes", self.call(["remove", "--all"])[1])

    def test_dry_run_preserves_all_files_state_and_backups(self):
        self.apply_fixture()
        snapshot = {p: (os.readlink(p) if p.is_symlink() else p.read_bytes(), stat.S_IMODE(p.lstat().st_mode))
                    for p in self.home.rglob("*") if p.is_file() or p.is_symlink()}
        code, output = self.call(["remove", "--all", "--dry-run"])
        self.assertEqual(code, 0, output)
        self.assertIn("restore file:", output)
        after = {p: (os.readlink(p) if p.is_symlink() else p.read_bytes(), stat.S_IMODE(p.lstat().st_mode))
                 for p in self.home.rglob("*") if p.is_file() or p.is_symlink()}
        self.assertEqual(snapshot, after)

    def test_drift_skips_only_edited_targets_and_force_restores_them(self):
        originals, _ = self.apply_fixture()
        edited = self.home / ".claude/CLAUDE.md"
        recreated = self.home / "rules/old.md"
        edited.write_text("hand edit")
        recreated.write_text("hand recreated")
        code, output = self.call(["remove", "--all"])
        self.assertEqual(code, 0, output)
        self.assertIn("drifted", output)
        self.assertEqual(read_text(edited), "hand edit")
        self.assertEqual(read_text(recreated), "hand recreated")
        self.assertEqual({r["file"] for r in Planner(self.home).state["changes"]}, {str(edited), str(recreated)})
        for path, (content, _) in originals.items():
            if path not in (edited, recreated):
                self.assertEqual(path.read_bytes(), content)
        self.assertEqual(self.call(["remove", "--all", "--force"])[0], 0)
        self.assertEqual(edited.read_bytes(), originals[edited][0])
        self.assertEqual(recreated.read_bytes(), originals[recreated][0])
        self.assertEqual(Planner(self.home).state["changes"], [])

    def test_state_only_removal_includes_unregistered_features_and_providers(self):
        path = self.put("extension", "original")
        Planner(self.home, False).apply("removed-extension", "unknown-provider", Change(path, "file", "file", "owned"))
        code, output = self.call(["remove", "--all", "--profile", str(self.home / "missing.toml")])
        self.assertEqual(code, 0, output)
        self.assertIn("unknown-provider:removed-extension: applied", output)
        self.assertEqual(read_text(path), "original")

    def test_cli_rejects_ambiguous_all_or_missing_removal_target(self):
        for arguments in (["remove"], ["remove", "instruction-files", "--all"], ["plan", "--all"]):
            with self.subTest(arguments=arguments), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    main(arguments)
                self.assertEqual(error.exception.code, 2)


class LegacyProfileTests(OwnershipHome):
    def test_old_profile_section_warns_and_is_ignored(self):
        path = self.put("profile.toml", '[instruction_migration.claude]\nsections=["Old"]\ndestination="archive.md"\n')
        with self.assertWarnsRegex(UserWarning, "instruction_migration is ignored"):
            profile = load_profile(path, self.home)
        self.assertNotIn("instruction_migration", profile)
        code, output = self.call(["apply", "--profile", str(path)])
        self.assertEqual(code, 0, output)
        self.assertIn("instruction_migration is ignored", output)
        self.assertFalse((self.home / "archive.md").exists())

    def test_migration_command_and_approval_flag_are_removed(self):
        for arguments in (["migrate-instructions"], ["apply", "--yes"]):
            with self.subTest(arguments=arguments), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    main(arguments)
                self.assertEqual(error.exception.code, 2)
        self.assertIn("retired-files", FEATURES)
