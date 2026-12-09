import os
import tomllib
from unittest.mock import patch

from test_kit import HomeTest
from kit.adapters import Claude, Codex
from kit.core import Planner, read_text


class SkillLinkTests(HomeTest):
    def setUp(self):
        super().setUp()
        self.home = self.home.resolve()
        self.bin = self.home / "bin"
        os.environ["HOME"] = str(self.home)
        self.profile_data = self.profile("skill-visibility", providers=("codex",))
        self.profile_data["features"]["skill-visibility"]["user"] = {"linked": "user_only"}

    def link_skill(self, folder=".claude/skills/linked", root=".agents/skills"):
        target = self.put(folder + "/SKILL.md", "---\nname: linked\n---\n# Example\n").parent
        link = self.home / root / "linked"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target, target_is_directory=True)
        return link, target

    def policy_record(self, planner):
        return next(r for r in planner.state["changes"] if r["format"] == "yaml-policy")

    def test_user_link_inventory_apply_idempotence_and_remove(self):
        link, target = self.link_skill()
        inventory = Codex(self.home).skill_inventory()
        self.assertEqual(inventory, [{"name": "linked", "scope": "user", "path": str(link)}])
        first = self.run_profile(self.profile_data)
        self.assertStatuses(first, ["applied"])
        policy = target / "agents/openai.yaml"
        self.assertIn("allow_implicit_invocation: false", read_text(policy))
        record = self.policy_record(first.planner)
        self.assertEqual(record["file"], str(policy))
        self.assertEqual(record["skill_link"], [str(link), str(target)])
        config = tomllib.loads(read_text(self.home / ".codex/config.toml"))
        self.assertEqual(config["skills"]["config"], [{"path": str(link), "enabled": True}])
        second = self.run_profile(self.profile_data)
        self.assertEqual(second.planner.count, 0)
        self.assertEqual(second.planner.diffs, [])
        self.assertFalse((second.planner.root / "backups").exists())
        self.assertEqual(Planner(self.home, False).remove("skill-visibility"), {"codex": "applied"})
        self.assertFalse(policy.exists())
        self.assertTrue(link.is_symlink())
        self.assertEqual(Planner(self.home).state["changes"], [])

    def test_prior_policy_restored_with_exact_bytes_and_mode(self):
        link, target = self.link_skill()
        original = "# preserved\ndisplay_name: Example\npolicy:\n  allow_implicit_invocation: true # original\n"
        policy = self.put(str(target.relative_to(self.home)) + "/agents/openai.yaml", original, 0o640)
        self.run_profile(self.profile_data)
        Planner(self.home, False).remove("skill-visibility")
        self.assertEqual(policy.read_bytes(), original.encode())
        self.assertEqual(policy.stat().st_mode & 0o777, 0o640)
        self.assertTrue(link.is_symlink())

    def test_both_provider_cache_targets_are_skipped(self):
        for provider in ("claude", "codex"):
            with self.subTest(provider=provider):
                link, target = self.link_skill(f".{provider}/plugins/cache/sample/skills/linked")
                adapter = Codex(self.home)
                self.assertNotIn(str(link), [s["path"] for s in adapter.skill_inventory()])
                self.assertTrue(any("cache" in warning for warning in adapter.warnings))
                # An explicit path must not bypass cache exclusion.
                changes = adapter.set_skill_visibility({"linked": "user_only"}, paths={"linked": str(link)})
                self.assertEqual(changes, [])
                self.assertStatuses(self.run_profile(self.profile_data), ["pending"])
                link = link.rename(link.with_name("alias"))
                self.assertStatuses(self.run_profile(self.profile_data), ["pending"])
                self.assertFalse((target / "agents/openai.yaml").exists())
                link.unlink()

    def test_configured_vendor_root_target_is_skipped(self):
        link, target = self.link_skill("vendor/catalog/linked")
        for option in ("plugin_skill_roots", "bundled_skill_roots"):
            with self.subTest(option=option):
                adapter = Codex(self.home, options={option: [str(target.parent)]})
                self.assertNotIn(str(link), [s["path"] for s in adapter.skill_inventory()])
                self.assertTrue(any("cache" in warning for warning in adapter.warnings))

    def test_cache_boundary_does_not_exclude_sibling_directory(self):
        link, target = self.link_skill(".codex/plugins/cache-user/linked")
        self.assertStatuses(self.run_profile(self.profile_data), ["applied"])
        self.assertTrue((target / "agents/openai.yaml").is_file())

    def test_claude_inventory_accepts_user_links_and_refuses_both_caches(self):
        link, target = self.link_skill("user-skills/linked", ".claude/skills")
        self.assertEqual(Claude(self.home).skill_inventory()[0]["path"], str(link))
        for provider in ("claude", "codex"):
            with self.subTest(provider=provider):
                link.unlink()
                target = self.put(f".{provider}/plugins/cache/linked/SKILL.md", "# Example\n").parent
                link.symlink_to(target, target_is_directory=True)
                adapter = Claude(self.home)
                self.assertNotIn(str(link), [s["path"] for s in adapter.skill_inventory()])
                self.assertTrue(any("cache" in warning for warning in adapter.warnings))

    def test_broken_and_non_directory_links_are_skipped_with_warnings(self):
        root = self.home / ".agents/skills"
        root.mkdir(parents=True)
        for name, target in [("broken", self.home / "missing"), ("file", self.put("ordinary.md", "# Example\n"))]:
            (root / name).symlink_to(target)
        adapter = Codex(self.home)
        self.assertEqual(adapter.skill_inventory(), [])
        self.assertTrue(any("broken" in warning for warning in adapter.warnings))
        self.assertTrue(any("non-directory" in warning for warning in adapter.warnings))

    def test_nested_policy_directory_or_file_link_is_refused(self):
        link, target = self.link_skill()
        for relative in ("agents", "agents/openai.yaml"):
            with self.subTest(relative=relative):
                other = self.put("other/openai.yaml", "display_name: Untouched\n")
                nested = target / relative
                nested.parent.mkdir(parents=True, exist_ok=True)
                nested.symlink_to(other.parent if relative == "agents" else other)
                runner = self.run_profile(self.profile_data)
                self.assertStatuses(runner, ["pending"])
                self.assertTrue(any("nested symlink" in w for r in runner.results for w in r.get("warnings", [])))
                self.assertEqual(read_text(other), "display_name: Untouched\n")
                self.assertEqual(runner.planner.state["changes"], [])
                nested.unlink()

    def test_nested_skill_file_link_is_skipped(self):
        link, target = self.link_skill()
        source = target / "SKILL.md"
        source.unlink()
        source.symlink_to(self.put("other-skill.md", "# Example\n"))
        adapter = Codex(self.home)
        self.assertEqual(adapter.skill_inventory(), [])
        self.assertTrue(any("symlink skill file" in w for w in adapter.warnings))

    def test_repointed_link_remove_is_drift_even_with_force(self):
        link, target = self.link_skill()
        self.run_profile(self.profile_data)
        policy = target / "agents/openai.yaml"
        written = policy.read_bytes()
        other = self.put("other/linked/SKILL.md", "# Example\n").parent
        other_policy = self.put("other/linked/agents/openai.yaml", "display_name: Untouched\n")
        link.unlink()
        link.symlink_to(other, target_is_directory=True)
        for force in (False, True):
            planner = Planner(self.home, False, force)
            self.assertEqual(planner.remove("skill-visibility"), {"codex": "drifted"})
            self.assertEqual(policy.read_bytes(), written)
            self.assertEqual(read_text(other_policy), "display_name: Untouched\n")
            self.assertEqual(self.policy_record(planner)["file"], str(policy))

    def test_repointed_link_apply_is_drift_without_writing_new_target(self):
        link, target = self.link_skill()
        self.run_profile(self.profile_data)
        other = self.put("other/linked/SKILL.md", "# Example\n").parent
        link.unlink()
        link.symlink_to(other, target_is_directory=True)
        runner = self.run_profile(self.profile_data, force=True)
        self.assertStatuses(runner, ["drifted"])
        self.assertFalse((other / "agents/openai.yaml").exists())
        self.assertTrue((target / "agents/openai.yaml").exists())

    def test_removed_link_blocks_restoration(self):
        link, target = self.link_skill()
        self.run_profile(self.profile_data)
        link.unlink()
        self.assertEqual(Planner(self.home, False, True).remove("skill-visibility"), {"codex": "drifted"})
        self.assertTrue((target / "agents/openai.yaml").is_file())

    def test_hand_edit_kept_until_force_and_unrelated_edits_retained(self):
        link, target = self.link_skill()
        policy = self.put(str(target.relative_to(self.home)) + "/agents/openai.yaml", "display_name: Example\n")
        self.run_profile(self.profile_data)
        policy.write_text(read_text(policy).replace("false", "true").replace("Example", "Edited"))
        self.assertEqual(Planner(self.home, False).remove("skill-visibility"), {"codex": "drifted"})
        self.assertIn("allow_implicit_invocation: true", read_text(policy))
        self.assertEqual(Planner(self.home, False, True).remove("skill-visibility"), {"codex": "applied"})
        self.assertEqual(read_text(policy), "display_name: Edited\n")

    def test_recovery_refuses_repointed_link(self):
        link, target = self.link_skill()
        adapter = Codex(self.home)
        change = next(c for c in adapter.set_skill_visibility({"linked": "user_only"}) if c.format == "yaml-policy")
        planner = Planner(self.home, False)
        with patch.object(planner, "_write", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                planner.apply("skill-visibility", "codex", change)
        other = self.put("other/linked/SKILL.md", "# Example\n").parent
        link.unlink()
        link.symlink_to(other, target_is_directory=True)
        recovered = Planner(self.home, False, True)
        self.assertIn("drifted recovery", recovered.recovery[0])
        self.assertEqual(len(recovered.state["pending"]), 1)
        self.assertFalse((target / "agents/openai.yaml").exists())
        self.assertFalse((other / "agents/openai.yaml").exists())

    def test_nested_link_added_after_apply_blocks_removal(self):
        link, target = self.link_skill()
        self.run_profile(self.profile_data)
        (target / "agents").rename(target / "original-agents")
        other = self.put("other/openai.yaml", "display_name: Untouched\n").parent
        (target / "agents").symlink_to(other, target_is_directory=True)
        self.assertEqual(Planner(self.home, False, True).remove("skill-visibility"), {"codex": "drifted"})
        self.assertEqual(read_text(other / "openai.yaml"), "display_name: Untouched\n")

    def test_plan_is_read_only_for_linked_policy(self):
        link, target = self.link_skill()
        runner = self.run_profile(self.profile_data, "plan")
        self.assertStatuses(runner, ["applied"])
        self.assertGreater(runner.planner.count, 0)
        self.assertFalse((target / "agents/openai.yaml").exists())
        self.assertFalse(runner.planner.path.exists())
