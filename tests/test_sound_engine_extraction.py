"""Contracts for the importable playback engine and compatibility shell."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

GWAY = Path(__file__).resolve().parents[1] / "scripts" / "gway"
sys.path.insert(0, str(GWAY))
from sound_engine import catalogue, player  # noqa: E402


class SoundEngineExtractionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        bindir = self.root / "bin"
        bindir.mkdir()
        self.runtime = self.root / "runtime"
        self.runtime.mkdir(mode=0o700)
        self.cleanup_log = self.root / "gpio-cleanups"
        pinctrl = bindir / "pinctrl"
        pinctrl.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$CLEANUP_LOG"\n')
        pinctrl.chmod(0o700)
        self.env = {
            **os.environ,
            "HOME": str(self.root),
            "XDG_RUNTIME_DIR": str(self.runtime),
            "XDG_STATE_HOME": str(self.root / "state"),
            "GWAY_SOUND_EVENT_DB": str(self.root / "events.sqlite3"),
            "GWAY_SOUND_GPIO_MUTE_FILE": str(self.runtime / "muted"),
            "NODE_SOUND_GPIO_MUTE_FILE": str(self.runtime / "muted"),
            "GWAY_SOUND_BACKEND_LOG": str(self.root / "backend.log"),
            "PATH": str(bindir) + os.pathsep + os.environ["PATH"],
            "PYTHONPATH": str(GWAY),
            "CLEANUP_LOG": str(self.cleanup_log),
        }

    def run_sound(self, args, *, module=False):
        argv = ([sys.executable, "-m", "sound_engine.cli"] if module else
                ["bash", str(GWAY / "sound.sh")])
        return subprocess.run(argv + args, env=self.env, cwd=self.root,
                              text=True, capture_output=True, timeout=10)

    def test_readonly_shell_modes_do_not_reset_gpio(self):
        for args in ([], ["list"], ["ls"], ["--help"], ["ok", "--dry-run"],
                     ["--event", "Stop", "--source", "codex", "--resolve"],
                     ["--list-motifs"], ["--pattern-json", "[[440,0.1,0]]", "--dry-run"]):
            with self.subTest(args=args):
                result = self.run_sound(args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(self.cleanup_log.exists(), result.stderr)

    def test_shell_and_module_keep_same_cli_output(self):
        sequence = json.dumps({"format": "gway-piano-v1", "notes": [[440, 0.1, 0]]})
        for args in (["list"], ["ok", "--dry-run"],
                     ["alert", "--dry-run"], ["--event", "Stop", "--source", "codex", "--resolve"],
                     ["--event", "unknown", "--source", "unknown"],
                     ["--sequence", sequence, "--dry-run"], ["--list-motifs"],
                     ["--backend", "audio", "--repeat", "0"]):
            with self.subTest(args=args):
                legacy = self.run_sound(args)
                module = self.run_sound(args, module=True)
                self.assertEqual((legacy.returncode, legacy.stdout, legacy.stderr),
                                 (module.returncode, module.stdout, module.stderr))

    def test_custom_preview_does_not_mutate_builtin_catalogue(self):
        before = dict(catalogue.PATTERNS)
        args = SimpleNamespace(pin=18, volume=0.42, backend="gpio", device="", dry_run=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            player.play_custom("custom", ((440, 0.1, 0),), args)
        self.assertIn("__custom_preview__: source motif - 440Hz/100ms", out.getvalue())
        self.assertEqual(before, catalogue.PATTERNS)

    def test_explicit_pattern_survives_backend_failure_without_catalogue_mutation(self):
        before = dict(catalogue.PATTERNS)
        args = SimpleNamespace(pin=18, volume=0.42, backend="audio", device="", dry_run=False)
        with mock.patch.object(player, "playback_muted", return_value=False), \
             mock.patch.object(player, "log_backend"), \
             mock.patch.object(player, "play_audio_pattern", side_effect=RuntimeError("fake backend")) as backend:
            with self.assertRaisesRegex(RuntimeError, "fake backend"):
                player.play_custom("custom", ((440, 0.1, 0),), args)
        backend.assert_called_once_with("__custom_preview__", ((440, 0.1, 0),),
                                        volume=0.42, device="")
        self.assertEqual(before, catalogue.PATTERNS)


if __name__ == "__main__":
    unittest.main()
