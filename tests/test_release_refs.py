# SPDX-License-Identifier: Apache-2.0
"""Exercise release ref promotion against a local bare Git remote."""

import base64
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = 'closure-labs/xo-nixpkg'
UPSTREAM = 'vatesfr/xen-orchestra'
REMOTE_URL = f'https://github.com/{REPOSITORY}.git'
PINS_PATH = 'nix/sources/xen-orchestra.json'
LATEST_TAG = 'refs/tags/latest'
STABLE_TAG = 'refs/tags/stable'
XO_610_BRANCH = 'refs/heads/xo-6.10'
XO_611_BRANCH = 'refs/heads/xo-6.11'

spec = importlib.util.spec_from_file_location('publication_controller', ROOT / 'ci/publication-controller.py')
controller = importlib.util.module_from_spec(spec)
spec.loader.exec_module(controller)


def git(directory, *args):
    return subprocess.run(['git', '-C', str(directory), *args], check=True, text=True, capture_output=True).stdout


class ReleaseRefs(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name) / 'work'
        self.remote = Path(temporary.name) / 'origin.git'
        git(temporary.name, 'init', '--object-format=sha1', '--initial-branch=main', str(self.work))
        git(temporary.name, 'init', '--bare', '--object-format=sha1', '--initial-branch=main', str(self.remote))
        git(self.work, 'config', 'commit.gpgsign', 'false')
        git(self.work, 'config', 'user.name', 'Release Ref Fixture')
        git(self.work, 'config', 'user.email', 'release-ref@example.invalid')
        git(self.work, 'remote', 'add', 'origin', str(self.remote))
        self.pins = self.work / PINS_PATH
        self.pins.parent.mkdir(parents=True)
        self.pushes = 0
        self.before_push = None
        self.compare_status = 'ahead'
        self.compare_merge_base = None
        self.comparisons = []
        self.live_minimum = None
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.work)
        for target, fake in (('release_git', self.remote_git), ('api', self.remote_api), ('run', lambda *args: None)):
            replacement = patch.object(controller, target, side_effect=fake)
            replacement.start()
            self.addCleanup(replacement.stop)

    def release(self, version, upstream_rev, stable=None):
        latest = {'version': version, 'rev': upstream_rev}
        self.pins.write_text(json.dumps({
            'schemaVersion': 2,
            'owner': 'vatesfr',
            'repo': 'xen-orchestra',
            'minimumSecureVersion': '6.10.2',
            'excludedStableVersions': ['6.8'],
            'channels': {
                'latest': latest,
                'stable': stable or {**latest, 'fallbackToLatest': True},
            },
        }))
        git(self.work, 'add', str(self.pins))
        git(self.work, 'commit', '--allow-empty', '-m', 'Release ' + version)
        git(self.work, 'push', 'origin', 'main')
        return git(self.work, 'rev-parse', 'HEAD').strip()

    def remote_api(self, repository, endpoint, **kwargs):
        if repository == REPOSITORY:
            self.assertEqual(endpoint, f'contents/{PINS_PATH}?ref=main')
            pinned = json.loads(git(self.work, 'show', 'HEAD:' + PINS_PATH))
            if self.live_minimum is not None:
                pinned['minimumSecureVersion'] = self.live_minimum
            return {
                'type': 'file',
                'path': PINS_PATH,
                'encoding': 'base64',
                'content': base64.encodebytes(json.dumps(pinned).encode()).decode(),
            }
        self.assertEqual(repository, UPSTREAM)
        self.assertTrue(endpoint.startswith('compare/'), endpoint)
        base, branch = endpoint.removeprefix('compare/').partition('?')[0].split('...', 1)
        self.assertRegex(base, r'^[0-9a-f]{40}$')
        self.assertRegex(branch, r'release-[0-9]+\.[0-9]+$')
        self.comparisons.append((base, branch))
        return {
            'status': self.compare_status,
            'base_commit': {'sha': base},
            'merge_base_commit': {'sha': self.compare_merge_base or base},
        }

    def remote_git(self, repository, *args):
        self.assertEqual(repository, REPOSITORY)
        self.assertIn(REMOTE_URL, args)
        if args[0] == 'push':
            self.pushes += 1
            self.assertIn('--atomic', args)
            if self.before_push is not None:
                self.before_push()
        local_args = [str(self.remote) if arg == REMOTE_URL else arg for arg in args]
        try:
            return git(self.work, *local_args)
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(f'Fixture Git {args[0]} failed') from exc

    def refs(self):
        refs = git(self.remote, 'for-each-ref', '--format=%(refname) %(objectname)').splitlines()
        return dict(ref.split() for ref in refs if not ref.startswith('refs/heads/main '))

    def test_first_release_and_repeated_promotion(self):
        revision = self.release('6.11.0', 'a' * 40)
        self.compare_status = 'identical'
        expected = {LATEST_TAG: revision, STABLE_TAG: revision, XO_611_BRANCH: revision}
        self.assertEqual(controller.promote_release_refs(REPOSITORY, revision), expected)
        self.assertEqual(self.refs(), expected)
        self.assertEqual(controller.promote_release_refs(REPOSITORY, revision), expected)
        self.assertEqual(self.refs(), expected)
        self.assertEqual(self.pushes, 1)

    def test_distinct_verified_series_move_existing_tags_and_create_both_branches(self):
        legacy = self.release('6.10.0', 'c' * 40)
        for tag in (LATEST_TAG, STABLE_TAG):
            git(self.remote, 'update-ref', tag, legacy)
        revision = self.release('6.11.0', 'a' * 40, stable={'version': '6.10.2', 'rev': 'b' * 40})
        expected = dict.fromkeys((LATEST_TAG, STABLE_TAG, XO_610_BRANCH, XO_611_BRANCH), revision)
        self.assertEqual(controller.promote_release_refs(REPOSITORY, revision), expected)
        self.assertEqual(self.refs(), expected)
        self.assertCountEqual(self.comparisons, [('a' * 40, 'release-6.11'), ('b' * 40, 'release-6.10')])
        self.assertEqual(self.pushes, 1)

    def test_older_release_cannot_move_promoted_refs_backward(self):
        older = self.release('6.11.0', 'a' * 40)
        newer = self.release('6.11.1', 'b' * 40)
        controller.promote_release_refs(REPOSITORY, newer)
        with self.assertRaises(ValueError):
            controller.promote_release_refs(REPOSITORY, older)
        self.assertEqual(self.refs(), {LATEST_TAG: newer, STABLE_TAG: newer, XO_611_BRANCH: newer})
        self.assertEqual(self.pushes, 1)

    def test_requires_the_vates_release_branch_to_contain_the_pinned_commit(self):
        revision = self.release('6.11.0', 'a' * 40)
        for status, merge_base in (('diverged', 'a' * 40), ('ahead', 'b' * 40)):
            with self.subTest(status=status, merge_base=merge_base):
                self.compare_status = status
                self.compare_merge_base = merge_base
                with self.assertRaises(ValueError):
                    controller.promote_release_refs(REPOSITORY, revision)
                self.assertEqual(self.refs(), {})
        self.assertEqual(self.pushes, 0)

    def test_rejects_stable_below_the_security_floor(self):
        revision = self.release('6.11.0', 'a' * 40, stable={'version': '6.9.1', 'rev': 'b' * 40})
        with self.assertRaises(ValueError):
            controller.promote_release_refs(REPOSITORY, revision)
        self.assertEqual(self.refs(), {})
        self.assertEqual(self.pushes, 0)

    def test_rejects_retained_release_below_live_floor_when_checkout_has_older_policy(self):
        old = self.release('6.11.0', 'a' * 40)
        self.live_minimum = '6.11.1'
        with self.assertRaises(ValueError):
            controller.promote_release_refs(REPOSITORY, old)
        self.assertEqual(self.refs(), {})
        self.assertEqual(self.pushes, 0)

    def test_conflicting_lease_rejects_the_entire_ref_update(self):
        ancestor = self.release('6.10.2', 'a' * 40)
        original = self.release('6.11.0', 'b' * 40)
        controller.promote_release_refs(REPOSITORY, original)
        candidate = self.release('6.12.0', 'c' * 40)
        self.before_push = lambda: git(self.remote, 'update-ref', STABLE_TAG, ancestor, original)
        with self.assertRaises(RuntimeError):
            controller.promote_release_refs(REPOSITORY, candidate)
        self.assertEqual(self.refs(), {LATEST_TAG: original, STABLE_TAG: ancestor, XO_611_BRANCH: original})
        self.assertEqual(self.pushes, 2)


if __name__ == '__main__':
    unittest.main()
