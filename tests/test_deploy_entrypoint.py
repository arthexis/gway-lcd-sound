"""Isolated shell entrypoint contract; never install or prune real releases."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class DeployEntrypointTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.fakebin = self.home / "bin"
        self.fakebin.mkdir()
        for name in ("dirname", "mkdir", "flock", "mktemp", "rm"):
            (self.fakebin / name).symlink_to(shutil.which(name))
        self.fake("id", "echo 1000")
        self.log = self.home / "calls"
        self.env = {
            **os.environ,
            "HOME": str(self.home),
            "PATH": str(self.fakebin),
            "LOG": str(self.log),
        }

    def fake(self, name, script):
        path = self.fakebin / name
        path.write_text("#!/bin/sh\n" + script + "\n")
        path.chmod(0o755)

    def fake_controller(self):
        # This fixture exercises argument forwarding, not controller discovery.
        # Ansibler tests the real interpreter probe and actual playbook runs.
        self.fake("controller-python", """
case "$3" in
  */controller_probe.py) printf '%s\n' "$0" ;;
  -c) echo 2.14.18 ;;
  -m) shift 4; exec ansible-playbook "$@" ;;
  *) exit 2 ;;
esac
""")
        self.env["ANSIBLER_CONTROLLER_PYTHON"] = str(self.fakebin / "controller-python")

    def deploy(self, *args):
        return subprocess.run(
            ["/bin/sh", str(ROOT / "deploy.sh"), *args],
            env=self.env, capture_output=True, text=True, timeout=10,
        )

    def test_prune_does_not_require_ansible(self):
        self.fake("python3", """printf '%s\\n' "$@" > "$LOG" """)
        result = self.deploy("--prune", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.log.read_text().splitlines(),
            [str(ROOT / "scripts/release_prune.py"), "--json"],
        )
        self.assertFalse((self.home / ".local/state").exists())

    def test_verify_does_not_require_ansible_and_cannot_override_layout(self):
        self.fake("python3", """printf '%s\n' "$@" > "$LOG" """)
        result = self.deploy("--verify")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log.read_text().splitlines(), [
            str(ROOT / "scripts/deployment_lock.py"), "run", "--", "python3",
            str(ROOT / "scripts/release_activation.py"), "verify", "--canonical",
        ])
        self.log.unlink()
        self.assertEqual(self.deploy("--verify", "--no-restart").returncode, 2)
        self.assertFalse(self.log.exists())

    def test_invalid_options_without_ansible_are_usage_errors(self):
        for args in (("--check",), ("--syntax-check", "-v"), ("--verify", "-v")):
            with self.subTest(args=args):
                self.assertEqual(self.deploy(*args).returncode, 2)
                self.assertFalse(self.log.exists())
                self.assertFalse((self.home / ".local/state").exists())

    def test_real_verify_uses_canonical_paths_not_compatibility_environment(self):
        if os.geteuid() == 0:
            self.skipTest("requires non-root owner")
        (self.fakebin / "python3").symlink_to(sys.executable)
        self.env["GWAY_LCD_SOUND_PREFIX"] = str(self.home / "other")
        self.env["GWAY_LCD_SOUND_BIN_DIR"] = str(self.home / "other-bin")
        other = self.home / "other"
        other.mkdir()
        (other / "current").symlink_to("/not-an-owned-release")
        result = self.deploy("--verify")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("No active LCD Sound release", result.stderr)
        self.assertEqual((other / "current").readlink(), Path("/not-an-owned-release"))
        self.assertFalse((self.home / "other-bin").exists())
        self.assertFalse((self.home / ".local/share/gway-lcd-sound").exists())

    def test_compatibility_internal_mode_requires_real_lock(self):
        if os.geteuid() == 0:
            self.skipTest("requires non-root owner")
        (self.fakebin / "python3").symlink_to(sys.executable)
        # Neither the historical --locked token nor the helper's subcommand
        # can bypass kernel lock verification.
        for command in (
            ["/bin/bash", str(ROOT / "scripts/deploy/install.sh"), "--locked", "install"],
            [sys.executable, str(ROOT / "scripts/release_activation.py"), "compatibility", "install"],
        ):
            with self.subTest(command=command):
                result = subprocess.run(command, env=self.env, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse((self.home / ".local/state").exists())
                self.assertFalse((self.home / ".local/share/gway-lcd-sound").exists())

    def test_install_requires_ansible(self):
        (self.fakebin / "python3").symlink_to(sys.executable)
        self.fake("controller-python", "echo 'Ansible core missing'; exit 1")
        self.env["ANSIBLER_CONTROLLER_PYTHON"] = str(self.fakebin / "controller-python")
        result = self.deploy()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No compatible installed Ansible controller", result.stderr)
        self.assertFalse(self.log.exists())

    def test_install_delegates_to_one_role_and_preserves_verbosity(self):
        (self.fakebin / "python3").symlink_to(sys.executable)
        self.fake_controller()
        self.fake("ansible-playbook",
                  """printf '%s\\n' "$ANSIBLE_ROLES_PATH" "$@" > "$LOG" """)
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log.read_text().splitlines(), [
            str(ROOT / "ansible/roles"),
            str(ROOT / "ansible/playbooks/install.yml"),
            "-i", "localhost,", "-c", "local",
        ])
        result = self.deploy("-vv")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log.read_text().splitlines(), [
            str(ROOT / "ansible/roles"),
            str(ROOT / "ansible/playbooks/install.yml"),
            "-i", "localhost,", "-c", "local", "-vv",
        ])

    def test_profiles_only_select_owner_local_install(self):
        (self.fakebin / "python3").symlink_to(sys.executable)
        self.fake_controller()
        self.fake("ansible-playbook", """printf '%s\n' "$@" > "$LOG" """)
        for profile in ("auto", "sender-only", "local-renderer"):
            with self.subTest(profile=profile):
                result = self.deploy("--profile", profile, "-v")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.log.read_text().splitlines(), [
                    str(ROOT / "ansible/playbooks/install.yml"), "-i", "localhost,", "-c", "local",
                    "-e", f"gway_lcd_sound_profile={profile}", "-v",
                ])

    def test_profiles_cannot_select_privileged_or_partial_operations(self):
        self.fake_controller()
        self.fake("ansible-playbook", 'echo unexpected > "$LOG"')
        for args in ((), ("mcp",), ("music-audio",), ("sender-only", "--verify"),
                     ("auto", "--prune"), ("auto", "--list-tags"), ("auto", "-e", "a=b"),
                     ("local-renderer", "--profile", "auto")):
            with self.subTest(args=args):
                self.assertEqual(self.deploy("--profile", *args).returncode, 2)
                self.assertFalse(self.log.exists())
                self.assertFalse((self.home / ".local/state").exists())

    def test_reject_unsafe_options_without_ansible_or_lock(self):
        self.fake_controller()
        self.fake("ansible-playbook", 'echo unexpected > "$LOG"')
        for args in (("--check",), ("-e", "gway_lcd_sound_prefix=/tmp/elsewhere"),
                     ("-i", "other,"), ("-c", "ssh"), ("--start-at-task", "Activate"),
                     ("--tags", "all"), ("--syntax-check", "--diff")):
            with self.subTest(args=args):
                self.assertEqual(self.deploy(*args).returncode, 2)
                self.assertFalse(self.log.exists())
                self.assertFalse((self.home / ".local/state").exists())

    def test_informational_modes_do_not_acquire_lock(self):
        self.fake_controller()
        self.fake("ansible-playbook", """printf '%s\\n' "$@" > "$LOG" """)
        for mode in ("--syntax-check", "--list-tasks", "--version", "--help"):
            with self.subTest(mode=mode):
                self.assertEqual(self.deploy(mode).returncode, 0)
                self.assertEqual(self.log.read_text().splitlines()[-1], mode)
                self.assertFalse((self.home / ".local/state").exists())


if __name__ == "__main__":
    unittest.main()
