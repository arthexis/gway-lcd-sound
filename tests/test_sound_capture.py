import os
import subprocess
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.gway.sound_engine import capture


def test_discovery_distinguishes_empty_and_unavailable(monkeypatch):
    monkeypatch.setattr(capture.shutil, "which", lambda _: None)
    assert capture.sources() is None
    monkeypatch.setattr(capture.shutil, "which", lambda _: "/fake/pactl")
    monkeypatch.setattr(capture.subprocess, "run", lambda *a, **k:
                        SimpleNamespace(returncode=0, stdout=""))
    assert capture.sources() == []
    monkeypatch.setattr(capture.subprocess, "run", lambda *a, **k:
                        SimpleNamespace(returncode=0, stdout="1\talsa_input.usb\tx\n2\talsa_output.monitor\tx\n"))
    assert capture.sources() == ["alsa_input.usb"]
    monkeypatch.setattr(capture.subprocess, "run", lambda *a, **k:
                        SimpleNamespace(returncode=1, stdout=""))
    assert capture.sources() is None


def mock_recorder(monkeypatch, code=124):
    monkeypatch.setattr(capture, "sources", lambda: ["alsa_input.usb"])
    monkeypatch.setattr(capture.shutil, "which", lambda name: "/fake/" + name)

    def run(command, **kwargs):
        assert command[:5] == ["/fake/timeout", "--signal=TERM",
                               "--kill-after=2s", "1s", "/fake/parec"]
        assert "--device=alsa_input.usb" in command
        assert kwargs["timeout"] == 6
        assert len(kwargs["pass_fds"]) == 1
        kwargs["stdout"].write(b"\x00\x00" * 8000)
        return SimpleNamespace(returncode=code)

    monkeypatch.setattr(capture.subprocess, "run", run)


def test_capture_wav_is_private_and_bounded(monkeypatch, tmp_path):
    root = tmp_path / "archive"
    mock_recorder(monkeypatch)
    result = capture.record("alsa_input.usb", 1, rate=8000, root=root)
    path = Path(result["path"])
    assert path.parent == root and result["duration_seconds"] == 1
    assert path.stat().st_mode & 0o777 == 0o600
    assert root.stat().st_mode & 0o777 == 0o700
    with wave.open(str(path), "rb") as audio:
        assert (audio.getframerate(), audio.getnframes(), audio.getnchannels()) == (8000, 8000, 1)
    assert capture.recordings(root) == {"recordings": [path.name], "truncated": False}


def test_failed_capture_and_lock_contention(monkeypatch, tmp_path):
    root = tmp_path / "archive"
    mock_recorder(monkeypatch, code=1)
    with pytest.raises(RuntimeError):
        capture.record("alsa_input.usb", 1, root=root)
    assert capture.recordings(root)["recordings"] == []
    lock = capture._lock(root)
    try:
        with pytest.raises(BlockingIOError):
            capture.record("alsa_input.usb", 1, root=root)
    finally:
        os.close(lock)


@pytest.mark.parametrize("source,seconds,name", [
    ("sink.monitor", 1, "ok"), ("--device=x", 1, "ok"),
    ("mic", 0, "ok"), ("mic", 61, "ok"), ("mic", 1, "../bad"),
])
def test_invalid_parameters_do_not_start_process(source, seconds, name, monkeypatch):
    monkeypatch.setattr(capture, "sources", lambda: pytest.fail("must validate first"))
    with pytest.raises(ValueError):
        capture.record(source, seconds, name=name)


def test_archive_rejects_symlink_and_public_directory(tmp_path):
    root = tmp_path / "real"
    root.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(root, target_is_directory=True)
    with pytest.raises(ValueError):
        capture.recordings(link)
    root.chmod(0o755)
    with pytest.raises(ValueError):
        capture.recordings(root)


def test_pcm_snapshot_validation_and_scaling(tmp_path):
    from scripts.gway.sound_engine import wav_file
    import struct
    path = tmp_path / "input.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(struct.pack("<hh", 2000, -2000))
    pcm = wav_file.load(path)
    assert pcm.seconds == 2 / 8000
    target = tmp_path / "scaled.wav"
    wav_file.render(pcm, target, .5)
    with wave.open(str(target), "rb") as wav:
        assert struct.unpack("<hh", wav.readframes(2)) == (1000, -1000)
    link = tmp_path / "link.wav"
    link.symlink_to(path)
    with pytest.raises(OSError):
        wav_file.load(link)
    path.write_bytes(b"bad")
    with pytest.raises((wave.Error, EOFError)):
        wav_file.load(path)


def test_wav_dry_run_through_public_cli(tmp_path):
    import json
    root = Path(__file__).resolve().parents[1] / "scripts/gway"
    path = tmp_path / "audio.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(b"\0\0" * 8000)
    result = subprocess.run(
        ["bash", str(root / "sound.sh"), "--file", str(path), "--backend", "audio", "--dry-run"],
        capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"format": "wav", "backend": "audio", "seconds": 1.0}
