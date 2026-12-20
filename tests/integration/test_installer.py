"""Installer acceptance tests: real committed sources, revision switch, rollback."""
from __future__ import annotations
import os
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[2]


def test_versioned_install_verify_and_rollback(tmp_path):
    checkout = tmp_path / "checkout"
    (checkout / "scripts" / "deploy").mkdir(parents=True)
    shutil.copytree(ROOT / "scripts" / "gway", checkout / "scripts" / "gway",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (checkout / "docs" / "man").mkdir(parents=True)
    shutil.copytree(ROOT / "docs" / "man" / "man1", checkout / "docs" / "man" / "man1")
    for name in ("deployment_lock.py", "release_preflight.py", "release_activation.py"):
        shutil.copy2(ROOT / "scripts" / name, checkout / "scripts" / name)
    shutil.copy2(ROOT / "scripts" / "deploy" / "install.sh",
                 checkout / "scripts" / "deploy" / "install.sh")
    shutil.copy2(ROOT / ".gitignore", checkout / ".gitignore")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(checkout), *args], text=True).strip()

    def commit(message):
        git("add", "-A")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "commit", "-qm", message)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    first = commit("first release")
    env = {**os.environ, "HOME": str(tmp_path),
           "GWAY_LCD_SOUND_PREFIX": str(tmp_path / "installed"),
           "GWAY_LCD_SOUND_BIN_DIR": str(tmp_path / "bin"),
           "GWAY_LCD_SOUND_MAN_DIR": str(tmp_path / "man")}
    installer = checkout / "scripts" / "deploy" / "install.sh"
    active = tmp_path / "installed" / "current"

    def run_raw(action, *options):
        return subprocess.run(["bash", str(installer), action, "--no-restart", *options],
                              env=env, text=True, capture_output=True, timeout=60)

    def run(action):
        result = run_raw(action)
        assert result.returncode == 0, result.stdout + result.stderr
        return result

    run("install")
    run("verify")
    assert (tmp_path / "bin" / "lcd-lockfile-runner").is_symlink()
    assert (tmp_path / "bin" / "gway-lcd-sound").is_symlink()
    assert (tmp_path / "man" / "gway-lcd-sound.1").is_symlink()
    assert active.resolve().name == first[:12]
    assert run_raw("install", "unexpected").returncode != 0

    # An explicit verify never reconciles pending state or retries a restart.
    for name, content, diagnostic in (
        ("activation.pending.json", "pending", "Interrupted activation pending"),
        ("renderer-restart.pending", "restart required\n", "Renderer restart obligation pending"),
    ):
        pending = active.parent / name
        pending.write_text(content)
        pending.chmod(0o600)
        refused = run_raw("verify")
        assert refused.returncode != 0 and diagnostic in refused.stderr
        assert pending.read_text() == content
        assert active.resolve().name == first[:12]
        pending.unlink()
    run("verify")

    legacy = tmp_path / "bin" / "gway-system-notify"
    legacy.write_text("#!/bin/sh\nexit 0\n")
    legacy.chmod(0o700)
    verified = run("verify")
    assert "stale independent legacy helper retained" in verified.stderr
    assert not legacy.is_symlink()

    dispatcher = tmp_path / "bin" / "gway-lcd-sound"
    dispatcher.unlink()
    dispatcher.symlink_to("/not-a-release-owned-dispatcher")
    divergent = run_raw("verify")
    assert divergent.returncode != 0
    assert "Missing installed command: gway-lcd-sound" in divergent.stderr
    assert dispatcher.readlink() == Path("/not-a-release-owned-dispatcher")
    run("install")
    assert dispatcher.is_symlink()
    assert "gway-lcd-sound" in os.readlink(dispatcher)

    # Dirty input is refused; a committed syntactically broken release also fails
    # before publishing or changing the active pointer.
    discovery = checkout / "scripts" / "gway" / "lcd_engine" / "hardware" / "discovery.py"
    discovery.write_text("this is not valid Python\n")
    assert run_raw("install").returncode != 0
    assert active.resolve().name == first[:12]
    broken = commit("invalid release")
    assert run_raw("install").returncode != 0
    assert active.resolve().name == first[:12]
    assert not (active.parent / "releases" / broken[:12]).exists()
    git("checkout", "-q", "--detach", first)

    command = checkout / "scripts" / "gway" / "lcd-actions-runner-status"
    command.write_text(command.read_text() + "\n# test revision\n")
    second = commit("second release")
    blocker = tmp_path / "bin" / "gway-app-observer"
    blocker.unlink()
    blocker.mkdir()
    blocked = run_raw("install")
    assert blocked.returncode != 0
    assert active.resolve().name == first[:12]
    assert not (active.parent / "releases" / second[:12]).exists()
    blocker.rmdir()

    run("install")
    assert active.resolve().name == second[:12]
    run("rollback")
    assert active.resolve().name == first[:12]
    run("verify")
