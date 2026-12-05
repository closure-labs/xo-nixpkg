# SPDX-License-Identifier: Apache-2.0
"""Verify branch-based promotion using the public channel announcement and release tips."""

import importlib.util
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    'release_branches', ROOT / 'scripts/resolve-xo-release-branches.py',
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

MASTER, LATEST, STABLE, OLD_LATEST, OLD_STABLE = (letter * 40 for letter in 'abcde')


def announcement(latest='6.11.0', stable='6.10.2'):
    return f'## **{latest}**\n<img id="latest" />\n## **{stable}**\n<img id="stable" />\n'


def release(version):
    return f'## **{version}** (2026-11-30)\n'


class ReleaseBranches(unittest.TestCase):
    def setUp(self):
        self.pin = {
            'excludedStableVersions': ['6.8'],
            'channels': {
                'latest': {'version': '6.10.0', 'rev': OLD_LATEST},
                'stable': {'version': '6.9.1', 'rev': OLD_STABLE},
            },
        }
        self.refs = {
            'refs/heads/master': MASTER,
            'refs/heads/release-6.11': LATEST,
            'refs/heads/release-6.10': STABLE,
        }
        self.context = {
            MASTER: announcement(),
            LATEST: release('6.11.0'),
            STABLE: release('6.10.2'),
        }
        self.branch_reads = []

    def discover(self):
        def resolve_branch(branch):
            self.branch_reads.append(branch)
            return self.refs['refs/heads/' + branch]

        with (patch.dict(os.environ, {}, clear=True),
              patch.object(mod, 'public_refs', return_value=self.refs),
              patch.object(mod, 'changelog', side_effect=self.context.__getitem__),
              patch.object(mod, 'branch_revision', side_effect=resolve_branch)):
            return mod.discover(self.pin)

    def test_tracks_latest_and_stable_at_their_own_branch_heads(self):
        self.context[LATEST] = release('6.11')
        self.assertEqual(self.discover(), [
            {'version': '6.11.0', 'sha': LATEST},
            {'version': '6.10.2', 'sha': STABLE},
        ])
        self.assertEqual(self.branch_reads, ['release-6.11', 'release-6.10'])

    def test_retains_stable_until_the_release_reaches_the_branch(self):
        for context in (release('6.10.0'), release('6.10.3'),
                        '## next\n\n' + release('6.10.2')):
            with self.subTest(context=context):
                self.context[STABLE] = context
                self.assertEqual(self.discover(), [
                    {'version': '6.11.0', 'sha': LATEST},
                    {'version': '6.9.1', 'sha': OLD_STABLE},
                ])

    def test_missing_exact_branch_keeps_existing_pin(self):
        self.refs.pop('refs/heads/release-6.10')
        self.refs['refs/heads/release-6.10-preview'] = STABLE
        self.assertEqual(self.discover()[1], {'version': '6.9.1', 'sha': OLD_STABLE})
        self.assertEqual(self.branch_reads, ['release-6.11'])

    def test_excluded_latest_cannot_be_used_as_stable(self):
        self.pin['minimumSecureVersion'] = '6.10.2'
        self.pin['excludedStableVersions'].append('6.11')
        self.context[STABLE] = release('6.10.0')
        with self.assertRaisesRegex(ValueError, 'excluded from use as stable'):
            self.discover()

    def test_affected_stable_falls_back_to_latest_while_release_branch_lags(self):
        self.pin['minimumSecureVersion'] = '6.10.2'
        self.context[STABLE] = release('6.10.0')
        self.assertEqual(self.discover(), [
            {'version': '6.11.0', 'sha': LATEST},
            {'version': '6.11.0', 'sha': LATEST, 'fallbackToLatest': True},
        ])

    def test_excluded_stored_stable_falls_back_even_when_it_meets_security_floor(self):
        self.pin['minimumSecureVersion'] = '6.9.0'
        self.pin['excludedStableVersions'].append('6.9.1')
        self.context[STABLE] = release('6.10.0')
        self.assertEqual(self.discover()[1], {
            'version': '6.11.0', 'sha': LATEST, 'fallbackToLatest': True,
        })

    def test_published_stable_below_security_floor_cannot_replace_fallback(self):
        self.pin['minimumSecureVersion'] = '6.10.3'
        self.pin['channels']['latest'] = {'version': '6.11.0', 'rev': LATEST}
        self.pin['channels']['stable'] = {
            'version': '6.11.0', 'rev': LATEST, 'fallbackToLatest': True,
        }
        self.assertEqual(self.discover()[1], {
            'version': '6.11.0', 'sha': LATEST, 'fallbackToLatest': True,
        })

    def test_fails_when_neither_stable_nor_resolved_latest_meets_security_floor(self):
        self.pin['minimumSecureVersion'] = '6.10.2'
        self.refs.pop('refs/heads/release-6.11')
        self.context[STABLE] = release('6.10.0')
        with self.assertRaises(ValueError):
            self.discover()

    def test_verified_stable_replaces_fallback_even_at_lower_version(self):
        self.pin['minimumSecureVersion'] = '6.10.2'
        self.pin['channels']['latest'] = {'version': '6.11.0', 'rev': LATEST}
        self.pin['channels']['stable'] = {
            'version': '6.11.0', 'rev': LATEST, 'fallbackToLatest': True,
        }
        self.assertEqual(self.discover(), [
            {'version': '6.11.0', 'sha': LATEST},
            {'version': '6.10.2', 'sha': STABLE},
        ])

    def test_fallback_tracks_latest_until_a_stable_release_is_verified(self):
        self.pin['minimumSecureVersion'] = '6.10.2'
        self.pin['channels']['latest'] = {'version': '6.11.0', 'rev': OLD_LATEST}
        self.pin['channels']['stable'] = {
            'version': '6.11.0', 'rev': OLD_LATEST, 'fallbackToLatest': True,
        }
        self.context[MASTER] = announcement(latest='6.11.1')
        self.context[LATEST] = release('6.11.1')
        self.context[STABLE] = release('6.10.0')
        self.assertEqual(self.discover(), [
            {'version': '6.11.1', 'sha': LATEST},
            {'version': '6.11.1', 'sha': LATEST, 'fallbackToLatest': True},
        ])

    def test_keeps_secure_stable_while_a_newer_stable_release_is_unavailable(self):
        self.pin['minimumSecureVersion'] = '6.10.1'
        self.pin['channels']['stable']['version'] = '6.10.1'
        self.context[STABLE] = release('6.10.0')
        self.assertEqual(self.discover()[1], {'version': '6.10.1', 'sha': OLD_STABLE})

    def test_same_version_never_repoints_an_existing_pin(self):
        self.pin['channels']['latest']['version'] = '6.11.0'
        self.assertEqual(self.discover()[0], {'version': '6.11.0', 'sha': OLD_LATEST})
        self.assertEqual(self.branch_reads, ['release-6.10'])

    def test_arriving_stable_waits_if_latest_still_uses_that_series(self):
        self.pin['channels']['latest']['version'] = '6.10.2'
        self.context[LATEST] = release('6.10.2')
        self.assertEqual(self.discover(), [
            {'version': '6.10.2', 'sha': OLD_LATEST},
            {'version': '6.9.1', 'sha': OLD_STABLE},
        ])
        self.assertEqual(self.branch_reads, ['release-6.11'])

    def test_changed_head_during_resolution_stops_before_promotion(self):
        with (patch.dict(os.environ, {}, clear=True),
              patch.object(mod, 'public_refs', return_value=self.refs),
              patch.object(mod, 'changelog', side_effect=self.context.__getitem__),
              patch.object(mod, 'branch_revision', return_value=STABLE)):
            with self.assertRaisesRegex(ValueError, 'Tack and Git disagree'):
                mod.discover(self.pin)

    def test_downgraded_or_excluded_announcements_fail(self):
        self.context[MASTER] = announcement(latest='6.9.2', stable='6.9.1')
        with self.assertRaisesRegex(ValueError, 'downgrade'):
            self.discover()
        self.context[MASTER] = announcement(stable='6.8.0')
        with self.assertRaisesRegex(ValueError, 'excluded'):
            self.discover()

    def test_missing_duplicate_or_unreleased_channel_badges_fail(self):
        for changelog in (
            release('6.11.0'),
            announcement() + '<img id="stable" />\n',
            announcement(stable='6.12.0'),
            announcement().replace('## **6.11.0**', '## next'),
        ):
            with self.subTest(changelog=changelog), self.assertRaises(ValueError):
                mod.channel_versions(changelog)

    def test_only_expected_tack_lock_identity_is_accepted(self):
        def update(args, *, cwd, **kwargs):
            self.assertEqual(args, ['tack', 'update', 'xo'])
            path = Path(cwd) / '.tack'
            self.assertIn('?ref=release-6.10"', (path / 'pins.toml').read_text())
            (path / 'pins.lock.json').write_text(json.dumps({'xo': lock}))

        lock = {'type': 'github', 'owner': 'vatesfr', 'repo': 'xen-orchestra', 'rev': STABLE}
        with patch.object(mod.subprocess, 'run', side_effect=update):
            self.assertEqual(mod.branch_revision('release-6.10'), STABLE)
            lock['owner'] = 'some-other-owner'
            with self.assertRaisesRegex(ValueError, 'Invalid Tack lock'):
                mod.branch_revision('release-6.10')

    def test_rolling_date_uses_exact_revision_metadata(self):
        with patch.object(mod, 'fetch', return_value=json.dumps({
            'sha': LATEST,
            'commit': {'committer': {'date': '2026-11-30T16:01:05Z'}},
        })) as fetch:
            self.assertEqual(mod.rolling_metadata(LATEST), {'rev': LATEST, 'date': '2026-11-30'})
            fetch.assert_called_once_with(mod.ROOT + '/commits/' + LATEST, api=True)
            with self.assertRaisesRegex(ValueError, 'immutable identity'):
                mod.rolling_metadata(STABLE)


if __name__ == '__main__':
    unittest.main()
