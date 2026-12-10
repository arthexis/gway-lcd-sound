"""Bounded PCM file playback input; never pass original paths to players."""
import array
import io
import math
import os
import stat
import sys
import wave
from dataclasses import dataclass

MAX_BYTES = 12 * 1024 * 1024


@dataclass(frozen=True)
class PCM:
    channels: int
    rate: int
    data: bytes

    @property
    def seconds(self):
        return len(self.data) / (2 * self.channels * self.rate)


def load(path):
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError("WAV must be a regular file at most 12 MiB")
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("WAV exceeds size limit")
    with wave.open(io.BytesIO(data), "rb") as wav:
        channels, rate, frames = wav.getnchannels(), wav.getframerate(), wav.getnframes()
        if (wav.getsampwidth() != 2 or channels not in (1, 2) or not
                8000 <= rate <= 48000 or not 0 < frames <= 60 * rate):
            raise ValueError("WAV requires 16-bit PCM, 1-2 channels, 8-48 kHz, at most 60 seconds")
        pcm = wav.readframes(frames)
        if len(pcm) != frames * channels * 2:
            raise ValueError("truncated WAV")
        return PCM(channels, rate, pcm)


def render(pcm, path, volume):
    if not math.isfinite(volume) or not 0 <= volume <= 1:
        raise ValueError("invalid WAV volume")
    samples = array.array("h")
    samples.frombytes(pcm.data)
    if sys.byteorder != "little":
        samples.byteswap()
    for i, sample in enumerate(samples):
        samples[i] = int(sample * volume)
    if sys.byteorder != "little":
        samples.byteswap()
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(pcm.channels)
        wav.setsampwidth(2)
        wav.setframerate(pcm.rate)
        wav.writeframes(samples.tobytes())
