"""Argument parsing and dispatch for the stable sound.sh entry point."""

import argparse
import fcntl
import json
import math
import os
import sqlite3
import stat
import sys
import tempfile
import time

from sound_sequence import validate as validate_sequence, parse_sequence

from . import mute as sound_mute
from .catalogue import DESCRIPTIONS, PATTERNS
from .event_store import DEFAULT_EVENT_DB, custom_pattern, event_database, motif_for, motif_identity, resolve_event
from .event_player import play_event, play_within
from .music_player import music_main
from .player import play_custom, play_pattern
from .runtime import DEFAULT_AUDIO_DEVICE, DEFAULT_BACKEND, DEFAULT_PIN, clamp, playback_muted, repeat_playback

def list_sounds():
    for name in PATTERNS:
        print(f"{name:<9} {DESCRIPTIONS[name]}")
    print("alert     alias for attention (unless custom)")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="sound.sh",
        description="GPIO earcon vocabulary for this host.",
    )
    parser.add_argument(
        "sound",
        nargs="?",
        default="list",
        help="sound name, list, all, or test",
    )
    parser.add_argument("--pattern-json", help="Internal: preview a validated JSON pattern without saving")
    parser.add_argument("--file", help="Local MIDI, RTTTL or bounded PCM WAV file")
    parser.add_argument("--track", type=int, help="Zero-based MIDI track (GPIO only)")
    parser.add_argument("--tempo", type=float, help="Playback speed multiplier (0.25-4)")
    parser.add_argument("--sequence", help="One-shot gway-piano-v1 JSON composition; never persisted")
    parser.add_argument("--motif", help="Explicit motif to play before a sound; bypasses event cooldown")
    parser.add_argument("--list-motifs", action="store_true", help="Print installed motif names as JSON")
    parser.add_argument("--event", help="Producer-owned event name")
    parser.add_argument("--source", help="Producer identity for event lookup")
    parser.add_argument("--resolve", action="store_true", help="Print event resolution as JSON without playback")
    parser.add_argument("--event-db", default=DEFAULT_EVENT_DB, help="SQLite event mapping path")
    parser.add_argument("--pin", type=int, default=DEFAULT_PIN, help="BCM GPIO pin, default 18")
    parser.add_argument("--volume", type=float, default=0.42, help="0.0-1.0, default 0.42")
    parser.add_argument("--pause", type=float, default=0.35, help="seconds between repeats or sounds (0-3)")
    parser.add_argument("--repeat", type=int, default=1, help="plays per invocation (1-20; default 1)")
    parser.add_argument("--within", type=float, help="suppress the same sound and motif for N seconds (0-86400)")
    parser.add_argument("--backend", choices=("auto", "audio", "gpio"), default=DEFAULT_BACKEND, help="playback backend; normal earcons use gpio")
    parser.add_argument("--device", default=DEFAULT_AUDIO_DEVICE, help="PulseAudio/PipeWire sink or ALSA device")
    parser.add_argument("--dry-run", action="store_true", help="print patterns without playing")
    return parser


def main(argv):
    if argv and argv[0] in ("status", "mute", "unmute", "toggle"):
        return sound_mute.main(argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.file is not None and not math.isfinite(args.volume):
        parser.error("invalid volume")
    args.volume = clamp(args.volume, 0.0, 1.0)
    if not math.isfinite(args.pause) or not 0 <= args.pause <= 3:
        parser.error("--pause must be between 0 and 3 seconds")
    if not 1 <= args.repeat <= 20:
        parser.error("--repeat must be between 1 and 20")
    if args.within is not None and (not math.isfinite(args.within) or not 0 <= args.within <= 86400):
        parser.error("--within must be between 0 and 86400 seconds")
    if args.within is not None and (args.sequence is not None or args.pattern_json or args.list_motifs or args.resolve):
        parser.error("--within requires a named sound or event playback")
    args.backend = (args.backend or "auto").strip().lower()
    if args.file is not None:
        return music_main(parser, args)
    if args.track is not None or args.tempo is not None:
        parser.error("--track and --tempo require --file")
    if args.sequence is not None:
        if args.pattern_json or args.event or args.motif or args.resolve or args.source or args.sound != "list":
            parser.error("--sequence cannot be combined with other sound selection")
        if args.repeat != 1:
            parser.error("--sequence cannot be repeated")
        try:
            pattern = tuple(tuple(note) for note in parse_sequence(args.sequence))
        except ValueError as exc:
            parser.error(str(exc))
        runtime = os.environ.get("XDG_RUNTIME_DIR") or os.path.join(tempfile.gettempdir(), f"gway-sound-{os.getuid()}")
        lock_dir = os.path.join(runtime, "gway-sound")
        if os.path.islink(lock_dir):
            parser.error("unsafe sound lock directory")
        os.makedirs(lock_dir, mode=0o700, exist_ok=True)
        dir_info = os.lstat(lock_dir)
        if (not stat.S_ISDIR(dir_info.st_mode)
                or dir_info.st_uid != os.getuid() or dir_info.st_mode & 0o077):
            parser.error("unsafe sound lock directory")
        lock_fd = os.open(os.path.join(lock_dir, "one-shot.lock"),
                          os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            lock_info = os.fstat(lock_fd)
            if lock_info.st_uid != os.getuid() or lock_info.st_mode & 0o077 or not stat.S_ISREG(lock_info.st_mode):
                parser.error("unsafe sound lock file")
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            repeat_playback(lambda: play_custom("sequence", pattern, args), args)
        finally:
            os.close(lock_fd)
        return 0
    if args.pattern_json:
        if args.event or args.motif or args.resolve:
            parser.error("--pattern-json cannot be combined with event or motif playback")
        try:
            raw = json.loads(args.pattern_json)
            pattern = tuple(tuple(note) for note in validate_sequence(raw))
            repeat_playback(lambda: play_custom("preview", pattern, args), args)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            parser.error(str(exc))
        return 0
    if args.list_motifs:
        if args.repeat != 1:
            parser.error("--repeat requires playback")
        if args.event or args.motif or args.sound != "list":
            parser.error("--list-motifs cannot be combined with playback")
        with event_database(args.event_db) as db:
            print(json.dumps([row[0] for row in db.execute("SELECT source FROM motifs ORDER BY source")]))
        return 0
    if args.motif and args.event:
        parser.error("--motif is only for direct sound playback")
    if args.resolve and not args.event:
        parser.error("--resolve requires --event")
    if args.resolve and args.repeat != 1:
        parser.error("--repeat cannot be used with --resolve")
    if args.source and not args.event:
        parser.error("--source requires --event")
    if args.event:
        try:
            with event_database(args.event_db) as db:
                resolved = resolve_event(args.source, args.event, db)
        except (sqlite3.Error, ValueError, OSError) as exc:
            parser.error(f"cannot resolve event: {exc}")
        if args.resolve:
            print(json.dumps(resolved, sort_keys=True))
            return 0
        if resolved["sound"] is None:
            # Unknown events stay silent, not an implicit 'ok' beep.
            return 0
        with event_database(args.event_db) as db:
            event_motif = motif_identity(resolved["source"])
            if motif_for(event_motif, db) is None:
                event_motif = None
        play_within(resolved["sound"], args, lambda: play_event(resolved, args), event_motif)
        return 0
    else:
        requested = args.sound.strip().lower().replace("_", "-")

    if requested in {"list", "ls"}:
        if args.within is not None:
            parser.error("--within requires a named sound or event playback")
        if args.repeat != 1:
            parser.error("--repeat requires playback")
        list_sounds()
        return 0
    if requested in {"all", "test", "demo"}:
        if args.within is not None:
            parser.error("--within requires a named sound or event playback")
        names = list(PATTERNS)
        for index, name in enumerate(names):
            if not args.dry_run and playback_muted():
                break
            print(name, flush=True)
            repeat_playback(lambda name=name: play_pattern(
                name, pin=args.pin, volume=args.volume, backend=args.backend,
                device=args.device, dry_run=args.dry_run), args)
            if index + 1 < len(names) and not args.dry_run and args.pause > 0 and not playback_muted():
                time.sleep(args.pause)
        return 0
    with event_database(args.event_db) as db:
        custom = custom_pattern(requested, db)
    if requested == "alert" and custom is None:
        requested = "attention"
    if requested not in PATTERNS and custom is None:
        parser.error(f"unknown sound: {requested}")
    def play_direct():
        if args.motif:
            with event_database(args.event_db) as db:
                motif = motif_for(args.motif, db)
                if motif is None:
                    parser.error("unknown motif")
            db_path = os.path.abspath(args.event_db)
            lock_path = os.path.join(os.path.dirname(db_path), "motif-play.lock")
            with open(lock_path, "a+b") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                if args.dry_run or not playback_muted():
                    play_pattern("__manual_motif__", pin=args.pin, volume=args.volume,
                                 backend=args.backend, device=args.device, dry_run=args.dry_run,
                                 pattern=motif[0])
                repeat_playback(lambda: (
                    play_custom(requested, custom, args) if custom is not None else
                    play_pattern(requested, pin=args.pin, volume=args.volume,
                                 backend=args.backend, device=args.device, dry_run=args.dry_run)), args)
        else:
            repeat_playback(lambda: (
                play_custom(requested, custom, args) if custom is not None else
                play_pattern(requested, pin=args.pin, volume=args.volume,
                             backend=args.backend, device=args.device, dry_run=args.dry_run)), args)
    play_within(requested, args, play_direct, motif_identity(args.motif) if args.motif else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
