"""Bounded owner-managed immutable release pruning. No service or data operations."""
from __future__ import annotations

import argparse
import json
import hashlib
import os
from pathlib import Path
import shutil
import stat
import sys

if __package__:
    from .deployment_lock import LockBusy, owner_lock, verify
    from .release_preflight import PRUNE_PENDING, LOCAL_NAME as NAME, LEGACY_NAME, canonical_paths, owner_path, pointer as release_pointer, COMMANDS, PUBLIC, OBSERVER, MANPAGE
else:
    from deployment_lock import LockBusy, owner_lock, verify
    from release_preflight import PRUNE_PENDING, LOCAL_NAME as NAME, LEGACY_NAME, canonical_paths, owner_path, pointer as release_pointer, COMMANDS, PUBLIC, OBSERVER, MANPAGE

OWNER = "gway-lcd-sound"
HAS_PREVIOUS = True
LIMIT = 64


def directory(path: Path) -> os.stat_result:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise ValueError(f"unsafe owner directory: {path}")
    return info


PUBLIC_PLAYER = Path("/usr/local/libexec/gway-home-tools/sound.sh")
PUBLIC_ALIASES = (Path("/usr/local/bin/sound"), Path("/usr/local/bin/sound.sh"))
PROMOTER = Path("/usr/local/sbin/gway-promote-sound")
COORDINATION = Path("/etc/gway-lcd-sound/retention-lock-v1.json")
PROTOCOL = b'RETENTION_LOCK_PROTOCOL = "gway-lcd-sound-owner-flock-v1"'
TRUSTED_UID = 0


def entry(path: Path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def trusted_root_entry(path: Path):
    """Read only fixed system paths; never follow untrusted system ancestors."""
    # A missing fixed endpoint cannot hold a reference. Validate every
    # ancestor before consuming any existing system-managed object.
    if entry(path) is None:
        return None
    for parent in reversed(path.parents):
        info = entry(parent)
        if info is None:
            return None
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != TRUSTED_UID
                or info.st_mode & 0o022):
            raise ValueError(f"unsafe public sound ancestor: {parent}")
    info = entry(path)
    if info is not None and (info.st_uid != TRUSTED_UID
            or (not stat.S_ISLNK(info.st_mode) and info.st_mode & 0o022)):
        raise ValueError(f"unsafe public sound path: {path}")
    return info


def trusted_bytes(path, info):
    if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
        raise ValueError(f"invalid coordination file: {path}")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        actual = os.fstat(handle.fileno())
        if (actual.st_dev, actual.st_ino, actual.st_uid, actual.st_mode) != (
                info.st_dev, info.st_ino, info.st_uid, info.st_mode):
            raise ValueError(f"coordination file changed: {path}")
        content = handle.read(65537)
    if len(content) > 65536:
        raise ValueError(f"oversized coordination file: {path}")
    return content


def public_sound_pin(releases, report):
    """Independent public player pins survive local activation and rollback."""
    pinned = set()
    player = trusted_root_entry(PUBLIC_PLAYER)
    promoter = trusted_root_entry(PROMOTER)
    for path in (*PUBLIC_ALIASES, PUBLIC_PLAYER):
        info = player if path == PUBLIC_PLAYER else trusted_root_entry(path)
        if info is None:
            continue
        if stat.S_ISREG(info.st_mode):
            continue
        if not stat.S_ISLNK(info.st_mode):
            raise ValueError(f"unknown public sound object: {path}")
        raw = path.readlink()
        if ".." in raw.parts:
            raise ValueError(f"ambiguous public sound link: {path}")
        target = Path(os.path.normpath(raw if raw.is_absolute() else path.parent / raw))
        if path != PUBLIC_PLAYER and target == PUBLIC_PLAYER:
            if player is None:
                raise ValueError("dangling public sound entry point")
            continue
        if not target.is_relative_to(releases):
            raise ValueError(f"unrecognized public sound link: {path}")
        parts = target.relative_to(releases).parts
        if (len(parts) != 4 or not LEGACY_NAME.fullmatch(parts[0])
                or parts[1:] != ("scripts", "gway", "sound.sh")):
            raise ValueError(f"ambiguous public sound pin: {path}")
        release = releases / parts[0]
        directory(release)
        directory(release / "scripts")
        directory(release / "scripts/gway")
        source = target.lstat()
        if (not stat.S_ISREG(source.st_mode) or source.st_uid != os.geteuid()
                or source.st_mode & 0o022 or not source.st_mode & 0o111):
            raise ValueError(f"invalid public sound pin: {path}")
        pinned.add(release)
    # A legacy helper can validate an active release, then publish it AFTER
    # prune's last check. Presence of the pin alone never proves coordination.
    if promoter is not None or pinned:
        receipt = trusted_root_entry(COORDINATION)
        if promoter is None or receipt is None:
            report["errors"].append("public sound promotion coordination not attested; retain all releases")
        else:
            try:
                helper = trusted_bytes(PROMOTER, promoter)
                proof = json.loads(trusted_bytes(COORDINATION, receipt))
                if (PROTOCOL not in helper.splitlines() or proof != {
                        "schema": 1, "helper_sha256": hashlib.sha256(helper).hexdigest()}):
                    raise ValueError("coordination receipt does not match installed helper")
            except (OSError, ValueError) as exc:
                report["errors"].append(f"public sound promotion coordination invalid: {exc}")
    return pinned


def local_command_pins(root, releases):
    """Known owner aliases may predate stable-current links; retain their targets."""
    home = root.parents[2]
    if canonical_paths(home)[0] != root:
        raise ValueError("prune requires the canonical owner-local layout")
    _, bin_dir, unit_dir, man_dir = canonical_paths(home)
    for parent in (bin_dir, unit_dir, man_dir):
        # Inspect only existing owner paths. The CLI validates the home itself.
        if entry(parent) is not None:
            directory(parent)
    paths = [bin_dir / name for name in (*COMMANDS, *PUBLIC)]
    paths += [unit_dir / Path(OBSERVER).name, man_dir / Path(MANPAGE).name]
    result = {}
    for path in paths:
        info = entry(path)
        if info is None or not stat.S_ISLNK(info.st_mode):
            continue
        if info.st_uid != os.geteuid():
            raise ValueError(f"unowned local command or unit link: {path}")
        target = path.resolve(strict=True)
        if target.is_relative_to(releases):
            parts = target.relative_to(releases).parts
            if len(parts) < 2 or not LEGACY_NAME.fullmatch(parts[0]):
                raise ValueError(f"ambiguous local release reference: {path}")
            release = releases / parts[0]
            directory(release)
            result.setdefault(release, []).append(f"local-link:{path.name}")
    return result


def inventory(root: Path) -> dict:
    return _inventory(root, None)


def _inventory(root, intent):
    report = {"owner": OWNER, "root": str(root), "dry_run": True,
              "protected": [], "candidates": [], "legacy": [], "errors": []}
    try:
        directory(root)
        if intent is None:
            if entry(root / PRUNE_PENDING) is not None:
                raise ValueError("pending prune; reconcile before deployment")
        else:
            _check_intent(root, intent)
        for name, reason in (("activation.pending.json", "interrupted activation journal"),
                             ("renderer-restart.pending", "pending renderer restart")):
            if entry(root / name) is not None:
                raise ValueError(f"{reason}; reconcile before pruning")
        releases = root / "releases"
        directory(releases)
        current = release_pointer(releases, "current")
        previous = release_pointer(releases, "previous")
        if current is None:
            raise ValueError("missing current pointer")
        if previous == current:
            raise ValueError("current and previous point to the same release")
        for name, target in (("current", current), ("previous", previous)):
            if target is not None and (root / name).resolve(strict=True) != target:
                raise ValueError(f"ambiguous {name} pointer")
        protected = {current: ["current"]}
        if previous is not None:
            protected.setdefault(previous, []).append("previous")
        for pinned in public_sound_pin(releases, report):
            protected.setdefault(pinned, []).append("public-sound")
        for pinned, reasons in local_command_pins(root, releases).items():
            protected.setdefault(pinned, []).extend(reasons)
        entries = sorted(releases.iterdir())
        if len(entries) > 4096:
            raise ValueError("release inventory limit exceeded")
        legacy_prefixes = {p.name[:12] for p in entries
                           if LEGACY_NAME.fullmatch(p.name) and not NAME.fullmatch(p.name)}
        unknown = False
        for path in entries:
            if not LEGACY_NAME.fullmatch(path.name):
                report["legacy"].append({"name": path.name, "reason": "unrecognized/staging"})
                unknown = True
                continue
            info = directory(path)
            if not NAME.fullmatch(path.name):
                report["legacy"].append({"name": path.name, "reason": "historical naming; not deletion eligible"})
                protected.setdefault(path, []).append("historical-name")
            elif path.name in legacy_prefixes:
                protected.setdefault(path, []).append("ambiguous-historical-prefix")
            item = {"name": path.name, "identity": [info.st_dev, info.st_ino]}
            if path in protected:
                item["reasons"] = protected[path]
                report["protected"].append(item)
            else:
                report["candidates"].append(item)
        if unknown:
            report["errors"].append("unrecognized or in-progress release entries present")
        if previous is None and report["candidates"]:
            report["errors"].append("previous pointer absent; rollback history not established")
    except (OSError, ValueError, RuntimeError) as exc:
        report["errors"].append(f"{type(exc).__name__}: {exc}")
        report["candidates"] = []
    report["status"] = "blocked" if report["errors"] else "candidates_ready"
    return report


def execute(root: Path, *, limit: int = LIMIT) -> dict:
    home = Path.home()
    if root != canonical_paths(home)[0]:
        raise ValueError("expected canonical release root")
    with owner_lock(home):
        owner_path(home, root)
        return _execute_locked(home, root, limit)


def _sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _check_intent(root, intent):
    stamp, data = intent
    path = root / PRUNE_PENDING
    info = path.lstat()
    if (not os.path.samestat(stamp, info) or stamp.st_ctime_ns != info.st_ctime_ns
            or info.st_nlink != 1 or info.st_size != len(data) or path.read_bytes() != data):
        raise ValueError("prune intent changed")


def _remove(home, root, fresh, candidate):
    verify(home)
    if (home != Path.home() or root != canonical_paths(home)[0]
            or fresh["errors"] or candidate not in fresh["candidates"]
            or not NAME.fullmatch(candidate["name"])):
        raise ValueError("unexpected prune candidate")
    path = root / "releases" / candidate["name"]
    marker = root / PRUNE_PENDING
    data = json.dumps({"schema": 1, "candidate": candidate,
                       "protected": fresh["protected"]}, sort_keys=True).encode()
    fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(fd)
        intent = os.fstat(fd), data
    _sync(root)
    if _inventory(root, intent) != fresh:
        raise ValueError("release plan changed during prune")
    verify(home)
    info = directory(path)
    if [info.st_dev, info.st_ino] != candidate["identity"]:
        raise ValueError("release identity changed")
    shutil.rmtree(path)
    _sync(path.parent)
    expected = dict(fresh, candidates=[item for item in fresh["candidates"] if item != candidate])
    if entry(path) is not None or _inventory(root, intent) != expected:
        raise ValueError("prune result unresolved")
    verify(home)
    _check_intent(root, intent)
    marker.unlink()
    _sync(root)


def _execute_locked(home, root, limit):
    verify(home)
    plan = inventory(root)
    receipt = {"owner": OWNER, "root": str(root), "dry_run": False,
               "status": "blocked", "protected": plan["protected"],
               "deleted": [], "skipped": [], "errors": list(plan["errors"])}
    if receipt["errors"]:
        return receipt
    if not shutil.rmtree.avoids_symlink_attacks:
        receipt["errors"].append("safe directory removal unavailable")
        return receipt
    if len(plan["candidates"]) > limit:
        receipt["errors"].append(f"candidate limit {limit} exceeded")
        return receipt
    for candidate in plan["candidates"]:
        fresh = inventory(root)
        if fresh["errors"]:
            receipt["errors"].extend(fresh["errors"])
            break
        match = next((r for r in fresh["candidates"] if r["name"] == candidate["name"]), None)
        if match != candidate:
            receipt["skipped"].append(candidate["name"])
            continue
        try:
            _remove(home, root, fresh, candidate)
            receipt["deleted"].append(candidate["name"])
        except (OSError, ValueError) as exc:
            receipt["errors"].append(f"{candidate['name']}: {type(exc).__name__}: {exc}")
            break
    receipt["status"] = "partial" if receipt["errors"] else "completed"
    return receipt


def format_result(report: dict) -> str:
    applied = "deleted" in report
    lines = [f"{OWNER} release retention — {'apply' if applied else 'dry-run'}",
             f"Root: {report['root']}",
             f"Status: {report['status']} | Protected: {len(report['protected'])} | "
             f"Candidates: {len(report.get('candidates', []))} | "
             f"Legacy: {len(report.get('legacy', []))}", ""]
    for label, items in (("Protected", report["protected"]),
                         ("Deletion candidates", report.get("candidates", [])),
                         ("Legacy (not eligible)", report.get("legacy", []))):
        if items:
            lines.append(label + ":")
            lines.extend("  " + item["name"] +
                         (" (" + ", ".join(item["reasons"]) + ")" if item.get("reasons") else "")
                         for item in items)
            lines.append("")
    if report["errors"]:
        lines.append("Blocking errors:")
        lines.extend("  - " + error for error in report["errors"])
    if applied:
        lines.append(f"Deleted {len(report['deleted'])} release(s).")
        lines.extend("  " + name for name in report["deleted"])
        lines.extend("  skipped " + name for name in report["skipped"])
    else:
        lines.append("No releases deleted (dry-run).")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Owner-managed release pruning")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if os.geteuid() == 0:
        parser.error("run as release owner, not root")
    try:
        root = canonical_paths(Path.home())[0]
        with owner_lock(Path.home()):
            owner_path(Path.home(), root)
            result = execute(root) if args.apply else inventory(root)
    except LockBusy as exc:
        print(f"LCD/Sound: {exc}", file=sys.stderr)
        return 3
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True) if args.json else format_result(result))
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
