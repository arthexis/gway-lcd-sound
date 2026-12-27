"""Hardware-free local socket and event-driven interaction contracts."""
import json
from pathlib import Path
import socket
import sys
import tempfile
from datetime import datetime, timezone

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/gway"))
from lcd_engine.interaction_host import Broker, Screen
from lcd_engine.lockfiles import load_next_event


class Clock:
    now = 0.

    def __call__(self):
        return self.now


class Peer:
    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.sock.settimeout(3)
        self.sock.connect(str(path))

    def receive(self):
        return json.loads(self.sock.recv(16385))

    def request(self, op, **fields):
        self.sock.sendall(json.dumps({"version": 1, "op": op, **fields}).encode())
        reply = self.receive()
        assert reply["type"] == "response", reply
        return reply

    def close(self):
        self.sock.close()


@pytest.fixture
def host():
    clock = Clock()
    with tempfile.TemporaryDirectory(prefix="lcd-int-") as root:
        broker = Broker(Path(root) / "broker.sock", {"demo.details": {"id": "string"}},
                        clock=clock)
        broker.start()
        peers = []
        def connect():
            peer = Peer(broker.path)
            peers.append(peer)
            return peer
        try:
            yield broker, clock, connect
        finally:
            for peer in peers:
                peer.close()
            broker.close()


def move(broker, clock, peer, at, edge=None):
    clock.now = at
    if edge is not None:
        broker.edge(edge)
    else:
        broker._wake()
    return peer.request("status")


def publish(peer, message_id="test", priority="normal", ttl=3600, **extra):
    return peer.request("publish", message_id=message_id, lines=["TITLE", "DETAIL"],
                        priority=priority, ttl_seconds=ttl, **extra)


def enter(host):
    broker, clock, connect = host
    owner, observer = connect(), connect()
    assert owner.request("register", action="demo.details")["ok"]
    assert publish(observer, action={"id": "demo.details", "args": {"id": "123"}})["ok"]
    broker.confirm(broker.selected_message().screen)
    assert move(broker, clock, observer, 1., True)["last_feedback"] == "pressed"
    assert move(broker, clock, observer, 1.81)["last_feedback"] == "long-armed"
    move(broker, clock, observer, 2., False)
    invocation = owner.receive()
    assert invocation["type"] == "invoke"
    assert invocation["args"] == {"id": "123"}
    assert not observer.request("claim", invocation_id=invocation["invocation_id"],
                                lines=["WRONG", "OWNER"])["ok"]
    reply = owner.request("claim", invocation_id=invocation["invocation_id"],
                          lines=["MODAL", "PAGE 1"])
    assert reply["ok"]
    return owner, observer, reply["token"]


def test_modal_button_priority_and_cancel(host):
    broker, clock, _ = host
    owner, observer, token = enter(host)
    assert broker.modal_screen().lines == ("MODAL", "PAGE 1")
    assert publish(observer, "critical", "critical", ttl=100)["ok"]
    assert broker.modal_screen().lines == ("MODAL", "PAGE 1")
    assert broker.selected_message().message_id == "critical"
    move(broker, clock, observer, 3., True)
    move(broker, clock, observer, 3.2, False)
    assert owner.receive()["gesture"] == "short"
    assert owner.request("render", token=token, lines=["MODAL", "PAGE 2"])["ok"]
    move(broker, clock, observer, 4., True)
    assert move(broker, clock, observer, 4.81)["last_feedback"] == "long-armed"
    assert move(broker, clock, observer, 8.)["last_feedback"] == "cancel-threshold"
    assert owner.receive() == {"version": 1, "type": "terminal", "reason": "cancel"}
    assert not observer.request("status")["modal"]
    assert broker.selected_message().message_id == "critical"
    move(broker, clock, observer, 9., False)
    assert not owner.request("render", token=token, lines=["STALE", "TOKEN"])["ok"]


def test_modal_timeout_not_renewed_by_render(host):
    broker, clock, _ = host
    owner, observer, token = enter(host)
    move(broker, clock, observer, 100.)
    assert owner.request("render", token=token, lines=["UPDATE", "NOT INPUT"])["ok"]
    assert move(broker, clock, observer, 301.99)["modal"]
    assert not move(broker, clock, observer, 302.)["modal"]
    assert owner.receive()["reason"] == "timeout"


def test_disconnect_releases_lease_and_registration(host):
    broker, clock, connect = host
    owner, observer, token = enter(host)
    owner.close()
    # EOF may be selected after a status packet, so retry a bounded number
    # of barriers, never wait for the inactivity deadline.
    for _ in range(10):
        status = observer.request("status")
        if not status["modal"]:
            break
    assert not status["modal"]
    new_owner = connect()
    assert new_owner.request("register", action="demo.details")["ok"]
    assert not new_owner.request("render", token=token, lines=["STALE", "TOKEN"])["ok"]


def test_registration_validation_and_generation_replacement(host):
    broker, clock, connect = host
    handler, sender = connect(), connect()
    assert not handler.request("register", action="unlisted")["ok"]
    assert handler.request("register", action="demo.details")["ok"]
    assert not sender.request("register", action="demo.details")["ok"]
    assert not publish(sender, action={"id": "demo.details", "args": {"id": 123}})["ok"]
    assert publish(sender, action={"id": "demo.details", "args": {"id": "old"}})["ok"]
    first = broker.selected_message()
    broker.confirm(first.screen)
    move(broker, clock, sender, 1., True)
    assert publish(sender, action={"id": "demo.details", "args": {"id": "new"}})["ok"]
    move(broker, clock, sender, 1.2, False)
    assert broker.selected_message().screen.key != first.screen.key
    assert broker.selected_message().screen.args == {"id": "new"}
    broker.confirm(broker.selected_message().screen)
    move(broker, clock, sender, 2., True)
    move(broker, clock, sender, 3., False)
    invoke = handler.receive()
    assert invoke["args"] == {"id": "new"}
    assert publish(sender)["ok"]
    assert not handler.request("claim", invocation_id=invoke["invocation_id"],
                               lines=["STALE", "CLAIM"])["ok"]


def test_builtin_modal_and_short_advance(host):
    broker, clock, connect = host
    peer = connect()
    screen = Screen("clock", ("CLOCK", "12:00"), "normal",
                    pages=(("CLOCK", "12:00"), ("UTC", "18:00")))
    broker.confirm(screen)
    move(broker, clock, peer, 1., True)
    move(broker, clock, peer, 1.2, False)
    assert broker.take_shorts() == (screen,)
    broker.confirm(screen)
    move(broker, clock, peer, 2., True)
    move(broker, clock, peer, 3., False)
    assert broker.modal_screen().lines == ("CLOCK", "12:00")
    move(broker, clock, peer, 4., True)
    move(broker, clock, peer, 4.2, False)
    assert broker.modal_screen().lines == ("UTC", "18:00")
    move(broker, clock, peer, 5., True)
    move(broker, clock, peer, 6., False)
    assert broker.modal_screen() is None


def test_queue_bounds_expiry_and_priority(host):
    broker, clock, connect = host
    peer = connect()
    assert publish(peer, "short-lived", "critical", ttl=1)["ok"]
    for n in range(31):
        assert publish(peer, f"message-{n}")["ok"]
    assert not publish(peer, "overflow")["ok"]
    assert broker.selected_message().message_id == "short-lived"
    move(broker, clock, peer, 1.)
    assert publish(peer, "new-critical", "critical")["ok"]
    assert broker.selected_message().message_id == "new-critical"
    broker.confirm(broker.selected_message().screen)
    move(broker, clock, peer, 2., True)
    move(broker, clock, peer, 2.2, False)
    assert broker.selected_message().message_id == "message-0"


def test_legacy_event_dismissal_never_removes_replacement(tmp_path):
    path = tmp_path / "lcd-event-1.lck"
    path.write_text("OLD\nDETAIL\n2099-01-01T00:00:00+00:00\n")
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    old = load_next_event([tmp_path], now=now)
    assert load_next_event([tmp_path], now=now, excluded=[old.generation]) is None
    replacement = tmp_path / "new"
    replacement.write_text("NEW\nDETAIL\n2099-01-01T00:00:00+00:00\n")
    replacement.replace(path)
    current = load_next_event([tmp_path], now=now, excluded=[old.generation])
    assert current.lines[0] == "NEW"
    assert current.generation != old.generation
    assert path.exists()


def test_generated_system_info_supports_contextual_pages(tmp_path):
    from argparse import Namespace
    from lcd_engine.lockfiles import load_rotation_script
    from lcd_lockfile_runner import Runner

    path = tmp_path / "lcd-rotation.script"
    path.write_text(
        '# Generated by lcd-system-info-publisher.\n'
        '# host\nframe "HOST test" "node up 1h"\n'
        '# net\nframe "NET wlan0 ok" "192.0.2.1"\n'
        '# health\nframe "SOC40C" "L0.1 FRAM80%"\n'
        '# disk\nframe "DISK /10%" "free 8G"\n'
        'frame "UNKEYED" "no action"\n'
    )
    runner = Runner(Namespace(lock_dir=[tmp_path]))
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    payloads = load_rotation_script([tmp_path], now=now)
    assert [p.rotation_key for p in payloads] == ["host", None, "health", "disk", None]
    screens = [runner.interaction_screen(p, "normal") for p in payloads]
    assert screens[0].pages[1][0] == "UPTIME"
    assert screens[2].pages[2][0] == "LOAD AVG"
    assert screens[3].pages[1][0] == "ROOT FREE"
    assert not screens[1].pages and not screens[4].pages
    path.write_text('# host\nframe "HOST custom" "not generated"\n')
    payload = load_rotation_script([tmp_path], now=now)[0]
    assert payload.rotation_key is None
    assert not runner.interaction_screen(payload, "normal").pages


def test_agentops_base_and_voice_stop_gestures(host):
    from lcd_engine.agentops import START, STOP
    broker, clock, connect = host
    observer = connect()
    base = Screen("normal:agentops", ("AGENT OPS 0/3", "Hold for voice"), "normal", action=START)
    broker.confirm(base)
    move(broker, clock, observer, 1., True)
    move(broker, clock, observer, 2., False)
    assert broker.take_base_actions() == (START,)
    broker.confirm(base)
    move(broker, clock, observer, 3., True)
    move(broker, clock, observer, 7.)
    move(broker, clock, observer, 8., False)
    assert broker.take_base_actions() == ()
    voice = Screen("voice:on", ("CODEX VOICE ON", ""), "voice", False, action=STOP)
    broker.confirm(voice)
    move(broker, clock, observer, 9., True)
    move(broker, clock, observer, 13.)
    assert broker.take_base_actions() == (STOP,)
    move(broker, clock, observer, 14., False)
    assert broker.take_base_actions() == ()
    broker.confirm(voice)
    move(broker, clock, observer, 15., True)
    move(broker, clock, observer, 16., False)
    assert broker.take_base_actions() == (STOP,)


def test_input_lifecycle_health_and_failures():
    from lcd_engine.input_gpio import InputLifecycle

    clock = Clock()
    edges = []
    state = {"probe": None, "fail_start": True, "fail_close": False}

    class Adapter:
        def __init__(self, chip, pin, callback):
            if state["fail_start"]:
                raise OSError("claim failed")
            self.callback = callback
            self.closed = 0

        def close(self):
            self.closed += 1
            if state["fail_close"]:
                raise OSError("cleanup failed")

    def probe(adapter):
        if state["probe"] == "error":
            raise OSError("probe failed")
        return state["probe"]

    lifecycle = InputLifecycle(Adapter, clock=clock, health_probe=probe)
    lifecycle.start(None, 17, edges.append)
    assert lifecycle.health()["channel"] == "inactive"
    with pytest.raises(OSError):
        lifecycle.start(0, 17, edges.append)
    assert lifecycle.health()["failure"] == "OSError"
    state["fail_start"] = False
    clock.now = 10.
    lifecycle.start(0, 17, edges.append)
    adapter = lifecycle.adapter
    assert lifecycle.health()["started_at_monotonic"] == 10.
    assert lifecycle.health()["failure"] is None
    with pytest.raises(RuntimeError):
        lifecycle.start(0, 17, edges.append)
    clock.now = 10000.
    assert lifecycle.health()["channel"] == "unknown"
    assert lifecycle.health()["last_edge_at_monotonic"] is None
    adapter.callback(True)
    assert edges == [True]
    assert lifecycle.health()["last_edge_at_monotonic"] == 10000.
    for value, expected in [(True, "available"), (False, "unavailable"),
                            (None, "unknown"), ("error", "unknown")]:
        state["probe"] = value
        assert lifecycle.health()["channel"] == expected
    assert lifecycle.health()["probe_error"] == "OSError"
    state["fail_close"] = True
    lifecycle.close()
    lifecycle.close()
    assert adapter.closed == 1
    assert lifecycle.health()["channel"] == "inactive"
    assert lifecycle.health()["failure"] == "OSError"


def test_gpio_adapter_held_button_and_claim_failure(monkeypatch):
    from types import SimpleNamespace
    from lcd_engine.input_gpio import EdgeGPIO

    events, closed, cancelled, callbacks = [], [], [], []
    api = SimpleNamespace(
        BOTH_EDGES=3, SET_PULL_UP=1,
        gpiochip_open=lambda chip: 42,
        gpio_claim_alert=lambda *args: None,
        gpio_set_debounce_micros=lambda *args: None,
        gpio_read=lambda *args: 0,
        gpiochip_close=closed.append,
    )

    def register(handle, pin, mode, callback):
        callbacks.append(callback)
        return SimpleNamespace(cancel=lambda: cancelled.append(True))

    api.callback = register
    monkeypatch.setitem(sys.modules, "lgpio", api)
    adapter = EdgeGPIO(0, 17, events.append)
    edge = callbacks[0]
    for level in (0, 2, 1):
        edge(0, 17, level, 0)
    assert events == []
    for level in (0, 1):
        edge(0, 17, level, 0)
    assert events == [True, False]
    adapter.close()
    assert cancelled == [True]
    assert closed == [42]

    def fail(*args):
        raise OSError("claim failed")

    api.gpio_claim_alert = fail
    with pytest.raises(OSError):
        EdgeGPIO(0, 17, events.append)
    assert closed == [42, 42]


def test_broker_input_health_status(tmp_path):
    clock = Clock()
    callbacks = []

    class Adapter:
        def __init__(self, chip, pin, callback):
            callbacks.append(callback)

        def close(self):
            pass

    broker = Broker(tmp_path / "broker.sock", {}, clock=clock,
                    input_factory=Adapter, input_health_probe=lambda adapter: False)
    broker.start(gpio_chip=0)
    try:
        peer = Peer(broker.path)
        try:
            status = peer.request("status")
            assert status["gpio"] is True
            assert status["input_health"]["channel"] == "unavailable"
            clock.now = 1.
            callbacks[0](True)
            assert peer.request("status")["input_health"]["last_edge_at_monotonic"] == 1.
        finally:
            peer.close()
    finally:
        broker.close()
    assert broker.gpio is None
