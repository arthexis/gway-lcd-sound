"""Event playback, motif context and opt-in cooldown serialization."""

import fcntl
import json
import os
import time

from .event_store import custom_pattern, event_database, motif_for, motif_identity
from .player import play_custom, play_pattern
from .runtime import log_backend, playback_muted, repeat_playback

def play_event(resolved, args):
    """Serialize source motif and event as one unit; commit context after motif playback."""
    if resolved["sound"] is None:
        return
    source = motif_identity(resolved["source"])
    db_path = os.path.abspath(args.event_db)
    lock_path = os.path.join(os.path.dirname(db_path), "motif-play.lock")
    with open(lock_path, "a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with event_database(db_path) as db:
            motif = motif_for(source, db)
            previous = db.execute("SELECT source, played_at FROM motif_context WHERE slot=1").fetchone()
            now = time.time()
            announce = bool(motif and (
                previous is None or previous[0] != source or
                now - previous[1] >= motif[1] or now < previous[1]
            ))
            if announce and not args.dry_run and not playback_muted():
                # Reuse the same playback backend; the motif is not part of public earcon vocabulary.
                play_pattern("__source_motif__", pin=args.pin, volume=args.volume,
                             backend=args.backend, device=args.device, pattern=motif[0])
                db.execute(
                    "INSERT INTO motif_context(slot,source,played_at) VALUES (1,?,?) "
                    "ON CONFLICT(slot) DO UPDATE SET source=excluded.source, played_at=excluded.played_at",
                    (source, time.time()),
                )
                db.commit()
            if args.dry_run:
                repeat_playback(lambda: print(json.dumps({
                    "source": source, "event": resolved["event"],
                    "motif": announce, "sound": resolved["sound"]
                }, sort_keys=True)), args)
            else:
                custom = custom_pattern(resolved["sound"], db)
                def play_one_event():
                    if custom is not None:
                        play_custom(resolved["sound"], custom, args)
                    else:
                        play_pattern(resolved["sound"], pin=args.pin, volume=args.volume,
                                     backend=args.backend, device=args.device)
                repeat_playback(play_one_event, args)


def play_within(name, args, callback, motif=None):
    """Optionally suppress identical named sounds and motifs across opt-in invocations.

    Serialize the check, playback and commit across processes. Muted, failed and
    dry-run attempts do not advance the window. Repeats are one invocation.
    """
    if args.within is None:
        return callback()
    db_path = os.path.abspath(args.event_db)
    identity = json.dumps([name, motif], separators=(",", ":"))
    with event_database(db_path):
        pass
    lock_path = os.path.join(os.path.dirname(db_path), "sound-within.lock")
    with open(lock_path, "a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with event_database(db_path) as db:
            row = db.execute("SELECT played_at FROM sound_within WHERE sound=?", (identity,)).fetchone()
            now = time.time()
            if row and 0 <= now - row[0] < args.within:
                log_backend(f"sound={name} skipped=within")
                return
            if args.dry_run or playback_muted() or args.volume <= 0:
                return callback()
            callback()
            db.execute("INSERT INTO sound_within(sound,played_at) VALUES (?,?) "
                       "ON CONFLICT(sound) DO UPDATE SET played_at=excluded.played_at", (identity, now))
            db.commit()
