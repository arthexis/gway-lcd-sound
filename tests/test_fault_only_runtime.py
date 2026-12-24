"""Verify diagnostic policy without producing sound or touching production files."""
import subprocess
from unittest.mock import Mock

from sound_engine import fault_journal
from sound_engine import config, runtime, state, playback


def test_fault_one_bounded_journal_entry_and_no_arbitrary_exception_text(monkeypatch):
    logger = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(fault_journal.subprocess, "run", logger)
    monkeypatch.setattr(fault_journal, "_last_fault", {})
    monkeypatch.setattr(fault_journal.time, "monotonic", lambda: 10.0)
    fault_journal.fault("gway-lcd-runner", "lcd-write-failed", error_type="OSError\nsecret")
    fault_journal.fault("gway-lcd-runner", "lcd-write-failed")
    logger.assert_called_once()
    assert logger.call_args.args[0][:6] == [
        "logger", "--priority", "user.err", "--tag", "gway-lcd-runner", "--"]
    assert "\n" not in logger.call_args.args[0][-1]
    assert len(logger.call_args.args[0][-1]) <= 190


def test_routine_sound_and_monitor_events_preserve_historical_logs(tmp_path, monkeypatch):
    sink = Mock()
    monkeypatch.setattr(state, "fault", sink)
    monkeypatch.setattr(runtime, "fault", sink)
    historical = tmp_path / "events.log"
    historical.write_text("keep existing evidence\n")
    monkeypatch.setattr(state, "LOG_FILE", historical)
    stamp = historical.stat().st_mtime_ns
    for event in ("baseline", "stopped", "play"):
        state.log(event, event_name="wifi-connect", detail="private detail")
    for message in ("sound=ok backend=audio ok", "skipped=muted", "skipped=within"):
        runtime.log_backend(message)
    assert sink.call_count == 0
    assert historical.stat().st_mtime_ns == stamp
    assert historical.read_text() == "keep existing evidence\n"
    state.log("error", error="private exception")
    state.log("play", event_name="undervoltage", detail="private data")
    runtime.log_backend("secret backend stderr", fault_code="audio-playback-failed")
    assert [c.args for c in sink.call_args_list] == [
        ("gway-event-sound", "monitor-error"),
        ("gway-event-sound", "undervoltage"),
        ("gway-sound-backend", "audio-playback-failed"),
    ]


def test_runtime_paths_and_no_persistent_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert fault_journal.runtime_directory("lcd-lockfile-runner") == tmp_path / "lcd-lockfile-runner"
    missing_runtime = tmp_path / "missing" / "gway-event-sound"
    monkeypatch.setattr(state, "STATE_DIR", missing_runtime)
    monkeypatch.setattr(state, "STATE_FILE", missing_runtime / "state.json")
    report = Mock()
    monkeypatch.setattr(state, "fault", report)
    state.save_state({"snapshot": "transient"})
    assert not missing_runtime.exists()
    report.assert_called_once_with("gway-event-sound", "volatile-state-unavailable",
                                   error_type="FileNotFoundError")


def test_missing_runtime_does_not_disable_confirmed_lcd_hardware(tmp_path, monkeypatch, lcd_module, fake_lcd):
    import argparse
    monkeypatch.setattr(lcd_module, "STATE_DIR", tmp_path)
    monkeypatch.setattr(lcd_module, "WORK_FILE", tmp_path / "unavailable" / "renderer" / "lcd-screen.txt")
    monkeypatch.setattr(lcd_module, "CURRENT_FRAME_FILE", tmp_path / "unavailable" / "renderer" / "lcd-current.json")
    monkeypatch.setattr(lcd_module, "HISTORY_FILE", tmp_path / "old.ndjson")
    report = Mock()
    monkeypatch.setattr(lcd_module, "fault", report)
    runner = lcd_module.Runner(argparse.Namespace(lock_dir=[str(tmp_path)], no_hardware=True))
    runner.lcd = fake_lcd
    assert runner.write_frame("hello", "world", "normal")
    assert fake_lcd.frames == [("hello".ljust(16), "world".ljust(16))]
    assert not (tmp_path / "old.ndjson").exists()
    assert not (tmp_path / "unavailable").exists()
    assert report.call_count == 2  # diagnostic sink itself rate-limits duplicates


def test_dry_run_does_not_log_a_simulated_hardware_fault(monkeypatch):
    recorder = Mock()
    monkeypatch.setattr(playback, "log", recorder)
    playback.play("undervoltage", "undervoltage", dry_run=True)
    recorder.assert_not_called()


def test_volatile_atomic_publisher_does_not_follow_existing_symlink(tmp_path):
    outside = tmp_path / "historical.json"
    outside.write_text("preserve")
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    target = runtime / "state.json"
    target.symlink_to(outside)
    fault_journal.write_runtime_text(target, "volatile")
    assert outside.read_text() == "preserve"
    assert not target.is_symlink()
    assert target.read_text() == "volatile"
    assert list(runtime.iterdir()) == [target]
