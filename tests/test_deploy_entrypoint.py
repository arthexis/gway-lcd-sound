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
        for name in ("dirname", "mkdir", "flock"):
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
            str(ROOT / "scripts/release_activation.py"), "verify",
            "--home", str(self.home), "--prefix", str(self.home / ".local/share/gway-lcd-sound"),
            "--bin-dir", str(self.home / ".local/bin"), "--unit-dir", str(self.home / ".config/systemd/user"),
            "--man-dir", str(self.home / ".local/share/man/man1"), "--canonical",
        ])
        self.log.unlink()
        self.assertEqual(self.deploy("--verify", "--no-restart").returncode, 2)
        self.assertFalse(self.log.exists())

    def test_install_requires_ansible(self):
        result = self.deploy()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ansible-playbook is required", result.stderr)
        self.assertFalse(self.log.exists())

    def test_install_delegates_to_one_role_and_preserves_verbosity(self):
        (self.fakebin / "python3").symlink_to(sys.executable)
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

    def test_reject_unsafe_options_without_ansible_or_lock(self):
        self.fake("ansible-playbook", 'echo unexpected > "$LOG"')
        for args in (("--check",), ("-e", "gway_lcd_sound_prefix=/tmp/elsewhere"),
                     ("-i", "other,"), ("-c", "ssh"), ("--start-at-task", "Activate"),
                     ("--tags", "all"), ("--syntax-check", "--diff")):
            with self.subTest(args=args):
                self.assertEqual(self.deploy(*args).returncode, 2)
                self.assertFalse(self.log.exists())
                self.assertFalse((self.home / ".local/state").exists())

    def test_informational_modes_do_not_acquire_lock(self):
        self.fake("ansible-playbook", """printf '%s\\n' "$@" > "$LOG" """)
        for mode in ("--syntax-check", "--list-tasks", "--version", "--help"):
            with self.subTest(mode=mode):
                self.assertEqual(self.deploy(mode).returncode, 0)
                self.assertEqual(self.log.read_text().splitlines()[-1], mode)
                self.assertFalse((self.home / ".local/state").exists())


if __name__ == "__main__":
    unittest.main()
