#!/usr/bin/env python3
"""Read-only deployment preflight and committed local release preparation."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile
import tempfile

PRUNE_PENDING = "prune.pending.json"
COMMANDS = {
    "lcd-lockfile-runner": "lcd_lockfile_runner.py",
    "lcd-system-info-publisher": "lcd_system_info_publisher.py",
    "lcd-actions-runner-status": "lcd-actions-runner-status",
    "gway-event-sound-monitor": "gway_event_sound_monitor.py",
    "codex-sound-hook": "codex-sound-hook",
    "github-actions-sound-hook": "github-actions-sound-hook",
    "github-actions-job-started": "github-actions-job-started",
    "github-actions-job-completed": "github-actions-job-completed",
    "gway-app-observer": "gway_app_observer.py",
    "gway-lcd-sound": "gway-lcd-sound",
    "gway-lcd-route": "gway-lcd-route",
    "gway-sound-route": "gway-sound-route",
}
PUBLIC = {"lcd": "gway-lcd-route", "sound": "gway-sound-route"}
GWAY = "scripts/gway/"
EXECUTABLES = {GWAY + name for name in (*COMMANDS.values(), "sound.sh", "lcd_control.py")}
MARKER = GWAY + ".transparent-public-cli-v1"
OBSERVER = "scripts/deploy/systemd/user/gway-app-observer.service"
MANPAGE = "docs/man/man1/gway-lcd-sound.1"
# The release owns these two non-payload assets, not the optional host profiles.
LOCAL_RELEASE_ASSETS = (OBSERVER, MANPAGE)
RENDERER_UNIT = "lcd-lockfile.service"
LOCAL_PROFILES = ("auto", "sender-only", "local-renderer")
MCP_MARKER = ".mcp-release-digest"
MCP_REQUIRED = {GWAY + name for name in (
    "lcd-sound-mcp", "lcd_sound_mcp.py", "gway-lcd-sound", "lcd_control.py", "sound.sh"
)}
# Preserve the historical MCP archive file modes and these forced executables.
MCP_EXECUTABLES = {GWAY + "lcd-sound-mcp", GWAY + "gway-lcd-sound"}
REFERENCE_TEMPLATES = {
    "config/systemd/gway/actions-runner/20-gway-sound.conf": "system-runner-drop-in",
    "config/systemd/gway/event-sound/gway-event-sound-hotplug@.service": "system-hotplug-unit",
    "config/systemd/gway/event-sound/gway-event-sound.service": "system-monitor-unit",
    "config/systemd/gway/lcd/gway-eth0-node-lcd.service": "system-monitor-unit",
    "config/systemd/gway/lcd/user/lcd-lockfile.service": "user-renderer-unit",
    "config/systemd/gway/lcd/user/lcd-system-info-publisher.service": "user-publisher-unit",
    "config/systemd/gway/lcd/user/lcd-system-info-publisher.timer": "user-publisher-timer",
    "config/systemd/gway/lcd/user/lcd-system-info-publisher.timer.d/98-boot-stagger-30s.conf": "user-timer-drop-in",
    "config/templates/gway-event-sound.env.template": "system-event-sound-drop-in",
    "config/templates/gway-lcd.env.template": "user-or-system-lcd-drop-in",
    "config/udev/rules.d/94-gway-event-sound.rules.template": "system-udev-rule",
}


def ownership():
    """Source policy only: no discovery, writes, service or hardware operations."""
    return {
        "schema": 1,
        "local_release": {
            "payload_prefix": GWAY,
            "assets": list(LOCAL_RELEASE_ASSETS),
            "managed_unit": {"source": OBSERVER, "policy": "link-shadow-only"},
            "renderer": {"unit": RENDERER_UNIT, "policy": "existing-active-restart-or-pending-retry"},
        },
        "reference_templates": {
            path: {"scope": scope, "policy": "explicit-operator-provisioning"}
            for path, scope in REFERENCE_TEMPLATES.items()
        },
        "mcp_release": {"payload_prefix": GWAY, "unit_installation": False},
        "external": {
            "system_sound_promotion": {
                "owner": "arthexis/gway-remote",
                "helper": "/usr/local/sbin/gway-promote-sound",
                "sudoers": "/etc/sudoers.d/gway-remote-public-sound",
                "aliases": ["/usr/local/bin/sound", "/usr/local/bin/sound.sh"],
                "pinned_target": "/usr/local/libexec/gway-home-tools/sound.sh",
            },
            "system_lcd": {"owner": "external/unverified", "policy": "preserve"},
            "fleet_lcd": {"owner": "arthexis/gway-remote", "policy": "separate-lifecycle"},
            "hook_registration": {"owner": "consumer/operator", "policy": "explicit"},
        },
    }


def local_release_member(name):
    return name.startswith(GWAY) or name in LOCAL_RELEASE_ASSETS

SHA = re.compile(r"[0-9a-f]{40}\Z")
LOCAL_NAME = re.compile(r"[0-9a-f]{12}\Z")
# Read historical rollback pointers, including the old timestamp fallback.
LEGACY_NAME = re.compile(r"[0-9a-f]{12,40}\Z")
PROBES = ("lcd-lockfile-runner", "lcd-system-info-publisher", "gway-event-sound-monitor",
          "gway-app-observer", "gway-lcd-sound", "gway-lcd-route", "gway-sound-route")
IMPORT_PROBES = ("lcd_engine.hardware.discovery", "lcd_engine.system_info.collectors",
                 "sound_engine.events", "event_engine.app_observer",
                 "event_engine.observer_lock", "event_engine.notification_journal")
# Preserve the historical explicit compatibility verify checks without
# tightening the supported candidate/rollback payload contract.
COMPATIBILITY_VERIFY_IMPORTS = ("sound_engine.cli", "sound_music", "sound_gpio_lock")


def absolute(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts or path == Path("/"):
        raise ValueError(f"unsafe absolute path: {path}")
    return path


def info(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def owner_dir(path, owner, *, ancestor=False):
    entry = info(path)
    if entry is None:
        return
    sticky = ancestor and entry.st_uid == 0 and entry.st_mode & stat.S_ISVTX
    allowed = (owner, 0) if ancestor else (owner,)
    if (not stat.S_ISDIR(entry.st_mode) or entry.st_uid not in allowed
            or (entry.st_mode & 0o022 and not sticky)):
        raise ValueError(f"unsafe owner directory: {path}")


def owner_path(home, path, owner=None):
    """No symlinks or unsafe existing ancestors; missing owner dirs are allowed."""
    home, path = absolute(home), absolute(path)
    if not path.is_relative_to(home):
        raise ValueError(f"deployment destination outside owner home: {path}")
    if owner is None:
        owner = os.geteuid()
    if not owner or info(home) is None:
        raise ValueError("deployment requires a real non-root owner home")
    for parent in reversed(home.parents):
        owner_dir(parent, owner, ancestor=True)
    owner_dir(home, owner)
    for part in path.relative_to(home).parts:
        home /= part
        owner_dir(home, owner)


def canonical_paths(home):
    home = absolute(home)
    return (home / ".local/share/gway-lcd-sound", home / ".local/bin",
            home / ".config/systemd/user", home / ".local/share/man/man1")


def local_name(revision):
    """New local releases retain the existing 12-character identity."""
    if not SHA.fullmatch(revision):
        raise ValueError("expected a full Git commit")
    return revision[:12]


def local_target(releases, revision):
    releases = absolute(releases)
    if releases.name != "releases":
        raise ValueError("expected local releases directory")
    return releases / local_name(revision)


def checkout(source, *, clean=True):
    source = absolute(source)
    if source.resolve(strict=True) != source or not source.is_dir():
        raise ValueError(f"source is not a real checkout directory: {source}")
    owner = os.geteuid()
    for parent in reversed(source.parents):
        owner_dir(parent, owner, ancestor=True)
    entry = source.lstat()
    if entry.st_uid not in (0, owner) or entry.st_mode & 0o022:
        raise ValueError("unsafe checkout ownership or permissions")
    git = ["git", "-C", str(source)]
    top = subprocess.check_output(git + ["rev-parse", "--show-toplevel"], text=True).strip()
    if Path(top) != source:
        raise ValueError("source must be the checkout root")
    revision = subprocess.check_output(git + ["rev-parse", "--verify", "HEAD^{commit}"], text=True).strip()
    short = local_name(revision)
    if subprocess.check_output(git + ["rev-parse", "--verify", short + "^{commit}"], text=True).strip() != revision:
        raise ValueError("ambiguous 12-character release identity")
    if clean and subprocess.check_output(git + ["status", "--porcelain", "--untracked-files=all"], text=True).strip():
        raise ValueError("dirty checkout; commit or remove changes before deployment")
    return revision


def archive(source, revision, *, mcp=False):
    """Select exact committed regular artifacts for the local or MCP profile.

    Both profiles share checkout verification, archive safety and bytecode
    refusal. MCP additionally retains its historical refusal of unsafe entries
    anywhere in the archive and its narrower payload/mode contract.
    """
    if checkout(source) != revision:
        raise ValueError("checkout changed after preflight")
    tar = subprocess.check_output(["git", "-C", str(source), "archive", "--format=tar", revision])
    files = {}
    with tarfile.open(fileobj=io.BytesIO(tar), mode="r:") as bundle:
        for member in bundle:
            name = member.name
            selected = name.startswith(GWAY) if mcp else local_release_member(name)
            if not selected and not mcp:
                continue
            parts = Path(name).parts
            if name.startswith("/") or ".." in parts or not (member.isdir() or member.isfile()):
                raise ValueError(f"unsafe archive entry: {name}")
            if not selected or member.isdir():
                continue
            if name in files:
                raise ValueError(f"unsafe archive entry: {name}")
            if "__pycache__" in parts or name.endswith((".pyc", ".pyo", ".pyd")):
                raise ValueError(f"committed bytecode is not a release artifact: {name}")
            if mcp:
                mode = 0o755 if name in MCP_EXECUTABLES else member.mode & 0o755
            else:
                mode = 0o755 if name in EXECUTABLES or member.mode & 0o111 else 0o644
            files[name] = (bundle.extractfile(member).read(), mode)
    required = MCP_REQUIRED if mcp else EXECUTABLES | {MARKER, MANPAGE}
    if not required.issubset(files):
        raise ValueError("missing required committed release files: " + ", ".join(sorted(required - files.keys())))
    if not mcp and OBSERVER in files and b"--notification-mode shadow" not in files[OBSERVER][0]:
        raise ValueError("observer unit must remain shadow-only")
    return files


def pointer(releases, name):
    path = releases.parent / name
    entry = info(path)
    if entry is None:
        return None
    if not stat.S_ISLNK(entry.st_mode) or entry.st_uid != os.geteuid():
        raise ValueError(f"unsafe {name} pointer: {path}")
    raw = Path(os.readlink(path))
    target = Path(os.path.normpath(raw if raw.is_absolute() else path.parent / raw))
    if target.parent != releases or not LEGACY_NAME.fullmatch(target.name):
        raise ValueError(f"{name} must point to a release owned by this installation")
    if info(target) is None:
        raise ValueError(f"dangling {name} pointer")
    owner_dir(target, os.geteuid())
    return target


def reserved_link(path):
    entry = info(path)
    if entry is not None and (not stat.S_ISLNK(entry.st_mode) or entry.st_uid != os.geteuid()):
        raise ValueError(f"unmanaged file at reserved deployment path: {path}")


def public_command(path, expected):
    entry = info(path)
    if entry is None:
        return
    if stat.S_ISLNK(entry.st_mode) and os.readlink(path) == str(expected):
        if entry.st_uid != os.geteuid():
            raise ValueError(f"unowned managed public command: {path}")
        return
    if not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError(f"external public command is not executable: {path}")


def paths(home, prefix, bin_dir, unit_dir, man_dir=None, *, canonical=False):
    home, prefix, bin_dir, unit_dir = map(absolute, (home, prefix, bin_dir, unit_dir))
    if home != Path.home():
        raise ValueError("deployment HOME does not match the effective owner HOME")
    defaults = canonical_paths(home)
    if canonical and (prefix, bin_dir, unit_dir) != defaults[:3]:
        raise ValueError("canonical Ansible deployment paths cannot be overridden")
    if canonical and man_dir is not None and absolute(man_dir) != defaults[3]:
        raise ValueError("canonical Ansible manual directory cannot be overridden")
    destinations = [prefix, bin_dir, unit_dir]
    if man_dir:
        man_dir = absolute(man_dir)
        destinations.append(man_dir)
    lock_state = home / ".local/state/gway-lcd-sound"
    for i, path in enumerate(destinations):
        if path.is_relative_to(lock_state) or lock_state.is_relative_to(path):
            raise ValueError("deployment destinations must not overlap the owner lock state")
        if path == home or any(path == other or path.is_relative_to(other)
                               for j, other in enumerate(destinations) if i != j):
            raise ValueError("deployment directories must be distinct and non-overlapping")
        owner_path(home, path)
    releases = prefix / "releases"
    owner_path(home, releases)
    pointer(releases, "current")
    pointer(releases, "previous")
    if info(prefix / PRUNE_PENDING) is not None:
        raise ValueError("pending prune; reconcile before deployment")
    pending = prefix / "renderer-restart.pending"
    entry = info(pending)
    if entry is not None:
        if (not stat.S_ISREG(entry.st_mode) or entry.st_uid != os.geteuid()
                or entry.st_nlink != 1 or stat.S_IMODE(entry.st_mode) != 0o600
                or pending.read_bytes() != b"restart required\n"):
            raise ValueError(f"unknown renderer restart obligation: {pending}")
    current = prefix / "current"
    for name in COMMANDS:
        reserved_link(bin_dir / name)
    for name, file in PUBLIC.items():
        public_command(bin_dir / name, current / GWAY / file)
    reserved_link(unit_dir / Path(OBSERVER).name)
    if man_dir:
        manual = man_dir / Path(MANPAGE).name
        reserved_link(manual)
        if info(manual) is not None and os.readlink(manual) != str(current / MANPAGE):
            raise ValueError(f"unrecognized manual page link: {manual}")
    return releases


def check_profile(profile, prefix, unit_dir):
    """Assert a pre-provisioned host layout without querying or changing systemd."""
    if profile not in LOCAL_PROFILES:
        raise ValueError("unknown local deployment profile")
    unit = unit_dir / RENDERER_UNIT
    if profile == "sender-only" and (info(unit) is not None
                                     or info(prefix / "renderer-restart.pending") is not None):
        raise ValueError("sender-only requires an absent renderer unit and no pending restart")
    if profile == "local-renderer" and not unit.is_file():
        raise ValueError("local-renderer requires an existing user renderer unit")


def inspect_local(home, prefix, bin_dir, unit_dir, man_dir=None, *, canonical=False,
                  source=None, expected_source=None, commands=None, public=None, profile="auto"):
    """Read-only shared plan for the canonical and compatibility installers."""
    releases = paths(home, prefix, bin_dir, unit_dir, man_dir, canonical=canonical)
    check_profile(profile, prefix, unit_dir)
    if commands and json.loads(commands) != COMMANDS:
        raise ValueError("managed command mapping cannot be overridden")
    if public and json.loads(public) != PUBLIC:
        raise ValueError("public command mapping cannot be overridden")
    if source is None:
        return {}
    if expected_source and source.resolve() != expected_source.resolve():
        raise ValueError("unexpected deployment checkout")
    source = Path(os.path.abspath(source))
    # Broker checkouts may live beside releases, never inside mutable destinations.
    destinations = [releases, bin_dir, unit_dir]
    if man_dir:
        destinations.append(man_dir)
    if (prefix.is_relative_to(source) or any(
        source.is_relative_to(path) or path.is_relative_to(source) for path in destinations
    )):
        raise ValueError("deployment destination overlaps the source checkout")
    revision = checkout(source)
    files = archive(source, revision)
    target = local_target(releases, revision)
    if info(target) is not None:
        verify_payload(target, files)
    return {"revision": revision, "short": target.name, "release": str(target),
            "releases": str(releases), "current": str(prefix / "current")}


def validate_owned_tree(target, *, label):
    """Common no-symlink, owner-only release tree check for legacy and activation."""
    target = absolute(target)
    owner = os.geteuid()
    owner_path(Path.home(), target)
    for directory, subdirs, names in os.walk(target, followlinks=False):
        directory = Path(directory)
        for name in subdirs:
            owner_dir(directory / name, owner)
        for name in names:
            path = directory / name
            entry = path.lstat()
            if (not stat.S_ISREG(entry.st_mode) or entry.st_uid != owner
                    or entry.st_nlink != 1 or entry.st_mode & 0o022):
                raise ValueError(f"unsafe {label} release file: {path}")


def probe_existing(target):
    """Read-only probe for historic rollback payloads, without a source checkout."""
    target = absolute(target)
    validate_owned_tree(target, label="legacy")
    for name in EXECUTABLES:
        path = target / name
        owner_path(Path.home(), path.parent)
        entry = info(path)
        if (entry is None or not stat.S_ISREG(entry.st_mode) or entry.st_uid != os.geteuid()
                or not os.access(path, os.X_OK)):
            raise ValueError(f"invalid rollback command: {name}")
    observer = target / OBSERVER
    if info(observer) is not None and (
        not observer.is_file() or observer.is_symlink() or b"--notification-mode shadow" not in observer.read_bytes()
    ):
        raise ValueError("invalid rollback observer unit")
    probe(target)


def report_failure(context, exc):
    """Common validation/operation-failure diagnostic and exit status."""
    print(f"LCD/Sound {context}: {exc}", file=sys.stderr)
    if isinstance(exc, (subprocess.CalledProcessError, subprocess.TimeoutExpired)) and (
            isinstance(exc.cmd, (tuple, list)) and list(exc.cmd[:2]) == ["systemctl", "--user"]):
        print("Check the release owner's systemd user manager, XDG_RUNTIME_DIR and "
              "DBUS_SESSION_BUS_ADDRESS. Retry deployment after recovery. "
              "Keep any pending renderer marker.", file=sys.stderr)
    if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
        print(exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else exc.stderr,
              file=sys.stderr)
    return 2


def verify_payload(target, files, *, allow_caches=True, private_metadata=()):
    """Require the exact committed regular payload, allowing only legacy pycache."""
    owner = os.geteuid()
    owner_dir(target, owner)
    seen = set()
    expected_dirs = {part.as_posix() for name in files for part in Path(name).parents}
    for directory, subdirs, names in os.walk(target, followlinks=False):
        directory = Path(directory)
        for name in subdirs:
            child = directory / name
            owner_dir(child, owner)
            relative = child.relative_to(target)
            if relative.as_posix() not in expected_dirs and not (
                allow_caches and name == "__pycache__" and relative.parent.as_posix() in expected_dirs
            ):
                raise ValueError(f"unexpected release directory: {relative}")
        for name in names:
            path = directory / name
            rel = path.relative_to(target).as_posix()
            entry = path.lstat()
            if (not stat.S_ISREG(entry.st_mode) or entry.st_uid != owner
                    or entry.st_nlink != 1 or entry.st_mode & 0o022):
                raise ValueError(f"unsafe release file: {rel}")
            if rel not in files:
                if allow_caches and directory.name == "__pycache__" and name.endswith(".pyc"):
                    continue
                raise ValueError(f"unexpected release file: {rel}")
            data, mode = files[rel]
            actual_mode = stat.S_IMODE(entry.st_mode)
            # Historical MCP digest markers inherited the owner's umask;
            # never relax executable payload modes or allow writable-by-others metadata.
            mode_ok = actual_mode == mode or (
                rel in private_metadata and actual_mode in (0o400, 0o440, 0o444, 0o600, 0o640, 0o644)
            )
            if path.read_bytes() != data or not mode_ok:
                raise ValueError(f"immutable release content or executable mode mismatch: {rel}")
            seen.add(rel)
    if seen != files.keys():
        raise ValueError("incomplete immutable release: " + ", ".join(sorted(files.keys() - seen)))


@contextmanager
def probe_environment():
    """All deployment probes are local, isolated from inherited imports and caches."""
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "GWAY_LCD_SOUND_FORCE_LOCAL": "1"}
    env.pop("PYTHONPATH", None)
    with tempfile.TemporaryDirectory(prefix="lcd-sound-probe-") as cache:
        env["PYTHONPYCACHEPREFIX"] = cache
        yield env


def probe_help(paths, env):
    # These local help-only processes share no output or mutable release state.
    # Bound CPU/memory on the appliance and join both workers before cleanup.
    def check(path):
        subprocess.run([str(path), "--help"], env=env, check=True,
                       capture_output=True, timeout=15)

    with ThreadPoolExecutor(max_workers=2) as workers:
        list(workers.map(check, paths))


def probe(target, *, compatibility_verify=False):
    imports = IMPORT_PROBES + (COMPATIBILITY_VERIFY_IMPORTS if compatibility_verify else ())
    script = ("import pathlib,sys; sys.path.insert(0,str(pathlib.Path(sys.argv[1]))); "
              + "; ".join(f"import {name}" for name in imports))
    with probe_environment() as env:
        subprocess.run([sys.executable, "-B", "-c", script, str(target / GWAY)],
                       env=env, check=True, capture_output=True, timeout=30)
        probe_help((target / GWAY / COMMANDS[name] for name in PROBES), env)


def probe_installed(bin_dir):
    """Exercise the stable installed links with the same help-only contract."""
    with probe_environment() as env:
        probe_help((bin_dir / name for name in PROBES), env)


def stage_payload(target, files, *, allow_existing_caches=False, probe_candidate=None,
                  private_metadata=()):
    """One immutable materialization transaction, with profile-specific validation."""
    releases = target.parent
    owner_path(Path.home(), releases)
    if info(target) is not None:
        verify_payload(target, files, allow_caches=allow_existing_caches,
                       private_metadata=private_metadata)
        if probe_candidate:
            probe_candidate(target)
            verify_payload(target, files, allow_caches=allow_existing_caches,
                           private_metadata=private_metadata)
        return False
    releases.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".staging.", dir=releases) as temp:
        staged = Path(temp)
        for name, (data, mode) in files.items():
            path = staged / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(mode)
        verify_payload(staged, files, allow_caches=False, private_metadata=private_metadata)
        if probe_candidate:
            probe_candidate(staged)
            verify_payload(staged, files, allow_caches=False, private_metadata=private_metadata)
        if info(target) is not None:
            raise ValueError("release destination appeared during preparation")
        os.rename(staged, target)
    return True


def prepare(source, revision, releases):
    files = archive(source, revision)
    return stage_payload(local_target(releases, revision), files,
                         allow_existing_caches=True, probe_candidate=probe)


def mcp_digest(files):
    """Historical MCP content digest: path order, bytes, length; no mode fields."""
    digest = hashlib.sha256()
    for name in sorted(files, key=Path):
        if name.startswith(GWAY):
            data, _ = files[name]
            digest.update(name.encode() + b"\0" + len(data).to_bytes(8, "big") + data)
    return digest.hexdigest()


def probe_mcp(target):
    """Probe only the provider's metadata protocol as the non-root staging owner."""
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    with probe_environment() as env:
        result = subprocess.run([str(target / GWAY / "lcd-sound-mcp")],
                                input=json.dumps(request) + "\n", text=True,
                                env=env, capture_output=True, check=True, timeout=15)
    reply = json.loads(result.stdout)
    # Do not send tools/call, contact a gateway, or touch hardware.
    response = reply.get("result") if isinstance(reply, dict) else None
    tools = response.get("tools") if isinstance(response, dict) else None
    if (not isinstance(reply, dict) or reply.get("jsonrpc") != "2.0" or reply.get("id") != 1
            or not isinstance(tools, list) or len(tools) != 2
            or not all(isinstance(tool, dict) and isinstance(tool.get("annotations"), dict)
                       and tool["annotations"].get("readOnlyHint") is False for tool in tools)
            or sorted(tool.get("name", "") for tool in tools if isinstance(tool.get("name"), str))
               != ["lcd", "sound"]):
        raise ValueError("invalid MCP provider tools/list contract")


def prepare_mcp(source, releases, revision):
    """Stage a full-SHA provider release; re-use requires exact commit evidence."""
    home = Path.home()
    releases = absolute(releases)
    if releases != canonical_paths(home)[0] / "mcp-releases":
        raise ValueError("MCP releases must use the canonical owner directory")
    if not SHA.fullmatch(revision):
        raise ValueError("invalid_full_sha")
    files = archive(source, revision, mcp=True)
    files[MCP_MARKER] = ((mcp_digest(files) + "\n").encode(), 0o644)
    return stage_payload(releases / revision, files, probe_candidate=probe_mcp,
                         private_metadata=(MCP_MARKER,))


@contextmanager
def open_publication_tree(target, home, owner):
    """Anchor root reads to checked directory descriptors without following links."""
    owner_path(home, target, owner)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        directory = Path("/")
        for part in target.parts[1:]:
            next_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
            directory /= part
            entry = os.fstat(fd)
            ancestor = directory != home and directory in home.parents
            sticky = ancestor and entry.st_uid == 0 and entry.st_mode & stat.S_ISVTX
            if (entry.st_uid not in ((owner, 0) if ancestor else (owner,))
                    or (entry.st_mode & 0o022 and not sticky)):
                raise ValueError(f"unsafe MCP release directory: {directory}")
        yield fd
    finally:
        os.close(fd)


def verify_mcp_digest(target, home, owner):
    """Publication integrity check only: do not execute an owner checkout or payload."""
    files = {}

    def fail_walk(error):
        raise error

    with open_publication_tree(target, home, owner) as tree:
        for directory, subdirs, names, fd in os.fwalk(
            ".", dir_fd=tree, follow_symlinks=False, onerror=fail_walk
        ):
            relative = Path(directory)
            opened_dir = os.fstat(fd)
            if opened_dir.st_uid != owner or opened_dir.st_mode & 0o022:
                raise ValueError(f"unsafe MCP release directory: {directory}")
            for child in subdirs:
                name = (relative / child).as_posix()
                entry = os.stat(child, dir_fd=fd, follow_symlinks=False)
                if (not stat.S_ISDIR(entry.st_mode) or entry.st_uid != owner
                        or entry.st_mode & 0o022):
                    raise ValueError(f"unsafe MCP release directory: {name}")
                if name not in ("scripts", "scripts/gway") and not name.startswith(GWAY):
                    raise ValueError(f"unexpected MCP release directory: {name}")
                if "__pycache__" in Path(name).parts:
                    raise ValueError(f"unexpected MCP release directory: {name}")
            for child in names:
                name = (relative / child).as_posix()
                entry = os.stat(child, dir_fd=fd, follow_symlinks=False)
                if (not stat.S_ISREG(entry.st_mode) or entry.st_uid != owner
                        or entry.st_nlink != 1 or entry.st_mode & 0o022):
                    raise ValueError(f"unsafe MCP release file: {name}")
                if name != MCP_MARKER and not name.startswith(GWAY):
                    raise ValueError(f"unexpected MCP release file: {name}")
                if name.endswith((".pyc", ".pyo", ".pyd")):
                    raise ValueError(f"unexpected MCP release file: {name}")
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                with os.fdopen(os.open(child, flags, dir_fd=fd), "rb") as stream:
                    opened = os.fstat(stream.fileno())
                    if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != owner
                            or opened.st_nlink != 1 or opened.st_mode & 0o022
                            or (opened.st_dev, opened.st_ino) != (entry.st_dev, entry.st_ino)):
                        raise ValueError(f"MCP release file changed during validation: {name}")
                    files[name] = (stream.read(), stat.S_IMODE(opened.st_mode))

    if not MCP_REQUIRED.issubset(files):
        raise ValueError("missing MCP required release files")
    if any(not files[name][1] & stat.S_IXUSR for name in MCP_EXECUTABLES):
        raise ValueError("MCP provider or dispatcher is not executable")
    marker = files.get(MCP_MARKER)
    if marker is None or marker[0].strip() != mcp_digest(files).encode():
        raise ValueError("MCP release digest mismatch")


def publication_release(releases, revision):
    from deployment_lock import publication_home
    releases = absolute(releases)
    home = publication_home(releases)
    owner = home.lstat().st_uid
    if not SHA.fullmatch(revision):
        raise ValueError("invalid publication revision")
    target = releases / revision
    owner_path(home, target, owner)
    if info(target) is None:
        raise ValueError("publication release does not exist")
    verify_mcp_digest(target, home, owner)
    return home


def manifest_destination(directory, path, releases, revision, *, test_registry=False,
                         broker_checkout=None, broker_revision=None):
    home = publication_release(releases, revision)
    if bool(broker_checkout) != bool(broker_revision):
        raise ValueError("broker checkout and revision must be supplied together")
    if broker_checkout:
        if not SHA.fullmatch(broker_revision):
            raise ValueError("invalid broker deployment revision")
        broker_checkout = absolute(broker_checkout)
        if broker_checkout != home / ".local/share/gway-lcd-sound/checkouts" / broker_revision:
            raise ValueError("unexpected broker checkout path")
        owner = home.lstat().st_uid
        owner_path(home, broker_checkout, owner)
        runner = broker_checkout / "broker-deploy.sh"
        entry = info(runner)
        if (entry is None or not stat.S_ISREG(entry.st_mode) or entry.st_uid != owner
                or entry.st_nlink != 1 or entry.st_mode & 0o022 or not entry.st_mode & 0o100):
            raise ValueError("unsafe broker runner")
    directory, path = absolute(directory), absolute(path)
    expected = home / "mcp-registry-test" if test_registry else Path("/etc/gway-mcp-providers")
    if directory != expected:
        raise ValueError("unexpected MCP registry destination")
    if path != directory / "lcd_sound.json":
        raise ValueError("manifest must be lcd_sound.json within its declared registry")
    for parent in reversed(directory.parents):
        entry = info(parent)
        if entry is None or not stat.S_ISDIR(entry.st_mode):
            raise ValueError(f"unsafe registry ancestor: {parent}")
    entry = info(directory)
    if entry is not None and not stat.S_ISDIR(entry.st_mode):
        raise ValueError("unsafe registry directory")
    entry = info(path)
    if entry is not None and (not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1
                              or entry.st_uid != 0 or stat.S_IMODE(entry.st_mode) != 0o644):
        raise ValueError("unsafe existing manifest")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("ownership", help="print the source ownership policy (no host inspection)")
    inspect = sub.add_parser("inspect")
    inspect.add_argument("--source", type=Path)
    inspect.add_argument("--expected-source", type=Path)
    inspect.add_argument("--home", type=Path, default=Path.home())
    for name in ("prefix", "bin-dir", "unit-dir"):
        inspect.add_argument("--" + name, type=Path, required=True)
    inspect.add_argument("--man-dir", type=Path)
    inspect.add_argument("--canonical", action="store_true")
    inspect.add_argument("--profile", choices=LOCAL_PROFILES, default="auto")
    inspect.add_argument("--commands")
    inspect.add_argument("--public")
    stage = sub.add_parser("prepare")
    stage.add_argument("--source", type=Path, required=True)
    stage.add_argument("--revision", required=True)
    stage.add_argument("--releases", type=Path, required=True)
    legacy = sub.add_parser("probe-existing")
    legacy.add_argument("--target", type=Path, required=True)
    pub = sub.add_parser("manifest-destination")
    pub.add_argument("--directory", type=Path, required=True)
    pub.add_argument("--path", type=Path, required=True)
    pub.add_argument("--releases", type=Path, required=True)
    pub.add_argument("--revision", required=True)
    pub.add_argument("--broker-checkout")
    pub.add_argument("--broker-revision")
    registry_mode = pub.add_mutually_exclusive_group()
    registry_mode.add_argument("--test-registry", action="store_true")
    registry_mode.add_argument("--production-registry", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.action == "ownership":
            print(json.dumps(ownership(), indent=2, sort_keys=True))
        elif args.action == "inspect":
            print(json.dumps(inspect_local(
                args.home, args.prefix, args.bin_dir, args.unit_dir, args.man_dir,
                canonical=args.canonical, source=args.source, expected_source=args.expected_source,
                commands=args.commands, public=args.public, profile=args.profile,
            )))
        elif args.action == "prepare":
            # The caller holds the owner transaction; direct unwrapped use fails.
            from deployment_lock import verify
            verify(Path.home())
            print("installed" if prepare(Path(os.path.abspath(args.source)), args.revision, args.releases) else "unchanged")
        elif args.action == "probe-existing":
            from deployment_lock import verify
            verify(Path.home())
            probe_existing(args.target)
        else:
            manifest_destination(args.directory, args.path, args.releases, args.revision,
                                 test_registry=args.test_registry, broker_checkout=args.broker_checkout,
                                 broker_revision=args.broker_revision)
        return 0
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        return report_failure("preflight", exc)


if __name__ == "__main__":
    raise SystemExit(main())
