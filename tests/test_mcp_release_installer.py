"""Offline tests for opt-in SHA-pinned release installation and failure recovery."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/deploy/install-mcp-release.py"
GWAY = SCRIPT.parent.parent / "gway"
spec = importlib.util.spec_from_file_location("mcp_release_installer", SCRIPT)
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


@unittest.skipIf(os.geteuid() == 0, "MCP staging requires a non-root owner")
class McpReleaseInstallerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        env = patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        self.releases = self.home / ".local/share/gway-lcd-sound/mcp-releases"
        self.source = self.root / "source"
        self.source.mkdir()
        self.git("init", "-q")
        payload = self.source / "scripts/gway"
        payload.mkdir(parents=True)
        # Exercise the real provider and launcher, including their metadata probe.
        for name in ("lcd-sound-mcp", "lcd_sound_mcp.py", "sound_sequence.py"):
            (payload / name).write_bytes((GWAY / name).read_bytes())
        # Metadata enumeration cannot call these hardware-facing dispatchers.
        for name in ("gway-lcd-sound", "lcd_control.py", "sound.sh"):
            path = payload / name
            path.write_text("#!/bin/sh\nexit 99\n")
            path.chmod(0o755)
        self.dependency = payload / "sound_engine/events.py"
        self.dependency.parent.mkdir()
        self.dependency.write_text("EVENT = 1\n")
        self.revision = self.commit("fixture")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.source), *args], text=True).strip()

    def commit(self, message):
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def install(self, revision=None, releases=None):
        return installer.install(self.source, releases or self.releases, revision or self.revision)

    def test_install_second_convergence_and_tamper_detection(self):
        self.assertTrue(self.install())
        target = self.releases / self.revision
        dependency = target / "scripts/gway/sound_engine/events.py"
        self.assertEqual(dependency.read_text(), "EVENT = 1\n")
        self.assertFalse(self.install())
        self.assertFalse(list(self.releases.glob(".staging.*")))
        dependency.write_text("tampered")
        with self.assertRaisesRegex(ValueError, "immutable release content or executable mode mismatch"):
            self.install()
        self.assertEqual(dependency.read_text(), "tampered")

    def test_reject_mismatched_sha_and_symlink_root(self):
        wrong = "0" * 40 if self.revision != "0" * 40 else "1" * 40
        with self.assertRaisesRegex(ValueError, "checkout changed after preflight"):
            self.install(wrong)
        with self.assertRaisesRegex(ValueError, "invalid_full_sha"):
            self.install(self.revision[:12])
        self.assertFalse(self.releases.exists())
        outside = self.root / "outside"
        outside.mkdir()
        sentinel = outside / "owner-data"
        sentinel.write_text("do not modify")
        with self.assertRaisesRegex(ValueError, "canonical owner directory"):
            self.install(releases=outside)
        self.releases.parent.mkdir(parents=True)
        self.releases.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "unsafe owner directory"):
            self.install()
        self.assertTrue(self.releases.is_symlink())
        self.assertEqual(list(outside.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_text(), "do not modify")

    def test_failure_before_promotion_keeps_previous_release(self):
        self.assertTrue(self.install())
        prior = self.releases / self.revision
        marker = prior / ".mcp-release-digest"
        previous_digest = marker.read_bytes()
        self.dependency.write_text("EVENT = 2\n")
        revision2 = self.commit("second")
        original_probe = installer.pre.probe_mcp

        def fail_on_staging(root):
            original_probe(root)
            if root.name.startswith(".staging."):
                raise RuntimeError("injected_validation_failure")

        with patch.object(installer.pre, "probe_mcp", side_effect=fail_on_staging):
            with self.assertRaisesRegex(RuntimeError, "injected_validation_failure"):
                self.install(revision2)
        self.assertEqual(list(self.releases.iterdir()), [prior])
        self.assertEqual(marker.read_bytes(), previous_digest)
        self.assertEqual((prior / "scripts/gway/sound_engine/events.py").read_text(), "EVENT = 1\n")
        self.assertFalse((self.releases / revision2).exists())


if __name__ == "__main__":
    unittest.main()
