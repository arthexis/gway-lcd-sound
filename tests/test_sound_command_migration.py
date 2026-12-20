"""User-level sound adoption is opt-in and fail-forward; system command untouched."""
import json
import os
import time
from pathlib import Path
import subprocess

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/deploy/migrate-sound-command.sh"

def fixture(tmp_path):
    home = tmp_path / "home"
    bindir = home / ".local/bin"
    bindir.mkdir(parents=True)
    prefix = home / ".local/share/gway-lcd-sound"
    release = prefix / "releases" / ("a" * 12)
    file = release / "scripts/gway/sound.sh"
    file.parent.mkdir(parents=True)
    (prefix / "current").symlink_to(release)
    target = prefix / "current/scripts/gway/sound.sh"
    target.write_text("#!/bin/sh\necho new\n")
    target.chmod(0o755)
    original = tmp_path / "system-sound"
    original.write_text("#!/bin/sh\necho old\n")
    original.chmod(0o755)
    link = bindir / "sound"
    link.symlink_to(original)
    env = dict(os.environ, HOME=str(home), GWAY_SOUND_ORIGINAL_COMMAND=str(original))
    def run(action):
        return subprocess.run(["bash", str(SCRIPT), action], env=env,
                              capture_output=True, text=True)
    return run, link, original, target, home

def test_adopt_verify_idempotent(tmp_path):
    run, link, original, target, home = fixture(tmp_path)
    assert run("inspect").returncode == 0
    assert link.resolve() == original
    assert run("adopt").returncode == 0
    assert link.resolve() == target.resolve()
    assert run("adopt").returncode == 0
    assert run("verify").returncode == 0
    assert subprocess.check_output([str(link)], text=True).strip() == "new"
    assert original.read_text().endswith("old\n")
    receipt = home / ".local/share/gway-lcd-sound/sound-adoption.original.json"
    record = json.loads(receipt.read_text())
    assert record["original"] == str(original) and record["link"] == str(link)
    assert receipt.stat().st_mode & 0o777 == 0o600

def test_refuses_unexpected_owner(tmp_path):
    run, link, original, target, home = fixture(tmp_path)
    other = tmp_path / "unmanaged-sound"
    other.write_text("#!/bin/sh\necho other\n")
    other.chmod(0o755)
    link.unlink()
    link.symlink_to(other)
    assert run("adopt").returncode != 0
    assert link.resolve() == other
    link.unlink()
    link.symlink_to(original)
    assert run("adopt").returncode == 0
    assert link.resolve() == target.resolve()
    assert run("adopt").returncode == 0
    assert run("verify").returncode == 0

def test_refuses_missing_release(tmp_path):
    run, link, original, target, home = fixture(tmp_path)
    target.unlink()
    assert run("adopt").returncode != 0
    assert link.resolve() == original

def test_parallel_adoption_serializes_and_preserves_owner(tmp_path):
    run, link, original, target, home = fixture(tmp_path)
    env = dict(os.environ, HOME=str(home), GWAY_SOUND_ORIGINAL_COMMAND=str(original))
    jobs = [subprocess.Popen(["bash", str(SCRIPT), "adopt"], env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True) for _ in range(6)]
    results = [job.communicate(timeout=10) for job in jobs]
    assert all(job.returncode == 0 for job in jobs), results
    assert link.resolve() == target.resolve()
    assert run("verify").returncode == 0
    assert original.read_text().endswith("old\n")

def test_adoption_waits_for_shared_deployment_lock(tmp_path):
    run, link, original, target, home = fixture(tmp_path)
    assert run("inspect").returncode == 0
    lock = home / ".local/state/gway-lcd-sound/deploy.lock"
    holder = subprocess.Popen(["python3", "-c",
                               "import fcntl,sys; f=open(sys.argv[1],'r+'); "
                               "fcntl.flock(f,fcntl.LOCK_EX); print('locked',flush=True); sys.stdin.read()",
                               str(lock)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    env = dict(os.environ, HOME=str(home), GWAY_SOUND_ORIGINAL_COMMAND=str(original))
    job = None
    try:
        assert holder.stdout.readline().strip() == "locked"
        job = subprocess.Popen(["bash", str(SCRIPT), "adopt"], env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        time.sleep(0.35)
        assert job.poll() is None
        assert link.readlink() == original
    finally:
        holder.communicate(timeout=5)
        if job is not None:
            job.communicate(timeout=10)
    assert job.returncode == 0
    assert link.resolve() == target.resolve()


def test_pending_recovery_and_unknown_receipt_preserved(tmp_path):
    run, link, original, target, home = fixture(tmp_path)
    prefix = home / ".local/share/gway-lcd-sound"
    journal = prefix / "activation.pending.json"
    journal.write_text("pending")
    assert run("adopt").returncode != 0
    assert link.readlink() == original and journal.read_text() == "pending"
    journal.unlink()
    receipt = prefix / "sound-adoption.original.json"
    receipt.write_text("unrecognized")
    receipt.chmod(0o600)
    assert run("adopt").returncode != 0
    assert receipt.read_text() == "unrecognized" and link.readlink() == original


def test_unsafe_owner_paths_and_regular_command_preserved(tmp_path):
    run, link, original, target, home = fixture(tmp_path)
    link.unlink()
    link.write_text("external executable")
    link.chmod(0o755)
    assert run("adopt").returncode != 0
    assert link.read_text() == "external executable"
    env = dict(os.environ, HOME=str(home), GWAY_SOUND_ORIGINAL_COMMAND=str(original),
               GWAY_LCD_SOUND_BIN_DIR=str(tmp_path))
    result = subprocess.run(["bash", str(SCRIPT), "adopt"], env=env,
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert original.read_text().endswith("old\n")
