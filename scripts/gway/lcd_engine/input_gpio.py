"""Event-driven GPIO input adapter for LCD interaction."""

import time

class EdgeGPIO:
    """lgpio stable-edge callbacks, not sampled GPIO reads."""
    def __init__(self, chip, pin, callback):
        import lgpio
        self.api = lgpio
        self.pin = pin
        self.handle = lgpio.gpiochip_open(chip)
        self.callback = None
        try:
            lgpio.gpio_claim_alert(self.handle, pin, lgpio.BOTH_EDGES, lgpio.SET_PULL_UP)
            lgpio.gpio_set_debounce_micros(self.handle, pin, 50000)
            self.armed = lgpio.gpio_read(self.handle, pin) == 1

            def edge(_chip, _pin, level, _tick):
                if level not in (0, 1):
                    return
                if not self.armed:
                    if level == 1:
                        self.armed = True
                    return
                callback(level == 0)

            self.callback = lgpio.callback(self.handle, pin, lgpio.BOTH_EDGES, edge)
        except Exception:
            self.close()
            raise

    def close(self):
        if self.callback is not None:
            self.callback.cancel()
        self.api.gpiochip_close(self.handle)


class InputLifecycle:
    """Own an optional input adapter independently of broker transport."""

    def __init__(self, factory=EdgeGPIO, *, clock=time.monotonic, health_probe=None):
        self.factory = factory
        self.clock = clock
        self.health_probe = health_probe
        self.adapter = None
        self.started_at = None
        self.last_edge_at = None
        self.failure = None

    def start(self, chip, pin, callback):
        if chip is not None:
            if self.adapter is not None:
                raise RuntimeError("GPIO input already started")
            self.failure = None
            self.last_edge_at = None
            self.started_at = None

            def observed(pressed):
                self.last_edge_at = self.clock()
                callback(pressed)

            try:
                self.adapter = self.factory(chip, pin, observed)
                self.started_at = self.clock()
            except Exception as exc:
                self.failure = type(exc).__name__
                raise

    def close(self):
        adapter, self.adapter = self.adapter, None
        if adapter is not None:
            try:
                adapter.close()
            except Exception as exc:
                # Preserve broker shutdown even if hardware cleanup fails.
                self.failure = type(exc).__name__

    def health(self):
        """Report evidence, never infer channel health from idle time."""
        adapter = self.adapter
        channel = "unknown" if adapter is not None else "inactive"
        probe_error = None
        if adapter is not None and self.health_probe is not None:
            try:
                result = self.health_probe(adapter)
                if result is True:
                    channel = "available"
                elif result is False:
                    channel = "unavailable"
            except Exception as exc:
                probe_error = type(exc).__name__
        return {"owned": adapter is not None, "channel": channel,
                "started_at_monotonic": self.started_at,
                "last_edge_at_monotonic": self.last_edge_at,
                "failure": self.failure, "probe_error": probe_error}
