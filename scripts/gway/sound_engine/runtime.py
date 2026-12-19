"""Shared settings and runtime state for the local playback engine."""

import json
import os
import time
from datetime import datetime, timezone

from . import mute as sound_mute

def default_pin():
    return int(os.environ.get("NODE_SOUND_GPIO_PIN") or os.environ.get("GWAY_SOUND_GPIO_PIN", "18"))

DEFAULT_BACKEND = "gpio"
def default_audio_device():
    return os.environ.get("NODE_SOUND_AUDIO_DEVICE") or os.environ.get("GWAY_SOUND_AUDIO_DEVICE", "")

def default_alsa_device():
    return os.environ.get("NODE_SOUND_ALSA_DEVICE") or os.environ.get("GWAY_SOUND_ALSA_DEVICE", "")

def backend_log():
    return os.environ.get("GWAY_SOUND_BACKEND_LOG", "/home/arthe/.local/state/codex-sound-hooks/backend.log")

def gpio_mute_file():
    return (
        os.environ.get("NODE_SOUND_GPIO_MUTE_FILE")
        or os.environ.get("GWAY_SOUND_GPIO_MUTE_FILE")
        or os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "gway-sound", "gpio-muted")
    )

MAX_DUTY_CYCLE = 28.0
SAMPLE_RATE = 48000
CHANNELS = 2
def audio_gain():
    return float(os.environ.get("NODE_SOUND_AUDIO_GAIN") or os.environ.get("GWAY_SOUND_AUDIO_GAIN", "2.0"))

def gpio_wait_seconds():
    return float(os.environ.get("NODE_SOUND_GPIO_WAIT_SECONDS") or os.environ.get("GWAY_SOUND_GPIO_WAIT_SECONDS", "8.0"))

def noise_alarm_suppress_file():
    return (
        os.environ.get("NODE_SOUND_NOISE_ALARM_SUPPRESS_FILE")
        or os.environ.get("GWAY_SOUND_NOISE_ALARM_SUPPRESS_FILE")
        or os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "gway-sound", "noise-alarm-suppress.json")
    )

def noise_alarm_suppress_seconds():
    return float(
        os.environ.get("NODE_SOUND_NOISE_ALARM_SUPPRESS_SECONDS")
        or os.environ.get("GWAY_SOUND_NOISE_ALARM_SUPPRESS_SECONDS", "15.0")
    )



def clamp(value, lower, upper):
    return max(lower, min(upper, value))


def log_backend(message):
    try:
        path = backend_log()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {message}\n")
    except Exception:
        pass


def pattern_seconds(pattern):
    return sum(max(0.0, duration) + max(0.0, pause) for _frequency, duration, pause in pattern)


def mark_noise_alarm_suppressed(name, backend, pattern):
    if backend != "gpio":
        return
    seconds = noise_alarm_suppress_seconds()
    if seconds <= 0:
        return
    now = time.time()
    suppress_until_epoch = now + pattern_seconds(pattern) + seconds
    payload = {
        "sound": name,
        "backend": backend,
        "pid": os.getpid(),
        "started_at": datetime.now(timezone.utc).isoformat(),
        "suppress_until": datetime.fromtimestamp(suppress_until_epoch, timezone.utc).isoformat(),
        "suppress_until_epoch": suppress_until_epoch,
    }
    try:
        path = noise_alarm_suppress_file()
        directory = os.path.dirname(path)
        os.makedirs(directory, mode=0o700, exist_ok=True)
        tmp_path = f"{path}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True)
            handle.write("\n")
        os.replace(tmp_path, path)
    except Exception as exc:
        log_backend(f"sound={name} noise_alarm_suppress_marker_failed={exc!r}")


def gpio_muted():
    # Retain legacy function name; the marker now mutes all backends.
    return os.path.exists(gpio_mute_file())


def playback_muted():
    return sound_mute.status()["muted"]

def repeat_playback(callback, args):
    for iteration in range(args.repeat):
        if not args.dry_run and playback_muted():
            log_backend(f"playback skipped=muted iteration={iteration + 1}")
            break
        callback()
        if iteration + 1 < args.repeat and not args.dry_run and args.pause > 0:
            time.sleep(args.pause)
