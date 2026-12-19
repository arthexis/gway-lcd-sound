"""Dispatch validated music and PCM file playback through local backends."""

import json
import math
import os
import shutil
import subprocess
import tempfile
import time
import wave

from sound_gpio_lock import playback_lock, play_interruptible
from sound_music import load_music, run_music_process

from .backends.audio import audio_commands, audio_env, render_wave
from .backends.gpio import configure_gpio, gpio_workdir, load_gpio, play_tone, reset_gpio, wait_for_gpio_ready
from .runtime import gpio_wait_seconds, log_backend, mark_noise_alarm_suppressed, playback_muted

def play_music_gpio(music, args):
    # Discovery must release the workdir lock before waiting for GPIO.
    with gpio_workdir() as directory:
        wait_for_gpio_ready(gpio_wait_seconds(), directory=directory)
        GPIO = load_gpio()
    next_suppression = 0.0

    def play_slice(frequency, duration):
        nonlocal next_suppression
        if frequency > 0 and time.monotonic() >= next_suppression:
            mark_noise_alarm_suppressed("music", "gpio", ((frequency, duration, 0),))
            next_suppression = time.monotonic() + 1
        # play_interruptible already holds the GPIO playback lock here.
        with gpio_workdir(directory):
            try:
                configure_gpio(GPIO, args.pin)
                play_tone(GPIO, args.pin, frequency, duration, args.volume)
            finally:
                reset_gpio(GPIO, args.pin)

    completed = play_interruptible(music.pattern, play_slice, playback_muted)
    log_backend(f"sound=music backend=gpio {'ok' if completed else 'stopped=muted'}")


def play_music_audio(music, args):
    """Use a validated private snapshot; never pass arbitrary user paths to a player."""
    with tempfile.TemporaryDirectory(prefix="gway-music-") as directory:
        wav_path = os.path.join(directory, "music.wav")
        if music.kind == "midi":
            synth = shutil.which("fluidsynth")
            bank = os.environ.get("GWAY_SOUND_SOUNDFONT", "/usr/share/sounds/sf2/default-GM.sf2")
            if not synth or not os.path.isfile(bank):
                raise RuntimeError("MIDI audio requires FluidSynth and a General MIDI SoundFont (GWAY_SOUND_SOUNDFONT)")
            midi_path = os.path.join(directory, "music.mid")
            with open(midi_path, "wb") as handle:
                handle.write(music.midi_bytes)
            status = run_music_process([synth, "-ni", "-F", wav_path, "-r", "44100", "-g",
                                        str(args.volume), bank, midi_path],
                                       playback_muted, 90, output_path=wav_path)
            if status is None:
                log_backend("sound=music backend=audio stopped=muted")
                return
            if status:
                raise RuntimeError(f"FluidSynth rendering failed (exit {status})")
        elif not render_wave(wav_path, music.pattern, args.volume, playback_muted):
            log_backend("sound=music backend=audio stopped=muted")
            return
        if playback_muted():
            return
        with wave.open(wav_path, "rb") as rendered:
            actual_seconds = rendered.getnframes() / rendered.getframerate()
        if actual_seconds > music.seconds + 30 or os.path.getsize(wav_path) > 80 * 1024 * 1024:
            raise RuntimeError("rendered music exceeds duration or size limit")
        for backend_name, command in audio_commands(wav_path, args.device):
            status = run_music_process(command, playback_muted, actual_seconds + 10,
                                       env=audio_env())
            if status is None:
                log_backend("sound=music backend=audio stopped=muted")
                return
            if status == 0:
                log_backend(f"sound=music backend={backend_name} ok")
                return
        raise RuntimeError("no audio player succeeded")


def music_main(parser, args):
    if (args.sequence is not None or args.pattern_json or args.event or args.motif
            or args.source or args.resolve or args.list_motifs or args.within is not None
            or args.sound != "list" or args.repeat != 1):
        parser.error("--file cannot be combined with other sound selection, cooldown or repeat")
    backend = "gpio" if args.backend == "auto" else args.backend
    try:
        if args.file.lower().endswith(".wav"):
            from sound_engine.wav_file import load, render
            if backend != "audio" or args.track is not None or args.tempo is not None:
                raise ValueError("WAV requires --backend audio, without track or tempo")
            pcm = load(args.file)
            if args.dry_run:
                print(json.dumps({"format": "wav", "backend": "audio",
                                  "seconds": pcm.seconds}, sort_keys=True))
                return 0
            if playback_muted() or args.volume <= 0:
                return 0
            with playback_lock("music-playback", timeout=0):
                with tempfile.TemporaryDirectory(prefix="gway-wav-") as directory:
                    target = os.path.join(directory, "audio.wav")
                    render(pcm, target, args.volume)
                    for backend_name, command in audio_commands(target, args.device):
                        status = run_music_process(command, playback_muted, pcm.seconds + 10,
                                                   env=audio_env())
                        if status is None or status == 0:
                            return 0
                    raise RuntimeError("no audio player succeeded")
        music = load_music(args.file, args.track, 1.0 if args.tempo is None else args.tempo)
        if backend == "audio" and music.kind == "midi" and (args.track is not None or args.tempo not in (None, 1.0)):
            raise ValueError("MIDI audio requires full file at original tempo")
        if not math.isfinite(args.volume):
            raise ValueError("invalid volume")
        if args.dry_run:
            print(json.dumps({"format": music.kind, "backend": backend, "track": args.track,
                              "tracks": music.tracks, "seconds": round(music.seconds, 3),
                              "steps": len(music.pattern)}, sort_keys=True))
            return 0
        if playback_muted() or args.volume <= 0:
            return 0
        with playback_lock("music-playback", timeout=0):
            if backend == "audio":
                play_music_audio(music, args)
            else:
                play_music_gpio(music, args)
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, wave.Error, EOFError) as exc:
        parser.error(str(exc))
