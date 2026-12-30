"""Hardware-free AgentOps base screen and voice bridge contracts."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import json
import subprocess
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/gway"))
from lcd_engine.agentops import AgentConsole, frame, combined_frame, START, STOP
from lcd_engine.model import Payload
from lcd_lockfile_runner import Runner
import lcd_lockfile_runner as lcd_runner

NOW = datetime(2026, 12, 2, tzinfo=timezone.utc)


def data(count=0, available=True):
    return {"admission": {"active_count": count, "capacity": 3, "available": available,
                          "active_issue": None, "reservations": []},
            "budget": {"five_hour": {"available": True, "remaining_percent": 0,
                                      "observed_at": NOW.isoformat(),
                                      "resets_at": (NOW+timedelta(hours=1)).isoformat()},
                       "weekly": {"available": False}}}


def test_idle_full_unknown_and_stale_budget():
    assert frame(None).line2 == "Status unknown"
    assert frame({"admission": None}).line2 == "Status unknown"
    assert frame(data(), 0).line1 == "AGENT OPS 0/3"
    assert frame(data(), 0).line2 == "Hold for voice"
    assert frame(data(), 2, now=NOW).line1 == "5H0% WLEN/A"
    assert frame(data(), 2, now=NOW).line2 == "W? WLEN/A"
    assert frame(data(), 2, now=NOW+timedelta(minutes=16)).line1 == "5H? WLEN/A"
    assert frame(data(3, False), 1).line2 == "Capacity full"
    assert frame(data(1, False)).line2 == "Admission busy"


def test_plan_specific_na_and_working_expected_usage():
    doc = data()
    doc["quota"] = {"plan": "prolite", "applicable_windows": ["weekly"]}
    doc["budget"]["five_hour"] = {"available": False, "applicable": False}
    doc["budget"]["weekly"] = {"available": True, "remaining_percent": 75,
        "observed_at": NOW.isoformat(), "resets_at": (NOW + timedelta(hours=84)).isoformat()}
    doc["budget_pacing"] = {"five_hour": {"actual_used_percent": None,
        "working_linear_expected_used_percent": None}, "weekly": {"actual_used_percent": 25,
        "working_linear_expected_used_percent": 50}}
    assert frame(doc, 2, now=NOW).line2 == "5HNA W75% WLE50%"
    assert frame(doc, 2, now=NOW+timedelta(minutes=16)).line2 == "5HNA W? WLEN/A"
    assert frame(doc, 3, now=NOW+timedelta(minutes=16)).line2 == "Hold for voice"
    doc["quota"] = {"plan": None, "applicable_windows": None}
    assert frame(doc, 2, now=NOW).line1 == "5H? WLEN/A"
    assert frame(doc, 2, now=NOW).line2 == "W75% WLE50%"
    doc["quota"] = {"plan": "plus", "applicable_windows": ["five_hour", "weekly"]}
    doc["budget"]["five_hour"] = {"available": True, "remaining_percent": 60,
        "observed_at": NOW.isoformat(), "resets_at": (NOW + timedelta(hours=2)).isoformat()}
    doc["budget_pacing"]["five_hour"] = {"actual_used_percent": 40, "working_linear_expected_used_percent": 60}
    assert frame(doc, 2, now=NOW).line1 == "5H60% WLE60%"
    assert frame(doc, 2, now=NOW).line2 == "W75% WLE50%"
    assert frame(doc, 3, now=NOW).line2 == "Hold for voice"


def test_inline_budget_width_and_unknown_pacing():
    doc = data()
    doc["quota"] = {"plan": "prolite", "applicable_windows": ["weekly"]}
    doc["budget"]["five_hour"] = {"available": False, "applicable": False}
    doc["budget"]["weekly"] = {"available": True, "remaining_percent": 100,
        "observed_at": NOW.isoformat(), "resets_at": (NOW+timedelta(minutes=1)).isoformat()}
    doc["budget_pacing"] = {"weekly": {"actual_used_percent": 0,
                                     "working_linear_expected_used_percent": 100}}
    page = frame(doc, 2, now=NOW)
    assert len(page.line1) <= 16 and len(page.line2) <= 16
    assert page.line2 == "5HNA W100 WLE100"
    doc["budget_pacing"]["weekly"]["actual_used_percent"] = 17
    assert frame(doc, 2, now=NOW).line2 == "5HNA W100 WLEN/A"
    doc["budget"]["weekly"]["remaining_percent"] = 93
    doc["budget_pacing"]["weekly"] = {"actual_used_percent": 7,
                                     "working_linear_expected_used_percent": 12.75}
    assert frame(doc, 2, now=NOW).line2 == "5HNA W93% WLE13%"


def test_eight_actual_slots_and_all_live_reservations_are_visible():
    doc = data(8, False)
    doc["admission"]["capacity"] = 8
    doc["admission"]["reservations"] = [
        {"issue": f"owner/repo{i}#1", "at": NOW.isoformat()} for i in range(8)
    ]
    assert frame(doc, 0, now=NOW).line1 == "AGENT OPS 8/8"
    assert frame(doc, 1, now=NOW).line2 == "Capacity full"
    rows = {frame(doc, i, now=NOW).line2 for i in range(11)}
    assert all(f"repo{i}#1" in rows for i in range(8))
    doc["admission"].update(active_count=0, available=True, reservations=[])
    assert frame(doc, 1, now=NOW).line2 == "8 slots free"


def test_status_cache_is_bounded_and_nonblocking(tmp_path):
    gate = threading.Event()
    entered = threading.Event()
    calls = []
    clock = [0.]

    def run(args, **kwargs):
        calls.append(args)
        entered.set()
        assert gate.wait(2)
        return SimpleNamespace(stdout=json.dumps({"status": "ok", "data": data()}))

    class Console(AgentConsole):
        done = threading.Event()
        def _refresh(self):
            super()._refresh()
            self.done.set()

    c = Console(tmp_path/"agent", clock=lambda: clock[0], run=run)
    assert c.payload().line2 == "Status unknown"
    assert entered.wait(1)
    assert c.payload().line2 == "Status unknown"
    gate.set()
    assert c.done.wait(2)
    assert c.payload().line1 == "5H? WLEN/A"
    assert c.payload().line1 == "AGENT OPS 0/3"
    assert len(calls) == 1
    clock[0] = 121
    assert c.payload().line2 == "Status unknown"


def test_background_refresh_keeps_status_fresh_without_frame_selection(tmp_path):
    clock = [0.]
    refreshed = threading.Event()
    calls = []

    class Console(AgentConsole):
        def _refresh(self):
            super()._refresh()
            refreshed.set()

    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(stdout=json.dumps({"status": "ok", "data": data()}))

    c = Console(tmp_path / "agent", clock=lambda: clock[0], run=run)
    for tick in (0., 61., 122., 183.):
        clock[0] = tick
        refreshed.clear()
        c.refresh_if_due()
        assert refreshed.wait(1)
    clock[0] = 220.
    assert c.payload().line1 == "AGENT OPS 0/3"
    assert len(calls) == 4


def test_failed_background_refresh_reports_unknown(tmp_path):
    clock = [0.]
    refreshed = threading.Event()
    fail = [False]

    class Console(AgentConsole):
        def _refresh(self):
            super()._refresh()
            refreshed.set()

    def run(args, **kwargs):
        if fail[0]:
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        return SimpleNamespace(stdout=json.dumps({"status": "ok", "data": data()}))

    c = Console(tmp_path / "agent", clock=lambda: clock[0], run=run)
    c.refresh_if_due()
    assert refreshed.wait(1)
    assert c.payload().line1 == "AGENT OPS 0/3"
    clock[0] = 61.
    fail[0] = True
    refreshed.clear()
    c.refresh_if_due()
    assert refreshed.wait(1)
    assert c.payload().line2 == "Status unknown"


def test_runner_refreshes_while_interaction_is_frozen(tmp_path, monkeypatch):
    executable = tmp_path / "agent"
    executable.touch()
    refreshed = threading.Event()

    class Console(AgentConsole):
        def _refresh(self):
            super()._refresh()
            refreshed.set()

    console = Console(executable, run=lambda *a, **kw: SimpleNamespace(
        stdout=json.dumps({"status": "ok", "data": data()})))
    class FrozenBroker:
        thread = SimpleNamespace(is_alive=lambda: True)
        def take_base_actions(self): return []
        def take_shorts(self): return []
        def modal_screen(self): return None
        def frozen(self): return True
        def close(self): pass

    r = Runner(SimpleNamespace(lock_dir=[tmp_path], rotation_seconds=10, event_seconds=10))
    r.agent_console = console
    r.interactive = FrozenBroker()
    monkeypatch.setattr(r, "setup", lambda: None)
    monkeypatch.setattr(r, "setup_interaction", lambda: None)
    monkeypatch.setattr(r, "cleanup_pid_files", lambda: None)
    monkeypatch.setattr(lcd_runner, "STOP", False)
    monkeypatch.setattr(lcd_runner, "log", lambda *a, **kw: None)
    def wait_frame():
        assert refreshed.wait(1)
        lcd_runner.STOP = True
    monkeypatch.setattr(r, "wait_frame", wait_frame)
    assert r.run_forever() == 0
    assert console.payload().line1 == "AGENT OPS 0/3"


def test_voice_never_starts_without_monitor_or_admission(tmp_path):
    calls = []
    def inactive(args, **kwargs):
        calls.append(args)
        raise subprocess.CalledProcessError(3, args)
    c = AgentConsole(tmp_path/"agent", run=inactive)
    c._voice(START, [tmp_path])
    assert c.feedback == "Monitor inactive"
    assert len(calls) == 1
    c.run = lambda args, **kwargs: calls.append(args)
    c._voice(START, [tmp_path])
    assert c.feedback == "Admission busy"
    assert len(calls) == 2


def test_fixed_voice_commands_and_existing_overlay(tmp_path):
    calls = []
    c = AgentConsole(tmp_path/"agent", clock=lambda: 1., run=lambda args, **kw: calls.append(args))
    c.data = data()
    c.updated = 0.
    c._voice(START, [tmp_path])
    assert calls[-1] == [str(tmp_path/"agent"), "voice", "start"]
    (tmp_path/"lcd-codex-voice.json").write_text(json.dumps(
        {"mode":"on","started_monotonic":0,"expires_monotonic":81}))
    c._voice(START, [tmp_path])
    assert calls[-1][0] == "systemctl"
    c._voice(STOP, [tmp_path])
    assert calls[-1] == [str(tmp_path/"agent"), "voice", "stop"]


def test_runner_adds_one_frame_and_preserves_short_action(tmp_path):
    r = Runner(SimpleNamespace(lock_dir=[tmp_path]))
    r.agent_console = SimpleNamespace(available=lambda: True,
                                      combined_payload=lambda slots, now: combined_frame(data(), slots, now=now),
                                      detail_pages=lambda: (("AGENT OPS 0/3", "Hold for voice"),))
    r.load_channels(NOW)
    r.configure_order()
    assert "agentops" not in r.order
    assert r.order.count("remote") == 1
    r.order_index = r.order.index("remote")
    screen = r.interaction_screen(r.current_payload(NOW), "normal")
    assert screen.action == START and screen.dismissible and screen.kind == "normal"
    assert screen.lines == ("REM ? AOP 0/3", "5H0% W? WLEN/A")
    assert ("AGENT OPS 0/3", "Hold for voice") in screen.pages


def test_native_wait_is_passive_redacted_and_deduplicated():
    from lcd_engine.agentops import native_wait_label
    wait={"generation":2,"sequence":1,"request_count":2,"state":"waiting",
          "updated_at":NOW.isoformat(),"expires_at":(NOW+timedelta(minutes=10)).isoformat(),
          "delivery_confirmed":False,"question":"PRIVATE"}
    doc=data(2)
    row={"issue":"owner/repo#1","at":NOW.isoformat(),"native_wait":wait,
         "progress":{"freshness":"fresh","phase":"waiting_for_operator"}}
    doc["admission"]["reservations"]=[row,dict(row)]
    frames=[frame(doc,i,now=NOW).line2 for i in range(5)]
    assert frames.count("Question pending")==1 and "Awaiting reply" not in frames
    assert not any("PRIVATE" in line for line in frames)
    assert native_wait_label(wait,NOW+timedelta(minutes=11))=="Reply expired?"
    assert native_wait_label({**wait,"state":"reply_pending"},NOW)=="Reply uncertain"
    assert native_wait_label({**wait,"state":"reply_sent"},NOW)=="Reply sent?"
    assert native_wait_label({**wait,"state":"resolved"},NOW)=="Reply unknown"
    assert native_wait_label({**wait,"state":"resolved","delivery_confirmed":True},NOW)=="Reply confirmed"
    assert native_wait_label({**wait,"generation":999},NOW)=="Reply unknown"


def test_shared_native_wait_contract():
    from lcd_engine.agentops import native_wait_label
    cases=json.loads((Path(__file__).parent/'fixtures/native_wait_contract.json').read_text())
    now=datetime(2026,12,4,4,tzinfo=timezone.utc)
    for case in cases:
        assert native_wait_label(case['wait'],now+timedelta(seconds=case['offset']))==case['lcd']


def test_old_le_is_never_shown_as_wle():
    doc = data()
    doc["budget_pacing"] = {"five_hour": {"actual_used_percent": 100,
                                         "linear_expected_used_percent": 50}}
    assert frame(doc, 2, now=NOW).line1 == "5H0% WLEN/A"
    doc["budget_pacing"]["five_hour"]["working_linear_expected_used_percent"] = 1.90
    assert frame(doc, 2, now=NOW).line1 == "5H0% WLE2%"


def test_console_rotates_eight_active_identities_across_refresh_without_polling_each_frame():
    # Drive the same payload() -> frame() path used by the LCD base screen.
    clock, commands = [0.0], []
    status = data(8, False)
    status["admission"].update(capacity=8, reservations=[
        {"issue": f"owner/job{n}#{n}", "at": NOW.isoformat(),
         "progress": {"phase": "executing", "freshness": "fresh"}}
        for n in range(1, 9)])
    status["admission"]["retained_resume_reservations"] = [{"issue": "owner/old#9"}]

    def read(args, **kwargs):
        commands.append(args)
        return SimpleNamespace(stdout=json.dumps({"status": "ok", "data": status}))

    console = AgentConsole(Path("/fixture/agent"), clock=lambda: clock[0], run=read)
    console._refresh()
    console.next_refresh = 60
    frames = []
    for index in range(19):
        if index == 10:
            clock[0] = 60
            console._refresh()
            console.next_refresh = 120
        frames.append(console.payload())
    assert [x.line2 for x in frames[3::2]] == [f"job{n}#{n}" for n in range(1, 9)]
    assert [x.line2 for x in frames[4::2]] == ["Agent executing"] * 8
    assert all(len(x.line1) <= 16 and len(x.line2) <= 16 for x in frames)
    assert console.payload().line2 == frames[0].line2 == "Admission busy"
    assert commands == [["/fixture/agent", "status", "--json"]] * 2
    status["admission"].update(active_count=0, reservations=[], available=True)
    console._refresh()
    idle = [console.payload().line2 for _ in range(3)]
    assert "8 slots free" in idle and "Hold for voice" in idle
    assert not any("job" in row or "old#" in row for row in idle)


def test_combined_frame_independent_capacity_and_weekly_budget():
    doc = data(1)
    doc["quota"] = {"plan": "prolite", "applicable_windows": ["weekly"]}
    doc["budget"]["five_hour"] = {"available": False, "applicable": False}
    doc["budget"]["weekly"] = {"available": True, "remaining_percent": 75,
        "observed_at": NOW.isoformat(), "resets_at": (NOW+timedelta(hours=1)).isoformat()}
    doc["budget_pacing"] = {"weekly": {"actual_used_percent": 25,
        "working_linear_expected_used_percent": 50}}
    view = combined_frame(doc, (2,8), now=NOW)
    assert view.line1 == "REM 2/8 AOP 1/3"
    assert view.line2 == "5HNA W75% WLE50%"
    assert combined_frame(doc, None, now=NOW).line1 == "REM ? AOP 1/3"
    assert combined_frame(None, (2,8), now=NOW).line1 == "REM 2/8 AOP ?"
    assert combined_frame(doc, (2,8), now=NOW+timedelta(minutes=16)).line2 == "5HNA W? WLEN/A"
    assert combined_frame(doc, (2,8), now=NOW, feedback="Voice started").line2 == "Voice started"


def test_combined_frame_extreme_width_and_independent_unknown():
    doc = data()
    doc["admission"]["capacity"] = 999
    window = {"available": True, "remaining_percent": 100,
        "observed_at": NOW.isoformat(), "resets_at": (NOW+timedelta(hours=1)).isoformat()}
    doc["budget"] = {"five_hour": window, "weekly": window}
    doc["budget_pacing"] = {"weekly": {"actual_used_percent": 0,
        "working_linear_expected_used_percent": 100}}
    view = combined_frame(doc, (8,8), now=NOW)
    assert len(view.line1) <= 16 and len(view.line2) <= 16
    assert "WLE100" in view.line2 and "5H100" in view.line2
    doc["admission"] = None
    assert combined_frame(doc, (8,8), now=NOW).line2 == view.line2
