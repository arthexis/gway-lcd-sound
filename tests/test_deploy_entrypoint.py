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

    def test_install_requires_ansible(self):
        result = self.deploy()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ansible-playbook is required", result.stderr)
        self.assertFalse(self.log.exists())

    def test_install_delegates_to_one_role_and_preserves_arguments(self):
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
        result = self.deploy("-e", "example=value with spaces")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log.read_text().splitlines(), [
            str(ROOT / "ansible/roles"),
            str(ROOT / "ansible/playbooks/install.yml"),
            "-i", "localhost,", "-c", "local", "-e", "example=value with spaces",
        ])


if __name__ == "__main__":
    unittest.main()
