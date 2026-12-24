# SPDX-License-Identifier: Apache-2.0
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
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

    @patch.object(relay.time, 'sleep')
    def test_new_branch_temporarily_missing_retries_only_the_read(self, sleep):
        def delayed(endpoint, body=None, **kwargs):
            if endpoint == 'git/ref/heads/' + DESTINATION and DESTINATION in self.api.refs and not sleep.called:
                return None
            return self.api(endpoint, body, **kwargs)
        self.assertEqual(relay.publish(self.plan, delayed), PULL_URL)
        sleep.assert_called_once_with(1)
        self.assertEqual([path for path, _ in self.api.writes], ['git/refs', 'pulls'])

    @patch.object(relay.time, 'sleep')
    def test_visibility_retries_are_bounded_and_never_accept_movement(self, sleep):
        with self.assertRaisesRegex(ValueError, 'not visible'):
            relay.verify_created_branch(self.api, DESTINATION, HEAD)
        self.assertEqual(sleep.call_count, 3)
        sleep.reset_mock()
        self.api.refs[DESTINATION] = INTERMEDIATE
        with self.assertRaisesRegex(ValueError, 'different SHA'):
            relay.verify_created_branch(self.api, DESTINATION, HEAD)
        sleep.assert_not_called()
        self.assertFalse(self.api.writes)

    def test_incorrect_decider_actor_blocks_existing_pr_reuse(self):
        spoof = copy.deepcopy(self.api.pull())
        spoof['user']['id'] = 123
        self.api.pulls = [spoof]
        with self.assertRaisesRegex(ValueError, 'does not match the Decider'):
            relay.publish(self.plan, self.api)
        self.assertEqual(self.api.writes, [])


class ReviewHandoffTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.event = Path(temp.name) / 'event.json'
        self.actor = {'login': 'maintainer', 'id': 123, 'type': 'User'}
        self.inputs = {'stage_branch': 'refs/pull/413/head', 'stage_sha': HEAD, 'title': 'Review handoff for #413'}
        self.event.write_text(json.dumps({'inputs': self.inputs, 'sender': self.actor}))
        self.env = dict(GITHUB_EVENT_PATH=str(self.event), RUNNER_TEMP=temp.name, GH_TOKEN='fixture',
                        GITHUB_ACTOR='maintainer', GITHUB_TRIGGERING_ACTOR='maintainer', GITHUB_ACTOR_ID='123',
                        GITHUB_REPOSITORY=relay.REPO, GITHUB_REPOSITORY_ID=str(relay.REPO_ID),
                        GITHUB_WORKFLOW_REF=relay.REPO + '/.github/workflows/open-staged-pr.yml@refs/heads/main',
                        GITHUB_REF='refs/heads/main', GITHUB_REF_PROTECTED='true', GITHUB_EVENT_NAME='workflow_dispatch',
                        GITHUB_SHA=BASE, GITHUB_WORKFLOW_SHA=BASE, XO_PR_BASE_SHA=BASE,
                        XO_PR_STAGE_BRANCH=self.inputs['stage_branch'], XO_PR_STAGE_SHA=HEAD, XO_PR_TITLE=self.inputs['title'])
        self.plan = dict(base=BASE, branch=self.inputs['stage_branch'], head=HEAD, title=self.inputs['title'], body='')
        repo = {'full_name': relay.REPO, 'id': relay.REPO_ID}
        self.branch = 'decider/pr-413'
        self.source = dict(number=413, state='open', draft=False, user=dict(self.actor), changed_files=1, commits=2,
                           base=dict(repo=dict(repo), ref='main', sha=BASE), review_comments=0,
                           head=dict(repo=dict(repo), ref='ci/change', sha=HEAD))
        self.role = {'role_name': 'maintain', 'user': dict(self.actor)}
        self.reviews = [{'state': 'COMMENTED'}]
        self.api = GitHubFixture()
        self.api.refs = {'main': BASE, 'ci/change': HEAD}
        self.api.comparison['files'] = [dict(filename='.github/workflows/ci.yml', status='modified')]
        self.pull = dict(copy.deepcopy(self.source), number=17, html_url=PULL_URL, user=dict(relay.BOT))
        self.pull['head']['ref'] = self.branch
        self.api.pull = lambda: self.pull
        self.after_create = lambda: None

    def call(self, endpoint, body=None, **kwargs):
        if endpoint == 'collaborators/maintainer/permission':
            return self.role
        if endpoint == 'pulls/413':
            return self.source
        if endpoint == 'pulls/413/reviews?per_page=100':
            return self.reviews
        if endpoint.startswith('pulls?'):
            self.assertEqual(parse_qs(urlsplit(endpoint).query),
                             {'state': ['all'], 'head': ['closure-labs:' + self.branch], 'per_page': ['2']})
            return self.api.pulls
        result = self.api(endpoint, body, **kwargs)
        if endpoint == 'git/refs':
            self.after_create()
        return result

    def handoff(self, write=True):
        return relay.review_handoff(self.plan, self.env, write=write, call=self.call)

    def test_dispatch_round_trip_and_exact_idempotent_reuse(self):
        # Exercise the actual two workflow entry points. No inputs are exported in the writer step.
        with patch.dict(relay.os.environ, self.env, clear=True), patch('builtins.print') as output, \
                patch.object(relay, 'review_handoff', side_effect=self.route):
            with patch.object(relay.sys, 'argv', ['relay', 'validate']):
                relay.main()
            output.assert_not_called()
            self.assertFalse(self.api.writes)
            for name in ('XO_PR_STAGE_BRANCH', 'XO_PR_STAGE_SHA', 'XO_PR_TITLE'):
                del relay.os.environ[name]
            with patch.object(relay.sys, 'argv', ['relay', 'publish']):
                relay.main()
            output.assert_called_once_with(PULL_URL)
        self.assertEqual(self.handoff(write=False), PULL_URL)
        self.assertEqual(self.handoff(), PULL_URL)
        self.assertEqual([path for path, _ in self.api.writes], ['git/refs', 'pulls'])
        self.assertEqual(self.api.writes[0][1], {'ref': 'refs/heads/' + self.branch, 'sha': HEAD})
        posted = self.api.writes[1][1]
        self.assertEqual((posted['head'], posted['base'], posted['title']), (self.branch, 'main', self.plan['title']))
        self.assertIn(HEAD, posted['body'])
        self.assertIn('#413', posted['body'])

    route_impl = staticmethod(relay.review_handoff)

    def route(self, plan, env, *, write):
        return self.route_impl(plan, env, write=write, call=self.call)

    def test_rejects_dispatch_and_actor_substitution_before_writes(self):
        for target, changes in (
            (self.env, {'GITHUB_REPOSITORY_ID': '2', 'GITHUB_ACTOR': 'other', 'GITHUB_TRIGGERING_ACTOR': 'other',
                        'GITHUB_ACTOR_ID': '999', 'GITHUB_REF_PROTECTED': 'false', 'GITHUB_WORKFLOW_REF': 'other'}),
            (self.plan, {'branch': 'refs/pull/0413/head', 'body': 'override', 'title': 'Other', 'head': INTERMEDIATE}),
            (self.role, {'role_name': 'write', 'user': dict(self.actor, id=999)}),
            (self.source, {'draft': True, 'state': 'closed', 'number': 414, 'user': dict(self.actor, id=999),
                           'review_comments': 1, 'commits': 3, 'changed_files': 2}),
            (self.source['head'], {'sha': BASE, 'repo': {'id': 42, 'full_name': relay.REPO}, 'ref': STAGE}),
            (self.source['base'], {'ref': 'other', 'sha': INTERMEDIATE, 'repo': {'id': 42}}),
            (self.api.refs, {'main': INTERMEDIATE, 'ci/change': INTERMEDIATE}),
        ):
            for name, value in changes.items():
                with self.subTest(field=name), patch.dict(target, {name: value}), self.assertRaises(ValueError):
                    self.handoff()
        self.assertFalse(self.api.writes)

    def test_staged_branches_cannot_be_handed_off_even_at_same_head(self):
        self.api.refs[STAGE] = HEAD
        self.source['head']['ref'] = STAGE
        with self.assertRaises(ValueError):
            self.handoff()
        self.assertFalse(self.api.writes)

    def test_rejects_release_and_archive_including_rename_sources(self):
        for name in ('.github/release-request.json', 'automation/decisions/security/entry.json'):
            for item in (dict(filename=name, status='added'), dict(filename='README.md', status='renamed',
                                                                    previous_filename=name)):
                self.api.comparison['files'] = [item]
                with self.subTest(item=item), self.assertRaises(ValueError):
                    self.handoff()
        self.assertFalse(self.api.writes)

    def test_rejects_formal_reviews_and_incomplete_inventory(self):
        for reviews in ([{'state': 'CHANGES_REQUESTED'}], [{'state': 'APPROVED'}], self.reviews * 100):
            self.reviews = reviews
            with self.assertRaises(ValueError):
                self.handoff()
        self.assertFalse(self.api.writes)

    def test_rejects_orphan_branch_even_at_same_sha(self):
        self.api.refs[self.branch] = HEAD
        with self.assertRaisesRegex(ValueError, 'existing handoff ref'):
            self.handoff()
        self.assertFalse(self.api.writes)

    def test_existing_pull_must_be_unique_ready_bot_owned_and_current(self):
        self.api.refs[self.branch] = HEAD
        for pulls in ([self.pull, self.pull], [dict(self.pull, state='closed')], [dict(self.pull, draft=True)],
                      [dict(self.pull, user=dict(relay.BOT, id=42))], [dict(self.pull, html_url='wrong')]):
            self.api.pulls = pulls
            with self.assertRaises(ValueError):
                self.handoff()
        self.assertFalse(self.api.writes)

    def test_rechecks_both_refs_before_opening(self):
        for branch in ('main', 'ci/change', self.branch):
            with self.subTest(branch=branch), patch.dict(self.api.refs):
                self.after_create = lambda: self.api.refs.update({branch: INTERMEDIATE})
                with self.assertRaises(ValueError):
                    self.handoff()
        self.assertEqual([path for path, _ in self.api.writes], ['git/refs'] * 3)

    def test_destination_move_during_final_scope_read_stops_before_pr(self):
        def race(endpoint, *args, **kwargs):
            if endpoint.startswith('compare/') and self.branch in self.api.refs:
                self.api.refs[self.branch] = INTERMEDIATE
            return self.call(endpoint, *args, **kwargs)
        with self.assertRaisesRegex(ValueError, 'branch moved before PR creation'):
            relay.review_handoff(self.plan, self.env, write=True, call=race)
        self.assertEqual([path for path, _ in self.api.writes], ['git/refs'])

    def test_ref_permission_denial_stops_without_fallback(self):
        attempts = []

        def denied(endpoint, body=None, **kwargs):
            if body is not None:
                attempts.append(endpoint)
                raise relay.ApiError('GitHub POST request failed with HTTP 403')
            return self.call(endpoint, **kwargs)
        with self.assertRaisesRegex(relay.ApiError, '403'):
            relay.review_handoff(self.plan, self.env, write=True, call=denied)
        self.assertEqual(attempts, ['git/refs'])
        self.assertNotIn(self.branch, self.api.refs)

    def test_no_second_write_on_ref_error(self):
        self.api.lost_ack.add('git/refs')
        with self.assertRaises(relay.ApiError):
            self.handoff()
        self.assertEqual([path for path, _ in self.api.writes], ['git/refs'])
        with self.assertRaises(ValueError):
            self.handoff()


if __name__ == '__main__':
    unittest.main()
