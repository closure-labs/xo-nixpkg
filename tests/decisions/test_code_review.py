# SPDX-License-Identifier: Apache-2.0
"""Restricted XO code authorization against live GitHub metadata fixtures."""
from copy import deepcopy
import unittest

from test_authority import HEAD  # Adds the protected controller directory to sys.path.
import code_review as review

REPO = 'closure-labs/xo-nixpkg'
DALE = {'login': 'declarative-dale', 'id': 52590374, 'type': 'User'}
OTHER = {'login': 'other', 'id': 17, 'type': 'User'}
BOT = {'login': 'cl-decider[bot]', 'id': 344936881, 'type': 'Bot'}
APPROVE = '/decider approve ' + HEAD
WITHDRAW = '/decider withdraw ' + HEAD
TEAM = 'orgs/closure-labs/teams/'
COLLABORATORS = f'repos/{REPO}/collaborators?affiliation=all'
REVIEWS = f'repos/{REPO}/pulls/7/reviews'


def row(user, *, state='APPROVED', body='', head=HEAD, review_id=10):
    return {'id': review_id, 'state': state, 'body': body, 'commit_id': head, 'user': user.copy()}


class GitHub:
    def __init__(self, *, author=BOT):
        self.pull = {'number': 7, 'state': 'open', 'user': author.copy(),
                     'base': {'ref': 'main', 'repo': {'full_name': REPO}},
                     'head': {'sha': HEAD, 'repo': {'full_name': REPO}}}
        self.reviews = [row(DALE)]
        self.teams = {
            slug: {'id': team_id, 'slug': slug, 'organization': {'login': 'closure-labs'}}
            for slug, team_id in [('maintainers', 20196828), ('super-admins', 20196962)]
        }
        self.members = {'maintainers': [], 'super-admins': [DALE.copy()]}
        self.memberships = {}
        self.roles = {user['login']: {'user': user.copy(), 'role_name': role}
                      for user, role in ((DALE, 'admin'), (OTHER, 'write'))}
        self.collaborators = [dict(DALE, role_name='admin')]
        self.calls = []

    def __call__(self, endpoint):
        self.calls.append(endpoint)
        if endpoint.startswith(TEAM):
            parts = endpoint.removeprefix(TEAM).split('/')
            slug = parts[0]
            if len(parts) == 1:
                return deepcopy(self.teams[slug])
            if parts[1].startswith('members?'):
                return deepcopy(self.members[slug])
            if parts[1] == 'memberships':
                return deepcopy(self.memberships.get((slug, parts[2]), {'state': 'active', 'role': 'member'}))
        if endpoint.startswith(COLLABORATORS):
            return deepcopy(self.collaborators)
        if endpoint.startswith(REVIEWS + '?'):
            return deepcopy(self.reviews)
        if endpoint.startswith(f'repos/{REPO}/collaborators/') and endpoint.endswith('/permission'):
            return deepcopy(self.roles[endpoint.split('/')[-2]])
        raise AssertionError(f'Unexpected API call: {endpoint}')

    def allow(self, allow_self_review=True, *, api=None, head=HEAD):
        return review.approval(api or self, REPO, self.pull, head, allow_self_review=allow_self_review)


class CodeReview(unittest.TestCase):
    def sole(self):
        api = GitHub(author=DALE)
        api.reviews = [row(DALE, state='COMMENTED', body=APPROVE)]
        return api

    def test_independent_native_review_from_either_pinned_team(self):
        for team in ('maintainers', 'super-admins'):
            for role in ('write', 'maintain', 'admin'):
                api = GitHub()
                api.reviews = [row(OTHER)]
                api.members[team].append(OTHER.copy())
                api.roles['other']['role_name'] = role
                with self.subTest(team=team, role=role):
                    self.assertEqual(api.allow(False), api.reviews[0])

    def test_independent_review_must_use_native_exact_head_state(self):
        api = GitHub()
        for record in (
            row(DALE, state='COMMENTED', body=APPROVE),
            row(DALE, head='b' * 40),
            row(BOT),
            row(OTHER),
        ):
            api.reviews = [record]
            with self.subTest(record=record), self.assertRaises(review.authority.HumanDecisionRequired):
                api.allow()

    def test_native_review_requires_active_membership_and_writable_role(self):
        api = GitHub()
        api.reviews = [row(OTHER)]
        api.members['maintainers'] = [OTHER.copy()]
        api.memberships[('maintainers', 'other')] = {'state': 'pending', 'role': 'member'}
        with self.assertRaises(review.authority.HumanDecisionRequired):
            api.allow()
        api.memberships.clear()
        api.roles['other']['role_name'] = 'read'
        with self.assertRaises(review.authority.HumanDecisionRequired):
            api.allow()

    def test_team_and_permission_response_identities_are_verified(self):
        api = GitHub()
        api.reviews = [row(OTHER)]
        api.members['maintainers'] = [OTHER.copy()]
        api.teams['maintainers']['id'] = 77
        with self.assertRaises(review.authority.AuthorityError):
            api.allow()
        api.teams['maintainers']['id'] = 20196828
        api.roles['other']['user']['id'] = 999
        with self.assertRaises(review.authority.AuthorityError):
            api.allow()
        api.roles['other']['user']['id'] = OTHER['id']
        api.members['maintainers'].append(OTHER.copy())
        with self.assertRaises(review.authority.AuthorityError):
            api.allow()

    def test_non_author_command_cannot_erase_native_changes_requested(self):
        api = GitHub()
        api.members['maintainers'] = [OTHER.copy()]
        api.reviews.extend([
            row(OTHER, state='CHANGES_REQUESTED', review_id=11),
            row(OTHER, state='COMMENTED', body=APPROVE, review_id=12),
        ])
        with self.assertRaises(review.authority.HumanDecisionRequired):
            api.allow()

    def test_sole_author_command_is_exact_and_explicitly_opted_in(self):
        api = self.sole()
        self.assertEqual(api.allow()['approvalMethod'], 'comment-review')
        with self.assertRaises(review.authority.HumanDecisionRequired):
            api.allow(False)
        for body in ('/decider approve aaaaaaa', '>' + APPROVE, APPROVE + '\nextra',
                     '/decider approve ' + 'b' * 40):
            api.reviews[0]['body'] = body
            with self.subTest(body=body), self.assertRaises(review.authority.HumanDecisionRequired):
                api.allow()
        api.reviews[0].update(body=APPROVE, commit_id='b' * 40)
        with self.assertRaises(review.authority.HumanDecisionRequired):
            api.allow()

    def test_no_self_approval_for_native_review_forks_or_other_users(self):
        for case in ('native', 'fork', 'author', 'reviewer'):
            api = self.sole()
            if case == 'native':
                api.reviews[0].update(state='APPROVED', approvalMethod='comment-review')
            elif case == 'fork':
                api.pull['head']['repo']['full_name'] = 'declarative-dale/xo-nixpkg'
            elif case == 'author':
                api.pull['user']['id'] = OTHER['id']
            else:
                api.reviews[0]['user']['login'] = OTHER['login']
            with self.subTest(case=case), self.assertRaises(review.authority.HumanDecisionRequired):
                api.allow()

    def test_later_withdrawal_dismissal_or_changes_request_revokes(self):
        for state, body in (('COMMENTED', WITHDRAW), ('DISMISSED', ''), ('CHANGES_REQUESTED', '')):
            api = self.sole()
            api.reviews.append(row(DALE, state=state, body=body, review_id=11))
            with self.subTest(state=state), self.assertRaises(review.authority.HumanDecisionRequired):
                api.allow()
            api.reviews.append(row(DALE, state='COMMENTED', body=APPROVE, review_id=12))
            self.assertEqual(api.allow()['id'], 12)

    def test_extra_team_member_collaborator_or_access_loss_prevents_self_review(self):
        for case in ('super-admin', 'repo-maintain', 'repo-admin', 'unknown-role', 'pending', 'write'):
            api = self.sole()
            if case == 'super-admin':
                api.members['super-admins'].append(OTHER.copy())
            elif case.startswith('repo-'):
                api.collaborators.append(dict(OTHER, role_name=case.removeprefix('repo-')))
            elif case == 'unknown-role':
                api.collaborators.append(dict(OTHER, role_name='custom'))
            elif case == 'pending':
                api.memberships[('super-admins', DALE['login'])] = {'state': 'pending', 'role': 'member'}
            else:
                api.roles[DALE['login']]['role_name'] = 'write'
            with self.subTest(case=case), self.assertRaises(review.authority.AuthorityError):
                api.allow()

    def test_late_eligible_independent_review_succeeds_when_sole_exception_unavailable(self):
        api = self.sole()
        api.members['super-admins'].append(OTHER.copy())
        api.collaborators.append(dict(OTHER, role_name='maintain'))
        api.reviews.append(row(OTHER, review_id=11))
        self.assertEqual(api.allow()['id'], 11)

    def test_write_collaborator_disables_exception_only_if_an_eligible_code_owner(self):
        api = self.sole()
        api.collaborators.append(dict(OTHER, role_name='write'))
        self.assertEqual(api.allow()['id'], 10)
        api.members['maintainers'].append(OTHER.copy())
        with self.assertRaises(review.authority.HumanDecisionRequired):
            api.allow()
        api.memberships[('maintainers', OTHER['login'])] = {'state': 'pending', 'role': 'member'}
        self.assertEqual(api.allow()['id'], 10)

    def test_review_and_rosters_fail_closed_when_reads_are_incomplete(self):
        for blocked in (COLLABORATORS, TEAM + 'super-admins/members?', REVIEWS):
            api = self.sole()

            def unavailable(endpoint):
                if endpoint.startswith(blocked):
                    raise review.authority.AuthorityError('API access lost')
                return api(endpoint)

            with self.subTest(blocked=blocked), self.assertRaises(review.authority.AuthorityError):
                api.allow(api=unavailable)

    def test_second_page_collaborator_is_included(self):
        api = self.sole()
        readers = [{'login': f'reader-{i}', 'id': i + 100, 'type': 'User', 'role_name': 'read'} for i in range(99)]

        def paginated(endpoint):
            if endpoint == COLLABORATORS + '&per_page=100&page=1':
                return api.collaborators + readers
            if endpoint == COLLABORATORS + '&per_page=100&page=2':
                return [dict(OTHER, role_name='maintain')]
            return api(endpoint)

        with self.assertRaises(review.authority.HumanDecisionRequired):
            api.allow(api=paginated)

    def test_role_loss_and_collaborator_drift_during_verification_block(self):
        for changed in ('role', 'roster', 'team'):
            api = self.sole()
            counts = {}

            def drift(endpoint):
                counts[endpoint] = counts.get(endpoint, 0) + 1
                if counts[endpoint] == 2:
                    if changed == 'role' and endpoint.endswith('/permission'):
                        api.roles[DALE['login']]['role_name'] = 'write'
                    elif changed == 'roster' and endpoint.startswith(COLLABORATORS):
                        api.collaborators.append(dict(OTHER, role_name='maintain'))
                    elif changed == 'team' and endpoint.startswith(TEAM + 'super-admins/members?'):
                        api.members['super-admins'].append(OTHER.copy())
                return api(endpoint)

            with self.subTest(changed=changed), self.assertRaises(review.authority.AuthorityError):
                api.allow(api=drift)

    def test_pr_context_cannot_be_missing_or_stale(self):
        api = self.sole()
        for mutation in ({'base': None}, {'state': 'closed'}, {'head': {'sha': 'b' * 40}}):
            pull = dict(api.pull, **mutation)
            with self.subTest(mutation=mutation), self.assertRaises(review.authority.AuthorityError):
                review.approval(api, REPO, pull, HEAD, allow_self_review=True)


if __name__ == '__main__':
    unittest.main()
