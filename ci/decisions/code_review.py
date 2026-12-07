# SPDX-License-Identifier: Apache-2.0
"""Live exact-head code review authority for the XO repository."""
import re

import decision_authority as authority
from review_protocol import effective_review

REPOSITORY = 'closure-labs/xo-nixpkg'
MAINTAINERS = 'maintainers'
MAINTAINERS_ID = 20196828
SOLE_LOGIN = 'declarative-dale'
SOLE_ID = 52590374
LOGIN = re.compile(r'[A-Za-z0-9-]+')
BOT_LOGIN = re.compile(r'[A-Za-z0-9-]+\[bot\]')
MAINTAIN_ROLES = {'maintain', 'admin'}
REVIEW_ROLES = MAINTAIN_ROLES | {'write'}
COLLABORATOR_ROLES = REVIEW_ROLES | {'read', 'triage'}
REPOSITORY_ROLES = COLLABORATOR_ROLES | {'none'}
NATIVE_STATES = {'APPROVED', 'CHANGES_REQUESTED', 'DISMISSED'}


def identity(user):
    if not isinstance(user, dict):
        raise authority.AuthorityError('Missing authenticated GitHub user')
    kind, login, user_id = user.get('type'), user.get('login'), user.get('id')
    if (kind not in ('User', 'Bot') or not isinstance(login, str)
            or not (LOGIN.fullmatch(login) or kind == 'Bot' and BOT_LOGIN.fullmatch(login))
            or type(user_id) is not int or user_id < 1):
        raise authority.AuthorityError('Invalid immutable GitHub user identity')
    return kind, login.lower(), user_id


def team_endpoint(slug):
    return f'orgs/{authority.APPROVER_ORG}/teams/{slug}'


def maintainers(api):
    endpoint = team_endpoint(MAINTAINERS)
    team = api(endpoint)
    if (not isinstance(team, dict) or type(team.get('id')) is not int or team['id'] != MAINTAINERS_ID
            or team.get('slug') != MAINTAINERS or not isinstance(team.get('organization'), dict)
            or team['organization'].get('login') != authority.APPROVER_ORG):
        raise authority.AuthorityError('Cannot authenticate the pinned Maintainers review team')
    members, ids = {}, set()
    for user in authority.collection(api, endpoint + '/members?role=all'):
        kind, login, user_id = identity(user)
        if kind != 'User' or login in members or user_id in ids:
            raise authority.AuthorityError('Invalid complete Maintainers membership inventory')
        members[login] = user_id
        ids.add(user_id)
    return members


def active_member(api, slug, members, login, user_id):
    if login not in members:
        return False
    if members[login] != user_id:
        raise authority.AuthorityError('Reviewer differs from the authenticated team member')
    membership = api(f'{team_endpoint(slug)}/memberships/{login}')
    if (not isinstance(membership, dict) or membership.get('state') not in ('active', 'pending')
            or membership.get('role') not in ('member', 'maintainer')):
        raise authority.AuthorityError('Invalid current review-team membership')
    return membership['state'] == 'active'


def repository_role(api, repository, user):
    _, login, _ = identity(user)
    permission = api(f'repos/{repository}/collaborators/{login}/permission')
    if not isinstance(permission, dict) or identity(permission.get('user')) != identity(user):
        raise authority.AuthorityError('Repository permission identity differs from the reviewer')
    role = permission.get('role_name', permission.get('permission'))
    if not isinstance(role, str) or role not in REPOSITORY_ROLES:
        raise authority.AuthorityError('Unknown effective reviewer repository role')
    return role


def code_owner(api, repository, user, super_admins, reviewers):
    _, login, user_id = identity(user)
    member = (active_member(api, authority.APPROVER_TEAM, super_admins, login, user_id)
              or active_member(api, MAINTAINERS, reviewers, login, user_id))
    return member and repository_role(api, repository, user) in REVIEW_ROLES


def sole_roster(api, repository, super_admins, reviewers):
    if super_admins != {SOLE_LOGIN: SOLE_ID}:
        raise authority.HumanDecisionRequired('Independent review required when Super Admins membership changes')
    rows = authority.collection(api, f'repos/{repository}/collaborators?affiliation=all')
    roster, logins, repository_maintainers = {}, set(), set()
    for user in rows:
        kind, login, user_id = identity(user)
        role = user.get('role_name')
        if user_id in roster or login in logins or not isinstance(role, str) or role not in COLLABORATOR_ROLES:
            raise authority.AuthorityError('Incomplete or ambiguous repository collaborator inventory')
        roster[user_id] = (kind, login, role)
        logins.add(login)
        if kind == 'User' and role in MAINTAIN_ROLES:
            repository_maintainers.add((login, user_id))
    if repository_maintainers != {(SOLE_LOGIN, SOLE_ID)}:
        raise authority.HumanDecisionRequired('Independent review required unless Dale is the only repository maintainer')
    for user_id, (kind, login, role) in roster.items():
        if kind == 'User' and role == 'write' and active_member(api, MAINTAINERS, reviewers, login, user_id):
            raise authority.HumanDecisionRequired('Independent review required when another eligible code owner is available')
    return roster


def review_records(api, repository, number, head, author, self_allowed):
    latest, records = {}, set()
    self_review, self_review_id = None, 0
    for review in authority.collection(api, f'repos/{repository}/pulls/{number}/reviews'):
        if not isinstance(review, dict) or type(review.get('id')) is not int or review['id'] < 1:
            raise authority.AuthorityError('Invalid authenticated PR review record')
        review_id = review['id']
        if review_id in records:
            raise authority.AuthorityError('Duplicate authenticated PR review ID')
        records.add(review_id)
        state = review.get('state')
        if state not in ('COMMENTED', 'APPROVED', 'CHANGES_REQUESTED', 'DISMISSED'):
            continue
        reviewer = identity(review.get('user'))
        if reviewer[0] == 'Bot':
            continue
        if reviewer[1] == author[1] or reviewer[2] == author[2]:
            if self_allowed and reviewer == author and review_id > self_review_id:
                try:
                    candidate = effective_review(review, head)
                except ValueError as error:
                    raise authority.AuthorityError(str(error)) from error
                if candidate is not None:
                    self_review_id = review_id
                    self_review = candidate if state == 'COMMENTED' and candidate['state'] == 'APPROVED' else None
            continue
        if state in NATIVE_STATES:
            prior = latest.get(reviewer[2])
            if prior is not None and identity(prior['user']) != reviewer:
                raise authority.AuthorityError('Conflicting immutable PR reviewer identity')
            if prior is None or review_id > prior['id']:
                latest[reviewer[2]] = review
    return list(latest.values()), self_review


def approval(api, repository, pull, head, *, allow_self_review):
    """Require an independent native code-owner review or the pinned sole-author acknowledgement."""
    if repository != REPOSITORY or not isinstance(pull, dict):
        raise authority.AuthorityError('Code review requires an exact open XO main PR')
    base, candidate = pull.get('base'), pull.get('head')
    target_repository = base.get('repo') if isinstance(base, dict) else None
    if (type(pull.get('number')) is not int
            or pull['number'] < 1 or not isinstance(head, str) or not authority.SHA.fullmatch(head)
            or pull.get('state') != 'open' or not isinstance(target_repository, dict)
            or base.get('ref') != 'main' or target_repository.get('full_name') != repository
            or not isinstance(candidate, dict) or candidate.get('sha') != head):
        raise authority.AuthorityError('Code review requires an exact open XO main PR')
    author = identity(pull.get('user'))
    source = candidate.get('repo')
    self_allowed = (allow_self_review is True and author == ('User', SOLE_LOGIN, SOLE_ID)
                    and isinstance(source, dict) and source.get('full_name') == repository)
    reviews, self_review = review_records(api, repository, pull['number'], head, author, self_allowed)
    review_required = 'An independent native code-owner review is required for the exact PR head'
    if not reviews and self_review is None:
        raise authority.HumanDecisionRequired(review_required)
    super_admins = authority.approver_members(api)
    reviewers = maintainers(api)
    approved = []
    for review in reviews:
        if not code_owner(api, repository, review['user'], super_admins, reviewers):
            continue
        if review['state'] == 'CHANGES_REQUESTED':
            raise authority.HumanDecisionRequired('An eligible code owner has unresolved requested changes')
        if review['state'] == 'APPROVED' and review.get('commit_id') == head:
            approved.append(review)
    if approved:
        selected = max(approved, key=lambda review: review['id'])
        if (authority.approver_members(api) != super_admins or maintainers(api) != reviewers
                or not code_owner(api, repository, selected['user'], super_admins, reviewers)):
            raise authority.AuthorityError('Code owner identity or access changed during review verification')
        return selected
    if self_review is None:
        raise authority.HumanDecisionRequired(review_required)
    roster = sole_roster(api, repository, super_admins, reviewers)
    user = self_review['user']
    if (not active_member(api, authority.APPROVER_TEAM, super_admins, SOLE_LOGIN, SOLE_ID)
            or repository_role(api, repository, user) not in MAINTAIN_ROLES):
        raise authority.HumanDecisionRequired('Sole-maintainer acknowledgement requires active maintain/admin access')
    if (authority.approver_members(api) != super_admins or maintainers(api) != reviewers
            or sole_roster(api, repository, super_admins, reviewers) != roster
            or not active_member(api, authority.APPROVER_TEAM, super_admins, SOLE_LOGIN, SOLE_ID)
            or repository_role(api, repository, user) not in MAINTAIN_ROLES):
        raise authority.AuthorityError('Sole-maintainer identity or access changed during review verification')
    return self_review
