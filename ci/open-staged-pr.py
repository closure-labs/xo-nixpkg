#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Open a Decider pull request using only immutable GitHub metadata."""
import argparse
from functools import cache
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlencode


REPO = 'closure-labs/xo-nixpkg'
REPO_ID = 1198726032
PREFIX = 'repos/' + REPO
BASE = 'main'
BOT = {'login': 'cl-decider[bot]', 'id': 344936881, 'type': 'Bot'}
DESTINATION_PREFIX = 'automation/cloud-pr-'
STAGING = re.compile(r'codex/staging/[a-z0-9](?:[a-z0-9-]{0,78}[a-z0-9])?')
PULL_REF = re.compile(r'refs/pull/([1-9][0-9]{0,9})/head')
SHA = re.compile(r'[0-9a-f]{40}')
MAX_COMMITS = 100
MAX_API_BYTES = 8 * 1024 * 1024
MAX_PLAN_BYTES = 20 * 1024


class ApiError(ValueError):
    """An API call failed or its acknowledgement was unavailable."""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(value):
    require(isinstance(value, str) and SHA.fullmatch(value), 'Expected a full lowercase Git SHA')
    return value


def bound_api_output():
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_API_BYTES, MAX_API_BYTES))


def api(endpoint, body=None, *, missing=False):
    method = 'POST' if body is not None else 'GET'
    args = ['gh', 'api', '--hostname', 'github.com', '--method', method, '--include', PREFIX + '/' + endpoint]
    if body is not None:
        args += ['--input', '-']
    with tempfile.TemporaryFile() as output:
        try:
            result = subprocess.run(args, input=None if body is None else json.dumps(body).encode(),
                                    stdout=output, stderr=subprocess.DEVNULL, timeout=30,
                                    preexec_fn=bound_api_output, check=False)
        except (OSError, subprocess.SubprocessError):
            raise ApiError(f'GitHub {method} request did not return an acknowledgement') from None
        if output.tell() >= MAX_API_BYTES:
            raise ApiError('GitHub API response exceeded its byte limit')
        output.seek(0)
        line = output.readline(8193)
        match = re.fullmatch(rb'HTTP/[0-9.]+ ([0-9]{3})[^\r\n]*\r?\n', line) if len(line) <= 8192 else None
        if not match:
            raise ApiError(f'GitHub {method} returned no valid HTTP status')
        status = int(match[1])
        if missing and status == 404:
            return None
        if result.returncode or status != (201 if body is not None else 200):
            raise ApiError(f'GitHub {method} request failed with HTTP {status}')
        headers = 0
        while True:
            line = output.readline(8193)
            headers += len(line)
            if not line or len(line) > 8192 or headers > 65536:
                raise ApiError('Invalid bounded GitHub API headers')
            if line in (b'\n', b'\r\n'):
                break
        try:
            return json.load(output)
        except (ValueError, RecursionError):
            raise ApiError('Invalid GitHub API response') from None


def branch_sha(call, branch, *, missing=False):
    value = call('git/ref/heads/' + branch, missing=missing)
    if value is None and missing:
        return None
    require(value.get('ref') == 'refs/heads/' + branch and value['object']['type'] == 'commit',
            'GitHub returned a different Git ref')
    return sha(value['object']['sha'])


def verify_created_branch(call, branch, head):
    # A successful POST can precede visibility on the read replica. Retry only
    # a missing ref, never a different commit, an API failure or the write.
    for delay in (0, 1, 2, 4):
        if delay:
            time.sleep(delay)
        observed = branch_sha(call, branch, missing=True)
        if observed is not None:
            require(observed == head, 'The new Decider branch points to a different SHA')
            return
    raise ValueError('The new Decider branch is not visible. Inspect GitHub before retrying')


def protected_base(env):
    base = sha(env.get('XO_PR_BASE_SHA'))
    require(env.get('GH_TOKEN'), 'The workflow GitHub token is required')
    require(env.get('GITHUB_REPOSITORY') == REPO and env.get('GITHUB_REF') == 'refs/heads/main'
            and env.get('GITHUB_REF_PROTECTED') == 'true' and env.get('GITHUB_EVENT_NAME') == 'workflow_dispatch'
            and env.get('GITHUB_WORKFLOW_SHA') == env.get('GITHUB_SHA') == base,
            'Expected the exact protected main workflow dispatch')
    return base


def request(plan):
    require(isinstance(plan, dict) and set(plan) == {'base', 'branch', 'head', 'title', 'body'},
            'Invalid staged pull request plan')
    require(isinstance(plan['branch'], str) and STAGING.fullmatch(plan['branch']),
            'Expected a staging branch under codex/staging/')
    sha(plan['base'])
    sha(plan['head'])
    title, body = plan['title'], plan['body']
    require(isinstance(title, str) and bool(title.strip()) and len(title.encode()) <= 200
            and not re.search(r'[\x00-\x1f\x7f]', title), 'Expected a short single-line pull request title')
    require(isinstance(body, str) and len(body.encode()) <= 8000
            and not re.search(r'[\x00-\x08\x0b-\x1f\x7f]', body), 'Expected a bounded pull request body')
    return plan


def stage_is_current(plan, call):
    require(branch_sha(call, plan['branch']) == plan['head'], 'The staging branch no longer points to the requested SHA')


def commit_tree(value):
    return sha(value['commit']['tree']['sha'])


def check_workflow_history(plan, call):
    compare = call(f"compare/{plan['base']}...{plan['head']}?per_page={MAX_COMMITS}")
    require(compare['base_commit']['sha'] == plan['base'] and compare['status'] in {'ahead', 'diverged'},
            'The staging commit has no changes relative to protected main')
    commits, count = compare['commits'], compare['total_commits']
    require(type(count) is int and 0 < count <= MAX_COMMITS and compare['ahead_by'] == count
            and isinstance(commits, list) and len(commits) == count,
            'The staged commit history is incomplete or exceeds the limit')
    heads = [sha(commit['sha']) for commit in commits]
    require(len(set(heads)) == count and heads[-1] == plan['head'],
            'GitHub returned a different staged commit history')
    base_tree = commit_tree(compare['merge_base_commit'])
    require(commit_tree(commits[-1]) != base_tree, 'The staged tree has no net changes')

    @cache
    def child_tree(parent, name):
        result = call('git/trees/' + parent)
        require(result['sha'] == parent and result['truncated'] is False and isinstance(result['tree'], list),
                'GitHub returned an incomplete or different Git tree')
        entries = [entry for entry in result['tree'] if entry['path'] == name]
        if not entries:
            return None
        require(len(entries) == 1 and entries[0]['type'] == 'tree' and entries[0]['mode'] == '040000',
                'A workflow directory must remain a Git tree')
        return sha(entries[0]['sha'])

    def workflow_tree(root):
        github = child_tree(root, '.github')
        return child_tree(github, 'workflows') if github else None

    expected = workflow_tree(commit_tree(compare['base_commit']))
    require(workflow_tree(base_tree) == expected,
            'Rebase the staging branch to include the protected workflow definitions')
    for commit in commits:
        require(workflow_tree(commit_tree(commit)) == expected,
                'Staged workflow edits require the workstation Decider path')


def verified_pull(pull, branch, head):
    number = pull['number']
    require(type(number) is int and number > 0 and pull['state'] in {'open', 'closed'}
            and pull['html_url'] == f'https://github.com/{REPO}/pull/{number}'
            and all(pull['user'].get(key) == value for key, value in BOT.items())
            and pull['base']['ref'] == BASE and pull['base']['repo']['full_name'] == REPO
            and pull['head']['ref'] == branch and pull['head']['repo']['full_name'] == REPO
            and pull['head']['sha'] == head, 'Pull request does not match the Decider, base, ref and exact SHA')
    return pull


def verified_pull_url(call, pull, branch, head):
    verified_pull(pull, branch, head)
    if pull['state'] == 'open':
        require(branch_sha(call, branch, missing=True) == head, 'Open pull request branch moved')
    return pull['html_url']


def read_existing_pull(call, branch, head):
    query = urlencode({'state': 'all', 'base': BASE, 'head': 'closure-labs:' + branch, 'per_page': 2})
    pulls = call('pulls?' + query)
    require(isinstance(pulls, list) and len(pulls) <= 1, 'Ambiguous Decider pull request inventory')
    return verified_pull_url(call, pulls[0], branch, head) if pulls else None


def validate(plan, call=api):
    request(plan)
    head = plan['head']
    existing = read_existing_pull(call, DESTINATION_PREFIX + head, head)
    if existing:
        return existing
    stage_is_current(plan, call)
    check_workflow_history(plan, call)
    return None


def publish(plan, call=api):
    request(plan)
    head = plan['head']
    branch = DESTINATION_PREFIX + head
    existing = read_existing_pull(call, branch, head)
    if existing:
        return existing

    destination = branch_sha(call, branch, missing=True)
    if destination is None:
        stage_is_current(plan, call)
        try:
            call('git/refs', {'ref': 'refs/heads/' + branch, 'sha': head})
        except ApiError:
            if branch_sha(call, branch, missing=True) != head:
                raise ValueError('Decider branch creation could not be verified') from None
        else:
            verify_created_branch(call, branch, head)
    else:
        require(destination == head, 'The reserved Decider branch has a different SHA')

    require(branch_sha(call, branch, missing=True) == head, 'The reserved Decider branch moved before PR creation')
    stage_is_current(plan, call)
    provenance = f"Staged from `{plan['branch']}` at `{head}`."
    body = plan['body'] + ('\n\n' if plan['body'] else '') + provenance
    try:
        created = call('pulls', {'base': BASE, 'head': branch, 'title': plan['title'], 'body': body})
    except ApiError:
        observed = read_existing_pull(call, branch, head)
        if observed is None:
            raise ValueError('Decider pull request creation could not be verified') from None
        return observed
    verified_pull(created, branch, head)
    stored = call(f"pulls/{created['number']}")
    require(stored['number'] == created['number'], 'GitHub read back a different pull request')
    return verified_pull_url(call, stored, branch, head)


def handoff_actor(plan, env):
    """Bind both steps to the original workflow dispatch, never to a staged branch."""
    require(set(plan) == {'base', 'branch', 'head', 'title', 'body'}
            and protected_base(env) == plan['base'] and env['GITHUB_REPOSITORY_ID'] == str(REPO_ID)
            and env['GITHUB_WORKFLOW_REF'] == REPO + '/.github/workflows/open-staged-pr.yml@refs/heads/main',
            'Expected the protected XO Decider workflow')
    match = PULL_REF.fullmatch(plan['branch'])
    require(match and plan['title'] == f'Review handoff for #{match[1]}' and plan['body'] == '',
            'Specify an exact pull ref, matching review handoff title and no body')
    event = json.loads(Path(env['GITHUB_EVENT_PATH']).read_bytes())
    inputs = event['inputs']
    require(inputs['stage_branch'] == plan['branch'] and inputs['stage_sha'] == sha(plan['head'])
            and inputs['title'] == plan['title'] and inputs.get('body', '') == '',
            'The handoff differs from the dispatch')
    actor = event['sender']
    require(actor['type'] == 'User' and type(actor['id']) is int and actor['id'] > 0
            and str(actor['id']) == env['GITHUB_ACTOR_ID'] and re.fullmatch('[A-Za-z0-9-]+', actor['login'])
            and actor['login'] == env['GITHUB_ACTOR'] == env['GITHUB_TRIGGERING_ACTOR'],
            'The original maintainer must dispatch the handoff')
    return int(match[1]), {key: actor[key] for key in ('type', 'id', 'login')}


def same_repo(side):
    return side['repo']['id'] == REPO_ID and side['repo']['full_name'] == REPO


def handoff_source(call, number, actor, base, head):
    role = call(f"collaborators/{actor['login']}/permission")
    require(role['role_name'] in ('maintain', 'admin')
            and all(role['user'][k] == v for k, v in actor.items()),
            'The dispatcher must be a current XO maintainer or administrator')
    source = call(f'pulls/{number}')
    branch = source['head']['ref']
    require(source['number'] == number and source['state'] == 'open' and source['draft'] is False
            and all(source['user'][k] == v for k, v in actor.items())
            and same_repo(source['base']) and same_repo(source['head'])
            and source['base']['ref'] == BASE and source['base']['sha'] == base
            and source['head']['sha'] == head and branch != BASE
            and re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_./-]*', branch)
            and not branch.startswith(('codex/staging/', 'automation/', 'decider/', 'gh-readonly-queue/'))
            and branch_sha(call, branch) == head and branch_sha(call, BASE) == base,
            'Expected your own ready, open XO code PR to current main at the exact head')
    return source


def handoff_scope(call, source, base, head):
    # A replacement must not discard blocking feedback, thread resolution or a native review.
    reviews = call(f"pulls/{source['number']}/reviews?per_page=100")
    require(source['review_comments'] == 0 and isinstance(reviews, list) and len(reviews) < 100
            and all(review['state'] == 'COMMENTED' for review in reviews),
            'Keep existing reviews and inline discussions on the original PR')
    # Bind the full file inventory to immutable commits, including the old side of renames.
    diff = call(f'compare/{base}...{head}?per_page={MAX_COMMITS}')
    files = diff['files']
    require(diff['base_commit']['sha'] == base and diff['status'] in ('ahead', 'diverged')
            and 0 < source['commits'] == diff['ahead_by'] == diff['total_commits'] == len(diff['commits']) <= MAX_COMMITS
            and diff['commits'][-1]['sha'] == head and 0 < len(files) == source['changed_files'] <= 300
            and len({item['filename'] for item in files}) == len(files),
            'Incomplete handoff history or changed-file inventory')
    for item in files:
        require(item['status'] != 'renamed' or item.get('previous_filename'), 'Missing rename origin')
        for name in {item['filename'], item.get('previous_filename', item['filename'])}:
            require(name and name != '.github/release-request.json' and not name.startswith('automation/decisions/'),
                    'Release requests and decision records cannot be handed off')


def review_handoff(plan, env, *, write, call=api):
    """Copy an existing maintainer PR head. Never import proposed code or modify an existing ref."""
    number, actor = handoff_actor(plan, env)
    base, head = plan['base'], plan['head']
    branch = f'decider/pr-{number}'
    source = handoff_source(call, number, actor, base, head)
    handoff_scope(call, source, base, head)
    query = urlencode({'state': 'all', 'head': 'closure-labs:' + branch, 'per_page': 2})
    pulls = call('pulls?' + query)
    require(isinstance(pulls, list) and len(pulls) <= 1, 'Ambiguous review handoff')

    def verify(pull):
        require(pull['state'] == 'open' and pull['draft'] is False and pull['number'] != number
                and same_repo(pull['head']) and same_repo(pull['base']) and pull['base']['sha'] == base,
                'Expected an open, ready handoff against current XO main')
        return verified_pull_url(call, pull, branch, head)

    if pulls:
        return verify(pulls[0])
    require(branch_sha(call, branch, missing=True) is None, 'Inspect the existing handoff ref before retrying')
    if not write:
        return None
    # Create only. A lost acknowledgement or orphan ref requires inspection, never a force push.
    handoff_source(call, number, actor, base, head)
    call('git/refs', {'ref': 'refs/heads/' + branch, 'sha': head})
    verify_created_branch(call, branch, head)
    current = handoff_source(call, number, actor, base, head)
    handoff_scope(call, current, base, head)
    body = (f'Review handoff for #{number} at `{head}`, requested by {actor["login"]}.\n\n'
            'Review this exact revision here. Source reviews do not transfer. '
            'Normal code-owner review, CI and the merge queue still apply.')
    # GitHub accepts a branch name, not an expected SHA, when opening a PR.
    require(branch_sha(call, branch) == head, 'The handoff branch moved before PR creation')
    created = call('pulls', {'base': BASE, 'head': branch, 'title': plan['title'], 'body': body})
    url = verify(created)
    require(verify(call(f"pulls/{created['number']}")) == url, 'The review handoff changed')
    handoff_source(call, number, actor, base, head)
    return url


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['validate', 'publish'])
    args = parser.parse_args()
    env = os.environ
    base = protected_base(env)
    path = Path(env['RUNNER_TEMP']) / 'xo-open-staged-pr.json'
    if args.operation == 'validate':
        plan = {'base': base, 'branch': env['XO_PR_STAGE_BRANCH'], 'head': env['XO_PR_STAGE_SHA'],
                'title': env['XO_PR_TITLE'], 'body': env.get('XO_PR_BODY', '')}
        existing = (review_handoff(plan, env, write=False) if PULL_REF.fullmatch(plan['branch'])
                    else validate(plan))
        if existing:
            print(existing)
            return
        with path.open('x', encoding='utf-8') as output:
            json.dump(plan, output, ensure_ascii=False)
    else:
        with path.open('rb') as source:
            data = source.read(MAX_PLAN_BYTES + 1)
        require(len(data) <= MAX_PLAN_BYTES, 'The staged pull request plan exceeds the byte limit')
        plan = json.loads(data)
        require(plan['base'] == base, 'The staged plan belongs to a different protected workflow SHA')
        if PULL_REF.fullmatch(plan['branch']):
            print(review_handoff(plan, env, write=True))
        else:
            print(publish(plan))


if __name__ == '__main__':
    try:
        main()
    except (ApiError, ValueError) as error:
        # API and domain errors use fixed messages, never untrusted GH output.
        print(str(error) if type(error) in (ApiError, ValueError) else 'Invalid staged pull request data',
              file=sys.stderr)
        raise SystemExit(1) from None
    except (KeyError, TypeError, AttributeError, OSError, RecursionError):
        print('Invalid staged pull request data or runner configuration', file=sys.stderr)
        raise SystemExit(1) from None
