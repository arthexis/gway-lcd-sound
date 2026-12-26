"""One Linux GPIO v2 input, polled by the broker's existing selector."""
import fcntl
import os
import struct
import time

# linux/gpio.h, asm-generic ioctl encoding used on Raspberry Pi.
# offsets[64], consumer, config (one debounce attribute and nine unused),
# num_lines, event_buffer_size, padding, returned line fd.
_REQUEST = struct.Struct("=I252x32sQI20xI4xI4xQ216xII20xi")
_VALUES = struct.Struct("=QQ")
_EVENT = struct.Struct("=QIIII24x")
_GET_LINE = 0xC000B407 | (_REQUEST.size << 16)
_GET_VALUES = 0xC000B40E | (_VALUES.size << 16)
_INPUT = 1 << 2
_BOTH_EDGES = (1 << 4) | (1 << 5)
_PULL_UP = 1 << 8
_DEBOUNCE = 3
_RISING, _FALLING = 1, 2


class EdgeGPIO:
    """Keep one exclusive line request. No notification FIFO or helper thread."""

    def __init__(self, chip, pin):
        self.pin = pin
        self.sequence = 0
        request = bytearray(_REQUEST.pack(
            pin, b"gway-lcd-button", _INPUT | _BOTH_EDGES | _PULL_UP,
            1, _DEBOUNCE, 50000, 1, 1, 32, -1))
        chip_fd = os.open(f"/dev/gpiochip{chip}", os.O_RDONLY | os.O_CLOEXEC)
        try:
            fcntl.ioctl(chip_fd, _GET_LINE, request)
            self.fd = _REQUEST.unpack(request)[-1]
        finally:
            os.close(chip_fd)
        try:
            os.set_blocking(self.fd, False)
            values = bytearray(_VALUES.pack(0, 1))
            fcntl.ioctl(self.fd, _GET_VALUES, values)
            self.armed = bool(_VALUES.unpack(values)[0] & 1)
            self.started = time.monotonic_ns()
        except Exception:
            self.close()
            raise

    def fileno(self):
        return self.fd

    def drain(self, edges, overflow):
        try:
            data = os.read(self.fd, 32 * _EVENT.size)
        except BlockingIOError:
            return
        if not data or len(data) % _EVENT.size:
            raise OSError("invalid GPIO event stream")
        for stamp, kind, offset, seq, _ in _EVENT.iter_unpack(data):
            if offset != self.pin or kind not in (_RISING, _FALLING):
                raise OSError("unexpected GPIO event")
            if seq != ((self.sequence + 1) & 0xffffffff):
                # A lost edge can turn a short press into an unintended hold.
                # Discard the whole batch and require a clean release.
                overflow.set()
                self.armed = True
                self.sequence = _EVENT.unpack_from(data, len(data) - _EVENT.size)[3]
                return
            self.sequence = seq
            if stamp <= self.started or not self.armed:
                self.armed = kind == _RISING
                continue
            edges.put_nowait((kind == _FALLING, stamp / 1_000_000_000))

    def close(self):
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1
