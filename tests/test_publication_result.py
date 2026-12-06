#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Retain actual publication branches, never infer transfers from a journal."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('publication_result_controller', ROOT / 'ci/publication-controller.py')
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)
import decision_packets as packets


class PublicationResult(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.directory = self.root / 'evidence'
        self.directory.mkdir()
        self.product = {'repository':'closure-labs/xo-nixpkg','revision':'a'*40,
                        'products':{'root':{'storePath':'/nix/store/'+'1'*32+'-root','narHash':'sha256-fixture'}},
                        'assets':{}}
        self.producer = {'repository':self.product['repository'],'revision':'a'*40,
                         'sourceRevision':'a'*40,'workflow':'.github/workflows/qualification.yml',
                         'runId':123,'runAttempt':1}
        self.scans = {'producer':self.producer,'transport':{'parts':{'distribution-cache.tar.part-000':{'size':7,'sha256':'f'*64}}}}
        self.source = {'reference':'ghcr.io/closure-labs/xo-nixpkg-decisions@sha256:'+'d'*64,
                       'sha256':'e'*64,'producer':self.producer}
        files = {}
        for name, value in [('product.json',self.product),('scans.json',self.scans)]:
            raw = json.dumps(value).encode(); (self.directory/name).write_bytes(raw)
            files[name] = {'sha256':hashlib.sha256(raw).hexdigest(),'size':len(raw)}
        self.directory.with_suffix('.source.json').write_text(json.dumps(self.source))
        self.descriptor = {'files':dict(files, **{'distribution-cache.tar.part-000':{'size':7,'sha256':'f'*64}}),'producer':self.producer}
        self.artifact = self.root/'publication-result.json'
        self.calls = []
        self.completed = []
        completed = self.completed
        class Journal:
            def __init__(self, repository, product):
                self.digest = hashlib.sha256(m.canonical(product)).hexdigest()
                self.branch = 'automation/publication-'+self.digest
                self.save_attempts = 0
            def complete(self, name, *args):
                completed.append(name)
        self.journal = Journal
        self.environment = patch.dict(os.environ, {'RUNNER_TEMP':str(self.root),
            'XO_NIXPKG_EVIDENCE':str(self.directory),'XO_NIXPKG_CACHIX_CACHE_URL':'https://fixture.invalid',
            'XO_NIXPKG_PUBLICATION_PURPOSE':'release','GITHUB_REPOSITORY':self.product['repository']})
        self.environment.start(); self.addCleanup(self.environment.stop)

    def output(self, args, **kwargs):
        if args[:2] == ['git','rev-parse']: return 'b'*40+'\n'
        if args[-1].endswith(':VERSION'): return '0.10.1\n'
        return json.dumps({'channels':{'latest':{'version':'6.9.1','rev':'c'*40}}})

    def execute(self, args=(), fail=False, fail_handoff=False, existing_tag_commit=None):
        def run(*args, **kwargs):
            self.calls.append(args)
            if fail: raise subprocess.CalledProcessError(27,args)
            if args == ('xo-nixpkg-restore-products','--materialize-only'):
                (self.directory/'distribution-cache.tar.part-000').write_bytes(b'fixture')
        cache = {'status':'verified','expected':{'root':'hash'},'observed':{'root':'hash'}}
        states = [dict(cache,status='partial'),cache] if args else [cache]
        refs = dict.fromkeys(('refs/heads/xo-6.9', 'refs/tags/latest', 'refs/tags/stable'), self.product['revision'])
        with patch.object(m,'Journal',self.journal), patch.object(m,'run',side_effect=run), \
                patch.object(m,'source_descriptor',return_value=self.descriptor), \
                patch.object(m.destinations,'cache',side_effect=states), \
                patch.object(m.destinations,'receipt',side_effect=lambda state,product:state), \
                patch.object(m,'remote_handoff',return_value=self.source, side_effect=RuntimeError('PRIVATE_TOKEN /private/path') if fail_handoff else None), \
                patch.object(m,'registry',contextlib.nullcontext), \
                patch.object(m,'publish_handoff',return_value=self.source), \
                patch.object(m,'promote_release_refs',return_value=refs) as promote, \
                patch.object(packets,'metadata',return_value={}), \
                patch.object(packets,'fetch',side_effect=lambda ref,target,digest:(target.mkdir(),(target/'decision-packet.json').write_text('{}'))), \
                patch.object(m.subprocess,'check_output',side_effect=self.output), \
                patch.object(m.subprocess,'run',return_value=subprocess.CompletedProcess([],0,(existing_tag_commit or 'f'*40)+'\n','')), \
                contextlib.redirect_stdout(io.StringIO()):
            m.main()
        if os.environ['XO_NIXPKG_PUBLICATION_PURPOSE'] == 'release':
            promote.assert_called_once_with(self.product['repository'], self.product['revision'])
        else:
            promote.assert_not_called()
        return json.loads(self.artifact.read_text())

    def test_public_retry_source_uses_only_the_exact_product_registry(self):
        source = dict(self.source, reference='ghcr.io/closure-labs/xo-nixpkg-products@sha256:' + 'd' * 64)
        with patch.object(packets, 'REGISTRY', packets.REGISTRY), \
                patch.object(packets, 'REFERENCE', packets.REFERENCE), \
                patch.object(m, 'registry', return_value=contextlib.nullcontext()), \
                patch.object(packets, 'inspect', return_value=({}, {})), \
                patch.object(packets, 'fetch_member', return_value=Path('descriptor')), \
                patch.object(packets, 'packet_descriptor', return_value=self.descriptor):
            self.assertEqual(m.source_descriptor(source), self.descriptor)
            self.assertEqual(packets.REGISTRY, 'ghcr.io/closure-labs/xo-nixpkg-products')
            with self.assertRaisesRegex(ValueError, 'exact private evidence or public product registry'):
                m.source_descriptor(dict(source, reference='ghcr.io/other/products@sha256:' + 'd' * 64))

    def test_rolling_publishes_same_exact_handoff_without_tag_or_release_leaves(self):
        os.environ['XO_NIXPKG_PUBLICATION_PURPOSE'] = 'rolling'
        result = self.execute()
        self.assertEqual(result['status'], 'verified')
        self.assertEqual(set(result['phaseMilliseconds']), {'admission', 'source-validation', 'journal', 'cache', 'handoff'})
        self.assertTrue(all(type(value) is int and value >= 0 for value in result['phaseMilliseconds'].values()))
        self.assertGreaterEqual(result['elapsedMilliseconds'], sum(result['phaseMilliseconds'].values()))
        self.assertEqual(result['productHash'], hashlib.sha256(m.canonical(self.product)).hexdigest())
        self.assertEqual(self.completed, ['cache', 'handoff'])
        for name in ('xoTagLeafInvocations','projectTagInvocations','releasePublishInvocations'):
            self.assertEqual(result['operations'][name], 0)
        self.assertFalse(any(c[0] in ('xo-nixpkg-tag-xo-release','xo-nixpkg-tag-release','xo-nixpkg-publish-release') for c in self.calls))
        self.assertIn(('xo-nixpkg-publication-gate',), self.calls)

    def test_explicit_versioned_path_still_checks_and_invokes_tag_and_release_leaves(self):
        with patch.object(m, 'verify_tag', side_effect=[False, True, True]), \
                patch.object(m, 'api', return_value={'tag_name':'v0.10.1','draft':False}):
            result = self.execute(existing_tag_commit=self.product['revision'])
        self.assertEqual(result['status'], 'verified')
        self.assertEqual(result['operations']['xoTagLeafInvocations'], 1)
        self.assertEqual(result['operations']['projectTagInvocations'], 1)
        self.assertEqual(result['operations']['releasePublishInvocations'], 1)
        self.assertIn(('xo-nixpkg-tag-release',), self.calls)
        self.assertIn(('xo-nixpkg-publish-release',), self.calls)
        self.assertIn(('xo-nixpkg-publication-gate',), self.calls)
        self.assertEqual(self.completed, ['cache', 'handoff', 'xo-tag', 'project-tag', 'github-release', 'release-refs'])

    def test_existing_project_tag_still_promotes_reviewed_xo_refs_without_transfer(self):
        result = self.execute()
        self.assertEqual(result['productHash'],hashlib.sha256(m.canonical(self.product)).hexdigest())
        self.assertEqual(result['sourceRevision'],self.product['revision'])
        self.assertEqual(result['producer'],self.producer)
        self.assertTrue(result['metadataSourceAvailable'])
        self.assertEqual(result['status'],'verified')
        self.assertEqual(result['operations'],dict(closurePacketFetches=0,cachePublishInvocations=0,
            handoffCopyAttempts=0,handoffPushInvocations=0,xoTagLeafInvocations=1,projectTagInvocations=0,
            releasePublishInvocations=0,xoTagRequired=False,journalSaveAttempts=0))
        self.assertNotIn(('xo-nixpkg-publish',),self.calls)
        self.assertEqual(self.calls.count(('xo-nixpkg-publication-gate',)),1)
        self.assertEqual(self.completed, ['cache', 'handoff', 'xo-tag', 'release-refs'])

    def test_cache_repair_records_fetch_and_publication_instead_of_noop(self):
        result = self.execute(args=('repair',))
        self.assertEqual(result['operations']['closurePacketFetches'],1)
        self.assertEqual(result['operations']['cachePublishInvocations'],1)
        self.assertIn(('xo-nixpkg-publish',),self.calls)

    def test_light_refresh_preserves_self_contained_handoff_without_duplicate_restore(self):
        self.descriptor['files'].pop('distribution-cache.tar.part-000')
        result = self.execute()
        self.assertEqual(result['operations']['closurePacketFetches'],1)
        self.assertEqual(result['operations']['handoffPushInvocations'],1)
        self.assertEqual(result['operations']['handoffCopyAttempts'],0)
        self.assertEqual(self.calls.count(('xo-nixpkg-restore-products','--materialize-only')),1)
        self.assertNotIn(('xo-nixpkg-publish',),self.calls)

    def test_failed_live_gate_replaces_stale_success_with_non_authoritative_summary(self):
        self.artifact.write_text('{"status":"verified"}')
        with self.assertRaises(subprocess.CalledProcessError): self.execute(fail=True)
        partial = json.loads(self.artifact.read_text())
        self.assertEqual(partial['status'], 'incomplete')
        self.assertFalse(partial['authorityClaim'])
        self.assertEqual(partial['failedStage'], 'admission')
        self.assertEqual(partial['completedStages'], [])
        self.assertNotIn('productHash', partial)
        self.assertEqual(set(partial['phaseMilliseconds']), {'admission'})
        self.assertGreaterEqual(partial['elapsedMilliseconds'], 0)

    def test_source_validation_failure_preserves_live_gate_and_records_its_own_phase(self):
        self.descriptor['producer'] = dict(self.producer, runAttempt=99)
        with self.assertRaisesRegex(ValueError, 'gated producer'):
            self.execute()
        partial = json.loads(self.artifact.read_text())
        self.assertEqual(partial['failedStage'], 'source-validation')
        self.assertEqual(set(partial['phaseMilliseconds']), {'admission', 'source-validation'})
        self.assertEqual(partial['completedStages'], [])
        self.assertEqual(self.calls, [('xo-nixpkg-publication-gate',)])

    def test_partial_cache_checkpoint_is_distinguished_from_handoff_attempt(self):
        with self.assertRaises(RuntimeError): self.execute(fail_handoff=True)
        partial = json.loads(self.artifact.read_text())
        self.assertEqual(partial['status'], 'incomplete')
        self.assertEqual(partial['failedStage'], 'handoff')
        self.assertEqual(partial['completedStages'], ['cache'])
        self.assertFalse(partial['authorityClaim'])
        self.assertNotIn('PRIVATE_TOKEN', self.artifact.read_text())
        self.assertNotIn('/private/path', self.artifact.read_text())
        self.assertEqual(set(partial['phaseMilliseconds']), {'admission', 'source-validation', 'journal', 'cache', 'handoff'})


    def test_phase_timings_use_disjoint_monotonic_intervals_and_snapshot_current_failure(self):
        with patch.object(m.time, 'monotonic_ns', side_effect=[1_000_000, 4_000_000, 9_000_000, 11_000_000]):
            timings = m.PhaseTimings()
            timings.advance('cache')
            self.assertEqual(timings.summary(), {'elapsedMilliseconds': 8,
                'phaseMilliseconds': {'admission': 3, 'cache': 5}})
            self.assertEqual(timings.summary(), {'elapsedMilliseconds': 10,
                'phaseMilliseconds': {'admission': 3, 'cache': 7}})
        with self.assertRaisesRegex(ValueError, 'Invalid publication timing stage'):
            timings.advance('PRIVATE_TOKEN /private/path')

    def test_handoff_observation_records_copy_before_execution_only_if_missing(self):
        for missing in (False,True):
            with self.subTest(missing=missing):
                observations = {'handoffCopyAttempts':0}
                calls = []
                def command(args, **kwargs):
                    calls.append(args)
                    if args[:2] == ['oras','copy']:
                        self.assertEqual(observations['handoffCopyAttempts'],1)
                        raise RuntimeError('copy interrupted')
                    return None if missing else b'present'
                with patch.dict(os.environ,{'GITHUB_REPOSITORY':self.product['repository']}), \
                        patch.object(m,'registry',contextlib.nullcontext), \
                patch.object(m,'publish_handoff',return_value=self.source), \
                patch.object(packets,'metadata',return_value={}), \
                        patch.object(m,'run'), patch.object(packets,'command',side_effect=command), \
                        patch.object(packets,'inspect',return_value=({},{})), \
                        patch.object(packets,'fetch_member'), patch.object(packets,'packet_descriptor',return_value=self.descriptor):
                    if missing:
                        with self.assertRaisesRegex(RuntimeError,'interrupted'):
                            m.remote_handoff(self.source,self.descriptor,observations)
                    else:
                        m.remote_handoff(self.source,self.descriptor,observations)
                self.assertEqual(observations['handoffCopyAttempts'],int(missing))
                self.assertEqual(sum(c[:2]==['oras','copy'] for c in calls),int(missing))

    def test_journal_records_metadata_without_replaying_destination_authority(self):
        journal = object.__new__(m.Journal)
        journal.save_attempts = 0
        journal.repository = self.product['repository']
        journal.digest = 'a' * 64
        journal.branch = 'automation/publication-' + journal.digest
        journal.commit = None
        journal.value = {'schema': 1, 'productHash': journal.digest, 'steps': []}
        def api(repository, path, data=None, **kwargs):
            if path == 'git/trees': return {'sha': 'd' * 40}
            if path == 'git/commits': return {'sha': 'e' * 40}
            if path == 'git/refs':
                return {'ref': 'refs/heads/' + journal.branch,
                        'object': {'type': 'commit', 'sha': 'e' * 40}}
            if path == 'git/ref/heads/' + journal.branch:
                return {'ref': 'refs/heads/' + journal.branch,
                        'object': {'type': 'commit', 'sha': 'e' * 40}}
            raise AssertionError('unexpected journal operation')
        with patch.object(m, 'api', side_effect=api), patch.object(m, 'run') as gate:
            journal.save()
        self.assertEqual(journal.save_attempts, 1)
        self.assertEqual(journal.commit, 'e' * 40)
        gate.assert_not_called()

    def test_access_lost_before_next_handoff_prevents_copy(self):
        calls = []
        def command(args, **kwargs):
            calls.append(args)
            return None
        def gate(*args, **kwargs):
            self.assertEqual(args, ('xo-nixpkg-publication-gate',))
            raise ValueError('current access lost')
        with patch.object(m, 'registry', contextlib.nullcontext), \
             patch.object(packets, 'command', side_effect=command), \
             patch.object(m, 'run', side_effect=gate):
            with self.assertRaisesRegex(ValueError, 'current access lost'):
                m.remote_handoff(self.source, self.descriptor)
        self.assertFalse(any(call[:2] == ['oras', 'copy'] for call in calls))


if __name__ == '__main__':
    unittest.main()
