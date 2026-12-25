"""Characterize the running renderer with competing sources, without hardware."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize(
    "legacy,event,notice,app_priority,reports,warning,voice,expected,slot",
    [
        (True, True, None, None, True, False, False, "actions-runner", "runner"),
        (False, True, None, None, True, False, False, "event", "event"),
        (False, False, None, None, True, False, False, "reports", "event"),
        (False, False, None, None, False, False, False, "high", "normal"),
        (True, True, "notice-critical", 0, True, False, True, "notice-critical", "runner"),
        (False, True, "notice-backup", None, True, False, True, "notice-backup", "runner"),
        (True, True, "notice-error", None, True, False, True, "notice-error", "runner"),
        (True, True, "notice-important", 1, True, False, True, "interactive", "runner"),
        (True, True, None, None, True, False, True, "voice", "runner"),
        (False, True, "notice-important", 2, True, False, False, "event", "event"),
        (False, False, "notice-important", 2, True, False, False, "interactive", "event"),
        (False, False, "notice-important", None, True, False, False, "notice-important", "event"),
        (False, False, "notice-important", 2, True, False, True, "voice", "event"),
        (False, False, None, None, False, True, True, "undervoltage", "normal"),
        (False, False, None, None, False, False, True, "voice", "normal"),
        (False, True, None, None, False, False, True, "voice", "event"),
        (False, True, None, None, False, True, True, "undervoltage", "event"),
    ],
)
@pytest.mark.parametrize("confirmed", [True, False])
def test_running_priority_and_frame_confirmation(
    lcd_module, monkeypatch, tmp_path, legacy, event, notice, app_priority,
    reports, warning, voice, expected, slot, confirmed,
):
    m = lcd_module
    now = datetime(2026, 12, 13, tzinfo=timezone.utc)
    clock = [0.0]
    trace = []
    ticks = []
    event_loads = []
    frames = []
    confirmations = []
    invalidations = []
    report_reads = []
    args = SimpleNamespace(lock_dir=[tmp_path], stop_embedded=False,
                           rotation_seconds=10, event_seconds=10, poll_seconds=.5)
    runner = m.Runner(args)
    runner.order = ("high", "low")
    base = m.Payload("BASE", "", "high")
    legacy_payload = m.Payload("LEGACY", "", "actions-runner")
    event_payload = m.Payload("EVENT", "", "event")
    event_record = m.EventPayload(("EVENT", ""), now + timedelta(minutes=1),
                                  tmp_path / "event")
    report = m.Payload("REPORT", "", "reports")
    alert = m.Payload("NOTICE", "", notice) if notice else None
    low_voltage = m.Payload("WARNING", "", "undervoltage") if warning else None
    voice_frame = SimpleNamespace(mode="on", dots=5, source=tmp_path / "voice")
    app_screen = m.Screen("app:1", ("APP", ""), "interactive")
    message = (SimpleNamespace(screen=app_screen, priority=app_priority)
               if app_priority is not None else None)
    broker = SimpleNamespace(
        thread=SimpleNamespace(is_alive=lambda: True),
        take_base_actions=lambda: (), take_shorts=lambda: (),
        modal_screen=lambda: None, frozen=lambda: False,
        selected_message=lambda: message, close=lambda: None,
        invalidate=lambda key=None: invalidations.append(key), confirm=confirmations.append,
    )
    # A real scheduler observes all ticks, including voice and warning frames.
    scheduler_class = m.Scheduler

    class RecordingScheduler(scheduler_class):
        def tick(self, **kwargs):
            trace.append("tick")
            result = super().tick(**kwargs)
            ticks.append(result)
            return result

    monkeypatch.setattr(m, "Scheduler", RecordingScheduler)
    monkeypatch.setattr(m, "STOP", False)
    monkeypatch.setattr(m, "now_utc", lambda: now)
    monkeypatch.setattr(m.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(m, "log", lambda *a, **kw: None)
    monkeypatch.setattr(runner, "setup", lambda: None)
    monkeypatch.setattr(runner, "setup_interaction", lambda: None)
    monkeypatch.setattr(runner, "cleanup_pid_files", lambda: None)
    monkeypatch.setattr(runner, "maintain_notices", lambda *a: None)
    refreshes = []
    loads = []
    monkeypatch.setattr(runner.agent_console, "available", lambda: True)
    monkeypatch.setattr(runner.agent_console, "refresh_if_due", lambda: refreshes.append(1))
    runner.interactive = broker
    monkeypatch.setattr(runner, "load_channels", lambda now: loads.append(1))
    monkeypatch.setattr(runner, "configure_order", lambda: None)
    if legacy or notice in m.HIGH_NOTICE_LABELS or app_priority in (0, 1):
        runner.order = ("remote", "low")
        monkeypatch.setattr(m, "remote_capacity", lambda **kw: pytest.fail("priority read Remote"))
    else:
        monkeypatch.setattr(runner, "current_payload", lambda now: base)
    monkeypatch.setattr(m, "active_runner_payload",
                        lambda *a, **kw: legacy_payload if legacy else None)
    monkeypatch.setattr(runner, "active_event", lambda now: event_record if event else None)

    def load_event(record):
        event_loads.append(record)
        return event_payload

    def load_reports(*a, **kw):
        report_reads.append(True)
        return report if reports else None

    def read_warning():
        trace.append("warning")
        return low_voltage

    def read_voice(*a):
        trace.append("voice")
        return voice_frame if voice else None

    def write_frame(line1, line2, label, **kwargs):
        trace.append("write")
        frames.append((label, kwargs))
        return confirmed

    def wait_frame():
        if clock[0] == 12:
            m.STOP = True
        else:
            clock[0] = 11 if clock[0] == 0 else 12

    monkeypatch.setattr(runner, "event_payload", load_event)
    monkeypatch.setattr(m, "reports_payload", load_reports)
    monkeypatch.setattr(m, "notice_payload", lambda *a, **kw: alert)
    monkeypatch.setattr(runner, "undervoltage_payload", read_warning)
    monkeypatch.setattr(m, "read_voice", read_voice)
    monkeypatch.setattr(runner, "write_frame", write_frame)
    monkeypatch.setattr(runner, "wait_frame", wait_frame)
    monkeypatch.setattr(runner, "interaction_screen",
                        lambda payload, source: m.Screen(source, (payload.line1, payload.line2), source))

    assert runner.run_forever() == 0
    assert trace == ["tick", "warning", "voice", "write"] * 3
    assert [tick.source for tick in ticks] == [slot] * 3
    assert [label for label, _ in frames] == [expected] * 3
    priority = legacy or notice in m.HIGH_NOTICE_LABELS or app_priority in (0, 1)
    assert len(report_reads) == (0 if priority or event else 3)
    assert len(refreshes) == len(loads) == (0 if priority else 3)
    assert ticks[1].advance_normal == (slot == "normal")
    assert ticks[1].advance_event == (slot == "event")
    assert runner.order_index == int(slot == "normal" and expected != "voice")
    if event:
        assert len(event_loads) == (0 if priority else 2 if slot == "event" and expected != "voice" else 1)
    if expected == "voice":
        assert all(kwargs["voice_dots"] == 5 for _, kwargs in frames)
    if expected == "interactive":
        assert not confirmed or all(screen is app_screen for screen in confirmations)
    assert len(confirmations) == (3 if confirmed else 0)
    assert len(invalidations) == (3 if confirmed else 6)
