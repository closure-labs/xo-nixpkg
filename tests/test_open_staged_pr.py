# SPDX-License-Identifier: Apache-2.0
import copy
import importlib.util
from pathlib import Path
import unittest
from urllib.parse import parse_qs, urlsplit


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('open_staged_pr', ROOT / 'ci/open-staged-pr.py')
relay = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(relay)


BASE, MERGE_BASE, INTERMEDIATE, HEAD = ('a' * 40, 'b' * 40, 'c' * 40, 'd' * 40)
BASE_TREE, FIRST_TREE, LAST_TREE = ('1' * 40, '2' * 40, '3' * 40)
GITHUB, WORKFLOWS, CHANGED_WORKFLOWS = ('4' * 40, '5' * 40, '6' * 40)
PROTECTED_TREE = '8' * 40
STAGE = 'codex/staging/document-example'
DESTINATION = 'automation/cloud-pr-' + HEAD
PULL_URL = f'https://github.com/{relay.REPO}/pull/17'


def commit(revision, tree):
    return {'sha': revision, 'commit': {'tree': {'sha': tree}}}


def entry(path, tree):
    return {'path': path, 'mode': '040000', 'type': 'tree', 'sha': tree}


class GitHubFixture:
    def __init__(self):
        self.calls = []
        self.refs = {STAGE: HEAD}
        self.comparison = {'base_commit': commit(BASE, PROTECTED_TREE), 'status': 'diverged',
                           'merge_base_commit': commit(MERGE_BASE, BASE_TREE),
                           'commits': [commit(INTERMEDIATE, FIRST_TREE), commit(HEAD, LAST_TREE)],
                           'total_commits': 2, 'ahead_by': 2}
        self.trees = {tree: [entry('.github', GITHUB)] for tree in (BASE_TREE, PROTECTED_TREE, FIRST_TREE, LAST_TREE)}
        self.trees[GITHUB] = [entry('workflows', WORKFLOWS)]
        self.pulls = []
        self.lost_ack = set()
        self.author = dict(relay.BOT)
        self.move_stage_after_ref = False

    @property
    def writes(self):
        return [(endpoint, body) for endpoint, body in self.calls if body is not None]

    def pull(self, state='open'):
        return {'number': 17, 'html_url': PULL_URL, 'state': state, 'user': self.author,
                'base': {'ref': 'main', 'repo': {'full_name': relay.REPO}},
                'head': {'ref': DESTINATION, 'sha': HEAD, 'repo': {'full_name': relay.REPO}}}

    def __call__(self, endpoint, body=None, *, missing=False):
        self.calls.append((endpoint, body))
        if endpoint.startswith('git/ref/heads/'):
            branch = endpoint.removeprefix('git/ref/heads/')
            if missing and branch not in self.refs:
                return None
            return {'ref': 'refs/heads/' + branch, 'object': {'type': 'commit', 'sha': self.refs[branch]}}
        if endpoint == f'compare/{BASE}...{HEAD}?per_page=100':
            return self.comparison
        if endpoint.startswith('git/trees/'):
            tree = endpoint.removeprefix('git/trees/')
            return {'sha': tree, 'truncated': False, 'tree': self.trees[tree]}
        if endpoint.startswith('pulls?'):
            if parse_qs(urlsplit(endpoint).query) != {
                    'state': ['all'], 'base': ['main'], 'head': ['closure-labs:' + DESTINATION], 'per_page': ['2']}:
                raise AssertionError('The pull request lookup omitted the exact scope')
            return self.pulls
        if endpoint == 'git/refs':
            branch = body['ref'].removeprefix('refs/heads/')
            if branch in self.refs:
                raise AssertionError('The writer attempted to create an existing ref')
            self.refs[branch] = body['sha']
            if self.move_stage_after_ref:
                self.refs[STAGE] = INTERMEDIATE
            value = {}
        elif endpoint == 'pulls':
            value = self.pull()
            self.pulls.append(value)
        elif endpoint == 'pulls/17':
            return self.pulls[0]
        else:
            raise AssertionError(f'Unexpected endpoint {endpoint}')
        if endpoint in self.lost_ack:
            raise relay.ApiError('Lost response after committing write')
        return value


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.api = GitHubFixture()
        self.plan = {'base': BASE, 'branch': STAGE, 'head': HEAD, 'title': 'Document exact staged ancestry',
                     'body': 'Literal $(command) and `${{ expression }}`.\n\nContent stays data.'}

    def test_validates_an_older_protected_base_without_mutating(self):
        relay.validate(self.plan, self.api)
        self.assertEqual(self.api.writes, [])

    def test_rejects_non_staging_ref_and_unsafe_title_before_api(self):
        for override in ({'branch': 'main'}, {'branch': 'codex/staging/../other'}, {'head': HEAD.upper()},
                         {'title': 'Title\nNext line'}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                relay.validate(dict(self.plan, **override), self.api)
        self.assertEqual(self.api.calls, [])

    def test_rejects_middle_workflow_edit_even_after_it_is_reverted(self):
        changed_github = '7' * 40
        self.api.trees[FIRST_TREE] = [entry('.github', changed_github)]
        self.api.trees[changed_github] = [entry('workflows', CHANGED_WORKFLOWS)]
        with self.assertRaisesRegex(ValueError, 'Staged workflow edits'):
            relay.validate(self.plan, self.api)
        self.assertEqual(self.api.writes, [])

    def test_rejects_unchanged_workflow_history_that_omits_new_protected_workflows(self):
        changed_github = '7' * 40
        self.api.trees[PROTECTED_TREE] = [entry('.github', changed_github)]
        self.api.trees[changed_github] = [entry('workflows', CHANGED_WORKFLOWS)]
        with self.assertRaisesRegex(ValueError, 'Rebase the staging branch'):
            relay.validate(self.plan, self.api)
        self.assertEqual(self.api.writes, [])

    def test_rejects_incomplete_or_excessive_comparison(self):
        for claimed_count in (3, 101):
            self.api.comparison.update(total_commits=claimed_count, ahead_by=claimed_count)
            with self.subTest(claimed_count=claimed_count), self.assertRaisesRegex(ValueError, 'incomplete'):
                relay.validate(self.plan, self.api)
        self.assertEqual(self.api.writes, [])

    def test_rejects_identical_candidate_tree(self):
        self.api.comparison['commits'][-1] = commit(HEAD, BASE_TREE)
        with self.assertRaisesRegex(ValueError, 'no net changes'):
            relay.validate(self.plan, self.api)
        self.assertEqual(self.api.writes, [])

    def test_dispatch_must_be_main_and_exact_workflow_sha(self):
        env = {'GH_TOKEN': 'example', 'XO_PR_BASE_SHA': BASE, 'GITHUB_REPOSITORY': relay.REPO,
               'GITHUB_REF': 'refs/heads/main', 'GITHUB_REF_PROTECTED': 'true',
               'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_WORKFLOW_SHA': BASE, 'GITHUB_SHA': BASE}
        self.assertEqual(relay.protected_base(env), BASE)
        for field, value in (('GITHUB_REF', 'refs/heads/' + STAGE), ('GITHUB_REF_PROTECTED', 'false'),
                             ('GITHUB_WORKFLOW_SHA', HEAD), ('GITHUB_EVENT_NAME', 'pull_request')):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'protected main'):
                relay.protected_base(dict(env, **{field: value}))

    def test_open_is_exact_and_retry_does_not_write_again(self):
        self.assertEqual(relay.publish(self.plan, self.api), PULL_URL)
        self.assertEqual(relay.publish(self.plan, self.api), PULL_URL)
        self.assertEqual(self.api.writes, [
            ('git/refs', {'ref': 'refs/heads/' + DESTINATION, 'sha': HEAD}),
            ('pulls', {'base': 'main', 'head': DESTINATION, 'title': self.plan['title'],
                       'body': self.plan['body'] + f'\n\nStaged from `{STAGE}` at `{HEAD}`.'}),
        ])

    def test_closed_pull_does_not_recreate_deleted_ref(self):
        self.api.pulls = [self.api.pull('closed')]
        self.assertEqual(relay.publish(self.plan, self.api), PULL_URL)
        self.assertNotIn(DESTINATION, self.api.refs)
        self.assertEqual(self.api.writes, [])

    def test_preflight_reuses_merged_pull_after_staging_and_destination_are_deleted(self):
        self.api.pulls = [dict(self.api.pull('closed'), merged=True)]
        self.api.refs.clear()
        self.api.comparison = None
        self.assertEqual(relay.validate(self.plan, self.api), PULL_URL)
        self.assertEqual(len(self.api.calls), 1)
        self.assertEqual(self.api.writes, [])

    def test_preflight_reuses_open_pull_after_staging_is_deleted(self):
        self.api.pulls = [self.api.pull()]
        self.api.refs = {DESTINATION: HEAD}
        self.api.comparison = None
        self.assertEqual(relay.validate(self.plan, self.api), PULL_URL)
        self.assertEqual(self.api.calls[1:], [('git/ref/heads/' + DESTINATION, None)])
        self.assertEqual(self.api.writes, [])

    def test_a_moved_stage_does_not_write(self):
        self.api.refs[STAGE] = INTERMEDIATE
        with self.assertRaisesRegex(ValueError, 'no longer points'):
            relay.publish(self.plan, self.api)
        self.assertEqual(self.api.writes, [])

    def test_stage_move_after_ref_creation_does_not_open_pull(self):
        self.api.move_stage_after_ref = True
        with self.assertRaisesRegex(ValueError, 'no longer points'):
            relay.publish(self.plan, self.api)
        self.assertEqual([endpoint for endpoint, _ in self.api.writes], ['git/refs'])

    def test_a_different_live_destination_cannot_be_reused(self):
        self.api.refs[DESTINATION] = INTERMEDIATE
        with self.assertRaisesRegex(ValueError, 'different SHA'):
            relay.publish(self.plan, self.api)
        self.assertEqual(self.api.writes, [])

    def test_lost_write_acknowledgements_are_read_back_once(self):
        self.api.lost_ack = {'git/refs', 'pulls'}
        self.assertEqual(relay.publish(self.plan, self.api), PULL_URL)
        self.assertEqual([endpoint for endpoint, _ in self.api.writes], ['git/refs', 'pulls'])

    def test_incorrect_decider_actor_blocks_existing_pr_reuse(self):
        spoof = copy.deepcopy(self.api.pull())
        spoof['user']['id'] = 123
        self.api.pulls = [spoof]
        with self.assertRaisesRegex(ValueError, 'does not match the Decider'):
            relay.publish(self.plan, self.api)
        self.assertEqual(self.api.writes, [])


if __name__ == '__main__':
    unittest.main()
