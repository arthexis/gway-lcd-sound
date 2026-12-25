"""Owner-local partial observations only. No admission or recovery path."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import subprocess
import time

from deployment_lock import observation_lock
import release_activation as activation
import release_preflight as pre
import release_prune as prune


@dataclass(frozen=True)
class Observation:
    challenge: str
    revision: str
    payload_sha256: str
    lock_identity: tuple
    release_identity: tuple
    renderer: tuple
    sampled_ns: int
    activation_pending: bool
    restart_pending: bool
    # No writer registration or independent runtime/lease proof here.
    writer_coverage: str = "unknown"
    backup_admitted: bool = False


def payload_digest(files):
    """Bind the full local archive including modes, not just the MCP subset."""
    digest = hashlib.sha256()
    for name, (data, mode) in sorted(files.items()):
        digest.update(name.encode() + b"\0" + mode.to_bytes(4, "big"))
        digest.update(len(data).to_bytes(8, "big") + data)
    return digest.hexdigest()


def _renderer(layout):
    runtime = f"/run/user/{os.geteuid()}"
    keys = ("LoadState", "ActiveState", "SubState", "Job", "MainPID", "InvocationID")
    result = subprocess.run(
        ["/usr/bin/systemctl", "--user", "show", activation.RENDERER,
         "--all", "--property=" + ",".join(keys)],
        env={"XDG_RUNTIME_DIR": runtime, "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + runtime + "/bus",
             "LC_ALL": "C"}, capture_output=True, text=True, timeout=5, check=True)
    lines = result.stdout.splitlines()
    values = dict(line.split("=", 1) for line in lines)
    if len(lines) != len(keys) or values.keys() != set(keys) or values["Job"] != "0":
        raise ValueError("renderer job pending or unknown")
    state = tuple(values[key] for key in keys)
    load, active, sub, _, pid, invocation = state
    if (load, active, sub) == ("loaded", "active", "running"):
        if (re.fullmatch("[1-9][0-9]*", pid) and re.fullmatch("[0-9a-f]{32}", invocation)
                and int(invocation, 16)):
            return state
    if (active, sub, pid) == ("inactive", "dead", "0"):
        if load == "loaded" or (load == "not-found" and pre.info(layout.unit / activation.RENDERER) is None):
            return state
    raise ValueError("renderer state unresolved")


def _clear(layout):
    if activation.state_bytes(layout.journal) is not None:
        raise ValueError("activation pending")
    if activation.state_bytes(layout.marker) is not None:
        raise ValueError("renderer restart pending")


def _stamp(path):
    entry = pre.info(path)
    if entry is None:
        return None
    return entry.st_dev, entry.st_ino, entry.st_ctime_ns, entry.st_mtime_ns


def _sample(layout, target, files):
    layout.validate()
    _clear(layout)
    report = prune.inventory(layout.prefix)
    if report["status"] != "candidates_ready" or report["errors"]:
        raise ValueError("release inventory unresolved")
    current = [item for item in report["protected"] if "current" in item["reasons"]]
    stamp = _stamp(target)
    if (not stamp or len(current) != 1 or current[0]["name"] != target.name
            or tuple(current[0]["identity"]) != stamp[:2]):
        raise ValueError("unexpected current release")
    activation.validate_target(layout, target)
    pre.verify_payload(target, files, allow_caches=False)
    activation.verify_active_links(layout, target)
    renderer = _renderer(layout)
    _clear(layout)
    return stamp, renderer, report, tuple(_stamp(path) for path in layout.link_paths().values())


@contextmanager
def observe(revision, files, expected_digest, *, deadline_ns):
    """Yield a fresh reader inside continuous shared exclusion.

    The caller must independently authenticate the revision and archive digest,
    issue a fresh challenge per read, and discard results on any error or exit.
    Never load installed code, repair pending state or acquire a writer lock.
    """
    home = Path.home()
    layout = activation.Layout(home, *pre.canonical_paths(home), canonical=True)
    target = pre.local_target(layout.releases, revision)
    payload = {name: (bytes(data), mode) for name, (data, mode) in files.items()}
    if not payload or payload_digest(payload) != expected_digest:
        raise ValueError("release registration mismatch")
    if type(deadline_ns) is not int:
        raise ValueError("invalid observation deadline")
    with observation_lock(home) as check:
        used = set()
        failed = False

        def guard():
            if failed or time.monotonic_ns() >= deadline_ns:
                raise ValueError("invalidated or expired observation")
            return check()

        guard()
        baseline = _sample(layout, target, payload)
        guard()

        def read(challenge):
            nonlocal failed
            try:
                guard()
                if not re.fullmatch("[0-9a-f]{64}", challenge) or challenge in used:
                    raise ValueError("invalid or reused challenge")
                used.add(challenge)
                if _sample(layout, target, payload) != baseline:
                    raise ValueError("release or renderer changed")
                identity = guard()
                return Observation(challenge, revision, expected_digest, identity,
                                   baseline[0], baseline[1], time.monotonic_ns(), False, False)
            except BaseException:
                failed = True
                raise

        yield read
        guard()
        if _sample(layout, target, payload) != baseline:
            raise ValueError("release or renderer changed")
        guard()
