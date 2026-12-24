"""Characterize hardware-output formatting and playback locking."""
from __future__ import annotations

import argparse
import fcntl
from pathlib import Path


def test_fake_lcd_records_exact_padded_rows(tmp_path, monkeypatch, lcd_module, fake_lcd):
    monkeypatch.setattr(lcd_module, "STATE_DIR", tmp_path)
    monkeypatch.setattr(lcd_module, "WORK_FILE", tmp_path / "lcd-screen.txt")
    monkeypatch.setattr(lcd_module, "HISTORY_FILE", tmp_path / "lcd-history.ndjson")
    monkeypatch.setattr(lcd_module, "CURRENT_FRAME_FILE", tmp_path / "lcd-current.json")
    runner = lcd_module.Runner(argparse.Namespace(
        lock_dir=[str(tmp_path)], no_hardware=True,
    ))
    runner.lcd = fake_lcd
    runner.write_frame(
        "Run PR #142",
        "feature/very-long-branch",
        "actions-runner",
        source="runner",
        origin="lcd-actions-runner.lck",
    )
    assert fake_lcd.frames == [
        ("Run PR #142".ljust(16), "feature/very-long-branch"[:16])
    ]
    assert (tmp_path / "lcd-screen.txt").read_text().splitlines() == [
        "Run PR #142".ljust(16), "feature/very-long-branch"[:16]
    ]
    assert (tmp_path / "lcd-current.json").read_text().count('"source": "runner"') == 1


def test_normal_frame_transitions_do_not_append_historical_log(tmp_path, monkeypatch, lcd_module, fake_lcd):
    monkeypatch.setattr(lcd_module, "STATE_DIR", tmp_path)
    monkeypatch.setattr(lcd_module, "WORK_FILE", tmp_path / "lcd-screen.txt")
    monkeypatch.setattr(lcd_module, "HISTORY_FILE", tmp_path / "lcd-history.ndjson")
    monkeypatch.setattr(lcd_module, "CURRENT_FRAME_FILE", tmp_path / "lcd-current.json")
    runner = lcd_module.Runner(argparse.Namespace(lock_dir=[str(tmp_path)], no_hardware=True))
    runner.lcd = fake_lcd

    history = tmp_path / "lcd-history.ndjson"
    history.write_text("historical evidence\n")
    before = history.stat().st_mtime_ns
    runner.write_frame("same", "frame", "script")
    runner.write_frame("same", "frame", "script")
    runner.write_frame("next", "frame", "script")

    assert history.read_text() == "historical evidence\n"
    assert history.stat().st_mtime_ns == before
    assert "next" in (tmp_path / "lcd-current.json").read_text()


def test_compact_history_retains_newest_entries(tmp_path, lcd_module):
    history = tmp_path / "lcd-history.ndjson"
    history.write_text("".join(f'{{"entry": {index}}}\n' for index in range(6)))

    kept = lcd_module.compact_history(history, max_bytes=1, retain_entries=3)

    assert kept == 3
    assert history.read_text().splitlines() == [
        '{"entry": 3}', '{"entry": 4}', '{"entry": 5}'
    ]


def test_sound_lock_contention_is_nonfatal(audio_harness):
    invoke, state, playback = audio_harness
    state.mkdir(parents=True, exist_ok=True)
    with (state / "play.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = invoke("actions-job-start", "busy")
        assert result.returncode == 0
        assert not playback.exists()
        assert not (state / "events.log").exists()
        assert not (state.parent / "journal.txt").exists()
