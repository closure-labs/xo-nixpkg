# SPDX-License-Identifier: Apache-2.0
"""Offline fixtures for the protected Node.js LTS update workflow."""
from datetime import date
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("node_lts", ROOT / "ci/update-node-lts.py")
lts = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(lts)
CURRENT = {"major": 26, "codename": "Lithium"}
INDEX = [
    {"version": "v28.0.0", "lts": False},
    {"version": "v27.9.0", "lts": "Example"},
    {"version": "v27.12.0-rc.1", "lts": "Example"},
    {"version": "v27.10.0", "lts": "Example"},
    {"version": "v26.16.0", "lts": "Lithium"},
    {"version": "v27.8.0", "lts": False},
    {"version": "v24.28.0", "lts": "Krypton"},
]
WORKFLOW = yaml.load((ROOT / ".github/workflows/update-node-lts.yml").read_text(), Loader=yaml.BaseLoader)
STEPS = WORKFLOW["jobs"]["update"]["steps"]
BY_ID = {step["id"]: step for step in STEPS if "id" in step}


class NodeLts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pin = Path(tmp.name) / "node-lts.json"
        self.before = json.dumps(CURRENT, indent=2) + "\n"
        self.pin.write_text(self.before)
        for name, value in (("PIN", self.pin), ("report", lambda _: None)):
            change = patch.object(lts, name, value)
            change.start()
            self.addCleanup(change.stop)

    def test_numeric_latest_including_odd_major_and_no_writes_during_discovery(self):
        line, versions, latest = lts.latest_lts(INDEX)
        self.assertEqual(latest, "27.10.0")
        self.assertEqual(versions, {"27.9.0", "27.10.0"})
        self.assertEqual(line, {"major": 27, "codename": "Example"})
        self.assertEqual(lts.update(INDEX), line)
        self.assertEqual(self.pin.read_text(), self.before)

    def test_no_downgrade_or_patch_pr(self):
        with patch.object(lts, "locked_versions") as evaluate:
            for index in (INDEX[-1:], INDEX[4:]):
                self.assertEqual(lts.update(index, prepare=True), {})
            evaluate.assert_not_called()
        self.assertEqual(self.pin.read_text(), self.before)

    def test_krypton_hold_applies_to_discovery_and_preparation_through_eol(self):
        pin = {"major": 24, "codename": "Krypton", "holdThrough": "2028-04-30"}
        before = json.dumps(pin, indent=2) + "\n"
        self.pin.write_text(before)
        with patch.object(lts, "locked_versions", return_value=["27.9.0"] * 2) as evaluate:
            for day in (date(2026, 12, 25), date(2028, 4, 30)):
                for index in (INDEX[-1:], INDEX[4:], INDEX):
                    for prepare in (False, True):
                        self.assertEqual(lts.update(index, prepare, today=day), {})
            self.assertEqual(self.pin.read_text(), before)
            next_day = date(2028, 5, 1)
            candidate = {"major": 27, "codename": "Example"}
            self.assertEqual(lts.update(INDEX, today=next_day), candidate)
            evaluate.assert_not_called()
            self.assertEqual(lts.update(INDEX, prepare=True, today=next_day), {"version": "27.9.0"})
            evaluate.assert_called_once_with(27)
            self.assertEqual(json.loads(self.pin.read_text()), candidate)

    def test_invalid_hold_cannot_publish(self):
        before = json.dumps(dict(CURRENT, holdThrough="2028-04-31"))
        self.pin.write_text(before)
        with patch.object(lts, "locked_versions") as evaluate, self.assertRaises(ValueError):
            lts.update(INDEX, prepare=True)
        evaluate.assert_not_called()
        self.assertEqual(self.pin.read_text(), before)

    def test_invalid_or_ambiguous_index_cannot_write_the_pin(self):
        for index in ([], INDEX[:1], INDEX + INDEX[1:2],
                      INDEX + [{"version": "v27.11.0", "lts": "Other"}],
                      [{"version": "v27.1.0", "lts": "Bad\noutput=unsafe"}],
                      [{"version": "v27.1.0", "lts": True}],
                      [{"version": "v27.1.0;bad", "lts": "Bad"}]):
            with self.subTest(index=index), self.assertRaises(ValueError):
                lts.update(index, prepare=True)
        self.assertEqual(self.pin.read_text(), self.before)

    def test_wait_for_matching_published_lts_packages(self):
        for pair in ([None, None], ["27.9.0", None], ["27.8.0"] * 2,
                     ["27.10.0", "27.9.0"], ["27.12.0-rc.1"] * 2):
            with self.subTest(pair=pair), patch.object(lts, "locked_versions", return_value=pair):
                self.assertEqual(lts.update(INDEX, prepare=True), {})
                self.assertEqual(self.pin.read_text(), self.before)

    def test_can_update_to_an_earlier_lts_patch_available_in_the_lock(self):
        with patch.object(lts, "locked_versions", return_value=["27.9.0"] * 2) as evaluate:
            self.assertEqual(lts.update(INDEX, prepare=True), {"version": "27.9.0"})
            self.assertEqual(lts.update(INDEX, prepare=True), {})
            evaluate.assert_called_once_with(27)
        self.assertEqual(json.loads(self.pin.read_text()), {"major": 27, "codename": "Example"})

    def test_existing_pr_or_failed_lookup_does_not_trigger_publication(self):
        script = BY_ID["proposal"]["run"]
        output = self.pin.parent / "output"
        for stub, result, success in (("echo 123", "", True), ("echo none", "needed=true", True),
                                      ("return 1", "", False)):
            output.write_text("")
            run = subprocess.run([shutil.which("bash"), "-ec", "gh() { " + stub + "; }\n" + script],
                                 env={"GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": "/dev/null",
                                      "GITHUB_REPOSITORY": "closure-labs/xo-nixpkg",
                                      "GITHUB_REPOSITORY_OWNER": "closure-labs", "MAJOR": "27"})
            self.assertEqual(run.returncode == 0, success)
            self.assertEqual(output.read_text().strip(), result)

    def test_writer_is_scoped_and_only_used_after_runtime_checks(self):
        self.assertEqual(set(WORKFLOW["on"]), {"workflow_dispatch", "schedule"})
        self.assertEqual(WORKFLOW["permissions"], {"contents": "read", "pull-requests": "read"})
        self.assertEqual(WORKFLOW["concurrency"]["cancel-in-progress"], "false")
        self.assertIn("state=all", BY_ID["proposal"]["run"])
        self.assertIn("base=main", BY_ID["proposal"]["run"])
        writer = BY_ID["writer"]
        self.assertEqual(writer["if"], "steps.candidate.outputs.version != ''")
        self.assertEqual(writer["with"]["repositories"], "xo-nixpkg")
        self.assertEqual({key: val for key, val in writer["with"].items() if key.startswith("permission-")},
                         {"permission-contents": "write", "permission-pull-requests": "write"})
        self.assertIn("process.release.lts", STEPS[STEPS.index(writer)-1]["run"])
        for step in STEPS[:STEPS.index(writer)]:
            self.assertNotIn("DECIDER_KEY", str(step))
            self.assertNotIn("steps.writer.outputs.token", str(step))
        publish, = STEPS[STEPS.index(writer)+1:]
        self.assertEqual(publish["env"]["GH_TOKEN"], "${{ steps.writer.outputs.token }}")
        self.assertEqual(publish["run"], '"$PUBLISHER_TOOL/bin/xo-nixpkg-open-update-pr" nix/sources/node-lts.json')
