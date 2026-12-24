"""Sound decisions with simulated observations and no physical devices."""
from __future__ import annotations

from scripts.gway.sound_engine import events, policy, observations, playback
from scripts.gway.sound_engine import state


def test_transitions_only_emit_when_state_changes(monkeypatch):
    emitted = []
    monkeypatch.setattr(events, "play", lambda event, sound, detail="", *, dry_run=False: emitted.append((event, sound)))
    baseline = {"eth0": "disconnected", "thermal": {"level": "normal"}, "undervoltage": {"active": False}}
    connected = {**baseline, "eth0": "connected"}
    runtime = {}
    events.process_changes(baseline, connected, runtime, dry_run=True)
    assert ("eth0-connected", "eth-connected") in emitted
    emitted.clear()
    events.process_changes(connected, connected, runtime, dry_run=True)
    assert not emitted


def test_thermal_escalation_and_repetition(monkeypatch):
    emitted = []
    monkeypatch.setattr(events, "play", lambda event, sound, detail="", *, dry_run=False: emitted.append(sound))
    time_value = [1000.0]
    monkeypatch.setattr(events.time, "monotonic", lambda: time_value[0])
    runtime = {"last_thermal_played_level": "normal", "last_thermal_at": 990.0}
    warm = {"thermal": {"level": "warm", "temp_c": 71.0}}
    events.handle_thermal({}, warm, runtime, dry_run=True)
    events.handle_thermal(warm, warm, runtime, dry_run=True)
    assert emitted == ["thermal-warm"]
    hot = {"thermal": {"level": "hot", "temp_c": 76.0}}
    events.handle_thermal(warm, hot, runtime, dry_run=True)
    assert emitted == ["thermal-warm", "thermal-hot"]
    time_value[0] += events.THERMAL_REPEAT_SECONDS
    events.handle_thermal(hot, hot, runtime, dry_run=True)
    assert emitted[-1] == "thermal-hot"
    assert len(emitted) == 3


def test_undervoltage_active_vs_historical(monkeypatch):
    emitted = []
    monkeypatch.setattr(events, "play", lambda event, sound, detail="", *, dry_run=False: emitted.append(sound))
    runtime = {}
    historical = {"undervoltage": {"active": False, "historical": True}}
    events.handle_undervoltage({}, historical, runtime, dry_run=True)
    assert emitted == []
    active = {"undervoltage": {"active": True, "historical": True, "raw": "throttled=0x1"}}
    events.handle_undervoltage(historical, active, runtime, dry_run=True)
    events.handle_undervoltage(active, active, runtime, dry_run=True)
    assert emitted == ["undervoltage"]


def test_sound_alias_and_usb_classification():
    assert playback.SOUND_ALIASES["thermal-critical"] == "critical"
    assert playback.SOUND_ALIASES["repo-upgrade-start"] == "busy"
    assert observations.classify_usb("1949", "0001", "Reader") == "kindle"
    assert policy.thermal_due("critical", "hot", 1.0, 1.0, 300)
    assert not policy.voltage_due(True, True, 20.0, 10.0, 60)


def test_state_write_is_atomic_and_recoverable(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    monkeypatch.setattr(state, "STATE_DIR", runtime)
    monkeypatch.setattr(state, "STATE_FILE", runtime / "state.json")
    state.save_state({"runtime": {"last_thermal_level": "warm"}})
    assert '"warm"' in (runtime / "state.json").read_text()
    assert not list(runtime.glob("*.tmp"))


def test_external_lcd_takeover_emits_once_without_rotation_noise(monkeypatch):
    emitted = []
    monkeypatch.setattr(events, "play", lambda event, sound, detail="", *, dry_run=False: emitted.append((event, sound, detail)))
    baseline = {
        "lcd_display": {"source": "normal", "origin": "clock"},
        "thermal": {"level": "normal"},
        "undervoltage": {"active": False},
    }
    runner = {**baseline, "lcd_display": {"source": "runner", "origin": "lcd-actions-runner.lck"}}
    runtime = {}

    events.process_changes(baseline, runner, runtime, dry_run=True)
    events.process_changes(runner, runner, runtime, dry_run=True)
    events.process_changes(runner, {**runner, "lcd_display": {"source": "normal", "origin": "clock"}}, runtime, dry_run=True)

    assert emitted == [("lcd-external-change", "notice", "runner")]


def test_reports_carousel_does_not_emit_takeover_or_rotation_audio(monkeypatch):
    emitted = []
    monkeypatch.setattr(events, "play", lambda event, sound, detail="", *, dry_run=False: emitted.append((event, sound, detail)))
    baseline = {"lcd_display": {"source": "normal", "origin": "clock"},
                "thermal": {"level": "normal"}, "undervoltage": {"active": False}}
    reports = {**baseline, "lcd_display": {"source": "reports", "origin": "lcd-reports.json"}}
    urgent = {**baseline, "lcd_display": {"source": "event", "origin": "lcd-event-alarm.lck"}}
    runtime = {}
    events.process_changes(baseline, reports, runtime, dry_run=True)
    events.process_changes(reports, reports, runtime, dry_run=True)
    events.process_changes(reports, urgent, runtime, dry_run=True)
    events.process_changes(urgent, reports, runtime, dry_run=True)
    events.process_changes(reports, baseline, runtime, dry_run=True)
    assert emitted == [("lcd-external-change", "notice", "event")]


def test_notice_pages_do_not_duplicate_producer_audio_or_replay_covered_legacy(monkeypatch):
    emitted = []
    monkeypatch.setattr(events, "play", lambda event, sound, detail="", *, dry_run=False:
                        emitted.append((event, sound, detail)))
    def frame(source, origin):
        return {"lcd_display": {"source": source, "origin": origin}}
    legacy = frame("event", "lcd-event-alarm.lck")
    later_event = frame("event", "lcd-event-different.lck")
    notice_path = "/tmp/lcd-notice-" + "a" * 32 + ".json"
    other_path = "/tmp/lcd-notice-" + "b" * 32 + ".json"
    sequence = [
        frame("normal", "clock"), legacy,
        frame("notice-error", notice_path),  # BLOCKED or FAILED, producer owns the cue.
        frame("notice-error", notice_path),  # Additional page of the same incident.
        frame("event", other_path),         # Mixed-version renderer marks a notice as an event.
        frame("notice-important", other_path),
        legacy,                            # Same legacy alert becomes visible again.
        later_event,                       # A new legacy takeover still deserves its cue.
        frame("reports", "lcd-reports.json"),
        later_event,                       # A true return after normal/Reports remains audible.
    ]
    runtime = {}
    for before, after in zip(sequence, sequence[1:]):
        events.process_changes(before, after, runtime, dry_run=True)
    assert emitted == [("lcd-external-change", "notice", "event")] * 3


def test_new_legacy_alert_at_same_path_during_notice_can_still_sound(monkeypatch):
    emitted = []
    monkeypatch.setattr(events, "play", lambda *args, **kwargs: emitted.append(args))
    old = {"lcd_display": {"source": "event", "origin": "alarm.lck", "generation": "1"}}
    refreshed = {"lcd_display": dict(old["lcd_display"], generation="2")}
    blocked = {"lcd_display": {"source": "notice-error", "origin": "notice"}}
    state = {}
    events.process_changes(old, blocked, state, dry_run=True)
    events.process_changes(blocked, refreshed, state, dry_run=True)
    events.process_changes(refreshed, refreshed, state, dry_run=True)
    assert emitted == [("lcd-external-change", "notice", "event")]
