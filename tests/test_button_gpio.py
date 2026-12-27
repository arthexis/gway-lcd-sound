"""GPIO ABI and selector tests with a pipe in place of the kernel line."""
import os
import selectors
import struct
import time

import pytest

from scripts.gway.lcd_engine import input_gpio as button
from scripts.gway.lcd_engine.interaction_host import Broker, Screen


@pytest.fixture
def line(tmp_path, monkeypatch):
    reader, writer = os.pipe()
    chip = os.open(os.devnull, os.O_RDONLY)
    level = [1]

    def claim(path, flags):
        assert path == "/dev/gpiochip0"
        return os.dup(chip)

    def ioctl(fd, op, data):
        # Verify offsets independently against Linux gpio_v2_line_request.
        if op == 0xC250B407:
            assert len(data) == 592
            assert struct.unpack_from("=I", data)[0] == 17
            assert struct.unpack_from("=QI", data, 288) == (0x134, 1)
            assert struct.unpack_from("=I4xI4xQ", data, 320) == (3, 50000, 1)
            assert struct.unpack_from("=II", data, 560) == (1, 32)
            struct.pack_into("=i", data, 588, os.dup(reader))
        else:
            assert op == 0xC010B40E
            assert struct.unpack("=QQ", data) == (0, 1)
            struct.pack_into("=Q", data, 0, level[0])

    def make(initial=1):
        level[0] = initial
        with monkeypatch.context() as m:
            m.setattr(button.os, "open", claim)
            m.setattr(button.fcntl, "ioctl", ioctl)
            return button.EdgeGPIO(0, 17)

    try:
        yield make, writer
    finally:
        for fd in (reader, writer, chip):
            os.close(fd)


def event(seq, falling, stamp, pin=17):
    return struct.pack("=QIIII24x", stamp, 2 if falling else 1, pin, seq, seq)


def test_first_edges_before_selector_wait_are_not_lost(line, tmp_path):
    make, writer = line
    b = Broker(tmp_path / "broker.sock", {})
    b.selector = selectors.DefaultSelector()
    b.gpio = make()
    b.confirm(Screen("host", ("HOST", "ready"), "normal"))
    start = time.monotonic_ns()  # Press follows frame confirmation.
    # No later edge, IPC or wake can rescue a missed initial notification.
    os.write(writer, event(1, True, start) + event(2, False, start + 300_000_000))
    b.selector.register(b.gpio, selectors.EVENT_READ, "gpio")
    # Bound the hardware-free test even if delivery regresses.
    select = b.selector.select

    def once(timeout):
        b.stop.set()
        return select(0)

    b.selector.select = once
    try:
        b._run()
        assert b.press_count == 1
        assert b.last_gesture == "short"
        assert [s.key for s in b.take_shorts()] == ["host"]
    finally:
        b.close()


def test_held_at_start_and_sequence_loss_cannot_invoke_action(line, tmp_path):
    make, writer = line
    b = Broker(tmp_path / "broker.sock", {})
    b.gpio = make(0)
    b.confirm(Screen("host", ("HOST", "ready"), "normal"))
    start = b.gpio.started + 1

    def feed(seq, falling):
        os.write(writer, event(seq, falling, start + seq * 100_000_000))
        b.gpio.drain(b.edges, b.overflow)
        b._drain_edges()

    try:
        feed(1, False)
        assert b.press_count == 0
        feed(2, True)
        feed(4, True)
        feed(5, False)
        assert not b.take_shorts() and not b.state.held
        feed(6, True)
        feed(7, False)
        assert len(b.take_shorts()) == 1
    finally:
        b.close()


def test_idle_selector_has_no_timer_and_closed_line_is_not_a_press(line, tmp_path):
    make, _ = line
    b = Broker(tmp_path / "broker.sock", {})
    b.gpio = make()
    b.selector = selectors.DefaultSelector()
    b.selector.register(b.gpio, selectors.EVENT_READ, "gpio")
    try:
        assert b.selector.select(0) == []
        b.gpio.drain(b.edges, b.overflow)
        assert b.edges.empty()
        assert b.state.deadline is None
        fd = b.gpio.fileno()
    finally:
        b.close()
    with pytest.raises(OSError):
        os.fstat(fd)


@pytest.mark.parametrize("failure", ["invalid", "io"])
def test_gpio_failure_keeps_broker_and_modal_alive(line, tmp_path, caplog, failure):
    make, writer = line
    b = Broker(tmp_path / "broker.sock", {}, clock=lambda: 10.)
    b.selector = selectors.DefaultSelector()
    gpio = b.gpio = make()
    b.selector.register(gpio, selectors.EVENT_READ, "gpio")
    token = b.state.acquire(0.)
    b.state.press(9., None)
    # A valid release followed by a malformed record must not reach the owner.
    stamp = gpio.started + 1
    os.write(writer, event(1, False, stamp) + event(2, True, stamp, pin=18))
    if failure == "io":
        def fail(*args):
            raise OSError(5, "input/output error")
        gpio.drain = fail
    select = b.selector.select
    calls = []

    def bounded(timeout):
        calls.append(timeout)
        if len(calls) == 2:
            b.stop.set()
            assert gpio.fd == -1 and not b.selector.get_map()
            assert b.state.owns(token) and not b.state.held
            assert b.edges.empty() and b.last_gesture is None
            assert timeout == 299.  # Only the existing modal idle timer remains.
            status = b._request(None, {"version": 1, "op": "status"}, 10.)
            assert status["modal"] and not status["gpio"]
        return select(0)

    b.selector.select = bounded
    try:
        b._run()
        assert len(calls) == 2
        assert caplog.text.count("lcd-gpio-input-disabled") == 1
        assert "OSError" in caplog.text
    finally:
        b.close()
