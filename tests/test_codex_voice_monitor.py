import importlib.util
import json
from pathlib import Path

import pytest

SOURCE = Path(__file__).parents[1] / "scripts/gway/codex_voice_monitor.py"
SPEC = importlib.util.spec_from_file_location("codex_voice_monitor", SOURCE)
monitor = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(monitor)


def test_monitor_cues_timeout_and_off_expiry(tmp_path, monkeypatch):
    sounds, kills = [], []
    alive = {(12, 7): (1, 7, "codex-voice-host")}
    monkeypatch.setattr(monitor, "cue", sounds.append)
    monkeypatch.setattr(monitor, "process_identity", lambda pid: alive.get((pid, 7)))
    monkeypatch.setattr(monitor.os, "pidfd_open", lambda pid: 123)
    monkeypatch.setattr(monitor.os, "close", lambda fd: None)
    monkeypatch.setattr(monitor.signal, "pidfd_send_signal", lambda fd, sig: kills.append((fd, sig)))
    instance = monitor.Monitor(tmp_path)
    instance.first_observation = False
    instance.tick(100, {(12, 7)})
    assert sounds == ["notice"]
    assert json.loads((tmp_path / "lcd-codex-voice.json").read_text())["mode"] == "on"
    instance.tick(179.9, None)  # A failed audio query must not lose an active session.
    assert not kills
    instance.tick(180, set())
    assert len(kills) == 1
    alive.clear()
    instance.tick(180.5, set())
    state = json.loads((tmp_path / "lcd-codex-voice.json").read_text())
    assert state["mode"] == "off" and state["expires_monotonic"] == 185.5
    assert sounds == ["notice", "ok"]
    instance.tick(185.5, set())
    assert not (tmp_path / "lcd-codex-voice.json").exists()


def test_pid_reuse_is_never_signalled(tmp_path, monkeypatch):
    monkeypatch.setattr(monitor, "cue", lambda _: None)
    monkeypatch.setattr(monitor, "process_identity", lambda _: (1, 999, "codex-voice-host"))
    monkeypatch.setattr(monitor.os, "pidfd_open", lambda _: pytest.fail("reused PID was signalled"))
    instance = monitor.Monitor(tmp_path)
    instance.active[(12, 7)] = 0
    instance.tick(81, None)
    assert not instance.active


def test_concurrent_calls_have_independent_deadlines_and_shared_off_frame(tmp_path, monkeypatch):
    cues, killed = [], []
    live = {11: (1, 111, "codex-voice-host"), 22: (1, 222, "codex-voice-host.original")}
    monkeypatch.setattr(monitor, "cue", cues.append)
    monkeypatch.setattr(monitor, "process_identity", live.get)
    monkeypatch.setattr(monitor.os, "pidfd_open", lambda pid: pid)
    monkeypatch.setattr(monitor.os, "close", lambda fd: None)
    monkeypatch.setattr(monitor.signal, "pidfd_send_signal", lambda fd, sig: killed.append(fd))
    instance = monitor.Monitor(tmp_path)
    instance.first_observation = False
    instance.tick(100, {(11, 111)})
    instance.tick(120, {(11, 111), (22, 222)})
    instance.tick(180, {(11, 111), (22, 222)})
    assert killed == [11]
    del live[11]
    instance.tick(181, {(22, 222)})
    frame = json.loads((tmp_path / "lcd-codex-voice.json").read_text())
    assert frame["mode"] == "on" and frame["started_monotonic"] == 120
    instance.tick(200, {(22, 222)})
    assert killed == [11, 22]
    del live[22]
    instance.tick(201, set())
    assert json.loads((tmp_path / "lcd-codex-voice.json").read_text())["mode"] == "off"
    assert cues == ["notice", "notice", "ok", "ok"]


def test_capture_requires_real_codex_voice_parent(monkeypatch):
    identities = {12: (10, 42, "codex-voice-host.original"), 10: (1, 3, "codex")}
    monkeypatch.setattr(monitor, "process_identity", identities.get)
    assert monitor.codex_voice_process(12) == (12, 42)
    identities[10] = (1, 3, "other")
    assert monitor.codex_voice_process(12) is None


def test_sound_failures_are_reported_without_sensitive_output(monkeypatch, capsys):
    monkeypatch.setattr(monitor.subprocess, "run", lambda *a, **k: type("Result", (), {"returncode": 7})())
    monitor.play_cue("notice")
    assert "voice cue notice failed with exit 7" in capsys.readouterr().err


def test_failed_stop_keeps_full_voice_bar_with_short_stale_expiry(tmp_path, monkeypatch):
    monkeypatch.setattr(monitor, "cue", lambda _: None)
    monkeypatch.setattr(monitor, "process_identity", lambda _: (1, 7, "codex-voice-host"))
    def deny(_pid):
        raise PermissionError("test")
    monkeypatch.setattr(monitor.os, "pidfd_open", deny)
    instance = monitor.Monitor(tmp_path)
    instance.active[(12, 7)] = 100
    instance.tick(250, None)
    state = json.loads((tmp_path / "lcd-codex-voice.json").read_text())
    assert state == {"mode": "on", "started_monotonic": 170, "expires_monotonic": 251}
