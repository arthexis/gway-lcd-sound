"""Behavioral tests for the owner deployment lock, with no hardware or Ansible."""
from __future__ import annotations

import fcntl
import importlib.util
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HELPER = Path(__file__).resolve().parents[1] / "scripts/deployment_lock.py"
spec = importlib.util.spec_from_file_location("lcd_deployment_lock", HELPER)
lock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lock)


@unittest.skipIf(os.geteuid() == 0, "requires a non-root owner")
class DeploymentLockTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.env = {**os.environ, "HOME": str(self.home)}
        self.lockfile = self.home.joinpath(*lock.STATE, "deploy.lock")

    def call(self, *args):
        return subprocess.run([sys.executable, str(HELPER), *args], env=self.env,
                              capture_output=True, text=True, timeout=10)

    def test_guard_requires_kernel_lock_and_nested_run_reuses_it(self):
        self.assertNotEqual(self.call("verify").returncode, 0)
        result = self.call("run", "--", sys.executable, str(HELPER), "run", "--",
                           sys.executable, str(HELPER), "verify")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lockfile.stat().st_mode & 0o777, 0o600)
        self.assertNotEqual(self.call("verify").returncode, 0)
        with lock.open_lock(self.home) as fd:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_publication_derives_owner_home_and_rejects_wrong_root(self):
        releases = self.home.joinpath(*lock.MCP_SUFFIX)
        result = self.call("run", "--", sys.executable, str(HELPER),
                           "verify", "--publication-releases", str(releases))
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.call("run", "--", sys.executable, str(HELPER),
                           "verify", "--publication-releases", str(self.home / "elsewhere"))
        self.assertNotEqual(result.returncode, 0)

    def test_foreign_contention_is_not_authorized_and_wait_is_bounded(self):
        # A real independent holder is not a valid enclosing transaction.
        proc = subprocess.Popen([sys.executable, str(HELPER), "run", "--",
                                 sys.executable, "-c",
                                 "import time; print('held', flush=True); time.sleep(30)"],
                                env=self.env, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(proc.stdout.readline().strip(), "held")
            self.assertNotEqual(self.call("verify").returncode, 0)
            with lock.open_lock(self.home, create=True) as fd:
                started = time.monotonic()
                with self.assertRaises(lock.LockBusy):
                    lock._acquire(fd, attempts=3, seconds=0.02)
                self.assertGreaterEqual(time.monotonic() - started, 0.04)
                self.assertLess(time.monotonic() - started, 2)
        finally:
            proc.terminate()
            proc.wait(timeout=10)
            proc.stdout.close()
        self.assertEqual(self.call("run", "--", "true").returncode, 0)

    def test_real_prune_waits_for_an_independent_transaction(self):
        root = self.home / ".local/share/gway-lcd-sound"
        releases = root / "releases"
        releases.mkdir(parents=True)
        active, previous, old = [releases / (c * 12) for c in "abc"]
        for path in (active, previous, old):
            path.mkdir()
        (root / "current").symlink_to(active)
        (root / "previous").symlink_to(previous)
        # The holder and prune are siblings, not nested broker phases.
        holder = subprocess.Popen([sys.executable, str(HELPER), "run", "--",
                                   sys.executable, "-c",
                                   "import time; print('held', flush=True); time.sleep(30)"],
                                  env=self.env, stdout=subprocess.PIPE, text=True)
        prune = None
        try:
            self.assertEqual(holder.stdout.readline().strip(), "held")
            # HOME alone cannot isolate the host's root-owned public sound pin.
            # Run the real CLI and flock in a sibling with fixture-only endpoints.
            script = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import release_prune as prune
system = Path.home() / "mock-system"
prune.PUBLIC_PLAYER = system / "player"
prune.PUBLIC_ALIASES = (system / "sound", system / "sound.sh")
prune.PROMOTER = system / "promoter"
prune.COORDINATION = system / "receipt"
raise SystemExit(prune.main(["--apply", "--json"]))
"""
            prune = subprocess.Popen([sys.executable, "-c", script, str(HELPER.parent)], env=self.env,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            time.sleep(0.3)
            self.assertIsNone(prune.poll())
            self.assertTrue(old.exists())
            holder.terminate()
            holder.wait(timeout=10)
            stdout, stderr = prune.communicate(timeout=10)
            self.assertEqual(prune.returncode, 0, stderr + stdout)
            self.assertFalse(old.exists())
            self.assertTrue(active.exists() and previous.exists())
        finally:
            if holder.poll() is None:
                holder.terminate()
                holder.wait(timeout=10)
            holder.stdout.close()
            if prune is not None and prune.poll() is None:
                prune.terminate()
                prune.communicate(timeout=10)

    def test_symlink_ancestor_and_unsafe_files_rejected_without_touching_target(self):
        outside = self.home / "outside"
        outside.mkdir()
        (self.home / ".local").symlink_to(outside, target_is_directory=True)
        self.assertNotEqual(self.call("run", "--", "true").returncode, 0)
        self.assertFalse((outside / "state").exists())
        (self.home / ".local").unlink()
        self.lockfile.parent.mkdir(parents=True)
        target = outside / "file"
        target.write_text("untouched")
        target.chmod(0o600)
        self.lockfile.symlink_to(target)
        self.assertNotEqual(self.call("run", "--", "true").returncode, 0)
        self.lockfile.unlink()
        os.link(target, self.lockfile)
        self.assertNotEqual(self.call("run", "--", "true").returncode, 0)
        self.lockfile.unlink()
        self.lockfile.write_text("unsafe")
        self.lockfile.chmod(0o644)
        self.assertNotEqual(self.call("run", "--", "true").returncode, 0)
        self.assertEqual(self.lockfile.read_text(), "unsafe")
        self.assertEqual(target.read_text(), "untouched")

    def test_supervisor_waits_for_signalled_child_before_unlocking(self):
        # Simulate cleanup following a signal, without invoking a real service.
        child_code = ("import signal,time,sys; "
                      "signal.signal(signal.SIGTERM, lambda *_: (print('cleanup', flush=True), "
                      "time.sleep(0.4), sys.exit(0))); "
                      "print('ready', flush=True); time.sleep(30)")
        proc = subprocess.Popen([sys.executable, str(HELPER), "run", "--",
                                 sys.executable, "-c", child_code], env=self.env,
                                stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(proc.stdout.readline().strip(), "ready")
            proc.send_signal(signal.SIGTERM)
            self.assertEqual(proc.stdout.readline().strip(), "cleanup")
            with lock.open_lock(self.home, create=True) as fd:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(proc.wait(timeout=10), 143)
            self.assertEqual(self.call("run", "--", "true").returncode, 0)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
            proc.stdout.close()


if __name__ == "__main__":
    unittest.main()
