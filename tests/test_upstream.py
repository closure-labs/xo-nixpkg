# SPDX-License-Identifier: Apache-2.0
"""Run recipes in disposable fixture trees. Only Nix and the network are mocked."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("prepare", ROOT / ".github/upstream/prepare.py")
prepare = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(prepare)
PERMISSIONS = "fs.R_OK" in (ROOT / "nix/compile-workspaces.nix").read_text()
FUSE = (ROOT / prepare.LEAF).exists()
FLAGS = "fs.constants.R_OK | fs.constants.W_OK"
HEAD = "f" * 64


def manifest(selector):
    return json.dumps({"dependencies": {"fuse-native": selector}})


class Worker(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        old = Path.cwd()
        self.addCleanup(os.chdir, old)
        os.chdir(tmp.name)
        for path in ["nix", "docs", ".github/upstream"]:
            shutil.copytree(ROOT / path, path)
        Path("tests").mkdir()
        for path in ["tests/test_fuse_compat.py", "default.nix", "flake.nix", "flake.lock"]:
            shutil.copy(ROOT / path, path)
        self.build = self.enterContext(patch.object(prepare, "build"))
        self.contents = self.enterContext(patch.object(prepare, "contents"))
        self.head = self.enterContext(patch.object(prepare, "libvhdi_head", return_value=HEAD))

    def test_retired_workarounds_are_noops(self):
        if prepare.LEAF.exists():
            shutil.rmtree(prepare.LEAF)
        Path("nix/compile-workspaces.nix").write_text("")
        prepare.permissions()
        prepare.fuse()
        self.contents.assert_not_called()
        self.build.assert_not_called()

    def test_hold_is_observational(self):
        record = {"id": "xo-node", "evidence": [
            {"ref": "node:lts", "status": "VERSION", "value": "v26.1.2"}]}
        with patch.dict(os.environ, WATCH_RECORD=json.dumps(record)), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            prepare.observe()
        self.assertIn("v26.1.2", out.getvalue())
        self.build.assert_not_called()

    @unittest.skipUnless(PERMISSIONS, "Permission workaround retired")
    def test_mixed_channels_keep_workaround(self):
        self.contents.side_effect = [FLAGS, "fs.R_OK | fs.W_OK", FLAGS]
        prepare.permissions()
        self.assertIn("fs.R_OK", Path("nix/compile-workspaces.nix").read_text())
        self.build.assert_not_called()

    @unittest.skipUnless(PERMISSIONS, "Permission workaround retired")
    def test_pin_mismatch_fails_before_edit(self):
        lock = json.loads(prepare.LOCK.read_text())
        prepare.locked(lock, "xo-latest")["locked"]["rev"] = "0" * 40
        prepare.LOCK.write_text(json.dumps(lock))
        with self.assertRaises(ValueError):
            prepare.permissions()
        self.contents.assert_not_called()
        self.build.assert_not_called()

    @unittest.skipUnless(PERMISSIONS, "Permission workaround retired")
    def test_remove_only_after_all_channels(self):
        self.contents.return_value = FLAGS
        prepare.permissions()
        self.assertNotIn("fs.R_OK", Path("nix/compile-workspaces.nix").read_text())
        self.assertEqual(self.contents.call_count, 3)
        self.build.assert_called_once_with(*(prepare.CHECKS + "xo-" + c for c in prepare.CHANNELS))

    @unittest.skipUnless(FUSE, "Private FUSE package retired")
    def test_fork_and_legacy_selector_ineligible(self):
        for selector in ["github:some/fork", "^2.2.6"]:
            self.contents.side_effect = [manifest("^3.0.1"), manifest(selector), manifest("^3.0.1")]
            prepare.fuse()
        self.assertTrue(prepare.LEAF.exists())
        self.build.assert_not_called()

    @unittest.skipUnless(FUSE, "Private FUSE package retired")
    def test_private_leaf_drift_blocks_deletion(self):
        self.contents.return_value = manifest("^3.0.1")
        (prepare.LEAF / "README.md").write_text("unreviewed")
        with self.assertRaises(ValueError):
            prepare.fuse()
        self.build.assert_not_called()

    @unittest.skipUnless(FUSE, "Private FUSE package retired")
    def test_fuse_candidate_and_rollback(self):
        self.contents.return_value = manifest("^3.0.1")
        self.build.side_effect = subprocess.CalledProcessError(1, "nix")
        with self.assertRaises(subprocess.CalledProcessError):
            prepare.fuse()
        self.assertTrue(prepare.LEAF.exists())
        self.assertEqual(Path("default.nix").read_text(), (ROOT / "default.nix").read_text())
        self.build.side_effect = None
        prepare.fuse()
        self.assertFalse(prepare.LEAF.exists())
        self.assertNotIn("fuse2", Path("default.nix").read_text())
        self.assertIn(prepare.CHECKS + "xo-server-service", self.build.call_args.args)
        self.assertIn(prepare.CHECKS + "automation-fixtures", self.build.call_args.args)

    def test_same_archive_version_noop(self):
        self.contents.return_value = '  version = "20260901";'
        prepare.libvhdi()
        self.build.assert_not_called()

    def relock(self, *command, drift=False):
        self.assertEqual(command, ("nix", "flake", "lock"))
        lock = json.loads(prepare.LOCK.read_text())
        node = prepare.locked(lock, "libvhdi-nixpkg")
        node["original"]["url"] = node["locked"]["url"] = prepare.ARCHIVES + HEAD + ".tar.gz"
        node["locked"]["narHash"] = "sha256-" + "a" * 43 + "="
        if drift:
            prepare.locked(lock, "nixpkgs")["locked"]["rev"] = "a" * 40
        prepare.LOCK.write_text(json.dumps(lock))

    def test_archive_requires_both_regressions(self):
        self.contents.side_effect = ['  version = "20260901";', '  version = "20270101";']
        with patch.object(prepare, "run", self.relock):
            prepare.libvhdi()
        self.assertIn(HEAD, prepare.FLAKE.read_text())
        self.build.assert_called_once_with(
            prepare.CHECKS + "libvhdi", prepare.PACKAGES + "libvhdi.tests.fixed-vhd",
            prepare.PACKAGES + "libvhdi.tests.vhdx-boundary")

    def test_lock_drift_rolls_back(self):
        self.contents.side_effect = ['  version = "20260901";', '  version = "20270101";']
        with patch.object(prepare, "run", lambda *cmd: self.relock(*cmd, drift=True)), \
                self.assertRaises(ValueError):
            prepare.libvhdi()
        for path in (prepare.FLAKE, prepare.LOCK):
            self.assertEqual(path.read_bytes(), (ROOT / path).read_bytes())
        self.build.assert_not_called()


if __name__ == "__main__":
    unittest.main()
