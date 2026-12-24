"""Regression for the installed sound hook after removal of the legacy sound link."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


HOOK = Path(__file__).resolve().parents[1] / "scripts/gway/codex-sound-hook"


class SoundHookResolutionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        release = self.root / "releases/revision/scripts/gway"
        release.mkdir(parents=True)
        shutil.copy2(HOOK, release / HOOK.name)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        self.hook = bin_dir / HOOK.name
        self.hook.symlink_to(release / HOOK.name)
        self.sound = release / "sound.sh"
        self.calls = self.root / "calls"
        self.state = self.root / "state"
        self.journal = self.root / "journal"
        logger = bin_dir / "logger"
        logger.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$JOURNAL_LOG"\n')
        logger.chmod(0o755)
        self.env = {
            **os.environ,
            "CODEX_SOUND_HOOK_STATE_DIR": str(self.state),
            "CODEX_SOUND_HOOK_VOLUME": "0.21",
            "CODEX_SOUND_HOOK_TIMEOUT": "2",
            "CODEX_SOUND_HOOKS_DISABLED": "0",
            "CODEX_SOUND_HOOK_LOCK_WAIT": "0",
            "SOUND_SPY": str(self.calls),
            "JOURNAL_LOG": str(self.journal),
            "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"),
        }
        self.env.pop("CODEX_SOUND_HOOK_SOUND_BIN", None)

    def stub(self, path, name):
        path.write_text(
            '#!/bin/sh\nprintf "%s %s\\n" "' + name + '" "$*" >> "$SOUND_SPY"\n'
        )
        path.chmod(0o755)

    def invoke(self):
        result = subprocess.run(
            ["bash", str(self.hook), "rfid-scan", "ok"],
            env=self.env, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.state / "events.log").exists())
        return self.journal.read_text() if self.journal.exists() else ""

    def test_release_owned_sound_resolves_through_installed_hook_symlink(self):
        self.stub(self.sound, "release")
        self.assertEqual(self.invoke(), "")
        self.assertEqual(self.calls.read_text(), "release ok --volume 0.21\n")

    def test_explicit_override_takes_precedence(self):
        self.stub(self.sound, "release")
        override = self.root / "custom-sound"
        self.stub(override, "override")
        self.env["CODEX_SOUND_HOOK_SOUND_BIN"] = str(override)
        self.assertEqual(self.invoke(), "")
        self.assertEqual(self.calls.read_text(), "override ok --volume 0.21\n")

    def test_missing_release_command_is_logged_and_nonfatal(self):
        log = self.invoke()
        self.assertIn("playback=failed rc=127 reason=executable-unavailable", log)
        self.assertNotIn("playback=ok", log)
        self.assertFalse(self.calls.exists())

    def test_broken_override_does_not_silently_fall_back(self):
        self.stub(self.sound, "release")
        override = self.root / "legacy-sound"
        override.symlink_to(self.root / "missing")
        self.env["CODEX_SOUND_HOOK_SOUND_BIN"] = str(override)
        self.assertIn("playback=failed rc=127 reason=executable-unavailable", self.invoke())
        self.assertFalse(self.calls.exists())

    def test_disabled_hook_still_skips_playback(self):
        self.stub(self.sound, "release")
        self.env["CODEX_SOUND_HOOKS_DISABLED"] = "1"
        self.assertEqual(self.invoke(), "")
        self.assertFalse(self.calls.exists())
