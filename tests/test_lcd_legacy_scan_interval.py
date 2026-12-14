"""Legacy ownership scans need not run on every LCD frame."""
from scripts.gway import lcd_lockfile_runner as runner


def test_legacy_scan_rate_independent_of_render_wakeups(monkeypatch):
    instance = runner.Runner.__new__(runner.Runner)
    instance.next_embedded_check = None
    now = [0.0]
    scans = []
    monkeypatch.setattr(runner.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(instance, "stop_embedded_lcd_runner", lambda: scans.append(now[0]))
    for tick in range(21):
        now[0] = tick / 2
        instance.stop_embedded_if_due()
    assert scans == [0.0, 5.0, 10.0]


def test_legacy_scan_after_long_sleep_does_not_catch_up(monkeypatch):
    instance = runner.Runner.__new__(runner.Runner)
    instance.next_embedded_check = None
    now = [0.0]
    scans = []
    monkeypatch.setattr(runner.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(instance, "stop_embedded_lcd_runner", lambda: scans.append(now[0]))
    instance.stop_embedded_if_due()
    now[0] = 60.0
    instance.stop_embedded_if_due()
    instance.stop_embedded_if_due()
    assert scans == [0.0, 60.0]
