# SPDX-License-Identifier: Apache-2.0
"""Execute the existing verdict truth table without Nix or candidate code."""
import itertools
import json
import os
from pathlib import Path
import re
import subprocess
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]


class GateOverhead(unittest.TestCase):
    def test_merge_queue_policy_covers_the_bounded_ci_critical_path(self):
        jobs = yaml.safe_load((ROOT / '.github/workflows/ci.yml').read_text())['jobs']
        critical_path = sum(jobs[name]['timeout-minutes']
                            for name in ('classify', 'preflight', 'validate', 'attest-builds', 'gate'))
        minimum = json.loads((ROOT / 'ci/publication-policy.json').read_text())['minimumQueueTimeoutMinutes']
        self.assertLessEqual(critical_path, minimum,
                             'Update the declared and live queue limit before extending CI deadlines')

    def test_existing_verdict_truth_table(self):
        for classify, preflight, enabled, validate in itertools.product(
                ('success', 'failure'), ('success', 'failure', 'skipped', 'cancelled', ''),
                ('true', 'false'), ('success', 'failure', 'skipped', 'cancelled')):
            expected = (classify == preflight == 'success'
                        and validate == ('success' if enabled == 'true' else 'skipped'))
            env = dict(os.environ, CLASSIFY_RESULT=classify, PREFLIGHT_RESULT=preflight,
                       VALIDATE_ENABLED=enabled, VALIDATE_RESULT=validate,
                       ATTEST_ENABLED='false', ATTEST_RESULT='skipped')
            result = subprocess.run(['bash', str(ROOT / 'ci/ci-verdict.sh')], env=env,
                                    capture_output=True, timeout=2)
            self.assertEqual(result.returncode == 0, expected,
                             (classify, preflight, enabled, validate))

    def test_unknown_flags_cannot_authorize_skipped_jobs(self):
        for flag in ('VALIDATE_ENABLED', 'ATTEST_ENABLED'):
            env = dict(os.environ, CLASSIFY_RESULT='success', PREFLIGHT_RESULT='success',
                       VALIDATE_ENABLED='false', VALIDATE_RESULT='skipped',
                       ATTEST_ENABLED='false', ATTEST_RESULT='skipped')
            env[flag] = 'unknown'
            result = subprocess.run(['bash', str(ROOT / 'ci/ci-verdict.sh')], env=env,
                                    capture_output=True, timeout=2)
            self.assertNotEqual(result.returncode, 0, flag)

    def test_attestation_failure_cancellation_and_unexpected_skip_block_the_gate(self):
        for enabled, result in itertools.product(('true', 'false'), ('success', 'failure', 'skipped', 'cancelled', '')):
            environment = dict(os.environ, CLASSIFY_RESULT='success', PREFLIGHT_RESULT='success',
                               VALIDATE_ENABLED='true', VALIDATE_RESULT='success',
                               ATTEST_ENABLED=enabled, ATTEST_RESULT=result)
            verdict = subprocess.run(['bash', str(ROOT / 'ci/ci-verdict.sh')], env=environment,
                                     capture_output=True, timeout=2)
            self.assertEqual(verdict.returncode == 0, result == ('success' if enabled == 'true' else 'skipped'))

    def test_gate_keeps_required_identity_dependencies_and_trusted_source(self):
        gate = yaml.safe_load((ROOT / '.github/workflows/ci.yml').read_text())['jobs']['gate']
        self.assertEqual(gate['name'], 'CI gate')
        self.assertEqual(gate['if'], 'always()')
        self.assertEqual(gate['needs'], ['classify', 'preflight', 'validate', 'attest-builds'])
        checkout = next(s for s in gate['steps'] if s.get('name') == 'Checkout protected verdict controller')
        self.assertEqual(checkout['with']['ref'], "${{ needs.classify.outputs.controller || '" + '0' * 40 + "' }}")
        self.assertFalse(checkout['with']['persist-credentials'])
        verdict = gate['steps'][-1]
        self.assertEqual(verdict['working-directory'], 'controller')
        self.assertEqual(verdict['run'], 'bash ci/ci-verdict.sh')
        self.assertFalse(any('setup-nix' in s.get('uses', '') for s in gate['steps']))

    def test_runtime_and_gate_require_the_same_complete_plan_for_this_attempt(self):
        jobs = yaml.safe_load((ROOT / '.github/workflows/ci.yml').read_text())['jobs']
        self.assertEqual(jobs['preflight']['outputs']['completed_plan'], '${{ steps.protected.outputs.completed_plan }}')
        protected = next(s for s in jobs['preflight']['steps'] if s.get('id') == 'protected')
        self.assertEqual(protected['working-directory'], 'controller')
        self.assertIn("hashFiles('controller/.github/workflows/ci.yml') == hashFiles('candidate/.github/workflows/ci.yml')", protected['if'])
        self.assertTrue(protected['run'].endswith(' ci:preflight'))
        pending = ("needs.preflight.outputs.completed_plan != format('{0}/{1}/{2}/{3}', "
                   "github.run_id, github.run_attempt, github.sha, needs.classify.outputs.controller)")
        self.assertEqual(jobs['validate']['if'],
                         "needs.classify.result == 'success' && needs.preflight.result == 'success' && " + pending)
        self.assertEqual(jobs['gate']['env']['VALIDATE_ENABLED'], '${{ ' + pending + ' }}')

    def test_independent_builds_cover_native_cleanup_and_strip_helpers(self):
        proof = yaml.safe_load((ROOT / '.github/workflows/reproducible-builds.yml').read_text())
        paths = proof.get('on', proof.get(True))['pull_request']['paths']
        for helper in ('cleanup-native-build-metadata.py', 'native-addon-manifest.py', 'strip-exclusions.sh'):
            self.assertIn('nix/' + helper, paths)
        self.assertEqual(proof['jobs']['build']['strategy']['matrix']['leg'], ['A', 'B'])

    def test_audit_keeps_daily_manual_entrypoints_only(self):
        document = yaml.safe_load((ROOT / '.github/workflows/security-audit.yml').read_text())
        events = document.get('on', document.get(True))
        self.assertEqual(set(events), {'schedule', 'workflow_dispatch'})
        self.assertEqual(events['schedule'], [{'cron': '43 4 * * *'}])
        self.assertIn("github.event_name == 'schedule'", document['jobs']['policy']['if'])


if __name__ == '__main__':
    unittest.main()
