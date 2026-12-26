#!/usr/bin/env python3
"""Durable owner-local LCD/Sound link cutover, compensation and restart recovery."""
from __future__ import annotations

import argparse
from functools import wraps
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import uuid

import release_preflight as pre
from deployment_lock import open_lock, owner_lock, verify as verify_lock

JOURNAL = "activation.pending.json"
MARKER = "renderer-restart.pending"
MARKER_BYTES = b"restart required\n"
RENDERER = pre.RENDERER_UNIT


class Layout:
    def __init__(self, home, prefix, bin_dir, unit_dir, man_dir=None, *, canonical=False):
        self.home, self.prefix, self.bin, self.unit = map(pre.absolute, (home, prefix, bin_dir, unit_dir))
        self.man = pre.absolute(man_dir) if man_dir else None
        self.canonical = canonical
        self.releases = self.prefix / "releases"
        self.current = self.prefix / "current"
        self.previous = self.prefix / "previous"
        self.journal = self.prefix / JOURNAL
        self.marker = self.prefix / MARKER

    def validate(self):
        pre.paths(self.home, self.prefix, self.bin, self.unit, self.man, canonical=self.canonical)

    def identity(self):
        return {"prefix": str(self.prefix), "bin": str(self.bin), "unit": str(self.unit),
                "man": str(self.man) if self.man else None, "canonical": self.canonical}

    def link_paths(self):
        result = {f"command:{name}": self.bin / name for name in pre.COMMANDS}
        result.update({f"public:{name}": self.bin / name for name in pre.PUBLIC})
        result["observer"] = self.unit / Path(pre.OBSERVER).name
        if self.man:
            result["man"] = self.man / Path(pre.MANPAGE).name
            result["previous"] = self.previous
        result["current"] = self.current
        return result

    def stable_target(self, key):
        kind, _, name = key.partition(":")
        if kind == "command":
            return str(self.current / pre.GWAY / pre.COMMANDS[name])
        if kind == "public":
            return str(self.current / pre.GWAY / pre.PUBLIC[name])
        if key == "observer":
            return str(self.current / pre.OBSERVER)
        if key == "man":
            return str(self.current / pre.MANPAGE)
        raise ValueError(f"not a stable link: {key}")


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_bytes(path, data):
    """Create an fsync'd 0600 state record, not in-place or through a symlink."""
    if pre.info(path) is not None:
        raise ValueError(f"state record already exists: {path}")
    fd, name = tempfile.mkstemp(prefix=".lcd-sound-state-", dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if pre.info(path) is not None:
            raise ValueError(f"state record appeared: {path}")
        os.replace(temp, path)
        sync_dir(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def state_bytes(path):
    entry = pre.info(path)
    if entry is None:
        return None
    if (not stat.S_ISREG(entry.st_mode) or entry.st_uid != os.geteuid()
            or entry.st_nlink != 1 or stat.S_IMODE(entry.st_mode) != 0o600
            or entry.st_size > 256 * 1024):
        raise ValueError(f"unsafe activation state record: {path}")
    return path.read_bytes()


def remove_record(path):
    # Revalidate owner/type before deleting the known private record.
    if state_bytes(path) is not None:
        path.unlink()
        sync_dir(path.parent)


def link_value(path):
    entry = pre.info(path)
    if entry is None:
        return None
    if not stat.S_ISLNK(entry.st_mode) or entry.st_uid != os.geteuid():
        raise ValueError(f"unmanaged file at transaction link: {path}")
    return os.readlink(path)


def release_target(layout, value):
    raw = Path(value)
    target = Path(os.path.normpath(raw if raw.is_absolute() else layout.prefix / raw))
    if target.parent != layout.releases or not pre.LEGACY_NAME.fullmatch(target.name):
        raise ValueError(f"transaction pointer outside owned releases: {value}")
    if pre.info(target) is None:
        raise ValueError(f"release missing: {target}")
    pre.owner_path(layout.home, target)
    return target


def target_present(target, relative):
    path = target / relative
    entry = pre.info(path)
    if entry is None:
        return False
    if not stat.S_ISREG(entry.st_mode) or entry.st_uid != os.geteuid() or entry.st_mode & 0o022:
        raise ValueError(f"unsafe release entry: {path}")
    return True


def validate_target(layout, target):
    target = release_target(layout, str(target))
    pre.validate_owned_tree(target, label="candidate")
    for file in pre.EXECUTABLES:
        if not target_present(target, file) or not os.access(target / file, os.X_OK):
            raise ValueError(f"missing candidate command: {file}")
    if layout.canonical and not target_present(target, pre.MARKER):
        raise ValueError("canonical candidate is missing public CLI contract")
    if target_present(target, pre.OBSERVER):
        if b"--notification-mode shadow" not in (target / pre.OBSERVER).read_bytes():
            raise ValueError("observer unit must remain shadow-only")
    return target


def plan(layout, target):
    """Only known owner links are changed; external public commands are untouched."""
    desired = []
    paths = layout.link_paths()

    def add(key, after):
        before = link_value(paths[key])
        if before != after:
            desired.append({"key": key, "before": before, "after": after})

    # Stable links first; the single current pointer is always switched last.
    for name in pre.COMMANDS:
        key = f"command:{name}"
        add(key, layout.stable_target(key))
    public_owned = target_present(target, pre.MARKER)
    for name in pre.PUBLIC:
        key = f"public:{name}"
        path, expected = paths[key], layout.stable_target(key)
        entry = pre.info(path)
        if entry is not None and (not stat.S_ISLNK(entry.st_mode) or os.readlink(path) != expected):
            pre.public_command(path, Path(expected))
            continue
        add(key, expected if public_owned else None)
    for key, relative in (("observer", pre.OBSERVER), ("man", pre.MANPAGE)):
        if key not in paths:
            continue
        expected = layout.stable_target(key)
        if target_present(target, relative):
            add(key, expected)
        elif link_value(paths[key]) == expected:
            add(key, None)
    old = link_value(layout.current)
    old_target = release_target(layout, old) if old is not None else None
    if old_target != target:
        if layout.man and old_target is not None:
            # The canonical and compatibility layouts share rollback history.
            add("previous", str(old_target))
        add("current", str(target))
    return desired


def validate_journal(layout, journal):
    if (not isinstance(journal, dict) or set(journal) != {"schema", "id", "layout", "links"}
            or journal["schema"] != 1 or journal["layout"] != layout.identity()
            or not isinstance(journal["id"], str) or not re.fullmatch("[0-9a-f]{32}", journal["id"])
            or not isinstance(journal["links"], list) or not journal["links"]):
        raise ValueError("unknown activation journal or different deployment layout")
    paths = layout.link_paths()
    seen = set()
    for entry in journal["links"]:
        if not isinstance(entry, dict) or set(entry) != {"key", "before", "after"}:
            raise ValueError("invalid activation journal entry")
        key, before, after = entry["key"], entry["before"], entry["after"]
        if not isinstance(key, str) or key not in paths or key in seen or before == after:
            raise ValueError("invalid or duplicate activation link")
        seen.add(key)
        for value in (before, after):
            if value is not None and (not isinstance(value, str) or not value or len(value) > 4096 or "\x00" in value):
                raise ValueError("invalid activation symlink value")
        if key in ("current", "previous"):
            if after is None:
                raise ValueError("activation cannot remove a release pointer")
            for value in (before, after):
                if value is not None:
                    release_target(layout, value)
        else:
            expected = layout.stable_target(key)
            if after not in (expected, None) or (key.startswith("command:") and after is None):
                raise ValueError("invalid managed destination in activation journal")
            if key.startswith("public:") and before not in (expected, None):
                raise ValueError("journal must never capture external public commands")
    if "current" in seen and journal["links"][-1]["key"] != "current":
        raise ValueError("current must be switched last")
    return journal


def temp_link(path, txid):
    return path.parent / f".lcd-sound-activation-{txid}-{path.name}"


def verify_recoverable(layout, journal):
    """Check every entry before restoring any; unexpected outside edits block recovery."""
    paths = layout.link_paths()
    for entry in journal["links"]:
        path = paths[entry["key"]]
        pre.owner_path(layout.home, path.parent)
        values = (entry["before"], entry["after"])
        if link_value(path) not in values:
            raise ValueError(f"activation link changed outside journal: {path}")
        temp = temp_link(path, journal["id"])
        if link_value(temp) not in (None, *values):
            raise ValueError(f"unexpected activation temporary link: {temp}")


def change_link(layout, journal, entry, *, reverse=False):
    path = layout.link_paths()[entry["key"]]
    pre.owner_path(layout.home, path.parent)
    new = entry["before" if reverse else "after"]
    old = entry["after" if reverse else "before"]
    current = link_value(path)
    if current not in (old, new):
        raise ValueError(f"activation link changed outside journal: {path}")
    temp = temp_link(path, journal["id"])
    previous_temp = link_value(temp)
    if previous_temp is not None:
        if previous_temp not in (old, new):
            raise ValueError(f"unexpected activation temporary link: {temp}")
        temp.unlink()
        sync_dir(path.parent)
    if current != new:
        if new is None:
            path.unlink()
        else:
            os.symlink(new, temp)
            # The journal records this exact temporary link if interrupted here.
            if link_value(path) != current:
                raise ValueError(f"activation link changed before replacement: {path}")
            os.replace(temp, path)
        sync_dir(path.parent)
    if link_value(path) != new:
        raise ValueError(f"could not verify activation link: {path}")


def journal_layout(layout, journal):
    """Recognize only equivalent default profiles and the pre-P1.2 canonical layout.

    Never infer a custom destination from an untrusted journal. The historical
    canonical profile did not manage man/previous, so compensate its entries
    with that exact original map before applying the new shared profile.
    """
    if not isinstance(journal, dict):
        raise ValueError("unknown activation journal")
    if journal.get("layout") == layout.identity():
        return layout
    home = layout.home
    default = (home / ".local/share/gway-lcd-sound", home / ".local/bin",
               home / ".config/systemd/user", home / ".local/share/man/man1")
    if (layout.prefix, layout.bin, layout.unit, layout.man) == default:
        for candidate in (Layout(home, *default, canonical=True),
                          Layout(home, *default, canonical=False),
                          Layout(home, *default[:3], canonical=True)):
            if journal.get("layout") == candidate.identity():
                candidate.validate()
                return candidate
    raise ValueError("unknown activation journal or different deployment layout")


def held_writer(func):
    """Direct Python callers share the verified outer CLI/Ansible lock."""
    @wraps(func)
    def guarded(layout, *args, **kwargs):
        if layout.home != Path.home():
            raise ValueError("unexpected writer home")
        with owner_lock(layout.home) as fd:
            def check():
                verify_lock(layout.home)
                with open_lock(layout.home) as named:
                    if not os.path.samestat(os.fstat(fd), os.fstat(named)):
                        raise ValueError("deployment lock changed during transaction")
            check()
            pre.owner_path(layout.home, layout.prefix)
            if pre.info(layout.prefix / pre.PRUNE_PENDING) is not None:
                raise ValueError("pending prune; reconcile before deployment")
            result = func(layout, *args, **kwargs)
            check()
            return result
    return guarded


@held_writer
def recover(layout):
    raw = state_bytes(layout.journal)
    if raw is None:
        return False
    journal = json.loads(raw)
    layout = journal_layout(layout, journal)
    journal = validate_journal(layout, journal)
    verify_recoverable(layout, journal)
    # Restore current first, then its stable links and prior previous pointer.
    for entry in reversed(journal["links"]):
        change_link(layout, journal, entry, reverse=True)
    for entry in journal["links"]:
        if link_value(layout.link_paths()[entry["key"]]) != entry["before"]:
            raise ValueError("activation compensation did not restore the snapshot")
    if state_bytes(layout.journal) != raw:
        raise ValueError("activation journal changed during recovery")
    verify_lock(layout.home)
    remove_record(layout.journal)
    return True


def verify_active_links(layout, target):
    if release_target(layout, link_value(layout.current) or "") != target:
        raise ValueError("active release differs from verified candidate")
    for name in pre.COMMANDS:
        key = f"command:{name}"
        path = layout.bin / name
        if link_value(path) != layout.stable_target(key) or not path.is_file() or not os.access(path, os.X_OK):
            raise ValueError(f"Missing installed command: {name}")
    public_owned = target_present(target, pre.MARKER)
    for name in pre.PUBLIC:
        key = f"public:{name}"
        path, expected = layout.bin / name, layout.stable_target(key)
        if public_owned:
            pre.public_command(path, Path(expected))
            if not path.is_file() or not os.access(path, os.X_OK):
                raise ValueError(f"missing public command: {name}")
        elif path.is_symlink() and os.readlink(path) == expected:
            raise ValueError(f"legacy release unexpectedly owns public command: {name}")
    for key, relative in (("observer", pre.OBSERVER), ("man", pre.MANPAGE)):
        if key not in layout.link_paths():
            continue
        path, expected = layout.link_paths()[key], layout.stable_target(key)
        if target_present(target, relative):
            if link_value(path) != expected or not path.is_file():
                raise ValueError(f"missing managed {key} link")
        elif path.is_symlink() and os.readlink(path) == expected:
            raise ValueError(f"stale managed {key} link")


def verify_active(layout, target):
    verify_active_links(layout, target)
    pre.probe_installed(layout.bin)


def verify_installation(layout):
    """Read-only compatibility verification; never reconcile or restart."""
    layout.validate()
    if state_bytes(layout.journal) is not None:
        raise ValueError("Interrupted activation pending; rerun install or rollback to reconcile")
    if state_bytes(layout.marker) is not None:
        raise ValueError("Renderer restart obligation pending; rerun installation")
    current = link_value(layout.current)
    if current is None:
        raise ValueError("No active LCD Sound release")
    target = validate_target(layout, release_target(layout, current))
    pre.probe(target, compatibility_verify=True)
    verify_active(layout, target)
    if target_present(target, pre.MARKER):
        for name in pre.PUBLIC:
            path = layout.bin / name
            if not path.is_symlink() or os.readlink(path) != layout.stable_target(f"public:{name}"):
                print(f"Notice: external public command preserved: {path}", file=sys.stderr)
    return target


def renderer_active(layout):
    if pre.info(layout.unit / RENDERER) is None:
        return False
    result = subprocess.run(["systemctl", "--user", "show", RENDERER, "--property=LoadState,ActiveState"],
                            text=True, capture_output=True, check=True, timeout=15)
    values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    if (values.get("LoadState") not in ("loaded", "not-found", "masked")
            or values.get("ActiveState") not in ("active", "inactive", "failed")
            or (values["ActiveState"] == "active" and values["LoadState"] != "loaded")):
        raise ValueError("unrecognized local renderer state")
    return values["ActiveState"] == "active"


@held_writer
def restart_renderer(layout):
    if state_bytes(layout.marker) != MARKER_BYTES:
        raise ValueError("invalid renderer restart obligation")
    if pre.info(layout.unit / RENDERER) is None:
        raise ValueError("pending renderer restart but local renderer unit is absent")
    # The marker remains until both the restart and its health confirmation succeed.
    subprocess.run(["systemctl", "--user", "restart", RENDERER], check=True, capture_output=True, timeout=30)
    subprocess.run(["systemctl", "--user", "is-active", RENDERER], check=True,
                   capture_output=True, timeout=15)
    if state_bytes(layout.marker) != MARKER_BYTES:
        raise ValueError("renderer restart obligation changed during verification")
    verify_lock(layout.home)
    remove_record(layout.marker)


@held_writer
def finish_renderer(layout, target):
    """A handler may discharge only the verified, committed release's obligation."""
    layout.validate()
    if state_bytes(layout.journal) is not None:
        raise ValueError("unfinished activation journal prevents renderer restart")
    if state_bytes(layout.marker) != MARKER_BYTES:
        raise ValueError("expected a pending renderer restart")
    target = validate_target(layout, target)
    if release_target(layout, link_value(layout.current) or "") != target:
        raise ValueError("active release changed before renderer restart")
    restart_renderer(layout)
    return {"renderer_restarted": True, "release": str(target)}


@held_writer
def activate(layout, target, *, no_restart=False, defer_restart=False, profile="auto"):
    layout.validate()
    pre.check_profile(profile, layout.prefix, layout.unit)
    if defer_restart and (not layout.canonical or no_restart):
        raise ValueError("deferred restart requires canonical activation with restart enabled")
    recovered = recover(layout)
    layout.validate()
    target = validate_target(layout, target)
    entries = plan(layout, target)
    pointer_change = any(entry["key"] == "current" for entry in entries)
    pending = state_bytes(layout.marker)
    if pending is not None and pending != MARKER_BYTES:
        raise ValueError("unknown renderer restart obligation")
    if pending and no_restart:
        raise ValueError("cannot suppress an existing renderer restart obligation")
    if pending and pre.info(layout.unit / RENDERER) is None:
        raise ValueError("pending renderer restart but local renderer unit is absent")
    restart = bool(pending) or (pointer_change and not no_restart and renderer_active(layout))
    # Parents are validated before creation; no unowned existing path is changed.
    for directory in (layout.prefix, layout.bin, layout.unit, layout.man):
        if directory is not None:
            directory.mkdir(parents=True, exist_ok=True)
            pre.owner_path(layout.home, directory)
    if restart and pending is None:
        private_bytes(layout.marker, MARKER_BYTES)
    if entries:
        journal = validate_journal(layout, {"schema": 1, "id": uuid.uuid4().hex,
                                           "layout": layout.identity(), "links": entries})
        journal_bytes = json.dumps(journal, sort_keys=True).encode() + b"\n"
        private_bytes(layout.journal, journal_bytes)
        try:
            verify_recoverable(layout, journal)
            for entry in entries:
                change_link(layout, journal, entry)
            verify_active(layout, target)
            for entry in entries:
                if link_value(layout.link_paths()[entry["key"]]) != entry["after"]:
                    raise ValueError("activation did not converge to journal plan")
        except (OSError, ValueError, subprocess.SubprocessError) as original:
            # Do not report success on a partial cutover. If compensation itself
            # fails, the durable journal remains for the next safe attempt.
            try:
                recover(layout)
            except (OSError, ValueError) as compensation:
                raise ValueError(f"activation failed ({original}); compensation blocked ({compensation}); journal retained") from compensation
            raise
        # Commit the verified link transaction before attempting any restart.
        # A crash after this point leaves only the explicit renderer obligation.
        if state_bytes(layout.journal) != journal_bytes:
            raise ValueError("activation journal changed before commit")
        verify_lock(layout.home)
        remove_record(layout.journal)
    else:
        verify_active(layout, target)
    if layout.man and not layout.canonical and not no_restart and pre.info(layout.unit / RENDERER) is not None:
        # Retain the compatibility installer's best-effort reload, only when
        # a definition may have changed. Never start/enable/restart observer.
        if pointer_change or any(entry["key"] == "observer" for entry in entries):
            try:
                subprocess.run(["systemctl", "--user", "daemon-reload"], check=True,
                               capture_output=True, timeout=15)
            except (OSError, subprocess.SubprocessError):
                print("Warning: user daemon-reload unavailable; run it after login", file=sys.stderr)
    if restart and not defer_restart:
        restart_renderer(layout)
    return {"changed": bool(entries or recovered or restart), "recovered": recovered,
            "renderer_restarted": restart and not defer_restart,
            "renderer_restart_pending": restart and defer_restart, "release": str(target)}


def compatibility(action, *, no_restart=False):
    """Orchestrate the existing owner-only compatibility lifecycle under its lock."""
    home = Path.home()
    verify_lock(home)
    names = ("PREFIX", "BIN_DIR", "UNIT_DIR", "MAN_DIR")
    destinations = tuple(Path(os.environ.get("GWAY_LCD_SOUND_" + name) or default)
                         for name, default in zip(names, pre.canonical_paths(home)))
    layout = Layout(home, *destinations)
    source = Path(__file__).resolve().parents[1]
    # Keep inspection before any recovery/staging, exactly as the former wrapper.
    selected = pre.inspect_local(home, *destinations, source=source if action == "install" else None,
                                 expected_source=source if action == "install" else None)
    if action == "verify":
        print(f"LCD Sound installation verified: {verify_installation(layout)}")
    else:
        changed = recover(layout)
        print(json.dumps({"changed": changed, "recovered": changed}))
        if action == "install":
            prepared = pre.prepare(source, selected["revision"], Path(selected["releases"]))
            print("installed" if prepared else "unchanged")
            target = Path(selected["release"])
        else:
            target = pre.pointer(layout.releases, "previous")
            if target is None:
                print("No previous release available", file=sys.stderr)
                return 1
            pre.probe_existing(target)
        print(json.dumps(activate(layout, target, no_restart=no_restart)))
    # Report but never delete or replace independently installed legacy helpers.
    for command in ("gway-eth0-node-lcd-monitor", "gway-event-sound-hotplug",
                    "gway-toggle-gpio-sound-mute", "gway-system-notify"):
        path = layout.bin / command
        if path.is_file() and not path.is_symlink():
            print(f"Warning: stale independent legacy helper retained: {path}", file=sys.stderr)
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "compatibility":
        parser = argparse.ArgumentParser(description="Owner-local compatibility deployment")
        parser.add_argument("action", choices=("install", "verify", "rollback"))
        parser.add_argument("--no-restart", action="store_true")
        args = parser.parse_args(argv[1:])
        try:
            return compatibility(args.action, no_restart=args.no_restart)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return pre.report_failure("compatibility", exc)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("activate", "recover", "verify", "finish-renderer"))
    parser.add_argument("--home", type=Path, default=Path.home())
    parser.add_argument("--prefix", type=Path)
    parser.add_argument("--bin-dir", type=Path)
    parser.add_argument("--unit-dir", type=Path)
    parser.add_argument("--man-dir", type=Path)
    parser.add_argument("--canonical", action="store_true")
    parser.add_argument("--target", type=Path)
    parser.add_argument("--profile", choices=pre.LOCAL_PROFILES, default="auto")
    parser.add_argument("--defer-renderer-restart", action="store_true")
    parser.add_argument("--no-restart", action="store_true")
    args = parser.parse_args(argv)
    try:
        destinations = (args.prefix, args.bin_dir, args.unit_dir, args.man_dir)
        if args.canonical and all(path is None for path in destinations):
            destinations = pre.canonical_paths(args.home)
        elif any(path is None for path in destinations[:3]):
            parser.error("provide prefix, bin-dir and unit-dir together, or use --canonical alone")
        verify_lock(args.home)
        layout = Layout(args.home, *destinations, canonical=args.canonical)
        layout.validate()
        if args.action != "activate" and (args.defer_renderer_restart or args.profile != "auto"):
            parser.error("profiles and deferred restart apply only to activation")
        if args.action == "finish-renderer":
            if not args.canonical or args.target is None or args.no_restart:
                parser.error("renderer handler requires a canonical target")
            print(json.dumps(finish_renderer(layout, args.target)))
        elif args.action == "recover":
            changed = recover(layout)
            print(json.dumps({"changed": changed, "recovered": changed}))
        elif args.action == "verify":
            if args.target is not None:
                parser.error("verification uses the selected current release")
            print(f"LCD Sound installation verified: {verify_installation(layout)}")
        else:
            if args.target is None:
                parser.error("activation requires a target")
            print(json.dumps(activate(layout, args.target, no_restart=args.no_restart,
                                      defer_restart=args.defer_renderer_restart, profile=args.profile)))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return pre.report_failure("activation", exc)


if __name__ == "__main__":
    raise SystemExit(main())
