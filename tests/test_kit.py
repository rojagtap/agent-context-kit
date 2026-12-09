import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.adapters import Claude, Codex, Copilot, OpenCode
from kit.cli import main
from kit.core import Planner, read_text
from kit.features import FEATURES
from kit.formats import ABSENT, block, edit, read_value
from kit.launcher import argv
from kit.model import Change, NeutralEvent
from kit.runner import Runner, load_profile

REPO = Path(__file__).resolve().parents[1]
# Resolved before tests replace PATH; used only by the opt-in real-CLI check.
REAL_CODEX = shutil.which("codex")


class HomeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ack-test-")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.env = patch.dict(os.environ, {"HOME": str(self.home), "PATH": str(self.bin) + os.pathsep + "/usr/bin:/bin",
                                           "ACK_DISABLE": ""})
        self.env.start()
        self.addCleanup(self.env.stop)

    def put(self, relative, text, mode=None):
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        if mode is not None:
            path.chmod(mode)
        return path

    def binary(self, name):
        return self.put("bin/" + name, '#!/bin/sh\nprintf "1.2.3\\n"\n', 0o755)

    def profile(self, *features, providers=("claude", "codex")):
        for provider in providers:
            self.binary("fake-" + provider)
        source = self.put("instructions.md", "Keep it short.\n")
        return {"bin_dir": str(self.bin), "project_dir": str(self.home / "project"),
                "providers": {name: {"binary": "fake-" + name, "mcp-default-off": {"launcher": name + "-context"}}
                              for name in providers},
                "features": {name: {"enabled": True, **{
                    "context-checkpoint": {"threshold_tokens": 10, "freshness_seconds": 60},
                    "instruction-files": {"user_source": str(source)},
                    "orchestrate": {"routing": {}},
                    "tool-nudge": {"rules": [{"marker": "project.marker", "command_regex": "grep", "advice": "Navigate symbols."}]},
                }.get(name, {})} for name in features}}

    def run_profile(self, profile, action="apply", force=False):
        runner = Runner(self.home, profile, action != "apply", force)
        runner.run(action)
        return runner

    def assertStatuses(self, runner, expected):
        self.assertEqual([r["status"] for r in runner.results if r["status"] != "disabled"], expected)


class CoreTests(HomeTest):
    def test_json_apply_twice(self):
        path = self.put("settings.json", '{ "other":  7, "feature": false }\n')
        change = Change(path, "json", ("feature",), True)
        first = Planner(self.home, False)
        self.assertEqual(first.apply("test", "provider", change), "change")
        second = Planner(self.home, False)
        self.assertEqual(second.apply("test", "provider", change), "same")
        self.assertEqual(second.count, 0)
        self.assertEqual(read_text(path), '{ "other":  7, "feature": true }\n')

    def test_json_restore_bytes(self):
        original = '{\n "a": { "owned": [ 1,  2 ], "keep": 1e2 },\n "b": true\n}\n'
        path = self.put("settings.json", original)
        planner = Planner(self.home, False)
        planner.apply("test", "provider", Change(path, "json", ("a", "owned"), []))
        planner.remove("test")
        self.assertEqual(path.read_bytes(), original.encode())

    def test_json_restore_with_unrelated_edit(self):
        path = self.put("settings.json", '{ "owned": [ 1,  2 ], "keep":  7 }\n')
        planner = Planner(self.home, False)
        planner.apply("test", "provider", Change(path, "json", ("owned",), []))
        path.write_text(read_text(path).replace('"keep":  7', '"keep":  9'))
        self.assertEqual(Planner(self.home, False).remove("test"), {"provider": "applied"})
        self.assertEqual(read_text(path), '{ "owned": [ 1,  2 ], "keep":  9 }\n')

    def test_deleted_json_value_restores_raw_with_other_edit(self):
        path = self.put("settings.json", '{ "owned": [ 1,  2 ], "keep":  7 }\n')
        Planner(self.home, False).apply("test", "provider", Change(path, "json", ("owned",), ABSENT))
        path.write_text(read_text(path).replace('"keep":  7', '"keep":  9'))
        Planner(self.home, False).remove("test")
        self.assertIn('"owned": [ 1,  2 ]', read_text(path))
        self.assertIn('"keep":  9', read_text(path))

    def test_new_file_removed(self):
        path = self.home / "new.json"
        planner = Planner(self.home, False)
        planner.apply("test", "provider", Change(path, "json", ("a", "b"), 1))
        planner.remove("test")
        self.assertFalse(path.exists())

    def test_update_then_remove_preserves_another_features_key(self):
        original = '{ "first": 0, "keep":  7 }\n'
        path = self.put("settings.json", original)
        planner = Planner(self.home, False)
        planner.apply("first-feature", "provider", Change(path, "json", ("first",), 1))
        planner.apply("second-feature", "provider", Change(path, "json", ("second",), 2))
        planner.apply("first-feature", "provider", Change(path, "json", ("first",), 3))
        planner.remove("first-feature")
        self.assertEqual(json.loads(read_text(path)), {"first": 0, "keep": 7, "second": 2})
        planner.remove("second-feature")
        self.assertEqual(read_text(path), original)

    def test_same_planner_detects_intervening_hand_edit(self):
        path = self.put("settings.json", '{"value":1}\n')
        change = Change(path, "json", ("value",), 2)
        planner = Planner(self.home, False)
        planner.apply("test", "provider", change)
        path.write_text('{"value":3}\n')
        self.assertEqual(planner.apply("test", "provider", change), "drifted")

    def test_new_parent_pruned_with_unrelated_edit(self):
        path = self.put("settings.json", '{"keep":1}\n')
        planner = Planner(self.home, False)
        planner.apply("test", "provider", Change(path, "json", ("new", "leaf"), True))
        path.write_text(read_text(path).replace('"keep":1', '"keep":2'))
        Planner(self.home, False).remove("test")
        self.assertEqual(json.loads(read_text(path)), {"keep": 2})

    def test_drift_preserved_and_force(self):
        path = self.put("settings.json", '{"value":1}\n')
        change = Change(path, "json", ("value",), 2)
        Planner(self.home, False).apply("test", "provider", change)
        path.write_text('{"value":3}\n')
        planner = Planner(self.home, False)
        self.assertEqual(planner.apply("test", "provider", change), "drifted")
        self.assertEqual(planner.remove("test"), {"provider": "drifted"})
        self.assertEqual(json.loads(read_text(path))["value"], 3)
        Planner(self.home, False, True).apply("test", "provider", change)
        Planner(self.home, False).remove("test")
        self.assertEqual(json.loads(read_text(path))["value"], 1)

    def test_backup_is_original_and_once(self):
        path = self.put("settings.json", '{"value":1}\n')
        planner = Planner(self.home, False)
        planner.apply("test", "provider", Change(path, "json", ("value",), 2))
        planner.apply("test", "provider", Change(path, "json", ("other",), 3))
        backups = list((planner.root / "backups").rglob("settings.json"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), b'{"value":1}\n')
        self.assertEqual(planner.path.stat().st_mode & 0o777, 0o600)

    def test_dry_run_never_writes(self):
        path = self.put("settings.json", '{"value":1}\n')
        planner = Planner(self.home)
        planner.apply("test", "provider", Change(path, "json", ("value",), 2))
        self.assertEqual(json.loads(read_text(path))["value"], 1)
        self.assertFalse(planner.root.exists())
        self.assertTrue(planner.diffs)

    def test_markdown_outside_block_unchanged(self):
        path = self.put("instructions.md", "outside without newline")
        planner = Planner(self.home, False)
        planner.apply("test", "provider", Change(path, "markdown", "test", block("test", "inside")))
        planner.remove("test")
        self.assertEqual(read_text(path), "outside without newline")

    def test_markdown_unrelated_edit_retained(self):
        original = "prefix\n" + block("test", "old") + "suffix\n"
        path = self.put("instructions.md", original)
        Planner(self.home, False).apply("test", "provider", Change(path, "markdown", "test", block("test", "new")))
        path.write_text(read_text(path).replace("suffix", "changed suffix"))
        Planner(self.home, False).remove("test")
        self.assertEqual(read_text(path), original.replace("suffix", "changed suffix"))

    def test_malformed_markdown_rejected(self):
        with self.assertRaises(ValueError):
            edit("<!-- agent-context-kit:begin test -->", "markdown", "test", "new")

    def test_toml_comments_and_restore(self):
        original = '# header\n[server]\nvalue = true # keep\nother = "same"\n'
        path = self.put("config.toml", original)
        Planner(self.home, False).apply("test", "provider", Change(path, "toml", ("server", "value"), False))
        self.assertIn("# header", read_text(path))
        self.assertIn("# keep", read_text(path))
        self.assertIn('other = "same"', read_text(path))
        path.write_text(read_text(path).replace('other = "same"', 'other = "changed"'))
        Planner(self.home, False).remove("test")
        self.assertEqual(read_text(path), original.replace('other = "same"', 'other = "changed"'))

    def test_toml_new_key_exact_restore(self):
        original = '# keep\n[server]\ncommand = "example"\n'
        path = self.put("config.toml", original)
        planner = Planner(self.home, False)
        planner.apply("test", "provider", Change(path, "toml", ("server", "enabled"), False))
        planner.remove("test")
        self.assertEqual(path.read_bytes(), original.encode())

    def test_toml_literal_and_multiline_restore_with_other_edit(self):
        original = "# head\n[section]\nowned = 'literal' # note\nother = 1\n"
        path = self.put("config.toml", original)
        Planner(self.home, False).apply("test", "provider", Change(path, "toml", ("section", "owned"), "new"))
        path.write_text(read_text(path).replace("other = 1", "other = 2"))
        Planner(self.home, False).remove("test")
        self.assertEqual(read_text(path), original.replace("other = 1", "other = 2"))

    def test_markdown_append_separator_owned(self):
        path = self.put("instructions.md", "outside without newline")
        Planner(self.home, False).apply("test", "provider", Change(path, "markdown", "test", block("test", "inside")))
        path.write_text(read_text(path).replace("outside", "edited outside"))
        Planner(self.home, False).remove("test")
        self.assertEqual(read_text(path), "edited outside without newline")

    def test_yaml_created_policy_removed_with_unrelated_edit(self):
        original = "display_name: Example\n"
        path = self.put("openai.yaml", original)
        Planner(self.home, False).apply("test", "provider", Change(path, "yaml-policy", "policy.allow_implicit_invocation",
                                                                     "  allow_implicit_invocation: false\n"))
        path.write_text(read_text(path).replace("Example", "Edited"))
        Planner(self.home, False).remove("test")
        self.assertEqual(read_text(path), original.replace("Example", "Edited"))

    def test_symlink_create_restore(self):
        path = self.home / "bin/link"
        planner = Planner(self.home, False)
        planner.apply("test", "provider", Change(path, "symlink", "file", str(self.home / "missing")))
        self.assertTrue(path.is_symlink())
        planner.remove("test")
        self.assertFalse(path.is_symlink())

    def test_configuration_symlink_rejected(self):
        target = self.put("real.json", "{}")
        link = self.home / "link.json"
        link.symlink_to(target)
        with self.assertRaises(ValueError):
            Planner(self.home, False).apply("test", "provider", Change(link, "json", ("a",), 1))
        self.assertEqual(read_text(target), "{}")


class AdapterTests(HomeTest):
    def test_full_adapter_interface(self):
        methods = ("detect", "capabilities", "settings_targets", "mcp_servers", "set_mcp_default", "launcher",
                   "set_skill_visibility", "set_output_style", "install_hook", "instruction_file", "context_size")
        for adapter in (Claude(self.home), Codex(self.home), Copilot(self.home), OpenCode(self.home)):
            for method in methods:
                self.assertTrue(callable(getattr(adapter, method)))

    def test_stubs_detect_and_unsupported(self):
        profile = self.profile("mcp-default-off", "context-checkpoint", providers=("copilot", "opencode", "unknown"))
        runner = self.run_profile(profile)
        self.assertStatuses(runner, ["unsupported"] * 6)
        self.assertTrue(Copilot(self.home, options={"binary": "fake-copilot"}).detect()["installed"])
        self.assertEqual(OpenCode(self.home).capabilities(), set())

    def test_claude_launch_only_selected(self):
        self.put(".claude.json", json.dumps({"mcpServers": {"a": {"command": "a"}, "b": {"command": "b"}}}))
        adapter = Claude(self.home)
        command = adapter.launcher(["a"])
        self.assertIn("--strict-mcp-config", command)
        self.assertEqual(json.loads(command[-1].removeprefix("--mcp-config=")), {"mcpServers": {"a": {"command": "a"}}})
        self.assertEqual(json.loads(adapter.launcher([])[-1].removeprefix("--mcp-config=")), {"mcpServers": {}})

    def test_codex_launch_disables_unselected(self):
        self.put(".codex/config.toml", '[mcp_servers.a]\ncommand="a"\n[mcp_servers.b]\ncommand="b"\n')
        command = Codex(self.home).launcher(["b"])
        self.assertIn('mcp_servers.a.enabled=false', command)
        self.assertIn('mcp_servers.b.enabled=true', command)
        self.assertNotIn('"', "".join(command))

    def test_codex_launch_refuses_names_outside_bare_keys(self):
        self.put(".codex/config.toml", '[mcp_servers."a.b"]\ncommand="a"\n')
        with self.assertRaises(ValueError):
            Codex(self.home).launcher([])

    @unittest.skipUnless(REAL_CODEX and os.environ.get("ACK_REAL_CODEX"),
                         "set ACK_REAL_CODEX=1 to check against the installed codex (real HOME only)")
    def test_codex_accepts_generated_server_switch(self):
        # Runs the real codex under the real HOME; `mcp list` only loads config.
        home = Path(os.environ["ACK_REAL_HOME"])
        names = tomllib.loads(read_text(home / ".codex/config.toml")).get("mcp_servers", {})
        if not names:
            self.skipTest("no Codex MCP servers configured")
        name = next(iter(names))
        command = argv({"binary": REAL_CODEX, "servers": list(names), "server_args": ["-c", "mcp_servers.{name}.enabled={enabled}"]},
                       [name], ["mcp", "list", "--json"])
        result = subprocess.run(command, capture_output=True, text=True, timeout=60,
                                env={**os.environ, "HOME": str(home)})
        self.assertEqual(result.returncode, 0, result.stderr)
        listed = {item["name"]: item for item in json.loads(result.stdout)}
        self.assertEqual(set(listed), set(names))
        self.assertTrue(listed[name]["enabled"])

    def test_launcher_unknown_rejected(self):
        for provider, servers in (("claude", {}), ("codex", [])):
            with self.assertRaises(ValueError):
                argv({"provider": provider, "binary": "unused", "servers": servers}, ["missing"], [])

    def test_launcher_lists_servers_without_starting_provider(self):
        profile = self.profile("mcp-default-off")
        for name in ("claude", "codex"):
            self.put("bin/fake-" + name, "#!" + sys.executable + "\nprint('STARTED')\n", 0o755)
        self.put(".claude.json", '{"mcpServers":{"b":{"command":"b"},"a":{"command":"a"}}}')
        self.put(".codex/config.toml", '[mcp_servers.b]\ncommand="b"\n[mcp_servers.a]\ncommand="a"\n')
        self.assertStatuses(self.run_profile(profile), ["applied", "applied"])
        for name in ("claude", "codex"):
            for args in (["--mcp", "list"], ["--mcp"]):
                with self.subTest(provider=name, args=args):
                    result = subprocess.run([str(self.bin / (name + "-context")), *args],
                                            text=True, capture_output=True, env=os.environ.copy())
                    self.assertEqual((result.returncode, result.stdout), (0, "a\nb\n"), result.stderr)

    def test_generated_launchers_run_through_symlinks(self):
        profile = self.profile("mcp-default-off")
        for name in ("claude", "codex"):
            self.put("bin/fake-" + name, "#!" + sys.executable + "\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n", 0o755)
        self.put(".claude.json", '{"mcpServers":{"a":{"command":"a"},"b":{"command":"b"}}}')
        self.put(".codex/config.toml", '[mcp_servers.a]\ncommand="a"\n[mcp_servers.b]\ncommand="b"\n')
        self.assertStatuses(self.run_profile(profile), ["applied", "applied"])
        for name in ("claude", "codex"):
            result = subprocess.run([str(self.bin / (name + "-context")), "--mcp", "a", "question"],
                                    text=True, capture_output=True, env=os.environ.copy())
            self.assertEqual(result.returncode, 0, result.stderr)
            command = json.loads(result.stdout)
            self.assertEqual(command[-1], "question")
            if name == "claude":
                self.assertEqual(set(json.loads(command[1].removeprefix("--mcp-config="))["mcpServers"]), {"a"})
            else:
                self.assertIn('mcp_servers.a.enabled=true', command)
                self.assertIn('mcp_servers.b.enabled=false', command)

    def test_codex_launcher_reads_servers_live(self):
        profile = self.profile("mcp-default-off", providers=("codex",))
        listing = self.home / "listing.json"
        # The fake codex answers `mcp list --json` from a file and otherwise prints its arguments.
        self.put("bin/fake-codex", "#!" + sys.executable + "\nimport json, sys\n"
                 "if sys.argv[1:] == ['mcp', 'list', '--json']:\n"
                 f"    sys.stdout.write(open({str(listing)!r}).read()); sys.exit()\n"
                 "print(json.dumps(sys.argv[1:]))\n", 0o755)
        self.put(".codex/config.toml", '[mcp_servers.a]\ncommand="a"\n[mcp_servers.b]\ncommand="b"\n')
        entry = lambda name, enabled, kind="stdio": {"name": name, "enabled": enabled, "transport": {"type": kind}}
        listing.write_text(json.dumps([entry("a", False), entry("b", False)]))
        self.assertStatuses(self.run_profile(profile), ["applied"])
        launcher = str(self.bin / "codex-context")
        call = lambda *args: subprocess.run([launcher, *args], text=True, capture_output=True, env=os.environ.copy())
        run = lambda *args: json.loads(call(*args).stdout)
        # After apply: b removed, and a plugin added c (stdio) and h (http), both on and absent from config.toml.
        listing.write_text(json.dumps([entry("a", False), entry("c", True), entry("h", True, "streamable_http")]))
        off_c = ["-c", 'mcp_servers.c.command="true"', "-c", "mcp_servers.c.enabled=false"]
        off_h = ["-c", 'mcp_servers.h.url="http://127.0.0.1:9"', "-c", "mcp_servers.h.enabled=false"]
        # A plugin server has no config entry, so it is turned off with a placeholder of its own transport.
        self.assertEqual(run("--mcp", "none", "q"), off_c + off_h + ["q"])
        self.assertEqual(run("--mcp", "a", "q"), ["-c", "mcp_servers.a.enabled=true"] + off_c + off_h + ["q"])
        # A requested server that is already on needs no flag.
        self.assertEqual(run("--mcp", "c", "q"), off_h + ["q"])
        # A transport without a known placeholder keeps the plain flag, as before placeholders existed.
        listing.write_text(json.dumps([entry("w", True, "websocket")]))
        self.assertEqual(run("q"), ["-c", "mcp_servers.w.enabled=false", "q"])
        # An unreadable listing falls back to the servers saved at apply.
        listing.write_text("not json")
        self.assertEqual(run("q"), ["-c", "mcp_servers.a.enabled=false", "-c", "mcp_servers.b.enabled=false", "q"])
        self.assertEqual(self.run_profile(profile).planner.count, 0)

    def test_claude_launcher_reads_servers_live_and_leaves_shared_list(self):
        profile = self.profile("mcp-default-off", providers=("claude",))
        self.put("bin/fake-claude", "#!" + sys.executable + "\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n", 0o755)
        original = '{"mcpServers":{"a":{"url":"old"}}}'
        self.put(".claude.json", original)
        self.assertStatuses(self.run_profile(profile), ["applied"])
        self.assertEqual(read_text(self.home / ".claude.json"), original)
        # Another tool rewrites the shared list after apply; the launcher sees the current entry.
        self.put(".claude.json", '{"mcpServers":{"a":{"url":"new"},"b":{"url":"b"}}}')
        launcher = str(self.bin / "claude-context")
        run = lambda *args: subprocess.run([launcher, *args], text=True, capture_output=True, env=os.environ.copy())
        command = json.loads(run("--mcp", "b", "mcp", "list").stdout)
        self.assertEqual(command[:2], ["--strict-mcp-config", '--mcp-config={"mcpServers": {"b": {"url": "b"}}}'])
        self.assertEqual(command[2:], ["mcp", "list"])
        self.assertEqual(json.loads(run("question").stdout)[1], '--mcp-config={"mcpServers": {}}')
        self.assertEqual(json.loads(run("--mcp", "none", "question").stdout), json.loads(run("question").stdout))
        self.assertEqual(run("--mcp", "list").stdout, "a\nb\n")
        for explicit in (["--strict-mcp-config", "--mcp-config", "f.json"], ["--mcp-config=f.json", "x"]):
            self.assertEqual(json.loads(run(*explicit).stdout), explicit)
        self.assertEqual(self.run_profile(profile).planner.count, 0)

    def test_launcher_name_already_on_path_refused(self):
        profile = self.profile("mcp-default-off", providers=("claude",))
        self.binary("claude-context")
        self.assertStatuses(self.run_profile(profile), ["error"])
        self.assertIn("already on PATH", self.run_profile(profile, "plan").results[0]["detail"])
        self.assertFalse((self.home / ".local/share/agent-context-kit/launchers").exists())

    def test_alias_block_owned_and_restored(self):
        rc = self.put(".zshrc", "export KEEP=1")
        profile = self.profile("mcp-default-off", providers=("claude",))
        profile["providers"]["claude"]["mcp-default-off"].update(rc_file=str(rc), aliases=["fake-claude"])
        self.assertStatuses(self.run_profile(profile), ["applied"])
        text = read_text(rc)
        self.assertIn(f"alias fake-claude={self.bin / 'claude-context'}\n", text)
        self.assertTrue(text.startswith("export KEEP=1\n# agent-context-kit:begin mcp-default-off claude\n"))
        self.assertEqual(self.run_profile(profile).planner.count, 0)
        self.assertStatuses(self.run_profile(profile, "verify"), ["applied"])
        Planner(self.home, False).remove("mcp-default-off")
        self.assertEqual(read_text(rc), "export KEEP=1")

    def test_alias_requires_rc_file(self):
        profile = self.profile("mcp-default-off", providers=("claude",))
        profile["providers"]["claude"]["mcp-default-off"]["aliases"] = ["claude"]
        self.assertStatuses(self.run_profile(profile), ["error"])

    def test_upgrade_restores_recorded_server_removals_without_fighting_later_entries(self):
        self.put(".claude.json", '{"mcpServers":{"a":{"url":"a"},"b":{"url":"b"}},"keep":1}')
        planner = Planner(self.home, False)
        for name in ("a", "b"):
            planner.apply("mcp-default-off", "claude", Change(self.home / ".claude.json", "json", ("mcpServers", name), ABSENT))
        # Another tool re-adds b after the old removal; a stays removed.
        self.put(".claude.json", '{"mcpServers":{"b":{"url":"b2"}},"keep":1}')
        runner = self.run_profile(self.profile("mcp-default-off", providers=("claude",)))
        self.assertStatuses(runner, ["applied"])
        self.assertEqual(json.loads(read_text(self.home / ".claude.json"))["mcpServers"], {"b": {"url": "b2"}, "a": {"url": "a"}})
        self.assertTrue(any("released changed key" in w for w in runner.results[0]["warnings"]))
        owned = [r["key_or_block"] for r in Planner(self.home).state["changes"] if r["format"] == "json"]
        self.assertEqual(owned, [])

    def test_adapter_changes_do_not_write(self):
        self.put(".claude.json", '{"mcpServers":{"a":{"command":"example"}}}')
        self.put(".codex/config.toml", '[mcp_servers.a]\ncommand="example"\n')
        for adapter in (Claude(self.home), Codex(self.home)):
            before = {str(t.file): read_text(t.file) for t in adapter.settings_targets()}
            adapter.set_mcp_default(set())
            adapter.set_output_style("plain")
            adapter.install_hook(NeutralEvent.TURN_END, "example --ack-owner=turn_end")
            after = {str(t.file): read_text(t.file) for t in adapter.settings_targets()}
            self.assertEqual(before, after)

    def test_claude_visibility_values(self):
        changes = Claude(self.home).set_skill_visibility({"a": "on", "b": "name_only", "c": "user_only", "d": "off"})
        self.assertEqual([c.value for c in changes], ["on", "name-only", "user-invocable-only", "off"])

    def test_codex_skill_scopes(self):
        profile = self.profile("skill-visibility", providers=("codex",))
        self.put(".codex/skills/a/SKILL.md", "# a\n")
        self.put("project/.agents/skills/b/SKILL.md", "# b\n")
        original = 'display_name: "Example"\npolicy:\n  allow_implicit_invocation: true # original\n  other: unchanged\n'
        self.put(".codex/skills/a/agents/openai.yaml", original)
        profile["features"]["skill-visibility"].update(user={"a": "name_only"}, project={"b": "off"})
        runner = self.run_profile(profile)
        self.assertStatuses(runner, ["applied"])
        config = tomllib.loads(read_text(self.home / ".codex/config.toml"))["skills"]["config"]
        self.assertEqual(len(config), 2)
        self.assertEqual([item["enabled"] for item in config], [True, False])
        yaml = read_text(self.home / ".codex/skills/a/agents/openai.yaml")
        self.assertIn("allow_implicit_invocation: false", yaml)
        self.assertIn("other: unchanged", yaml)
        second = self.run_profile(profile)
        self.assertEqual(second.planner.count, 0)
        Planner(self.home, False).remove("skill-visibility")
        self.assertEqual(read_text(self.home / ".codex/skills/a/agents/openai.yaml"), original)

    def test_hook_commands_use_python3_from_path(self):
        # An absolute interpreter path breaks hooks when that Python is removed, and changes Codex trust hashes.
        profile = self.profile("tool-nudge", providers=("claude",))
        profile["features"]["tool-nudge"]["rules"] = [{"marker": "m", "command_regex": "x", "advice": "a"}]
        self.assertStatuses(self.run_profile(profile), ["applied"])
        commands = [hook["command"] for groups in json.loads(read_text(self.home / ".claude/settings.json"))["hooks"].values()
                    for group in groups for hook in group["hooks"]]
        self.assertTrue(commands)
        self.assertTrue(all(command.startswith("python3 ") for command in commands), commands)

    def test_installed_scripts_parse_on_python_3_9(self):
        # Hooks and launchers run under whatever python3 is first on PATH, which can be the macOS 3.9.
        import ast
        for name in ("hooks.py", "hook_wrapper.py", "launcher.py"):
            with self.subTest(name=name):
                ast.parse(read_text(REPO / "kit" / name), feature_version=(3, 9))

    def test_launchers_hide_unlisted_skills_per_session(self):
        profile = self.profile("mcp-default-off", "skill-visibility")
        profile["features"]["skill-visibility"].update(new_skills="hidden", user={"listed": "user_only"})
        skill = lambda root, name: self.put(f"{root}/{name}/SKILL.md", f"---\nname: {name}\ndescription: d\n---\nx\n")
        for root in (".claude/skills", ".agents/skills"):
            skill(root, "listed")
        for name in ("bin/fake-claude", "bin/fake-codex"):
            self.put(name, "#!" + sys.executable + "\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n", 0o755)
        self.put(".codex/config.toml", "")
        self.assertStatuses(self.run_profile(profile), ["applied", "applied", "applied", "applied"])
        # Skills added after apply: a user skill and a project skill found above the session folder.
        for root in (".claude/skills", ".agents/skills"):
            skill(root, "new-user")
            skill("project/" + root, "new-project")
        cwd = self.home / "project/sub"
        cwd.mkdir(parents=True)
        run = lambda name, *args: json.loads(subprocess.run([str(self.bin / name), *args], cwd=cwd, text=True,
                                                            capture_output=True, env=os.environ.copy(), check=True).stdout)
        claude = run("claude-context", "q")
        settings = json.loads(next(a for a in claude if a.startswith("--settings=")).removeprefix("--settings="))
        # Callable by /name, hidden from the model; the listed skill keeps its profile entry.
        self.assertEqual(settings, {"skillOverrides": {"new-project": "user-invocable-only", "new-user": "user-invocable-only"}})
        codex = run("codex-context", "q")
        hidden = sorted(a for a in codex if a.startswith("skills.config="))
        self.assertEqual(len(hidden), 1)
        self.assertEqual(sorted(str(Path(entry.split('"')[1]).resolve()) for entry in hidden[0].split("path=")[1:]),
                         sorted(str((self.home / root / "SKILL.md").resolve()) for root in
                                (".agents/skills/new-user", "project/.agents/skills/new-project")))
        self.assertIn("enabled=false", hidden[0])
        # A profile entry may use the skill's name: field rather than its folder name.
        self.put(".claude/skills/folder-name/SKILL.md", "---\nname: Display Name\ndescription: d\n---\nx\n")
        profile["features"]["skill-visibility"]["keep"] = ["Display Name"]
        self.run_profile(profile)
        claude = run("claude-context", "q")
        self.assertNotIn("folder-name", next(a for a in claude if a.startswith("--settings=")))
        del profile["features"]["skill-visibility"]["keep"]
        shutil.rmtree(self.home / ".claude/skills/folder-name")
        self.run_profile(profile)
        # A skill present in two Codex user folders is loaded from both, so both copies are turned off.
        skill(".codex/skills", "new-user")
        twice = next(a for a in run("codex-context", "q") if a.startswith("skills.config="))
        self.assertEqual(twice.count("new-user/SKILL.md"), 2)
        # --skills keeps named skills on for one session.
        claude = run("claude-context", "--skills", "new-user", "q")
        settings = json.loads(next(a for a in claude if a.startswith("--settings=")).removeprefix("--settings="))
        self.assertEqual(settings, {"skillOverrides": {"new-project": "user-invocable-only"}})
        self.assertEqual(claude[-1], "q")
        # A caller's own --settings is left alone: no second settings argument is added.
        self.assertEqual([a for a in run("claude-context", "--settings", "{}", "q") if a.startswith("--settings")], ["--settings"])
        self.assertEqual(self.run_profile(profile).planner.count, 0)

    def test_claude_launcher_hides_synced_skills(self):
        profile = self.profile("mcp-default-off", "skill-visibility")
        profile["features"]["skill-visibility"].update(new_skills="hidden", keep=["kept"])
        skill = lambda root, name: self.put(f"{root}/{name}/SKILL.md", f"---\nname: {name}\ndescription: d\n---\nx\n")
        for name in ("synced-a", "kept"):
            skill(".claude/skills/synced/group-one", name)
        skill(".claude/skills/synced/group-two", "synced-b")
        skill(".agents/skills/synced/group-one", "codex-synced")
        for name in ("bin/fake-claude", "bin/fake-codex"):
            self.put(name, "#!" + sys.executable + "\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n", 0o755)
        self.put(".codex/config.toml", "")
        self.run_profile(profile)
        run = lambda name: json.loads(subprocess.run([str(self.bin / name), "q"], cwd=self.home, text=True,
                                                     capture_output=True, env=os.environ.copy(), check=True).stdout)
        claude = run("claude-context")
        settings = json.loads(next(a for a in claude if a.startswith("--settings=")).removeprefix("--settings="))
        # The synced container folder itself is not a skill; kept skills stay visible.
        self.assertEqual(settings, {"skillOverrides": {"synced-a": "user-invocable-only",
                                                       "synced-b": "user-invocable-only"}})
        # Codex turns synced skills off by SKILL.md path.
        hidden = next(a for a in run("codex-context") if a.startswith("skills.config="))
        self.assertEqual([Path(entry.split('"')[1]) for entry in hidden.split("path=")[1:]],
                         [self.home / ".agents/skills/synced/group-one/codex-synced/SKILL.md"])
        self.assertIn("enabled=false", hidden)
        self.assertEqual(self.run_profile(profile).planner.count, 0)

    def test_launchers_leave_skills_alone_without_new_skills(self):
        profile = self.profile("mcp-default-off", "skill-visibility")
        self.put(".claude/skills/new-user/SKILL.md", "---\nname: new-user\ndescription: d\n---\nx\n")
        self.put("bin/fake-claude", "#!" + sys.executable + "\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n", 0o755)
        self.put(".codex/config.toml", "")
        self.run_profile(profile)
        result = json.loads(subprocess.run([str(self.bin / "claude-context"), "q"], text=True, capture_output=True,
                                           env=os.environ.copy(), check=True).stdout)
        self.assertFalse(any(a.startswith("--settings") for a in result))

    def test_codex_trust_state_does_not_move_hooks_inline(self):
        self.put(".codex/config.toml", '[hooks.state."/x/hooks.json:stop:0:0"]\ntrusted_hash = "sha256:a"\n')
        changes = Codex(self.home).install_hook(NeutralEvent.TURN_END, "command --ack-owner=turn_end")
        self.assertEqual({c.file.name for c in changes}, {"hooks.json"})

    def test_codex_inline_hooks(self):
        self.put(".codex/config.toml", '# comment\n[hooks]\nStop = []\n')
        changes = Codex(self.home).install_hook(NeutralEvent.PRE_COMPACT, "command --ack-owner=pre_compact")
        self.assertEqual(changes[0].format, "toml")
        self.assertEqual(changes[0].key_or_block, ("hooks", "PreCompact"))


class RunnerTests(HomeTest):
    def test_all_features_twice_and_remove(self):
        self.put(".claude.json", '{ "mcpServers": {"a":{"command":"example"}}, "keep":  1 }\n')
        self.put(".claude/settings.json", '{ "keep":  2 }\n')
        self.put(".codex/config.toml", '# preserve\n[mcp_servers.a]\ncommand="example"\n')
        initial = {p: p.read_bytes() for p in self.home.rglob("*") if p.is_file()}
        enabled = [name for name in FEATURES if name != "fleet"]
        profile = self.profile(*enabled)
        first = self.run_profile(profile)
        self.assertStatuses(first, ["applied"] * (2 * len(enabled)))
        self.assertGreater(first.planner.count, 0)
        second = self.run_profile(profile)
        self.assertStatuses(second, ["applied"] * (2 * len(enabled)))
        self.assertEqual(second.planner.count, 0)
        verify = self.run_profile(profile, "verify")
        self.assertStatuses(verify, ["applied"] * (2 * len(enabled)))
        for feature in reversed(enabled):
            self.assertNotIn("error", Planner(self.home, False).remove(feature).values())
        for path, value in initial.items():
            self.assertEqual(path.read_bytes(), value)
        self.assertEqual(Planner(self.home).state["changes"], [])

    def test_missing_provider_does_not_stop_other(self):
        profile = self.profile("instruction-files")
        profile["providers"]["claude"]["binary"] = "absent-test-binary"
        runner = self.run_profile(profile)
        self.assertStatuses(runner, ["pending", "applied"])
        self.assertTrue((self.home / ".codex/AGENTS.md").exists())
        self.assertFalse((self.home / ".claude/CLAUDE.md").exists())

    def test_failure_does_not_stop_other_features(self):
        profile = self.profile("mcp-default-off", "instruction-files", providers=("claude",))
        profile["providers"]["claude"]["mcp-default-off"]["launcher"] = "../escape"
        runner = self.run_profile(profile)
        self.assertStatuses(runner, ["error", "applied"])
        self.assertTrue((self.home / ".claude/CLAUDE.md").exists())

    def test_missing_skill_pending_and_other_feature_applies(self):
        profile = self.profile("skill-visibility", "instruction-files", providers=("codex",))
        profile["features"]["skill-visibility"]["user"] = {"missing": "off"}
        runner = self.run_profile(profile)
        self.assertStatuses(runner, ["pending", "applied"])

    def test_status_drift_preserved(self):
        profile = self.profile("instruction-files", providers=("claude",))
        self.run_profile(profile)
        path = self.home / ".claude/CLAUDE.md"
        path.write_text(read_text(path).replace("Keep it short.", "Hand edit."))
        runner = self.run_profile(profile, "status")
        self.assertStatuses(runner, ["drifted"])
        self.run_profile(profile)
        self.assertIn("Hand edit.", read_text(path))

    def test_minimum_version_pending(self):
        profile = self.profile("instruction-files", providers=("claude",))
        profile["providers"]["claude"]["min_version"] = "2.0.0"
        self.assertStatuses(self.run_profile(profile), ["pending"])

    def test_probe_unknown_without_endpoint(self):
        self.assertEqual(FEATURES["mcp-default-off"].needed(Claude(self.home), {}), "unknown")

    def test_probe_native_obsolete(self):
        profile = self.profile("mcp-default-off", providers=("claude",))
        profile["features"]["mcp-default-off"]["probe_endpoint"] = "https://example.invalid/probe"
        with patch("urllib.request.urlopen", return_value=io.BytesIO(b'{"native_support":true}')):
            self.assertStatuses(self.run_profile(profile), ["obsolete"])
        self.assertEqual(Planner(self.home).state["changes"], [])

    def test_fleet_default_disabled(self):
        runner = self.run_profile(self.profile(providers=("claude",)))
        self.assertTrue(all(result["status"] == "disabled" for result in runner.results))

    def test_fleet_installed_skips(self):
        self.binary("fleet")
        profile = self.profile("fleet", providers=("claude",))
        runner = self.run_profile(profile)
        self.assertStatuses(runner, ["obsolete"])
        detail = next(r["detail"] for r in runner.results if r["feature"] == "fleet")
        self.assertEqual(detail, "already installed; nothing to install or remove")

    def test_fleet_missing_never_installs(self):
        profile = self.profile("fleet", providers=("claude",))
        command = [sys.executable, "-c", 'from pathlib import Path; p=Path(' + repr(str(self.bin / "fleet")) + '); p.write_text("#!/bin/sh\\nexit 0\\n"); p.chmod(0o755)']
        profile["features"]["fleet"]["install_command"] = command
        self.assertStatuses(self.run_profile(profile, "plan"), ["pending"])
        self.assertFalse((self.bin / "fleet").exists())
        self.assertStatuses(self.run_profile(profile), ["pending"])
        self.assertFalse((self.bin / "fleet").exists())
        self.assertEqual(self.run_profile(profile).planner.count, 0)

    def test_existing_hooks_retained(self):
        original = '{"hooks":{"Stop":[{"hooks":[{"type":"command","command":"user-command"}]}]},"keep":true}\n'
        path = self.put(".claude/settings.json", original)
        profile = self.profile("context-checkpoint", providers=("claude",))
        self.run_profile(profile)
        self.assertIn("user-command", read_text(path))
        self.assertEqual(self.run_profile(profile).planner.count, 0)
        Planner(self.home, False).remove("context-checkpoint")
        self.assertEqual(read_text(path), original)

    def test_profile_paths_relative_to_profile(self):
        path = self.put("profile/config.toml", 'bin_dir="${HOME}/bin"\n[features.instruction-files]\nuser_source="instructions.md"\n')
        profile = load_profile(path, self.home)
        self.assertEqual(profile["bin_dir"], str(self.bin))
        self.assertEqual(profile["features"]["instruction-files"]["user_source"], str(path.parent / "instructions.md"))

    def test_cli_example_plan_clean(self):
        result = subprocess.run([sys.executable, str(REPO / "bin/agent-context-kit"), "plan", "--profile", str(REPO / "profiles/example.toml")],
                                capture_output=True, text=True, env=os.environ.copy())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pending", result.stdout)
        self.assertIn("unsupported", result.stdout)
        self.assertFalse((self.home / ".local/state").exists())

    def test_cli_error_exit_and_remove_without_profile(self):
        profile = self.profile("instruction-files", providers=("claude",))
        self.run_profile(profile)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["remove", "instruction-files"]), 0)
            self.assertEqual(main(["plan", "--profile", str(self.home / "missing.toml")]), 1)
        self.assertFalse((self.home / ".claude/CLAUDE.md").exists())


class HookTests(HomeTest):
    def invoke(self, provider="claude", event="turn_end", payload=None, options=None, config=None):
        config_path = self.put("hook-config.json", json.dumps(config or {"feature": "context-checkpoint", "provider": provider,
                                 "options": {"threshold_tokens": 10, "freshness_seconds": 60, **(options or {})}}))
        return subprocess.run([sys.executable, str(REPO / "kit/hooks.py"), str(config_path), event],
                              input=json.dumps(payload or self.payload(provider)), text=True, capture_output=True,
                              timeout=5, env=os.environ.copy())

    def payload(self, provider="claude", tokens=11):
        payload = {"session_id": "test-session", "cwd": str(self.home)}
        if provider == "claude":
            path = self.put("transcript.jsonl", json.dumps({"type": "assistant", "message": {"usage": {
                "input_tokens": tokens - 3, "cache_creation_input_tokens": 1, "cache_read_input_tokens": 2}}}) + "\n")
            payload["transcript_path"] = str(path)
        else:
            payload["token_usage"] = {"input_tokens": tokens}
        return payload

    def progress(self, complete=True):
        return self.put("progress/test-session.md", "# Goal\nSave work\n# Findings/Decisions\nA decision\n# Open questions\nNone\n# Next step\n" + ("Continue\n" if complete else "\n"))

    def test_hook_crash_silent_zero(self):
        result = self.invoke(config={"unexpected": True})
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_invalid_input_silent_zero(self):
        result = subprocess.run([sys.executable, str(REPO / "kit/hooks.py"), "missing", "turn_end"],
                                input="invalid", capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_old_handoff_without_growth_stays_silent(self):
        path = self.progress()
        os.utime(path, (time.time() - 10000, time.time() - 10000))
        for provider in ("claude", "codex"):
            with self.subTest(provider=provider):
                for _ in range(3):
                    result = self.invoke(provider, payload=self.payload(provider, tokens=1000))
                    self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_growth_since_write_blocks_once_per_write(self):
        path = self.progress()
        options = {"refresh_growth_tokens": 500}
        for provider in ("claude", "codex"):
            with self.subTest(provider=provider):
                session = "grow-" + provider
                handoff = self.put(f"progress/{session}.md", read_text(path))
                invoke = lambda tokens: self.invoke(provider, payload={**self.payload(provider, tokens), "session_id": session},
                                                    options=options)
                self.assertEqual(invoke(1000).stdout, "")
                self.assertEqual(invoke(1499).stdout, "")
                reason = json.loads(invoke(1500).stdout)["reason"]
                self.assertIn(f"refresh {handoff} (context grew 500 tokens", reason)
                self.assertEqual(invoke(1600).stdout, "")
                os.utime(handoff, (time.time() + 5, time.time() + 5))
                self.assertEqual(invoke(1700).stdout, "")
                self.assertTrue(invoke(2200).stdout)

    def test_handoff_path_stays_at_first_cwd(self):
        moved = self.home / "sub"
        moved.mkdir()
        session = {"session_id": "test-session"}
        self.assertEqual(self.invoke(event="session_start", payload={**session, "cwd": str(self.home)}).stdout, "")
        self.progress()
        result = self.invoke(payload={**self.payload(), "cwd": str(moved)})
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        result = self.invoke(event="pre_compact", payload={**session, "cwd": str(moved), "session_id": "other"})
        self.assertIn(str(moved / "progress/other.md"), json.loads(result.stdout)["reason"])

    def test_complete_fresh_silent(self):
        self.progress()
        for provider in ("claude", "codex"):
            result = self.invoke(provider)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_empty_section_blocks(self):
        self.progress(False)
        result = self.invoke()
        self.assertIn("Next step", json.loads(result.stdout)["reason"])

    def test_below_threshold_silent(self):
        result = self.invoke(payload=self.payload(tokens=9))
        self.assertEqual(result.stdout, "")

    def test_precompact_blocks_without_handoff(self):
        for provider in ("claude", "codex"):
            with self.subTest(provider=provider):
                result = self.invoke(provider, event="pre_compact")
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                reason = f"Before compaction, save a handoff; write {self.home / 'progress/test-session.md'}"
                expected = ({"decision": "block", "reason": reason} if provider == "claude"
                            else {"continue": False, "stopReason": reason})
                self.assertEqual(json.loads(result.stdout), expected)

    def test_stop_retry_never_loops(self):
        for provider in ("claude", "codex"):
            payload = self.payload(provider)
            payload["stop_hook_active"] = True
            self.assertEqual(self.invoke(provider, payload=payload).stdout, "")

    def test_disable_honored(self):
        for value in ("all", "context-checkpoint"):
            with patch.dict(os.environ, {"ACK_DISABLE": value}):
                self.assertEqual(self.invoke().stdout, "")

    def test_latest_assistant_usage(self):
        path = self.put("transcript.jsonl", '\n'.join(json.dumps(value) for value in [
            {"type": "assistant", "message": {"usage": {"input_tokens": 100}}},
            {"type": "assistant", "message": {"usage": {"input_tokens": 9}}},
            {"type": "user", "message": {"usage": {"input_tokens": 100}}}]) + '\n')
        payload = {"session_id": "test-session", "cwd": str(self.home), "transcript_path": str(path)}
        self.assertEqual(self.invoke(payload=payload).stdout, "")

    def test_codex_post_model_usage_from_transcript(self):
        path = self.put("transcript.jsonl", json.dumps({"payload": {"info": {"last_token_usage": {"input_tokens": 20}}}}) + "\n")
        payload = {"session_id": "test-session", "cwd": str(self.home), "transcript_path": str(path)}
        self.assertEqual(json.loads(self.invoke("codex", payload=payload).stdout)["decision"], "block")

    def test_codex_usage_capture_then_stop(self):
        options = {"context_usage_dir": str(self.home / "usage")}
        result = self.invoke("codex", event="model_usage", options=options)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        payload = {"session_id": "test-session", "cwd": str(self.home)}
        result = self.invoke("codex", payload=payload, options=options)
        self.assertEqual(json.loads(result.stdout)["decision"], "block")
        self.progress()
        self.assertEqual(self.invoke("codex", payload=payload, options=options).stdout, "")

    def test_precompact_without_usage_requires_handoff(self):
        payload = {"session_id": "test-session", "cwd": str(self.home)}
        self.assertIn("handoff", json.loads(self.invoke("codex", event="pre_compact", payload=payload).stdout)["stopReason"])

    def test_precompact_missing_transcript_still_checks_handoff(self):
        payload = {"session_id": "test-session", "cwd": str(self.home), "transcript_path": str(self.home / "missing")}
        result = self.invoke(event="pre_compact", payload=payload)
        self.assertEqual(json.loads(result.stdout)["decision"], "block")

    def test_tool_nudge_marker_and_regex(self):
        config = {"feature": "tool-nudge", "provider": "claude", "options": {"rules": [
            {"marker": "project.marker", "command_regex": "grep", "advice": "Navigate symbols."}]}}
        payload = {"cwd": str(self.home), "tool_name": "Bash", "tool_input": {"command": "grep Symbol"}}
        for provider in ("claude", "codex"):
            with self.subTest(provider=provider, marker=False):
                config["provider"] = provider
                self.assertEqual(self.invoke(event="pre_tool", config=config, payload=payload).stdout, "")
        self.put("project.marker", "")
        for provider in ("claude", "codex"):
            with self.subTest(provider=provider, marker=True):
                config["provider"] = provider
                response = self.invoke(event="pre_tool", config=config, payload=payload)
                self.assertEqual((response.returncode, response.stderr), (0, ""))
                self.assertEqual(json.loads(response.stdout), {"hookSpecificOutput": {
                    "hookEventName": "PreToolUse", "additionalContext": "Navigate symbols."}})

    def test_tool_nudge_finds_marker_above_cwd_or_in_named_folder(self):
        self.put("repo/project.marker", "")
        (self.home / "repo/src/deep").mkdir(parents=True)
        (self.home / "other").mkdir()
        config = {"feature": "tool-nudge", "provider": "codex", "options": {"rules": [
            {"marker": "project.marker", "command_regex": "rg", "advice": "Navigate symbols."}]}}
        # Shape captured from a live Codex unified-exec call: tool_name Bash, tool_input.command.
        cases = {(str(self.home / "repo/src/deep"), "rg -n Symbol ."): True,
                 (str(self.home), "rg -n --glob '*.java' Symbol repo/src"): True,
                 (str(self.home), f"rg -n Symbol {self.home / 'repo'}"): True,
                 (str(self.home), "rg -n Symbol ."): False,
                 (str(self.home), "rg -n Symbol other"): False,
                 (str(self.home), "rg -n Symbol 'unbalanced"): False}
        for (cwd, command), fires in cases.items():
            with self.subTest(cwd=cwd, command=command):
                payload = {"session_id": "s", "cwd": cwd, "hook_event_name": "PreToolUse",
                           "tool_name": "Bash", "tool_use_id": "call_1", "tool_input": {"command": command}}
                result = self.invoke(event="pre_tool", config=config, payload=payload)
                self.assertEqual((result.returncode, result.stderr, bool(result.stdout)), (0, "", fires))

    def test_tool_nudge_exclude_regex_suppresses_match(self):
        self.put("project.marker", "")
        config = {"feature": "tool-nudge", "provider": "claude", "options": {"rules": [
            {"marker": "project.marker", "command_regex": r"\bgrep\b.*Symbol", "exclude_regex": r"\.sql\b",
             "advice": "Navigate symbols."}]}}
        cases = {"grep -rn Symbol src": True, "grep -n Symbol db/schema.sql": False,
                 "grep -n Symbol a.java\necho db/x.sql": False}
        for command, fires in cases.items():
            with self.subTest(command=command):
                payload = {"cwd": str(self.home), "tool_name": "Bash", "tool_input": {"command": command}}
                self.assertEqual(bool(self.invoke(event="pre_tool", config=config, payload=payload).stdout), fires)
                self.assertEqual(self.invoke(event="pre_tool", config=config,
                                            payload={**payload, "tool_name": "Read"}).stdout, "")

    def test_session_path_traversal_never_read(self):
        payload = self.payload()
        payload["session_id"] = "../escape"
        self.assertIn("unavailable", json.loads(self.invoke(payload=payload).stdout)["reason"])


class DenylistTests(HomeTest):
    def test_optional_denylist(self):
        path = os.environ.get("ACK_DENYLIST")
        if not path:
            self.skipTest("ACK_DENYLIST is unset")
        denied = [line.strip() for line in Path(path).read_text().splitlines() if line.strip()]
        hits = []
        # In a checkout, tracked files are what gets exported; a copy without git (an archive) is checked whole.
        tracked = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z"], capture_output=True, text=True)
        names = (tracked.stdout.split("\0") if tracked.returncode == 0
                 else [str(path.relative_to(REPO)) for path in REPO.rglob("*") if "__pycache__" not in path.parts])
        for file in (REPO / name for name in names if name):
            if not file.is_file():
                continue
            data = file.read_bytes()
            hits.extend(f"{file.relative_to(REPO)}: {term}" for term in denied if term.encode() in data)
        self.assertEqual(hits, [], "forbidden strings found:\n" + "\n".join(hits))


if __name__ == "__main__":
    unittest.main()
