"""Coordinate earcon playback without exposing hardware to producers."""

from sound_gpio_lock import alert_playback

from .backends.audio import play_audio_pattern
from .backends.gpio import play_gpio_pattern
from .catalogue import DESCRIPTIONS, PATTERNS
from .runtime import log_backend, mark_noise_alarm_suppressed, playback_muted

def play_pattern(name, *, pin, volume, backend, device, dry_run=False, pattern=None):
    if pattern is None:
        if name not in PATTERNS:
            raise RuntimeError(f"unknown sound: {name}")
        pattern = PATTERNS[name]
    if dry_run:
        steps = " ".join(f"{freq}Hz/{duration * 1000:.0f}ms" for freq, duration, _pause in pattern)
        print(f"{name}: {DESCRIPTIONS.get(name, 'source motif')} - {steps} backend={backend} device={device or 'default'}")
        return
    if backend == "auto":
        backend = "gpio"
    if playback_muted():
        log_backend(f"sound={name} backend={backend} skipped=muted")
        return
    if backend == "audio":
        try:
            play_audio_pattern(name, pattern, volume=volume, device=device)
            return
        except Exception as exc:
            log_backend("audio playback failed", fault_code="audio-playback-failed")
            raise
    # Button feedback is opportunistic: never wait behind an alert.
    with alert_playback(timeout=0 if name in ("button", "button-long", "button-cancel") else 10):
        if playback_muted():
            return
        mark_noise_alarm_suppressed(name, backend, pattern)
        try:
            directory = play_gpio_pattern(pattern, pin=pin, volume=volume)
        except Exception:
            log_backend("GPIO playback failed", fault_code="gpio-playback-failed")
            raise
    log_backend(f"sound={name} backend=gpio pin={pin} cwd={directory} ok")


def play_custom(pattern, args):
    # Retain the historical diagnostic name, without mutating the built-in catalogue.
    play_pattern("__custom_preview__", pin=args.pin, volume=args.volume,
                 backend=args.backend, device=args.device, dry_run=args.dry_run,
                 pattern=pattern)
