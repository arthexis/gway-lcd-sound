import json
import argparse
from datetime import datetime, timedelta, timezone

import pytest

from scripts.gway.lcd_engine.voice import dot_cells, read_voice
from scripts.gway.lcd_engine.hardware.aip31068 import AiP31068LCD
from scripts.gway.lcd_engine.hardware.pcf8574 import LCDTimings, PCF8574LCD
from tests.fixtures.hardware import RecordingBus


@pytest.mark.parametrize("dots,expected", [(0, []), (1, [0]), (4, [3]),
                                           (5, [4]), (6, [4, 0]),
                                           (79, [4] * 15 + [3]), (80, [4] * 16)])
def test_bar_uses_one_column_per_second(dots, expected):
    assert list(map(ord, dot_cells(dots).rstrip())) == expected


@pytest.mark.parametrize("driver", ["pcf", "aip"])
def test_custom_glyphs_and_two_rows(monkeypatch, driver):
    monkeypatch.setattr("scripts.gway.lcd_engine.hardware.pcf8574.time.sleep", lambda _: None)
    monkeypatch.setattr("scripts.gway.lcd_engine.hardware.aip31068.time.sleep", lambda _: None)
    bus = RecordingBus()
    lcd = (PCF8574LCD(bus=bus, address=0x27, timings=LCDTimings()) if driver == "pcf"
           else AiP31068LCD(bus=bus))
    commands, data = [], []
    monkeypatch.setattr(lcd, "command", commands.append)
    monkeypatch.setattr(lcd, "data", data.append)
    lcd.write_voice_frame("CODEX VOICE ON", 6)
    assert commands[:5] == [0x40, 0x48, 0x50, 0x58, 0x60]
    assert data[:40] == sum(([mask] * 8 for mask in (16, 24, 28, 30, 31)), [])
    assert data[56:58] == [4, 0]
    commands.clear()
    lcd.write_voice_frame("CODEX VOICE ON", 7)
    assert commands == [0x80, 0xC0, 0x02]


def test_voice_state_is_bounded_and_expires(tmp_path):
    state = tmp_path / "lcd-codex-voice.json"
    state.write_text(json.dumps({"mode": "on", "started_monotonic": 100,
                                 "expires_monotonic": 180}))
    assert read_voice([tmp_path], 101).dots == 1
    assert read_voice([tmp_path], 179).dots == 79
    assert read_voice([tmp_path], 180) is None
    state.write_text(json.dumps({"mode": "off", "started_monotonic": 180,
                                 "expires_monotonic": 185}))
    assert read_voice([tmp_path], 184.9).mode == "off"
    assert read_voice([tmp_path], 185) is None
    state.write_text(json.dumps({"mode": "on", "started_monotonic": 100,
                                 "expires_monotonic": 10000}))
    assert read_voice([tmp_path], 101) is None


def test_voice_overrides_existing_runner_and_event(tmp_path, lcd_module, monkeypatch, capsys):
    now = datetime.now(timezone.utc)
    (tmp_path / "lcd-actions-runner").write_text(
        "Runner\nBusy\n" + (now + timedelta(minutes=1)).isoformat() + "\n")
    (tmp_path / "lcd-event-1.lck").write_text("Event\nAlert\n")
    (tmp_path / "lcd-codex-voice.json").write_text(json.dumps({
        "mode": "on", "started_monotonic": 100, "expires_monotonic": 180}))
    monkeypatch.setattr(lcd_module.time, "monotonic", lambda: 105)
    args = argparse.Namespace(lock_dir=[str(tmp_path)], dry_run=True, no_hardware=True,
                              stop_embedded=False, rotation_seconds=10.0,
                              event_seconds=10.0, poll_seconds=0.1)
    lcd_module.Runner(args).run_once()
    output = capsys.readouterr().out
    assert "CODEX VOICE ON" in output and "5 dots" in output


@pytest.mark.parametrize("priority", ["undervoltage", "notice-critical", "notice-error"])
def test_urgent_frames_preempt_voice(tmp_path, lcd_module, monkeypatch, capsys, priority):
    (tmp_path / "lcd-codex-voice.json").write_text(json.dumps({
        "mode": "on", "started_monotonic": 100, "expires_monotonic": 180}))
    monkeypatch.setattr(lcd_module.time, "monotonic", lambda: 105)
    args = argparse.Namespace(lock_dir=[str(tmp_path)], dry_run=True, no_hardware=True,
                              stop_embedded=False, rotation_seconds=10.0,
                              event_seconds=10.0, poll_seconds=0.1)
    runner = lcd_module.Runner(args)
    frame = lcd_module.Payload("URGENT", "TEST", label=priority)
    monkeypatch.setattr(runner, "undervoltage_payload",
                        lambda: frame if priority == "undervoltage" else None)
    monkeypatch.setattr(lcd_module, "notice_payload",
                        lambda *a, **kw: frame if priority != "undervoltage" else None)
    runner.run_once()
    assert "URGENT" in capsys.readouterr().out
