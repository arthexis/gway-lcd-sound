"""Contracts for the importable playback engine and compatibility shell."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

GWAY = Path(__file__).resolve().parents[1] / "scripts" / "gway"
sys.path.insert(0, str(GWAY))
from sound_engine import catalogue, event_store, music_player, player, runtime  # noqa: E402
from sound_engine.backends import gpio  # noqa: E402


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

    def test_gpio_workdir_restored_after_playback_and_failure(self):
        original = os.getcwd()
        directory = self.root / "gpio"
        hardware = mock.Mock()
        for failure in (None, RuntimeError("fake tone failure")):
            with self.subTest(failure=failure), \
                 mock.patch.dict(os.environ, {"NODE_SOUND_GPIO_WORKDIR": str(directory)}), \
                 mock.patch.object(gpio, "wait_for_gpio_ready"), \
                 mock.patch.object(gpio, "load_gpio", return_value=hardware), \
                 mock.patch.object(gpio, "configure_gpio"), \
                 mock.patch.object(gpio, "reset_gpio") as reset, \
                 mock.patch.object(gpio, "play_tone") as tone:
                def play(*args):
                    self.assertEqual(os.getcwd(), str(directory))
                    if failure:
                        raise failure
                tone.side_effect = play
                if failure:
                    with self.assertRaisesRegex(RuntimeError, "fake tone failure"):
                        gpio.play_gpio_pattern(((440, 0.1, 0),), pin=18, volume=0.42)
                else:
                    self.assertEqual(gpio.play_gpio_pattern(
                        ((440, 0.1, 0),), pin=18, volume=0.42), str(directory))
                self.assertEqual(os.getcwd(), original)
                reset.assert_called_once_with(hardware, 18)

    def test_relative_gpio_workdir_is_not_resolved_again_inside_it(self):
        original = os.getcwd()
        relative = os.path.relpath(self.root / "relative-gpio", original)
        with mock.patch.dict(os.environ, {"NODE_SOUND_GPIO_WORKDIR": relative}):
            with gpio.gpio_workdir() as directory:
                self.assertEqual(directory, str(self.root / "relative-gpio"))
                with mock.patch.object(gpio, "ensure_gpio_workdir",
                                       side_effect=AssertionError("resolved twice")) as resolve:
                    gpio.gpio_ready_error(directory)
                    resolve.assert_not_called()
            with gpio.gpio_workdir(directory):
                self.assertEqual(os.getcwd(), directory)
        self.assertEqual(os.getcwd(), original)

    def test_music_gpio_workdir_restored(self):
        original = os.getcwd()
        directory = self.root / "music-gpio"
        music = SimpleNamespace(pattern=((440, 0.1, 0),))
        args = SimpleNamespace(pin=18, volume=0.42)
        hardware = mock.Mock()

        def interruptible(pattern, callback, muted):
            # Simulate the playback-lock boundary: cwd must be restored
            # before waiting for GPIO, including between slices.
            self.assertEqual(os.getcwd(), original)
            callback(440, 0.1)
            self.assertEqual(os.getcwd(), original)
            callback(440, 0.1)
            return True

        def tone(*unused):
            self.assertEqual(os.getcwd(), str(directory))

        with mock.patch.dict(os.environ, {"NODE_SOUND_GPIO_WORKDIR": os.path.relpath(directory, original)}), \
             mock.patch.object(music_player, "wait_for_gpio_ready"), \
             mock.patch.object(music_player, "load_gpio", return_value=hardware), \
             mock.patch.object(music_player, "configure_gpio"), \
             mock.patch.object(music_player, "reset_gpio") as reset, \
             mock.patch.object(music_player, "mark_noise_alarm_suppressed"), \
             mock.patch.object(music_player, "log_backend"), \
             mock.patch.object(music_player, "play_interruptible", side_effect=interruptible), \
             mock.patch.object(music_player, "play_tone", side_effect=tone) as play:
            music_player.play_music_gpio(music, args)
            self.assertEqual(os.getcwd(), original)
            self.assertEqual(reset.call_count, 2)
            play.side_effect = RuntimeError("fake music failure")
            with self.assertRaisesRegex(RuntimeError, "fake music failure"):
                music_player.play_music_gpio(music, args)
            self.assertEqual(os.getcwd(), original)
            self.assertEqual(reset.call_count, 3)

    def test_legacy_editor_database_survives_engine_initialization(self):
        path = self.root / "events.sqlite3"
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE sounds (name TEXT PRIMARY KEY, notes TEXT NOT NULL)")
            db.execute("CREATE TABLE motifs (source TEXT PRIMARY KEY, notes TEXT NOT NULL, cooldown_seconds REAL NOT NULL DEFAULT 45)")
            db.execute("INSERT INTO sounds VALUES (?, ?)", ("custom", '[[440, 0.1, 0]]'))
            db.execute("INSERT INTO motifs VALUES (?, ?, ?)", ("codex", '[[550, 0.2, 0]]', 17))
        path.chmod(0o600)
        for expected in ("ok", "custom"):
            with event_store.event_session(path) as db:
                self.assertEqual(event_store.custom_pattern("custom", db), ((440, 0.1, 0),))
                self.assertEqual(event_store.motif_for("codex", db), (((550, 0.2, 0),), 17))
                self.assertEqual(event_store.resolve_event("codex", "Stop", db)["sound"], expected)
                db.execute("UPDATE events SET sound='custom' WHERE source='codex' AND event='Stop'")
            with event_store.event_session(path, editor=True) as db:
                self.assertEqual(db.execute("SELECT sound FROM events WHERE source='codex' AND event='Stop'").fetchone(), ("custom",))
        self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_editor_schema_initialization_is_atomic(self):
        path = self.root / "events.sqlite3"
        def fail_after_first_table(db):
            db.execute("CREATE TABLE motifs (source TEXT PRIMARY KEY)")
            raise RuntimeError("schema failure")
        with mock.patch.object(event_store, "initialize_composition_schema",
                               side_effect=fail_after_first_table):
            with self.assertRaisesRegex(RuntimeError, "schema failure"):
                event_store.event_database(path, editor=True)
        with contextlib.closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(), [])
        with event_store.event_session(path, editor=True) as db:
            self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall(),
                             [("motifs",), ("sounds",)])

    def test_event_session_closes_and_rolls_back(self):
        path = self.root / "events.sqlite3"
        with mock.patch.dict(os.environ, {"GWAY_SOUND_EVENT_DB": str(path)}):
            with event_store.event_session() as db:
                db.execute("INSERT INTO sounds VALUES (?, ?)", ("custom", "[]"))
            with self.assertRaisesRegex(RuntimeError, "rollback"):
                with event_store.event_session() as db:
                    db.execute("DELETE FROM sounds WHERE name='custom'")
                    raise RuntimeError("rollback")
            with event_store.event_session() as db:
                self.assertEqual(db.execute("SELECT name FROM sounds").fetchone(), ("custom",))
            with self.assertRaisesRegex(Exception, "closed"):
                db.execute("SELECT 1")

    def test_runtime_settings_follow_environment_after_import(self):
        with mock.patch.dict(os.environ, {"NODE_SOUND_GPIO_PIN": "23",
                                          "GWAY_SOUND_GPIO_PIN": "24",
                                          "NODE_SOUND_AUDIO_GAIN": "1.5"}):
            self.assertEqual(runtime.default_pin(), 23)
            self.assertEqual(runtime.audio_gain(), 1.5)
            os.environ["NODE_SOUND_GPIO_PIN"] = ""
            self.assertEqual(runtime.default_pin(), 24)
            os.environ["NODE_SOUND_AUDIO_GAIN"] = "invalid"
            with self.assertRaises(ValueError):
                runtime.audio_gain()

    def test_invalid_numeric_environment_does_not_prevent_import(self):
        result = subprocess.run(
            [sys.executable, "-c", "import sound_engine.cli"],
            env={**self.env, "NODE_SOUND_GPIO_PIN": "invalid",
                 "NODE_SOUND_AUDIO_GAIN": "invalid",
                 "NODE_SOUND_GPIO_WAIT_SECONDS": "invalid"},
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_custom_preview_does_not_mutate_builtin_catalogue(self):
        before = dict(catalogue.PATTERNS)
        args = SimpleNamespace(pin=18, volume=0.42, backend="gpio", device="", dry_run=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            player.play_custom(((440, 0.1, 0),), args)
        self.assertIn("__custom_preview__: source motif - 440Hz/100ms", out.getvalue())
        self.assertEqual(before, catalogue.PATTERNS)

    def test_explicit_pattern_survives_backend_failure_without_catalogue_mutation(self):
        before = dict(catalogue.PATTERNS)
        args = SimpleNamespace(pin=18, volume=0.42, backend="audio", device="", dry_run=False)
        with mock.patch.object(player, "playback_muted", return_value=False), \
             mock.patch.object(player, "log_backend"), \
             mock.patch.object(player, "play_audio_pattern", side_effect=RuntimeError("fake backend")) as backend:
            with self.assertRaisesRegex(RuntimeError, "fake backend"):
                player.play_custom(((440, 0.1, 0),), args)
        backend.assert_called_once_with("__custom_preview__", ((440, 0.1, 0),),
                                        volume=0.42, device="")
        self.assertEqual(before, catalogue.PATTERNS)


if __name__ == "__main__":
    unittest.main()
