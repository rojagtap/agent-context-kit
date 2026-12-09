import os
import subprocess
import sys
from unittest.mock import patch

from test_kit import HomeTest, REPO


class InstallTests(HomeTest):
    def setUp(self):
        super().setUp()
        (self.bin / "python3").symlink_to(sys.executable)
        self.target = self.home / ".local/bin/agent-context-kit"
        self.profile = self.home / ".config/agent-context-kit/profile.toml"

    def install(self, *args):
        return subprocess.run(["/bin/sh", str(REPO / "install.sh"), *args],
                              env=os.environ.copy(), capture_output=True, text=True)

    def test_install_is_idempotent_and_does_not_apply(self):
        first = self.install()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(self.target.readlink(), REPO / "bin/agent-context-kit")
        self.assertEqual(self.profile.read_bytes(), (REPO / "profiles/example.toml").read_bytes())
        self.assertEqual(self.profile.with_name("instructions.example.md").read_bytes(),
                         (REPO / "profiles/instructions.example.md").read_bytes())
        self.assertIn("Edit", first.stdout)
        self.assertIn(" plan", first.stdout)
        self.assertIn(" apply", first.stdout)
        self.profile.write_text("# user profile\n")
        before = self.target.lstat().st_mtime_ns
        second = self.install()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.profile.read_text(), "# user profile\n")
        self.assertEqual(self.target.lstat().st_mtime_ns, before)
        self.assertFalse((self.home / ".local/state").exists())
        self.assertFalse((self.home / ".local/share").exists())
        self.assertFalse((self.home / ".claude").exists())
        self.assertFalse((self.home / ".codex").exists())
        help_result = subprocess.run([str(self.target), "--help"], env=os.environ.copy(),
                                     capture_output=True, text=True)
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn("--override", help_result.stdout)

    def test_custom_bin_dir_and_uninstall_only_own_link(self):
        custom = self.home / "custom bin"
        self.assertEqual(self.install("--bin-dir", str(custom)).returncode, 0)
        target = custom / "agent-context-kit"
        profile_bytes = self.profile.read_bytes()
        result = self.install("--bin-dir", str(custom), "--uninstall")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(target.is_symlink())
        self.assertIn("remove --all", result.stdout)
        self.assertEqual(self.profile.read_bytes(), profile_bytes)
        self.assertEqual(self.install("--uninstall", "--bin-dir", str(custom)).returncode, 0)
        target.symlink_to(self.home / "other-tool")
        self.assertEqual(self.install("--uninstall", "--bin-dir", str(custom)).returncode, 0)
        self.assertEqual(target.readlink(), self.home / "other-tool")
        target.unlink()
        target.write_text("user command\n")
        self.assertEqual(self.install("--uninstall", "--bin-dir", str(custom)).returncode, 0)
        self.assertEqual(target.read_text(), "user command\n")

    def test_refuse_existing_file_or_foreign_symlink(self):
        self.target.parent.mkdir(parents=True)
        self.target.write_text("user command\n")
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Refusing to overwrite", result.stderr)
        self.assertEqual(self.target.read_text(), "user command\n")
        self.assertFalse(self.profile.exists())
        self.target.unlink()
        self.target.symlink_to(self.home / "missing-command")
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(self.target.readlink(), self.home / "missing-command")

    def test_preserve_existing_profile_and_instruction_symlinks(self):
        self.profile.parent.mkdir(parents=True)
        self.profile.symlink_to(self.home / "missing-profile")
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(self.profile.readlink(), self.home / "missing-profile")
        self.assertFalse((self.home / "missing-profile").exists())
        self.profile.unlink()
        instructions = self.profile.with_name("instructions.example.md")
        instructions.symlink_to(self.home / "missing-instructions")
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(instructions.readlink(), self.home / "missing-instructions")
        self.assertFalse((self.home / "missing-instructions").exists())

    def test_reject_old_or_missing_python_before_writing(self):
        (self.bin / "python3").unlink()
        self.put("bin/python3", "#!/bin/sh\nexit 1\n", 0o755)
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("3.11", result.stderr)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.profile.exists())
        with patch.dict(os.environ, {"PATH": str(self.home / "empty-bin")}):
            result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("3.11", result.stderr)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.profile.exists())

    def test_invalid_arguments_do_not_write(self):
        for args in (("--bin-dir",), ("--bin-dir", ""), ("--unknown",)):
            with self.subTest(args=args):
                self.assertNotEqual(self.install(*args).returncode, 0)
                self.assertFalse(self.target.exists())
                self.assertFalse(self.profile.exists())
