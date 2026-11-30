# SPDX-License-Identifier: Apache-2.0
"""Release subjects are candidates; two immutable changelogs corroborate identity."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('release_discovery', ROOT / 'scripts/discover-xo-releases.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
LATEST, STABLE = 'a' * 40, 'b' * 40
SNAPSHOT = '## **6.10.0**\n<img id="latest" />\n## **6.9.1**\n<img id="stable" />\n'


def commit(sha, subject):
    return {'sha': sha, 'commit': {'message': subject}}


def context(version):
    return '## **' + version + '**\n<img id="latest" />\n'


class ReleaseDiscovery(unittest.TestCase):
    def setUp(self):
        self.commits = [commit(LATEST, 'feat: release 6.10.0 (#10689)'),
                        commit(STABLE, 'feat: release 6.9.1 (#10533)')]
        self.contexts = {LATEST: context('6.10.0'), STABLE: context('6.9.1')}

    def select(self, snapshot=SNAPSHOT, commits=None):
        channels = mod.channel_versions(snapshot)
        selected = mod.select(channels, commits or self.commits, self.contexts.__getitem__)
        if set(selected) == {'latest', 'stable'}:
            return [selected['latest'], selected['stable']]
        return None

    def discover(self, snapshot, commits, maintenance_commits=(), maintenance_context=None, *,
                 stable_version='6.9.1'):
        head = 'c' * 40
        def fetch(url, *, api=False):
            if url.endswith('/commits/master'):
                return json.dumps({'sha': LATEST})
            if '/git/matching-refs/' in url:
                return json.dumps([
                    {'ref': 'refs/heads/release-6.10-preview', 'object': {'type': 'commit', 'sha': 'd' * 40}},
                    {'ref': 'refs/heads/release-6.10', 'object': {'type': 'commit', 'sha': head}},
                ])
            if '/commits?path=' in url:
                if url.endswith('&sha=' + head):
                    return json.dumps(maintenance_commits)
                if url.endswith('&sha=' + LATEST):
                    return json.dumps(commits)
                raise AssertionError('History lookup used an unexpected ref')
            if url.endswith('/' + STABLE + '/CHANGELOG.md'):
                return maintenance_context
            if url.endswith('/' + LATEST + '/CHANGELOG.md'):
                return snapshot
            raise AssertionError('Unexpected lookup ' + url)

        pin = {'excludedStableVersions': ['6.8'],
               'channels': {'stable': {'version': stable_version, 'rev': STABLE}}}
        with patch.dict(os.environ, {}, clear=True), patch.object(mod, 'fetch', side_effect=fetch):
            return mod.discover(pin)

    def test_stable_cut_can_be_verified_in_a_separate_maintenance_history(self):
        snapshot = SNAPSHOT.replace('6.10.0', '6.11.0').replace('6.9.1', '6.10.2')
        result = self.discover(snapshot, [commit(LATEST, 'feat: release 6.11 (#10949)')],
                               [commit(STABLE, 'fix: release XO 6.10.2')],
                               '## **6.10.2**\n<img id="stable" />\n')
        self.assertEqual([(row['version'], row['sha']) for row in result],
                         [('6.11.0', LATEST), ('6.10.2', STABLE)])

    def test_missing_stable_cut_retains_the_exact_existing_pin(self):
        snapshot = SNAPSHOT.replace('6.10.0', '6.11.0').replace('6.9.1', '6.10.2')
        latest = [commit(LATEST, 'feat: release 6.11 (#10949)')]
        for history in ([], [commit(STABLE, 'fix: release 6.10.2')]):
            with self.subTest(history=history):
                result = self.discover(snapshot, latest, history, context('6.10.0'))
                self.assertEqual(result[1], {'version': '6.9.1', 'sha': STABLE})

    def test_contradictory_stable_metadata_never_uses_the_fallback(self):
        snapshot = SNAPSHOT.replace('6.10.0', '6.11.0').replace('6.9.1', '6.10.2')
        latest = [commit(LATEST, 'feat: release 6.11 (#10949)')]
        with self.assertRaisesRegex(ValueError, 'heading disagrees'):
            self.discover(snapshot, latest, [commit(STABLE, 'fix: release 6.10.2')],
                          '## **6.10.2**\n')
        for pinned in ('6.10.2', '6.10.3'):
            with self.subTest(pinned=pinned), self.assertRaisesRegex(ValueError, 'reverify'):
                self.discover(snapshot, latest, stable_version=pinned)
        with self.assertRaisesRegex(ValueError, 'Could not verify latest'):
            self.discover(SNAPSHOT, [])

    def test_official_grammar_excludes_lite_technical_and_scoped_package_releases(self):
        for subject in ('feat(lite): 0.27.0 (#1)', 'feat: technical release (#2)',
                        'feat(xo-server): 5.1.0', 'feat!: release 6.10.0', 'release 6.10.0'):
            self.assertIsNone(mod.MARKER.fullmatch(subject))
        for subject in ('feat: release 6.10.0 (#1)', 'feat: release XO 6.10.0 (#1)',
                        'feat: release  6.10.0 (#1)', 'feat: release 6.10.0'):
            self.assertIsNotNone(mod.MARKER.fullmatch(subject))

    def test_subject_typo_needs_snapshot_and_immutable_cut_agreement(self):
        self.commits[0]['commit']['message'] = 'feat: release 9.10.0 (#10689)'
        result = self.select()
        self.assertEqual([(v['version'], v['sha']) for v in result], [('6.10.0', LATEST), ('6.9.1', STABLE)])
        self.contexts[LATEST] = context('6.11.0')
        self.assertIsNone(self.select())

    def test_repeated_page_boundary_commit_is_idempotent(self):
        result = self.select(commits=[self.commits[0], *self.commits])
        self.assertEqual(result[0]['sha'], LATEST)

    def test_two_different_cuts_for_same_channel_are_ambiguous(self):
        other = 'c' * 40
        self.contexts[other] = context('6.10.0')
        with self.assertRaisesRegex(ValueError, 'Ambiguous duplicate'):
            self.select(commits=[self.commits[0], commit(other, 'feat: release 6.10.0 (#3)'), self.commits[1]])
        with self.assertRaisesRegex(ValueError, 'Ambiguous duplicate'):
            self.select(commits=[*self.commits, commit(other, 'feat: release 6.10.0 (#3)')])

    def test_missing_duplicate_reversed_or_unreleased_channel_badges_fail(self):
        for snapshot in (SNAPSHOT.replace('<img id="stable" />', ''),
                         SNAPSHOT + '<img id="latest" />',
                         SNAPSHOT.replace('6.10.0', '6.8.0'),
                         SNAPSHOT.replace('## **6.10.0**', '## **next**')):
            with self.subTest(snapshot=snapshot), self.assertRaises(ValueError):
                self.select(snapshot=snapshot)

    def test_unrelated_historical_layouts_do_not_block_current_channels(self):
        historical = (
            ('6.8.0', '<img id="latest" />\n## **6.8.0**\n'),
            ('6.5.1', '## **6.5.1**\n' + context('6.5.0')),
            ('6.2.2', '## ** 6.2.2 **\n<img id="latest" />\n'),
        )
        for version, text in historical:
            with self.subTest(version=version):
                self.contexts['c' * 40] = text
                cut = commit('c' * 40, 'feat: release ' + version)
                for commits in ([cut, *self.commits], [*self.commits, cut]):
                    self.assertEqual(self.select(commits=commits)[0]['sha'], LATEST)

    def test_current_candidate_layout_errors_still_fail_closed(self):
        for subject, text in (
            ('6.10.0', '<img id="latest" />\n## **6.8.0**\n'),
            ('9.10.0', '<img id="latest" />\n## **6.10.0**\n'),
            ('9.10.0', '## ** 6.10.0 **\n<img id="latest" />\n'),
        ):
            with self.subTest(subject=subject, text=text):
                self.contexts['c' * 40] = text
                with self.assertRaises(ValueError):
                    self.select(commits=[*self.commits, commit('c' * 40, 'feat: release ' + subject)])

    def test_duplicate_with_subject_typo_after_both_channels_is_rejected(self):
        self.contexts['c' * 40] = context('6.10.0')
        with self.assertRaisesRegex(ValueError, 'Ambiguous duplicate'):
            self.select(commits=[*self.commits, commit('c' * 40, 'feat: release 9.10.0')])

    def test_excluded_stable_policy_normalizes_trailing_zero(self):
        with self.assertRaisesRegex(ValueError, 'excluded stable'):
            self.discover(SNAPSHOT.replace('6.9.1', '6.8.0.0'), self.commits)

    def test_canonical_heading_must_own_latest_badge_at_release_cut(self):
        self.contexts[LATEST] = '## **6.11.0**\n' + context('6.10.0')
        with self.assertRaisesRegex(ValueError, 'heading disagrees'):
            self.select()

    def test_both_channels_reject_downgrades_and_accept_equal_canonical_versions(self):
        releases = self.select()
        pin = {'channels': {'latest': {'version': '6.10', 'rev': LATEST},
                            'stable': {'version': '6.9.1.0', 'rev': STABLE}}}
        mod.check_progress(pin, releases)
        for channel in ('latest', 'stable'):
            with self.subTest(channel=channel):
                pin['channels'][channel]['version'] = '99.0.0'
                with self.assertRaisesRegex(ValueError, 'Refusing to downgrade ' + channel):
                    mod.check_progress(pin, releases)
                pin['channels'][channel]['version'] = releases[0 if channel == 'latest' else 1]['version']

    def test_equal_version_cannot_be_remapped_to_a_different_commit(self):
        releases = self.select()
        for channel in ('latest', 'stable'):
            pin = {'channels': {'latest': {'version': '6.10', 'rev': LATEST},
                                'stable': {'version': '6.9.1.0', 'rev': STABLE}}}
            pin['channels'][channel]['rev'] = 'c' * 40
            with self.subTest(channel=channel), self.assertRaisesRegex(ValueError, 'remap immutable ' + channel):
                mod.check_progress(pin, releases)

    def test_rolling_metadata_is_bound_to_requested_commit_and_date(self):
        response = {'sha': LATEST, 'commit': {'committer': {'date': '2026-10-29T12:00:00Z'}}}
        with patch.object(mod, 'fetch', return_value=json.dumps(response)):
            self.assertEqual(mod.rolling_metadata(LATEST), {'rev': LATEST, 'date': '2026-10-29'})
        for value in ({**response, 'sha': STABLE}, {'sha': LATEST, 'commit': {}}):
            with patch.object(mod, 'fetch', return_value=json.dumps(value)), self.assertRaises(ValueError):
                mod.rolling_metadata(LATEST)

    def test_rate_limit_or_network_failure_exposes_no_token_or_remote_body(self):
        result = subprocess.CompletedProcess([], 22, b'', b'HTTP 403 secret-token private-body')
        with patch.object(mod.subprocess, 'run', return_value=result), self.assertRaisesRegex(ValueError, 'rate limits') as raised:
            mod.fetch(mod.ROOT + '/commits/master', api=True)
        self.assertNotIn('secret-token', str(raised.exception))
        self.assertNotIn('private-body', str(raised.exception))

    def test_subprocess_exceptions_do_not_expose_authenticated_arguments(self):
        for error in (subprocess.TimeoutExpired(['curl', 'secret-token'], 150),
                      OSError('secret-token launch error')):
            with patch.object(mod.subprocess, 'run', side_effect=error), self.assertRaises(ValueError) as raised:
                mod.fetch(mod.ROOT + '/commits/master', api=True)
            self.assertNotIn('secret-token', str(raised.exception))
