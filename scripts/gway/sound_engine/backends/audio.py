"""PCM rendering and conventional audio output."""

import math
import os
import shutil
import struct
import subprocess
import tempfile
import wave

from ..runtime import audio_gain, CHANNELS, default_alsa_device, SAMPLE_RATE, clamp, log_backend

def audio_env():
    env = os.environ.copy()
    runtime_dir = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    if os.path.isdir(runtime_dir):
        env.setdefault("XDG_RUNTIME_DIR", runtime_dir)
        pulse_socket = os.path.join(runtime_dir, "pulse", "native")
        if os.path.exists(pulse_socket):
            env.setdefault("PULSE_SERVER", f"unix:{pulse_socket}")
    return env


def sample_envelope(index, total):
    if total <= 1:
        return 1.0
    attack = min(int(SAMPLE_RATE * 0.012), max(1, total // 4))
    release = min(int(SAMPLE_RATE * 0.018), max(1, total // 4))
    if index < attack:
        return index / attack
    if index >= total - release:
        return max(0.0, (total - index - 1) / release)
    return 1.0


def render_wave(path, pattern, volume, cancelled=None):
    amplitude = int(32767 * clamp(volume * audio_gain(), 0.0, 1.0))
    with wave.open(path, "wb") as wav:
        wav.setnchannels(CHANNELS)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        for frequency, duration, pause in pattern:
            tone_samples = max(1, int(SAMPLE_RATE * duration))
            frames = bytearray()
            for index in range(tone_samples):
                if cancelled is not None and index % 2048 == 0 and cancelled():
                    return False
                envelope = sample_envelope(index, tone_samples)
                sample = int(amplitude * envelope * math.sin(2 * math.pi * frequency * index / SAMPLE_RATE)) if frequency > 0 else 0
                frames.extend(struct.pack("<h", sample) * CHANNELS)
            wav.writeframes(frames)
            pause_samples = int(SAMPLE_RATE * pause)
            if pause_samples > 0:
                wav.writeframes(b"\x00\x00" * CHANNELS * pause_samples)
    return True


def audio_commands(path, device):
    if shutil.which("paplay"):
        command = ["paplay"]
        if device:
            command.extend(["--device", device])
        command.append(path)
        yield "paplay", command
    if shutil.which("pw-play"):
        command = ["pw-play"]
        if device:
            command.extend(["--target", device])
        command.append(path)
        yield "pw-play", command
    if shutil.which("aplay"):
        command = ["aplay", "-q"]
        alsa_device = default_alsa_device() or device
        if alsa_device:
            command.extend(["-D", alsa_device])
        command.append(path)
        yield "aplay", command


def play_audio_pattern(name, pattern, *, volume, device):
    if volume <= 0:
        return
    last_error = "no audio player found"
    with tempfile.NamedTemporaryFile(prefix=f"gway-sound-{name}-", suffix=".wav", delete=False) as handle:
        path = handle.name
    try:
        render_wave(path, pattern, volume)
        for backend_name, command in audio_commands(path, device):
            result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=audio_env(), check=False)
            if result.returncode == 0:
                log_backend(f"sound={name} backend={backend_name} device={device or 'default'} ok")
                return
            stderr = result.stderr.decode("utf-8", "replace").strip()
            last_error = f"{backend_name} exited {result.returncode}: {stderr}"
            log_backend(f"sound={name} backend={backend_name} device={device or 'default'} failed={last_error!r}")
    finally:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
    raise RuntimeError(last_error)
