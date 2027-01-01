"""Optional disconnected USB output is not a playback fault."""
from types import SimpleNamespace
import subprocess
from pathlib import Path
import sys

import pytest

GWAY = Path(__file__).resolve().parents[1] / 'scripts' / 'gway'
sys.path.insert(0, str(GWAY))
from sound_engine.backends import audio  # noqa: E402

USB = 'alsa_output.usb-Jabra.test'
PATTERN = ((440, 0.01, 0),)


def test_missing_explicit_usb_sink_skips_render_and_play(monkeypatch):
    monkeypatch.setattr(audio, 'default_alsa_device', lambda: '')
    monkeypatch.setattr(audio.shutil, 'which', lambda _: '/fake/pactl')
    monkeypatch.setattr(audio.subprocess, 'run', lambda *a, **k:
                        SimpleNamespace(returncode=0, stdout='74\talsa_output.analog\tx\n'))
    monkeypatch.setattr(audio, 'render_wave', lambda *a, **k: pytest.fail('rendered absent output'))
    assert audio.expected_usb_output_absent(USB)
    audio.play_audio_pattern('notice', PATTERN, volume=0.2, device=USB)
    assert not audio.expected_usb_output_absent('')
    assert not audio.expected_usb_output_absent('alsa_output.analog')


def test_missing_mic_is_not_evidence_that_speaker_is_unavailable(monkeypatch):
    monkeypatch.setattr(audio, 'default_alsa_device', lambda: '')
    monkeypatch.setattr(audio.shutil, 'which', lambda _: '/fake/pactl')
    monkeypatch.setattr(audio.subprocess, 'run', lambda *a, **k:
                        SimpleNamespace(returncode=0, stdout=f'74\t{USB}\tx\n'))
    assert not audio.expected_usb_output_absent(USB)
    monkeypatch.setattr(audio.subprocess, 'run', lambda *a, **k:
                        SimpleNamespace(returncode=1, stdout=''))
    assert not audio.expected_usb_output_absent(USB)
    monkeypatch.setattr(audio.subprocess, 'run', lambda *a, **k:
                        SimpleNamespace(returncode=0, stdout='malformed'))
    assert not audio.expected_usb_output_absent(USB)
    monkeypatch.setattr(audio, 'default_alsa_device', lambda: 'hw:Other')
    assert not audio.expected_usb_output_absent(USB)


@pytest.mark.parametrize('disconnected', [True, False])
def test_failed_playback_only_ignored_if_target_disappeared(monkeypatch, disconnected):
    states = iter([False, disconnected])
    monkeypatch.setattr(audio, 'expected_usb_output_absent', lambda _: next(states))
    monkeypatch.setattr(audio, 'render_wave', lambda *a, **k: None)
    monkeypatch.setattr(audio, 'audio_commands', lambda *a: [('paplay', ['fake'])])
    monkeypatch.setattr(audio.subprocess, 'run', lambda *a, **k:
                        subprocess.CompletedProcess(['fake'], 1, stderr=b'failed'))
    if disconnected:
        audio.play_audio_pattern('notice', PATTERN, volume=0.2, device=USB)
    else:
        with pytest.raises(RuntimeError):
            audio.play_audio_pattern('notice', PATTERN, volume=0.2, device=USB)
