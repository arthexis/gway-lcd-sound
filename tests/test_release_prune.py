"""Owner-only pruning of immutable releases, no service or data mutation."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import sys
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/release_prune.py"
spec = importlib.util.spec_from_file_location("owner_prune_test", SCRIPT)
prune = importlib.util.module_from_spec(spec)
with patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]):
    spec.loader.exec_module(prune)


class ReleasePruneTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        env = patch.dict(os.environ, HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.root = self.home / ".local/share" / prune.OWNER
        # Root-managed paths are isolated fixtures; no actual host inspection.
        system = self.home / "system"
        system.mkdir()
        for name, value in {
            "PUBLIC_PLAYER": system / "sound-player",
            "PUBLIC_ALIASES": (system / "sound", system / "sound.sh"),
            "PROMOTER": system / "promoter",
            "COORDINATION": system / "receipt",
            "trusted_root_entry": lambda path: prune.entry(path),
        }.items():
            mock = patch.object(prune, name, value)
            mock.start()
            self.addCleanup(mock.stop)
        self.releases = self.root / "releases"
        self.releases.mkdir(parents=True)
        n = 40 if prune.OWNER == "gway-rfid" else 12
        self.active, self.prev, self.old = ("a"*n, "b"*n, "c"*n)
        for name in (self.active, self.prev, self.old):
            (self.releases / name).mkdir()
            (self.releases / name / "marker").write_text("release")
        (self.root / "current").symlink_to(self.releases / self.active)
        if prune.HAS_PREVIOUS:
            (self.root / "previous").symlink_to(self.releases / self.prev)

    def test_read_only_and_apply_keep_active_and_rollback(self):
        data = self.root / "database.sqlite"
        data.write_text("persistent")
        with patch.object(prune.os, "geteuid", return_value=self.root.stat().st_uid):
            preview = prune.inventory(self.root)
            self.assertEqual(preview["status"], "candidates_ready")
            self.assertIn(self.old, [item["name"] for item in preview["candidates"]])
            self.assertTrue((self.releases / self.old).exists())
            result = prune.execute(self.root)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(set(result["deleted"]), {self.old} if prune.HAS_PREVIOUS else {self.old, self.prev})
        self.assertTrue((self.releases / self.active).exists())
        self.assertTrue((self.releases / self.prev).exists() if prune.HAS_PREVIOUS else True)
        self.assertEqual(data.read_text(), "persistent")

    def test_pointer_switch_prevents_deletion(self):
        with patch.object(prune.os, "geteuid", return_value=self.root.stat().st_uid):
            original = prune.inventory
            calls = 0
            def changed(root):
                nonlocal calls
                calls += 1
                if calls == 2:
                    (self.root / "current").unlink()
                    (self.root / "current").symlink_to(self.releases / self.old)
                return original(root)
            with patch.object(prune, "inventory", side_effect=changed):
                result = prune.execute(self.root)
        self.assertNotIn(self.old, result["deleted"])
        self.assertTrue((self.releases / self.old).exists())

    def test_symlink_release_and_unknown_names_block_apply(self):
        outside = self.home / "elsewhere"
        outside.mkdir()
        (self.releases / ("d" * len(self.old))).symlink_to(outside, target_is_directory=True)
        with patch.object(prune.os, "geteuid", return_value=self.root.stat().st_uid):
            report = prune.execute(self.root)
        self.assertEqual(report["deleted"], [])
        self.assertTrue(outside.exists())
        self.assertTrue((self.releases / self.old).exists())


    def test_interruption_leaves_intent_after_removal(self):
        remove = prune.shutil.rmtree
        def crash(path):
            remove(path)
            os._exit(17)

        pid = os.fork()
        if not pid:
            try:
                crash.avoids_symlink_attacks = remove.avoids_symlink_attacks
                with patch.object(prune.shutil, "rmtree", crash):
                    prune.execute(self.root)
            finally:
                os._exit(2)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 17)
        self.assertFalse((self.releases / self.old).exists())
        marker = self.root / prune.PRUNE_PENDING
        before = marker.read_bytes()
        self.assertEqual(json.loads(before)["candidate"]["name"], self.old)
        self.assertEqual(marker.stat().st_mode & 0o777, 0o600)
        self.assertEqual(prune.inventory(self.root)["status"], "blocked")
        self.assertEqual(prune.execute(self.root)["status"], "blocked")
        self.assertEqual(marker.read_bytes(), before)

    def test_direct_writer_excludes_reader_and_refuses_false_success(self):
        def unchanged(path):
            with self.assertRaises(prune.LockBusy), sys.modules["deployment_lock"].observation_lock(self.home):
                self.fail("reader entered during deletion")
            self.assertTrue((self.root / prune.PRUNE_PENDING).exists())
        unchanged.avoids_symlink_attacks = True
        with patch.object(prune.shutil, "rmtree", unchanged):
            result = prune.execute(self.root)
        self.assertEqual(result["deleted"], [])
        self.assertTrue(result["errors"])
        self.assertTrue((self.root / prune.PRUNE_PENDING).exists())
        self.assertTrue((self.releases / self.old).exists())

    def test_interrupted_partial_tree_is_never_retried(self):
        def partial(path):
            (path / "marker").unlink()
            raise OSError("interrupted")
        partial.avoids_symlink_attacks = True
        with patch.object(prune.shutil, "rmtree", partial):
            self.assertEqual(prune.execute(self.root)["status"], "partial")
        self.assertEqual(prune.execute(self.root)["status"], "blocked")
        self.assertTrue((self.releases / self.old).is_dir())

    def pin(self, name):
        source = self.releases / name / "scripts/gway/sound.sh"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("#!/bin/sh\nexit 0\n")
        source.chmod(0o755)
        prune.PUBLIC_PLAYER.symlink_to(source)
        for path in prune.PUBLIC_ALIASES:
            path.symlink_to(prune.PUBLIC_PLAYER)
        return source

    def attest(self):
        helper = prune.PROTOCOL + b"\n"
        prune.PROMOTER.write_bytes(helper)
        prune.COORDINATION.write_text(json.dumps(
            {"schema": 1, "helper_sha256": hashlib.sha256(helper).hexdigest()}))

    def test_independent_pin_is_preserved_across_upgrades_and_rollback(self):
        pinned = self.pin(self.old)
        other = self.releases / ("d" * 12)
        other.mkdir()
        self.attest()
        report = prune.inventory(self.root)
        self.assertEqual(report["status"], "candidates_ready", report)
        self.assertIn("public-sound", next(item["reasons"] for item in report["protected"]
                                           if item["name"] == self.old))
        result = prune.execute(self.root)
        self.assertEqual(result["deleted"], [other.name], result)
        self.assertTrue(pinned.exists())
        self.assertEqual(prune.execute(self.root)["deleted"], [])

    def test_legacy_helper_blocks_even_before_pin_exists_and_receipt_must_match(self):
        prune.PROMOTER.write_text("# legacy helper")
        self.assertEqual(prune.execute(self.root)["deleted"], [])
        self.attest()
        prune.PROMOTER.write_bytes(prune.PROMOTER.read_bytes() + b"# changed")
        self.assertEqual(prune.execute(self.root)["deleted"], [])
        self.assertTrue((self.releases / self.old).exists())

    def test_unattested_pin_and_dangling_pin_block(self):
        source = self.pin(self.old)
        self.assertEqual(prune.execute(self.root)["deleted"], [])
        self.attest()
        source.unlink()
        self.assertEqual(prune.execute(self.root)["deleted"], [])

    def test_mixed_legacy_pointers_and_prefix_alias_not_removed(self):
        historical = self.releases / (self.active + "d" * 28)
        historical.mkdir()
        (self.root / "current").unlink()
        (self.root / "current").symlink_to(historical)
        result = prune.execute(self.root)
        self.assertEqual(result["deleted"], [self.old], result)
        self.assertTrue(historical.exists())
        self.assertTrue((self.releases / self.active).exists())

    def test_pending_restart_or_missing_previous_refuses_deletion(self):
        marker = self.root / "renderer-restart.pending"
        marker.touch()
        self.assertEqual(prune.execute(self.root)["deleted"], [])
        marker.unlink()
        (self.root / "previous").unlink()
        self.assertEqual(prune.execute(self.root)["deleted"], [])
        self.assertTrue((self.releases / self.old).exists())

    def test_pointer_chain_and_duplicate_pointer_are_ambiguous(self):
        (self.root / "previous").unlink()
        (self.root / "previous").symlink_to(self.root / "current")
        self.assertEqual(prune.execute(self.root)["deleted"], [])
        (self.root / "previous").unlink()
        (self.root / "previous").symlink_to(self.releases / self.active)
        self.assertEqual(prune.execute(self.root)["deleted"], [])

    def test_preserved_owner_public_link_pins_old_release(self):
        source = self.releases / self.old / "marker"
        alias = self.home / ".local/bin/sound"
        alias.parent.mkdir(parents=True)
        alias.symlink_to(source)
        report = prune.execute(self.root)
        self.assertEqual(report["status"], "completed", report)
        self.assertEqual(report["deleted"], [])
        self.assertTrue(alias.exists())

    def test_unknown_staging_directory_blocks_apply_without_removal(self):
        stage = self.releases / ".staging-interrupted"
        stage.mkdir()
        self.assertEqual(prune.execute(self.root)["deleted"], [])
        self.assertTrue(stage.exists())


if __name__ == "__main__":
    unittest.main()
