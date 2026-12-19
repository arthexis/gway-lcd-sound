"""GPIO PWM output with lazy hardware discovery and explicit pin cleanup."""

from contextlib import contextmanager
import os
import tempfile
import threading
import time

from ..runtime import gpio_wait_seconds, MAX_DUTY_CYCLE, clamp

def ensure_gpio_workdir():
    candidates = []
    configured = os.environ.get("NODE_SOUND_GPIO_WORKDIR") or os.environ.get("GWAY_SOUND_GPIO_WORKDIR")
    if configured:
        candidates.append(configured)
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    candidates.append(os.path.join(runtime_dir, "gway-sound"))
    candidates.append(os.path.join(tempfile.gettempdir(), f"gway-sound-{os.getuid()}"))

    last_error = ""
    for candidate in candidates:
        try:
            os.makedirs(candidate, mode=0o700, exist_ok=True)
            os.chmod(candidate, 0o700)
            return os.path.abspath(candidate)
        except Exception as exc:
            last_error = f"{candidate}: {exc}"
    raise RuntimeError(f"no writable GPIO workdir available: {last_error}")


# Serialize engine-owned directory changes; cwd is process-wide.
_WORKDIR_LOCK = threading.RLock()


@contextmanager
def gpio_workdir(directory=None):
    with _WORKDIR_LOCK:
        original = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
        try:
            if directory is None:
                directory = ensure_gpio_workdir()
            os.chdir(directory)
            yield directory
        finally:
            try:
                os.fchdir(original)
            finally:
                os.close(original)


def load_gpio():
    try:
        import RPi.GPIO as GPIO  # type: ignore
    except Exception as exc:
        raise RuntimeError(f"RPi.GPIO unavailable: {exc}") from exc
    return GPIO


def gpio_ready_error(directory=None):
    try:
        if directory is None:
            ensure_gpio_workdir()
        elif not os.path.isdir(directory):
            raise RuntimeError(f"GPIO workdir missing: {directory}")
    except Exception as exc:
        return f"GPIO workdir unavailable: {exc}"
    if not (os.path.exists("/dev/gpiomem") or os.path.exists("/dev/gpiochip0")):
        return "GPIO device node is missing"
    try:
        import RPi.GPIO  # type: ignore  # noqa: F401
    except Exception as exc:
        return f"RPi.GPIO unavailable: {exc}"
    return ""


def wait_for_gpio_ready(timeout_seconds, *, directory=None):
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    last_error = gpio_ready_error(directory)
    while last_error and time.monotonic() < deadline:
        time.sleep(0.15)
        last_error = gpio_ready_error(directory)
    if last_error:
        raise RuntimeError(last_error)


def configure_gpio(GPIO, pin):
    GPIO.setwarnings(False)
    mode = GPIO.getmode()
    if mode is None:
        GPIO.setmode(GPIO.BCM)
    elif mode != GPIO.BCM:
        raise RuntimeError(f"different GPIO mode already active: {mode}")
    GPIO.setup(pin, GPIO.OUT)


def reset_gpio(GPIO, pin):
    try:
        GPIO.cleanup(pin)
    except Exception:
        pass


def play_tone(GPIO, pin, frequency, duration, volume):
    duty = clamp(volume, 0.0, 1.0) * MAX_DUTY_CYCLE
    if duty <= 0 or frequency <= 0 or duration <= 0:
        time.sleep(max(0.0, duration))
        return
    pwm = GPIO.PWM(pin, int(round(frequency)))
    pwm.start(0)
    try:
        attack = min(0.012, duration / 4)
        release = min(0.018, duration / 4)
        sustain = max(0.0, duration - attack - release)
        for step in range(1, 5):
            pwm.ChangeDutyCycle(duty * step / 4)
            time.sleep(attack / 4)
        if sustain > 0:
            time.sleep(sustain)
        for step in range(3, -1, -1):
            pwm.ChangeDutyCycle(duty * step / 4)
            time.sleep(release / 4)
    finally:
        pwm.stop()


def play_gpio_pattern(pattern, *, pin, volume):
    with gpio_workdir() as directory:
        wait_for_gpio_ready(gpio_wait_seconds(), directory=directory)
        GPIO = load_gpio()
        try:
            configure_gpio(GPIO, pin)
            for frequency, duration, pause in pattern:
                play_tone(GPIO, pin, frequency, duration, volume)
                if pause > 0:
                    time.sleep(pause)
        finally:
            reset_gpio(GPIO, pin)
    return directory
