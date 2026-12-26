"""Hardware-free transaction and recovery contracts using real symlinks and state."""
from __future__ import annotations

import importlib
import io
import os
from pathlib import Path
import subprocess
import sys
import json
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    activation = importlib.import_module("release_activation")
    pre = importlib.import_module("release_preflight")
    evidence = importlib.import_module("release_evidence")
    locks = importlib.import_module("deployment_lock")
    prune = importlib.import_module("release_prune")


@unittest.skipIf(os.geteuid() == 0, "requires the non-root release owner")
class ActivationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        # The simulated installation has no system sound integration. Never
        # mix a real host's independent pin with this temporary release tree.
        system = self.home / "mock-system"
        endpoints = patch.multiple(prune, PUBLIC_PLAYER=system / "player",
                                   PUBLIC_ALIASES=(system / "sound", system / "sound.sh"),
                                   PROMOTER=system / "promoter", COORDINATION=system / "receipt")
        endpoints.start()
        self.addCleanup(endpoints.stop)
        self.prefix = self.home / ".local/share/gway-lcd-sound"
        self.bin = self.home / ".local/bin"
        self.unit = self.home / ".config/systemd/user"
        self.layout = activation.Layout(self.home, self.prefix, self.bin, self.unit, canonical=True)
        self.old = self.release("a")
        self.new = self.release("b")
        self.older = self.release("c")
        self.bin.mkdir(parents=True)
        self.unit.mkdir(parents=True)

    def release(self, character, *, public=True):
        target = self.layout.releases / (character * 12)
        for file in pre.EXECUTABLES:
            path = target / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\nexit 0\n")
            path.chmod(0o755)
        for relative, content in ((pre.OBSERVER, "ExecStart=observer --notification-mode shadow\n"),
                                  (pre.MANPAGE, "manual\n")):
            path = target / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        if public:
            (target / pre.MARKER).write_text("contract")
        return target

    def renderer(self):
        (self.unit / activation.RENDERER).touch()
        fake = self.home / "fake-bin"
        fake.mkdir()
        systemctl = fake / "systemctl"
        systemctl.write_text("""#!/bin/sh
case "$2" in
  show) printf 'LoadState=loaded\\nActiveState=%s\\n' "$(cat "$HOME/state")";;
  restart) echo restart >> "$HOME/restarts"; test ! -e "$HOME/restart-failure";;
  is-active) test ! -e "$HOME/health-failure";;
  *) exit 99;;
esac
""")
        systemctl.chmod(0o755)
        os.environ["PATH"] = f"{fake}:{os.environ['PATH']}"
        (self.home / "state").write_text("active")

    def restarts(self):
        path = self.home / "restarts"
        return len(path.read_text().splitlines()) if path.exists() else 0

    def states(self, layout=None):
        layout = layout or self.layout
        result = {}
        for key, path in layout.link_paths().items():
            if path.is_symlink():
                result[key] = os.readlink(path)
            elif path.exists():
                result[key] = "external"
            else:
                result[key] = None
        return result

    def observation(self):
        layout = activation.Layout(self.home, *pre.canonical_paths(self.home), canonical=True)
        activation.activate(layout, self.old)
        activation.activate(layout, self.new)
        with locks.owner_lock(self.home):
            pass
        files = {str(p.relative_to(self.new)): (p.read_bytes(), p.stat().st_mode & 0o777)
                 for p in self.new.rglob("*") if p.is_file()}
        renderer = patch.object(evidence, "_renderer", return_value=("fixture",))
        self.addCleanup(renderer.stop)
        renderer.start()
        return lambda: evidence.observe("b" * 40, files, evidence.payload_digest(files),
                                        deadline_ns=time.monotonic_ns() + 30_000_000_000)

    def test_held_observation_excludes_installer_and_prune_without_authorizing(self):
        observe = self.observation()
        with observe() as read:
            first = read("1" * 64)
            self.assertEqual(first.writer_coverage, "unknown")
            self.assertFalse(first.backup_admitted)
            with self.assertRaises(locks.UnsafeLock):
                locks.verify(self.home)
            result = subprocess.run(["bash", str(SCRIPTS / "deploy/install.sh"), "--locked", "install"],
                                    text=True, capture_output=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("no enclosing", result.stderr)
            # Use the real prune entry point and flock with a zero wait budget.
            run = ("import deployment_lock as lock, release_prune as prune, functools;"
                   "lock._acquire=functools.partial(lock._acquire, attempts=1, seconds=0);"
                   "raise SystemExit(prune.main(['--apply']))")
            result = subprocess.run([sys.executable, "-B", "-c", run], cwd=SCRIPTS,
                                    text=True, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 3, result.stderr)
            self.assertTrue(self.older.is_dir())
            second = read("2" * 64)
            self.assertEqual(first.lock_identity, second.lock_identity)
            self.assertGreater(second.sampled_ns, first.sampled_ns)
        with self.assertRaises(locks.UnsafeLock):
            read("3" * 64)
        with locks.owner_lock(self.home), self.assertRaises(locks.LockBusy), observe():
            self.fail("reader admitted a writer")
        with observe() as fresh:
            fresh("4" * 64)

    def test_direct_writers_cannot_enter_observation_or_ignore_pending_prune(self):
        import functools
        observe = self.observation()
        writers = [(activation.activate, self.old), (activation.recover,),
                   (activation.finish_renderer, self.new), (activation.restart_renderer,)]
        before = self.states()
        acquire = functools.partial(locks._acquire, attempts=1, seconds=0)
        with observe(), patch.object(locks, "_acquire", acquire):
            for func, *args in writers:
                with self.assertRaises(locks.LockBusy):
                    func(self.layout, *args)
        activation.private_bytes(self.prefix / pre.PRUNE_PENDING, b"unknown")
        for func, *args in writers:
            with self.assertRaisesRegex(ValueError, "pending prune"):
                func(self.layout, *args)
        self.assertEqual(self.states(), before)

    def test_held_observation_pending_and_staging_are_never_repaired(self):
        observe = self.observation()
        for path in (self.layout.journal, self.layout.marker, self.prefix / pre.PRUNE_PENDING):
            activation.private_bytes(path, b"interrupted")
            with self.assertRaisesRegex(ValueError, "pending"), observe():
                self.fail("pending obligation")
            self.assertEqual(path.read_bytes(), b"interrupted")
            path.unlink()
        (self.layout.releases / ".staging.unsure").mkdir()
        with self.assertRaisesRegex(ValueError, "inventory"), observe():
            self.fail("staging unresolved")

    def test_held_observation_invalidates_on_change_or_replay(self):
        observe = self.observation()
        with self.assertRaisesRegex(ValueError, "reused"), observe() as read:
            read("1" * 64)
            read("1" * 64)
        with self.assertRaisesRegex(ValueError, "expired"), observe() as read:
            with patch.object(time, "monotonic_ns", return_value=10**30):
                read("2" * 64)
        with self.assertRaisesRegex(ValueError, "pending"), observe():
            activation.private_bytes(self.layout.marker, activation.MARKER_BYTES)
        self.layout.marker.unlink()
        with self.assertRaisesRegex(ValueError, "changed"), observe():
            self.layout.current.unlink()
            self.layout.current.symlink_to(self.new)
        with self.assertRaisesRegex(ValueError, "mismatch"), observe() as read:
            (self.new / pre.MARKER).write_text("changed bytes")
            read("3" * 64)

    def test_observation_rejects_wrong_reference_and_renderer_turnover(self):
        observe = self.observation()
        with self.assertRaisesRegex(ValueError, "registration"), evidence.observe(
                "b" * 40, {"file": (b"x", 0o600)}, "0" * 64,
                deadline_ns=time.monotonic_ns() + 30_000_000_000):
            self.fail("wrong reviewed digest")
        with self.assertRaisesRegex(ValueError, "changed"), observe() as read:
            evidence._renderer.return_value = ("replacement",)
            read("a" * 64)
        with self.assertRaisesRegex(ValueError, "current release"), observe():
            self.layout.current.unlink()
            self.layout.current.symlink_to(self.older)

    def test_held_observation_never_creates_or_reacquires_lock(self):
        observe = self.observation()
        path = self.home.joinpath(*locks.STATE, "deploy.lock")
        with self.assertRaises(locks.UnsafeLock), observe() as read:
            path.unlink()
            path.touch(mode=0o600)
            read("1" * 64)
        path.unlink()
        with self.assertRaises(FileNotFoundError), observe():
            self.fail("missing lock")
        self.assertFalse(path.exists())

    def test_observation_renderer_requires_stable_complete_response(self):
        state = ("LoadState=loaded\nActiveState=active\nSubState=running\nJob=0\n"
                 "MainPID=456\nInvocationID=" + "a" * 32)
        with patch.object(subprocess, "run") as show:
            show.return_value.stdout = state
            self.assertEqual(evidence._renderer(self.layout)[1], "active")
            for bad in (state.replace("Job=0", "Job=4"), state.replace("running", "stop"),
                        state.replace("456", "0"), state.split("Job")[0], state + "\nJob=0"):
                show.return_value.stdout = bad
                with self.assertRaises(ValueError):
                    evidence._renderer(self.layout)

    def test_first_install_drift_repair_and_unchanged_are_sender_only(self):
        external = self.bin / "sound"
        external.symlink_to("/bin/true")
        first = activation.activate(self.layout, self.old)
        self.assertTrue(first["changed"])
        self.assertFalse(first["renderer_restarted"])
        self.assertEqual(self.layout.current.resolve(), self.old)
        self.assertEqual(os.readlink(external), "/bin/true")
        self.assertFalse(activation.activate(self.layout, self.old)["changed"])
        observer = self.unit / Path(pre.OBSERVER).name
        observer.unlink()
        repair = activation.activate(self.layout, self.old)
        self.assertTrue(repair["changed"])
        self.assertFalse(repair["renderer_restarted"])
        self.assertTrue(observer.is_file())
        self.assertFalse(self.layout.journal.exists())

    def test_existing_optional_units_are_not_installed_modified_or_started(self):
        # Installed optional user profiles belong to their operator, not the release.
        files = ("lcd-system-info-publisher.service", "lcd-system-info-publisher.timer",
                 "lcd-system-info-publisher.timer.d/98-boot-stagger-30s.conf",
                 "gway-event-sound.service")
        for name in files:
            path = self.unit / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("operator configuration")
        run = subprocess.run

        def forbid_service_operations(command, *args, **kwargs):
            if Path(command[0]).name == "systemctl":
                self.fail(f"unexpected service operation: {command}")
            return run(command, *args, **kwargs)

        # The no-renderer deployment must not contact the service manager at all,
        # while installed command help probes still execute normally.
        with patch.object(activation.subprocess, "run", side_effect=forbid_service_operations):
            activation.activate(self.layout, self.old)
            activation.activate(self.layout, self.new)
        self.assertEqual(
            {p.relative_to(self.unit).as_posix() for p in self.unit.rglob("*") if p.is_file()},
            set(files) | {Path(pre.OBSERVER).name},
        )
        for name in files:
            self.assertEqual((self.unit / name).read_text(), "operator configuration")

    def test_shared_legacy_tree_guard_rejects_unsafe_rollback_payload(self):
        suspect = self.old / "unmanaged-link"
        suspect.symlink_to("/bin/true")
        with self.assertRaisesRegex(ValueError, "unsafe legacy release file"):
            pre.probe_existing(self.old)
        with self.assertRaisesRegex(ValueError, "unsafe candidate release file"):
            activation.validate_target(self.layout, self.old)
        self.assertFalse(self.layout.current.exists())

    def test_verify_is_read_only_and_reports_external_command(self):
        external = self.bin / "sound"
        external.symlink_to("/bin/true")
        activation.activate(self.layout, self.old)
        before = self.states()
        with patch.object(pre, "probe") as probe, patch.object(activation, "restart_renderer") as restart:
            self.assertEqual(activation.verify_installation(self.layout), self.old)
            probe.assert_called_once_with(self.old, compatibility_verify=True)
            restart.assert_not_called()
            self.assertEqual(self.states(), before)
            external.unlink()
            with self.assertRaisesRegex(ValueError, "missing public command"):
                activation.verify_installation(self.layout)
            self.assertFalse(external.exists())
            external.symlink_to("/bin/true")
            self.assertEqual(self.states(), before)
            activation.private_bytes(self.layout.marker, activation.MARKER_BYTES)
            with self.assertRaisesRegex(ValueError, "Renderer restart obligation pending"):
                activation.verify_installation(self.layout)
            self.assertTrue(self.layout.marker.exists())
            activation.remove_record(self.layout.marker)
            activation.private_bytes(self.layout.journal, b"pending")
            with self.assertRaisesRegex(ValueError, "Interrupted activation pending"):
                activation.verify_installation(self.layout)
            self.assertEqual(self.layout.journal.read_bytes(), b"pending")
            self.assertEqual(self.states(), before)
            restart.assert_not_called()

    def test_first_install_link_failure_compensates_all_changes(self):
        actual = activation.change_link
        def fail(layout, journal, entry, *, reverse=False):
            actual(layout, journal, entry, reverse=reverse)
            if not reverse and entry["key"] == "command:gway-app-observer":
                raise OSError("injected link failure")
        before = self.states()
        with patch.object(activation, "change_link", side_effect=fail):
            with self.assertRaisesRegex(OSError, "injected"):
                activation.activate(self.layout, self.old)
        self.assertEqual(self.states(), before)
        self.assertFalse(self.layout.journal.exists())

    def test_upgrade_post_cutover_failure_restores_original_links(self):
        activation.activate(self.layout, self.old)
        missing = self.bin / "gway-app-observer"
        missing.unlink()
        divergent = self.bin / "gway-lcd-sound"
        divergent.unlink()
        divergent.symlink_to("/not-our-release")
        before = self.states()
        with patch.object(activation, "verify_active", side_effect=ValueError("injected verify failure")):
            with self.assertRaisesRegex(ValueError, "injected verify"):
                activation.activate(self.layout, self.new)
        self.assertEqual(self.states(), before)
        self.assertEqual(self.layout.current.resolve(), self.old)
        self.assertFalse(self.layout.journal.exists())

    def test_interrupted_cutover_journal_blocks_prune_then_recovers(self):
        activation.activate(self.layout, self.old)
        code = ("import os,sys; from pathlib import Path; import release_activation as a; "
                "layout=a.Layout(*map(Path,sys.argv[1:5]),canonical=True); "
                "a.verify_active=lambda *args: os._exit(73); a.activate(layout,Path(sys.argv[5]))")
        env = {**os.environ, "PYTHONPATH": str(SCRIPTS)}
        interrupted = subprocess.run([sys.executable, "-c", code, str(self.home), str(self.prefix),
                                      str(self.bin), str(self.unit), str(self.new)], env=env,
                                     capture_output=True, timeout=10)
        self.assertEqual(interrupted.returncode, 73, interrupted.stderr)
        self.assertTrue(self.layout.journal.is_file())
        self.assertEqual(self.layout.current.resolve(), self.new)
        report = prune.inventory(self.prefix)
        self.assertTrue(any("activation journal" in item for item in report["errors"]))
        self.assertEqual(report["candidates"], [])
        recovered = activation.activate(self.layout, self.new)
        self.assertTrue(recovered["changed"] and recovered["recovered"])
        self.assertEqual(self.layout.current.resolve(), self.new)
        self.assertFalse(self.layout.journal.exists())

    def test_prune_reconciles_after_upgrade_failure_rollback_and_retry(self):
        self.layout = activation.Layout(self.home, self.prefix, self.bin, self.unit,
                                        pre.canonical_paths(self.home)[3], canonical=True)
        activation.activate(self.layout, self.older)
        activation.activate(self.layout, self.old)
        with patch.object(activation, "verify_active", side_effect=ValueError("injected verify failure")):
            with self.assertRaises(ValueError):
                activation.activate(self.layout, self.new)
        self.assertEqual(self.layout.current.resolve(), self.old)
        self.assertEqual(self.layout.previous.resolve(), self.older)
        self.assertTrue(self.new.exists())  # install failure never prunes
        activation.activate(self.layout, self.new)
        self.assertEqual(self.layout.previous.resolve(), self.old)
        activation.activate(self.layout, self.old)  # rollback
        self.assertEqual(self.layout.previous.resolve(), self.new)
        result = prune.execute(self.prefix)
        self.assertEqual(result["deleted"], [self.older.name], result)
        self.assertFalse(activation.activate(self.layout, self.old)["changed"])
        self.assertEqual(prune.execute(self.prefix)["deleted"], [])

    def test_unexpected_change_blocks_compensation_without_overwrite(self):
        activation.activate(self.layout, self.old)
        missing = self.bin / "gway-app-observer"
        missing.unlink()
        with patch.object(activation, "verify_active", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                activation.activate(self.layout, self.new)
        missing.unlink()
        missing.symlink_to("/different-operator-owned-target")
        before = self.states()
        with self.assertRaisesRegex(ValueError, "outside journal"):
            activation.activate(self.layout, self.new)
        self.assertEqual(self.states(), before)
        self.assertTrue(self.layout.journal.exists())

    def test_temporary_link_interruption_is_cleaned_by_recovery(self):
        entries = activation.plan(self.layout, self.old)
        journal = activation.validate_journal(self.layout, {
            "schema": 1, "id": "e" * 32, "layout": self.layout.identity(), "links": entries,
        })
        activation.private_bytes(self.layout.journal, json.dumps(journal).encode())
        first = entries[0]
        path = self.layout.link_paths()[first["key"]]
        temp = activation.temp_link(path, journal["id"])
        temp.symlink_to(first["after"])
        self.assertTrue(activation.recover(self.layout))
        self.assertFalse(temp.is_symlink())
        self.assertFalse(self.layout.current.exists())

    def test_renderer_retry_is_durable_and_same_sha_does_not_restart_twice(self):
        self.renderer()
        (self.home / "restart-failure").touch()
        with self.assertRaises(subprocess.CalledProcessError):
            activation.activate(self.layout, self.old)
        self.assertEqual(self.layout.current.resolve(), self.old)
        self.assertFalse(self.layout.journal.exists())
        self.assertEqual(self.layout.marker.read_bytes(), activation.MARKER_BYTES)
        self.assertEqual(self.restarts(), 1)
        blocked = prune.execute(self.prefix)
        self.assertEqual(blocked["deleted"], [])
        self.assertTrue(any("pending renderer restart" in item for item in blocked["errors"]))
        (self.home / "restart-failure").unlink()
        (self.home / "health-failure").touch()
        with self.assertRaises(subprocess.CalledProcessError):
            activation.activate(self.layout, self.old)
        self.assertTrue(self.layout.marker.exists())
        self.assertEqual(self.restarts(), 2)
        (self.home / "health-failure").unlink()
        self.assertTrue(activation.activate(self.layout, self.old)["renderer_restarted"])
        self.assertFalse(self.layout.marker.exists())
        self.assertEqual(self.restarts(), 3)
        self.assertFalse(activation.activate(self.layout, self.old)["changed"])
        self.assertEqual(self.restarts(), 3)

    def test_user_bus_diagnostics_keep_original_error(self):
        error = subprocess.CalledProcessError(1, ["systemctl", "--user", "show", activation.RENDERER],
                                              stderr=b"Failed to connect to bus")
        with patch.object(sys, "stderr", new_callable=io.StringIO) as stderr:
            self.assertEqual(pre.report_failure("activation", error), 2)
            self.assertIn("DBUS_SESSION_BUS_ADDRESS", stderr.getvalue())
            self.assertIn("Failed to connect to bus", stderr.getvalue())

    def test_layout_profiles_fail_before_mutation_and_never_enable_units(self):
        for profile in ("local-renderer", "publish-mcp", "music-audio"):
            with self.subTest(profile=profile), self.assertRaises(ValueError):
                activation.activate(self.layout, self.old, profile=profile)
        self.assertFalse(self.layout.current.exists())
        with patch.object(activation, "renderer_active", return_value=False):
            activation.activate(self.layout, self.old, profile="sender-only")
        self.renderer()
        with self.assertRaisesRegex(ValueError, "sender-only"):
            activation.activate(self.layout, self.new, profile="sender-only")
        self.assertEqual(self.layout.current.resolve(), self.old)
        (self.home / "state").write_text("inactive")
        result = activation.activate(self.layout, self.new, profile="local-renderer", defer_restart=True)
        self.assertFalse(result["renderer_restart_pending"])
        self.assertEqual(self.restarts(), 0)

    def test_deferred_renderer_survives_interruption_and_retries_until_healthy(self):
        self.renderer()
        result = activation.activate(self.layout, self.old, defer_restart=True)
        self.assertTrue(result["renderer_restart_pending"])
        self.assertFalse(result["renderer_restarted"])
        self.assertFalse(self.layout.journal.exists())
        self.assertEqual(self.restarts(), 0)
        self.assertTrue(self.layout.marker.exists())
        # A lost notification must be recovered on the same SHA.
        retry = activation.activate(self.layout, self.old, defer_restart=True)
        self.assertTrue(retry["changed"] and retry["renderer_restart_pending"])
        with self.assertRaisesRegex(ValueError, "active release changed"):
            activation.finish_renderer(self.layout, self.new)
        self.assertEqual(self.restarts(), 0)
        (self.home / "health-failure").touch()
        with self.assertRaises(subprocess.CalledProcessError):
            activation.finish_renderer(self.layout, self.old)
        self.assertTrue(self.layout.marker.exists())
        (self.home / "health-failure").unlink()
        activation.finish_renderer(self.layout, self.old)
        self.assertFalse(self.layout.marker.exists())
        self.assertFalse(activation.activate(self.layout, self.old, defer_restart=True)["changed"])
        with self.assertRaisesRegex(ValueError, "pending renderer restart"):
            activation.finish_renderer(self.layout, self.old)
        self.assertEqual(self.restarts(), 2)

    def test_handler_rejects_journal_or_missing_unit_and_preserves_marker(self):
        self.renderer()
        activation.activate(self.layout, self.old, defer_restart=True)
        activation.private_bytes(self.layout.journal, b"{}")
        with self.assertRaisesRegex(ValueError, "unfinished activation journal"):
            activation.finish_renderer(self.layout, self.old)
        self.layout.journal.unlink()
        (self.unit / activation.RENDERER).unlink()
        with self.assertRaisesRegex(ValueError, "unit is absent"):
            activation.finish_renderer(self.layout, self.old)
        with self.assertRaisesRegex(ValueError, "sender-only"):
            activation.activate(self.layout, self.old, profile="sender-only")
        self.assertTrue(self.layout.marker.exists())
        self.assertEqual(self.restarts(), 0)

    def test_same_sha_link_repair_does_not_notify_renderer(self):
        self.renderer()
        activation.activate(self.layout, self.old)
        (self.bin / "gway-lcd-route").unlink()
        result = activation.activate(self.layout, self.old, defer_restart=True)
        self.assertTrue(result["changed"])
        self.assertFalse(result["renderer_restart_pending"])
        self.assertEqual(self.restarts(), 1)

    def test_active_renderer_obligation_survives_compensation(self):
        self.renderer()
        activation.activate(self.layout, self.old)
        with patch.object(activation, "verify_active", side_effect=ValueError("broken cutover")):
            with self.assertRaisesRegex(ValueError, "broken cutover"):
                activation.activate(self.layout, self.new)
        self.assertEqual(self.layout.current.resolve(), self.old)
        self.assertTrue(self.layout.marker.is_file())
        self.assertEqual(self.restarts(), 1)
        activation.activate(self.layout, self.new)
        self.assertFalse(self.layout.marker.exists())
        self.assertEqual(self.restarts(), 2)

    def test_pending_marker_cannot_be_suppressed_or_sent_to_absent_unit(self):
        activation.activate(self.layout, self.old)
        activation.private_bytes(self.layout.marker, activation.MARKER_BYTES)
        with self.assertRaisesRegex(ValueError, "cannot suppress"):
            activation.activate(self.layout, self.new, no_restart=True)
        with self.assertRaisesRegex(ValueError, "unit is absent"):
            activation.activate(self.layout, self.new)
        self.assertEqual(self.layout.current.resolve(), self.old)
        self.assertTrue(self.layout.marker.exists())

    def test_default_profiles_share_manual_previous_and_recovery(self):
        man = self.home / ".local/share/man/man1"
        canonical = activation.Layout(self.home, self.prefix, self.bin, self.unit, man, canonical=True)
        compatibility = activation.Layout(self.home, self.prefix, self.bin, self.unit, man)
        activation.activate(canonical, self.old)
        self.assertTrue((man / Path(pre.MANPAGE).name).is_file())
        self.assertFalse(canonical.previous.exists())
        activation.activate(compatibility, self.new, no_restart=True)
        self.assertEqual(canonical.previous.resolve(), self.old)
        with patch.object(activation, "verify_active", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                activation.activate(canonical, self.older)
        self.assertTrue(canonical.journal.exists())
        self.assertEqual(canonical.current.resolve(), self.older)
        self.assertTrue(activation.recover(compatibility))
        self.assertEqual(canonical.current.resolve(), self.new)
        self.assertEqual(canonical.previous.resolve(), self.old)
        activation.activate(compatibility, self.old, no_restart=True)
        self.assertEqual(canonical.current.resolve(), self.old)
        self.assertEqual(canonical.previous.resolve(), self.new)
        self.assertFalse(activation.activate(canonical, self.old)["changed"])
        with patch.object(activation, "verify_active", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                activation.activate(compatibility, self.older, no_restart=True)
        self.assertTrue(activation.recover(canonical))
        self.assertEqual(canonical.current.resolve(), self.old)
        self.assertEqual(canonical.previous.resolve(), self.new)

    def test_upgrade_recovers_previous_canonical_no_manual_journal(self):
        legacy = self.layout
        activation.activate(legacy, self.old)
        with patch.object(activation, "verify_active", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                activation.activate(legacy, self.new)
        self.assertEqual(legacy.current.resolve(), self.new)
        man = self.home / ".local/share/man/man1"
        canonical = activation.Layout(self.home, self.prefix, self.bin, self.unit, man, canonical=True)
        self.assertTrue(activation.recover(canonical))
        self.assertEqual(canonical.current.resolve(), self.old)
        self.assertFalse(canonical.journal.exists())
        activation.activate(canonical, self.new)
        self.assertEqual(canonical.previous.resolve(), self.old)
        self.assertTrue((man / Path(pre.MANPAGE).name).is_file())

    def test_unknown_manual_and_custom_layout_not_overwritten(self):
        man = self.home / ".local/share/man/man1"
        layout = activation.Layout(self.home, self.prefix, self.bin, self.unit, man, canonical=True)
        activation.activate(layout, self.old)
        page = man / Path(pre.MANPAGE).name
        page.unlink()
        page.symlink_to("/unknown-manual")
        with self.assertRaisesRegex(ValueError, "unrecognized manual"):
            activation.activate(layout, self.new)
        self.assertEqual(page.readlink(), Path("/unknown-manual"))
        self.assertEqual(layout.current.resolve(), self.old)
        page.unlink()
        with patch.object(activation, "verify_active", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                activation.activate(layout, self.new)
        custom = activation.Layout(self.home, self.prefix, self.bin, self.unit, self.home / "custom-man")
        with self.assertRaisesRegex(ValueError, "different deployment layout"):
            activation.recover(custom)
        self.assertTrue(layout.journal.exists())
        self.assertTrue(activation.recover(layout))

    def test_compatibility_previous_pointer_rolls_back_with_links(self):
        layout = activation.Layout(self.home, self.prefix, self.bin, self.unit, self.home / "man")
        activation.activate(layout, self.older, no_restart=True)
        activation.activate(layout, self.old, no_restart=True)
        self.assertEqual(layout.previous.resolve(), self.older)
        before = self.states(layout)
        with patch.object(activation, "verify_active", side_effect=ValueError("failed verify")):
            with self.assertRaisesRegex(ValueError, "failed verify"):
                activation.activate(layout, self.new, no_restart=True)
        self.assertEqual(self.states(layout), before)
        self.assertEqual(layout.previous.resolve(), self.older)
        activation.activate(layout, self.new, no_restart=True)
        self.assertEqual(layout.previous.resolve(), self.old)
        self.assertTrue((layout.man / Path(pre.MANPAGE).name).is_file())


if __name__ == "__main__":
    unittest.main()
