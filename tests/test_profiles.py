import contextlib
import io

from kit.cli import main
from kit.runner import load_profile
from test_kit import HomeTest


class ProfileTests(HomeTest):
    def test_deep_merge_and_replacement(self):
        base = self.put("base/profile.toml", '''items = ["one", "two"]
scalar = 1
[providers.claude]
enabled = true
[providers.claude.mcp-default-off]
launcher = "base-context"
aliases = ["one", "two"]
[features.context-checkpoint]
enabled = true
threshold_tokens = 100
''')
        local = self.put("local/override.toml", '''items = ["three"]
scalar = { nested = true }
[providers.claude.mcp-default-off]
launcher = "local-context"
aliases = []
[features.context-checkpoint]
threshold_tokens = 200
new_option = 7
[extra]
value = "allowed"
''')
        profile = load_profile(base, self.home, local)
        self.assertEqual(profile["items"], ["three"])
        self.assertEqual(profile["scalar"], {"nested": True})
        self.assertTrue(profile["providers"]["claude"]["enabled"])
        self.assertEqual(profile["providers"]["claude"]["mcp-default-off"],
                         {"launcher": "local-context", "aliases": []})
        self.assertEqual(profile["features"]["context-checkpoint"],
                         {"enabled": True, "threshold_tokens": 200, "new_option": 7})
        self.assertEqual(profile["extra"], {"value": "allowed"})
        local.write_text('scalar = 2\n[providers]\nclaude = false\n')
        profile = load_profile(base, self.home, local)
        self.assertEqual(profile["scalar"], 2)
        self.assertIs(profile["providers"]["claude"], False)

    def test_paths_resolve_per_file_and_expand_home(self):
        base = self.put("base/profile.toml", '''bin_dir = "bin"
project_dir = "${HOME}/project"
[features.instruction-files]
user_source = "instructions.md"
project_source = "~/project.md"
[providers.claude.instruction-files]
addition = "base.md"
''')
        local = self.put("local/override.toml", '''[features.instruction-files]
user_source = "local.md"
[providers.claude.instruction-files]
addition = "~/addition.md"
[providers.claude.mcp-default-off]
rc_file = "shellrc"
[providers.claude]
plugin_skill_roots = ["plugins", "${HOME}/other"]
[features.orchestrate]
mcp_definitions = "servers.json"
[features.skill-visibility.paths]
example = "skills/example"
[features.retired-files]
paths = ["old.md"]
[features.output-style.projects]
"project" = "plain"
''')
        profile = load_profile(base, self.home, local)
        self.assertEqual(profile["bin_dir"], str(base.parent / "bin"))
        self.assertEqual(profile["project_dir"], str(self.home / "project"))
        self.assertEqual(profile["features"]["instruction-files"],
                         {"user_source": str(local.parent / "local.md"),
                          "project_source": str(self.home / "project.md")})
        provider = profile["providers"]["claude"]
        self.assertEqual(provider["instruction-files"]["addition"], str(self.home / "addition.md"))
        self.assertEqual(provider["mcp-default-off"]["rc_file"], str(local.parent / "shellrc"))
        self.assertEqual(provider["plugin_skill_roots"], [str(local.parent / "plugins"), str(self.home / "other")])
        self.assertEqual(profile["features"]["orchestrate"]["mcp_definitions"], str(local.parent / "servers.json"))
        self.assertEqual(profile["features"]["skill-visibility"]["paths"]["example"], str(local.parent / "skills/example"))
        self.assertEqual(profile["features"]["retired-files"]["paths"], [str(local.parent / "old.md")])
        self.assertEqual(profile["features"]["output-style"]["projects"], {str(local.parent / "project"): "plain"})

    def test_optional_default_and_required_explicit_override(self):
        base = self.put("base/profile.toml", "value = 1\n")
        self.assertEqual(load_profile(base, self.home), {"value": 1})
        self.put("base/profile.local.toml", "value = 2\n")
        self.assertEqual(load_profile(base, self.home), {"value": 2})
        explicit = self.put("explicit.toml", "value = 3\n")
        self.assertEqual(load_profile(base, self.home, explicit), {"value": 3})
        with self.assertRaises(FileNotFoundError):
            load_profile(base, self.home, self.home / "missing.toml")
        with contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(main(["plan", "--profile", str(base), "--override", str(self.home / "missing.toml")]), 1)
        self.assertIn("missing.toml", error.getvalue())

    def test_cli_second_apply_with_unchanged_override_has_no_diffs(self):
        self.binary("fake-claude")
        base = self.put("profile.toml", '''[providers.claude]
binary = "fake-claude"
[features.output-style]
enabled = true
default = "Learning"
''')
        local = self.put("profile.local.toml", '[features.output-style]\ndefault = "plain"\n')
        explicit = self.home / "override.toml"
        for args in (["--profile", str(base)], ["--profile", str(base), "--override", str(explicit)]):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["apply", *args]), 0)
            with contextlib.redirect_stdout(io.StringIO()) as second:
                self.assertEqual(main(["apply", *args]), 0)
            self.assertIn("no changes", second.getvalue())
            self.assertNotIn("---", second.getvalue())
            if local.exists():
                local.rename(explicit)
        self.assertIn('"outputStyle": "default"', (self.home / ".claude/settings.json").read_text())
