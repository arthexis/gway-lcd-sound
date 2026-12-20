"""Offline preflight and immutable release behavior using real Git repositories."""
from __future__ import annotations

import importlib.util
import json
import os
import runpy
import sys
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/release_preflight.py"
spec = importlib.util.spec_from_file_location("lcd_release_preflight", SCRIPT)
pre = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pre)


class OwnershipTests(unittest.TestCase):
    def test_every_tracked_template_is_classified(self):
        root = SCRIPT.parent.parent
        tracked = set(subprocess.check_output(
            ["git", "-C", str(root), "ls-files", "config/", "scripts/deploy/systemd/"],
            text=True,
        ).splitlines())
        self.assertEqual(tracked, set(pre.REFERENCE_TEMPLATES) | {pre.OBSERVER})
        self.assertEqual(set(pre.LOCAL_RELEASE_ASSETS), {pre.OBSERVER, pre.MANPAGE})
        for name in pre.REFERENCE_TEMPLATES:
            self.assertFalse(pre.local_release_member(name), name)
        self.assertEqual(pre.RENDERER_UNIT, "lcd-lockfile.service")

    def test_read_only_source_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "HOME": tmp}
            output = subprocess.check_output(
                [sys.executable, str(SCRIPT), "ownership"], env=env, text=True,
            )
            self.assertEqual(list(Path(tmp).iterdir()), [])
        policy = json.loads(output)
        self.assertEqual(policy, pre.ownership())
        self.assertFalse(policy["mcp_release"]["unit_installation"])
        self.assertEqual(policy["local_release"]["managed_unit"]["policy"], "link-shadow-only")
        self.assertEqual(policy["external"]["system_sound_promotion"]["owner"], "arthexis/gway-remote")
        self.assertEqual(policy["external"]["system_lcd"]["owner"], "external/unverified")


@unittest.skipIf(os.geteuid() == 0, "requires non-root owner")
class PreflightTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        patcher = patch.dict(os.environ, {"HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.source = self.home / "checkout"
        self.source.mkdir()
        self.prefix = self.home / ".local/share/gway-lcd-sound"
        self.bin = self.home / ".local/bin"
        self.unit = self.home / ".config/systemd/user"
        self.releases = self.prefix / "releases"
        self.git("init", "-q")
        for name in pre.EXECUTABLES:
            self.write(name, "#!/bin/sh\nexit 0\n", 0o755)
        for name in ("lcd_engine/hardware/discovery.py", "lcd_engine/system_info/collectors.py",
                     "sound_engine/events.py", "event_engine/app_observer.py",
                     "event_engine/observer_lock.py", "event_engine/notification_journal.py"):
            self.write(pre.GWAY + name, "# fixture\n")
        self.write(pre.GWAY + "lcd-sound-mcp", "#!/bin/sh\nexit 0\n", 0o755)
        self.write(pre.GWAY + "lcd_sound_mcp.py", "# provider fixture\n")
        self.write(pre.MARKER, "marker")
        self.write(pre.OBSERVER, "ExecStart=observer --notification-mode shadow\n")
        self.write(pre.MANPAGE, "man page")
        self.write(".gitignore", "__pycache__/\n*.pyc\n")
        self.revision = self.commit("fixture")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.source), *args], text=True).strip()

    def commit(self, message):
        self.git("add", "-A")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def write(self, name, contents, mode=0o644):
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
        path.chmod(mode)
        return path

    def paths(self):
        return pre.paths(self.home, self.prefix, self.bin, self.unit, canonical=True)

    def test_shared_plan_derives_identity_and_is_read_only(self):
        man = self.home / ".local/share/man/man1"
        actual = pre.inspect_local(self.home, self.prefix, self.bin, self.unit, man,
                                   canonical=True, source=self.source, expected_source=self.source)
        expected = {"revision": self.revision, "short": self.revision[:12],
                    "release": str(self.releases / self.revision[:12]),
                    "releases": str(self.releases), "current": str(self.prefix / "current")}
        self.assertEqual(actual, expected)
        proc = subprocess.run([sys.executable, str(SCRIPT), "inspect", "--home", str(self.home),
                               "--prefix", str(self.prefix), "--bin-dir", str(self.bin),
                               "--unit-dir", str(self.unit), "--man-dir", str(man),
                               "--canonical", "--source", str(self.source)],
                              text=True, capture_output=True, check=True)
        self.assertEqual(json.loads(proc.stdout), expected)
        self.assertFalse(self.prefix.exists())
        self.assertFalse(man.exists())
        self.assertTrue(pre.LOCAL_NAME.fullmatch(actual["short"]))
        with self.assertRaisesRegex(ValueError, "full Git commit"):
            pre.local_target(self.releases, actual["short"])

    def test_shared_plan_refuses_corrupt_existing_release_before_recovery(self):
        self.assertTrue(pre.prepare(self.source, self.revision, self.releases))
        target = pre.local_target(self.releases, self.revision)
        (target / pre.MANPAGE).write_text("tampered")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            pre.inspect_local(self.home, self.prefix, self.bin, self.unit,
                              canonical=True, source=self.source)
        self.assertFalse((self.prefix / "current").exists())

    def test_clean_exact_release_no_bytecode_unchanged_then_detect_tamper(self):
        self.write(pre.GWAY + "__pycache__/ignored.pyc", "ignored")
        self.assertEqual(self.paths(), self.releases)
        self.assertTrue(pre.prepare(self.source, self.revision, self.releases))
        target = self.releases / self.revision[:12]
        self.assertFalse(list(target.rglob("*.pyc")))
        self.assertEqual((target / pre.MANPAGE).read_text(), "man page")
        self.assertFalse(pre.prepare(self.source, self.revision, self.releases))
        # Existing runtime pycache doesn't imply committed payload drift.
        cache = target / pre.GWAY / "__pycache__"
        cache.mkdir()
        (cache / "old.pyc").write_bytes(b"cache")
        self.assertFalse(pre.prepare(self.source, self.revision, self.releases))
        (target / pre.GWAY / "lcd_engine/hardware/discovery.py").write_text("# tampered")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            pre.prepare(self.source, self.revision, self.releases)

    def test_optional_templates_never_enter_local_or_mcp_release(self):
        for name in pre.REFERENCE_TEMPLATES:
            self.write(name, "# explicitly operator-managed template")
        # Even a newly added unclassified unit is not implicitly installed.
        self.write("scripts/deploy/systemd/user/not-authorized.service", "[Service]\n")
        revision = self.commit("optional host templates")
        self.assertTrue(pre.prepare(self.source, revision, self.releases))
        local = self.releases / revision[:12]
        self.assertEqual(
            sorted(p.relative_to(local).as_posix() for p in local.rglob("*")
                   if p.is_file() and not p.relative_to(local).as_posix().startswith(pre.GWAY)),
            sorted(pre.LOCAL_RELEASE_ASSETS),
        )
        mcp = runpy.run_path(str(SCRIPT.parent / "deploy/install-mcp-release.py"))
        releases = self.prefix / "mcp-releases"
        self.assertTrue(mcp["install"](self.source, releases, revision))
        provider = releases / revision
        self.assertEqual(
            [p.relative_to(provider).as_posix() for p in provider.rglob("*")
             if p.is_file() and not p.relative_to(provider).as_posix().startswith(pre.GWAY)],
            [".mcp-release-digest"],
        )

    def test_candidate_and_explicit_compatibility_import_contract(self):
        target = self.source
        # The three historical verify-only imports are not a new rollback gate.
        pre.probe(target)
        with self.assertRaises(subprocess.CalledProcessError):
            pre.probe(target, compatibility_verify=True)
        for module in pre.COMPATIBILITY_VERIFY_IMPORTS:
            self.write(pre.GWAY + module.replace(".", "/") + ".py", "# verify fixture")
        pre.probe(target, compatibility_verify=True)
        broken = self.write(pre.GWAY + "sound_music.py", "not valid python !!!")
        pre.probe(target)
        with self.assertRaises(subprocess.CalledProcessError):
            pre.probe(target, compatibility_verify=True)
        self.assertTrue(broken.is_file())
        self.assertFalse(list(target.rglob("*.pyc")))

    def test_installed_help_uses_same_commands_and_isolated_environment(self):
        self.bin.mkdir(parents=True)
        log = self.home / "probes"
        for name in pre.PROBES:
            path = self.bin / name
            path.write_text("#!/bin/sh\n"
                            'test "$1" = --help && test "$GWAY_LCD_SOUND_FORCE_LOCAL" = 1 && '
                            'test -z "${PYTHONPATH+x}" && test -n "$PYTHONPYCACHEPREFIX" || exit 8\n'
                            'printf "%s\\n" "${0##*/}" >> "$PROBE_LOG"\n')
            path.chmod(0o755)
        with patch.dict(os.environ, {"PYTHONPATH": "/untrusted", "PROBE_LOG": str(log)}):
            pre.probe_installed(self.bin)
        self.assertEqual(log.read_text().splitlines(), list(pre.PROBES))

    def test_dirty_checkout_nonroot_subtree_and_committed_symlink_refused(self):
        self.write(pre.GWAY + "new.py", "dirty")
        with self.assertRaisesRegex(ValueError, "dirty checkout"):
            pre.checkout(self.source)
        with self.assertRaisesRegex(ValueError, "checkout root"):
            pre.checkout(self.source / "scripts")
        (self.source / pre.GWAY / "new.py").unlink()
        link = self.source / pre.GWAY / "bad.py"
        link.symlink_to("/etc/passwd")
        revision = self.commit("unsafe symlink")
        with self.assertRaisesRegex(ValueError, "unsafe archive entry"):
            pre.prepare(self.source, revision, self.releases)
        self.assertFalse(self.releases.exists())

    def test_invalid_candidate_never_published(self):
        self.write(pre.GWAY + "lcd_engine/hardware/discovery.py", "not valid python !!!")
        revision = self.commit("broken")
        with self.assertRaises(subprocess.CalledProcessError):
            pre.prepare(self.source, revision, self.releases)
        self.assertFalse((self.releases / revision[:12]).exists())
        self.assertFalse(list(self.releases.glob(".staging.*")))

    def test_paths_refuse_symlink_directories_and_unsafe_pointers(self):
        outside = self.home / "elsewhere"
        outside.mkdir()
        (self.home / ".local").symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "unsafe owner directory"):
            self.paths()
        self.assertEqual(list(outside.iterdir()), [])
        (self.home / ".local").unlink()
        self.releases.mkdir(parents=True)
        (self.prefix / "current").symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "must point to a release"):
            self.paths()
        (self.prefix / "current").unlink()
        (self.prefix / "current").symlink_to(self.releases / ("a" * 12))
        with self.assertRaisesRegex(ValueError, "dangling"):
            self.paths()

    def test_reserved_conflict_and_public_external_preservation(self):
        self.bin.mkdir(parents=True)
        external = self.bin / "sound"
        external.write_text("#!/bin/sh\nexit 0\n")
        external.chmod(0o755)
        self.paths()
        reserved = self.bin / "gway-lcd-sound"
        reserved.write_text("unmanaged")
        with self.assertRaisesRegex(ValueError, "unmanaged file"):
            self.paths()
        self.assertEqual(reserved.read_text(), "unmanaged")
        self.assertEqual(external.read_text(), "#!/bin/sh\nexit 0\n")
        reserved.unlink()
        external.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "not executable"):
            self.paths()

    def test_publication_verifies_committed_digest_and_rejects_other_registry(self):
        # Use the real MCP staging helper with an isolated owner directory.
        mcp = runpy.run_path(str(SCRIPT.parent / "deploy/install-mcp-release.py"))
        releases = self.prefix / "mcp-releases"
        self.assertTrue(mcp["install"](self.source, releases, self.revision))
        # publication_release imports the shared lock helper by its real script path.
        with patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]):
            registry = self.home / "mcp-registry-test"
            pre.manifest_destination(registry, registry / "lcd_sound.json", releases, self.revision,
                                     test_registry=True)
            with self.assertRaisesRegex(ValueError, "unexpected MCP registry"):
                pre.manifest_destination(self.home / "other", self.home / "other/lcd_sound.json",
                                         releases, self.revision, test_registry=True)
            (releases / self.revision / pre.GWAY / "lcd_sound_mcp.py").write_text("# tampered")
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                pre.publication_release(releases, self.revision)

    def test_canonical_destination_overrides_refused(self):
        with self.assertRaisesRegex(ValueError, "cannot be overridden"):
            pre.paths(self.home, self.home / "other", self.bin, self.unit, canonical=True)
        self.assertFalse((self.home / "other").exists())


if __name__ == "__main__":
    unittest.main()
