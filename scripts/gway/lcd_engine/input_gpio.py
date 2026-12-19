"""Event-driven GPIO input adapter for LCD interaction."""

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
