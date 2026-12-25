#!/usr/bin/env python3
"""Owner-scoped, Linux flock for all managed LCD/Sound deployment entrypoints."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import time

STATE = (".local", "state", "gway-lcd-sound")
MCP_SUFFIX = (".local", "share", "gway-lcd-sound", "mcp-releases")
ATTEMPTS = 3
WAIT_SECONDS = 60
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class UnsafeLock(ValueError):
    pass


class LockBusy(TimeoutError):
    pass


def _absolute(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts or path == Path("/"):
        raise UnsafeLock("expected an absolute, non-root owner home")
    return path


def _directory(fd, owner, *, ancestor=False):
    info = os.fstat(fd)
    trusted_sticky = ancestor and info.st_uid == 0 and info.st_mode & stat.S_ISVTX
    if not stat.S_ISDIR(info.st_mode):
        raise UnsafeLock("not a deployment lock directory")
    if info.st_uid not in ((0, owner) if ancestor else (owner,)):
        raise UnsafeLock("deployment lock directory has an unexpected owner")
    if info.st_mode & 0o022 and not trusted_sticky:
        raise UnsafeLock("deployment lock directory is writable by others")
    return info


@contextmanager
def open_lock(home, *, create=False):
    """Walk directories using no-follow dirfds. Never unlink or truncate a lock."""
    home = _absolute(home)
    uid = os.geteuid()
    if create and uid == 0:
        raise UnsafeLock("run deployment as its non-root owner")
    dirs = [os.open("/", DIR_FLAGS)]
    fd = None
    try:
        for part in home.parts[1:]:
            dirs.append(os.open(part, DIR_FLAGS, dir_fd=dirs[-1]))
        owner = os.fstat(dirs[-1]).st_uid
        if owner == 0 or (uid != 0 and uid != owner):
            raise UnsafeLock("deployment home must belong to the non-root owner")
        for parent in dirs[:-1]:
            _directory(parent, owner, ancestor=True)
        _directory(dirs[-1], owner)
        for part in STATE:
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=dirs[-1])
                except FileExistsError:
                    pass
            dirs.append(os.open(part, DIR_FLAGS, dir_fd=dirs[-1]))
            _directory(dirs[-1], owner)
        flags = os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
        flags |= (os.O_RDWR | os.O_CREAT) if create else os.O_RDONLY
        fd = os.open("deploy.lock", flags, 0o600, dir_fd=dirs[-1])
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise UnsafeLock("deployment lock must be an owner-only regular file (0600)")
        yield fd
    finally:
        if fd is not None:
            os.close(fd)
        for directory in reversed(dirs):
            os.close(directory)


def _identity(info):
    return (os.major(info.st_dev), os.minor(info.st_dev), info.st_ino)


def _ancestors():
    """Kernel process ancestry, not an untrusted env flag or supplied PID."""
    pid = os.getpid()
    seen = set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        yield pid
        # comm may contain spaces and parentheses; PPID follows the state.
        data = Path(f"/proc/{pid}/stat").read_text()
        pid = int(data.rsplit(")", 1)[1].split()[1])


def _enclosing_lock(fd):
    ancestors = set(_ancestors())
    identity = _identity(os.fstat(fd))
    for line in Path("/proc/locks").read_text().splitlines():
        fields = line.split()
        if len(fields) < 8 or fields[1:4] != ["FLOCK", "ADVISORY", "WRITE"]:
            continue
        major, minor, inode = fields[5].split(":")
        if (int(major, 16), int(minor, 16), int(inode)) == identity:
            if int(fields[4]) in ancestors:
                return True
    return False


def verify(home):
    """Require a real exclusive flock held by this process or an ancestor."""
    with open_lock(home) as fd:
        if not _enclosing_lock(fd):
            raise UnsafeLock("no enclosing LCD/Sound deployment lock; use the deployment wrapper")


def _acquire(fd, *, attempts=ATTEMPTS, seconds=WAIT_SECONDS):
    for _ in range(attempts):
        deadline = time.monotonic() + seconds
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                time.sleep(min(0.2, left))
    raise LockBusy("deployment or pruning already in progress (3 x 60s)")


@contextmanager
def owner_lock(home):
    with open_lock(home, create=True) as fd:
        # Nested, serial broker phases share the verified enclosing transaction.
        if not _enclosing_lock(fd):
            _acquire(fd)
        # Rewalk after waiting: a renamed/replaced path must not be certified.
        with open_lock(home) as current:
            if (_identity(os.fstat(current)) != _identity(os.fstat(fd))
                    or not _enclosing_lock(current)):
                raise UnsafeLock("deployment lock identity changed")
        yield fd


@contextmanager
def observation_lock(home):
    """Exclude managed writers without granting nested writer authority."""
    if os.geteuid() == 0 or home != Path.home():
        raise UnsafeLock("expected the deployment owner")
    pid = os.getpid()
    with open_lock(home) as fd:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LockBusy("deployment writer active") from exc
        identity = _identity(os.fstat(fd))
        live = True

        def check():
            if not live or os.getpid() != pid or Path.home() != home:
                raise UnsafeLock("stale observation")
            with open_lock(home) as named:
                if _identity(os.fstat(named)) != identity:
                    raise UnsafeLock("observation lock replaced")
            # Check this open description, not another reader on the inode.
            for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines():
                fields = line.split()
                if (len(fields) == 9 and fields[0] == "lock:"
                        and fields[2:6] == ["FLOCK", "ADVISORY", "READ", str(pid)]
                        and fields[7:] == ["0", "EOF"]):
                    major, minor, inode = fields[6].split(":")
                    if (int(major, 16), int(minor, 16), int(inode)) == identity:
                        return identity
            raise UnsafeLock("observation lock lost")

        try:
            check()
            yield check
            check()
        finally:
            live = False


def publication_home(releases):
    path = _absolute(releases)
    if path.parts[-len(MCP_SUFFIX):] != MCP_SUFFIX:
        raise UnsafeLock("publication release root must be under the owner's canonical MCP path")
    return Path(*path.parts[:-len(MCP_SUFFIX)])


def run_commands(home, commands):
    """Supervise the child until exit, including ordinary INT/TERM interruption.

    The owner lock remains held during sudo, which closes inherited descriptors.
    Pass the fd to non-sudo children as an additional lifetime safeguard.
    """
    with owner_lock(home) as fd:
        child = None
        interrupted = []
        def forward(signum, _frame):
            interrupted.append(signum)
            if child is not None:
                try:
                    os.killpg(child.pid, signum)
                except (ProcessLookupError, PermissionError):
                    # sudo may already be forwarding to a privileged child; keep waiting.
                    pass

        old = {sig: signal.signal(sig, forward) for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
        try:
            for command in commands:
                if interrupted:
                    return 128 + interrupted[0]
                child = subprocess.Popen(command, pass_fds=(fd,), start_new_session=True)
                if interrupted:
                    forward(interrupted[0], None)
                rc = child.wait()
                child = None
                if interrupted:
                    return 128 + interrupted[0]
                if rc:
                    return 128 - rc if rc < 0 else rc
            return 0
        finally:
            for sig, handler in old.items():
                signal.signal(sig, handler)


def broker():
    root = Path(__file__).resolve().parents[1]
    revision = root.name
    if len(revision) != 40 or any(c not in "0123456789abcdef" for c in revision):
        raise UnsafeLock("expected a full-SHA broker checkout")
    if os.geteuid() == 0:
        raise UnsafeLock("run broker as its non-root owner")
    git = ["git", "-C", str(root)]
    if (subprocess.check_output(git + ["rev-parse", "--verify", "HEAD"], text=True).strip() != revision
            or subprocess.check_output(git + ["status", "--porcelain", "--untracked-files=all"], text=True).strip()):
        raise UnsafeLock("broker checkout revision mismatch or dirty checkout")
    os.environ["XDG_RUNTIME_DIR"] = f"/run/user/{os.geteuid()}"
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=" + os.environ["XDG_RUNTIME_DIR"] + "/bus"
    common = ["-i", "localhost,", "-c", "local", "-e", f"lcd_sound_revision={revision}"]
    return run_commands(Path.home(), [
        ["ansible-playbook", str(root / "ansible/playbooks/stage-mcp-release.yml"), *common],
        ["/bin/sh", str(root / "deploy.sh")],
        ["sudo", "-n", "ansible-playbook", str(root / "ansible/playbooks/publish-mcp.yml"), *common,
         "-e", f"lcd_sound_deployment_revision={revision}", "-e", f"lcd_sound_deployment_checkout={root}"],
    ])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    runner = sub.add_parser("run", help="run a local command under the owner's lock")
    runner.add_argument("command", nargs=argparse.REMAINDER)
    sub.add_parser("broker", help="run the pinned local broker transaction")
    guard = sub.add_parser("verify", help="verify enclosing owner lock without acquiring")
    home = guard.add_mutually_exclusive_group()
    home.add_argument("--home", type=Path)
    home.add_argument("--publication-releases", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == "run":
            command = args.command
            if command and command[0] == "--":
                command = command[1:]
            if not command:
                parser.error("run requires a command")
            return run_commands(Path.home(), [command])
        if args.action == "broker":
            return broker()
        verify(publication_home(args.publication_releases)
               if args.publication_releases else args.home or Path.home())
        return 0
    except LockBusy as exc:
        print(f"LCD/Sound: {exc}", file=sys.stderr)
        return 3
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"LCD/Sound: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
