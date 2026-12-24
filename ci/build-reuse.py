#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Collect sandboxed CI builds and reuse independently authenticated exact NARs."""
import argparse
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import tempfile
import time
import sys
sys.path.insert(0, str(Path(__file__).with_name('decisions')))
import operations

REPOSITORY = 'closure-labs/xo-nixpkg'
WORKFLOW = '.github/workflows/ci.yml'
# These exact reviewed workflows disable PR receipt export and PR attestation.
# New workflow versions conservatively retain historical discovery until reviewed.
NO_PR_RECEIPT_WORKFLOWS = frozenset({
    '9bb58a9672874320546752f5f3f19264a465d9bd858fb2f1274ce69527f35282',
    '60131a500c8cf4274142617cc2356d9cba6e288af73c3541c15f989ed3ae7d5b',
    'e87c94f3313406676c6597dae716ba9e5cd0cda406dafcba30c0da0e620388fe',
    '7188f8ae88246f17dc317abade2898bdcef550339702741313db40b277ed7c88',
    '8e1d6ea2bf2d5e2c4ecb1ebc7ecb780f66c4afb9a7e5775f4a721894cc2561e0',
})
SHA = re.compile(r'[a-f0-9]{40}')
STORE = re.compile(r'/nix/store/[a-z0-9]{32}-[^/\s]+')
ATTRIBUTES = {
    'xo-latest': 'latest', 'xo-stable': 'stable', 'xo-rolling': 'rolling',
    'libvhdi': 'libvhdi', 'supply-protector-latest': 'supply-protector-latest',
    'supply-protector-stable': 'supply-protector-stable',
    'supply-protector-rolling': 'supply-protector-rolling',
    'automation-runtime': 'automation-runtime',
}


class UnavailableProducer(ValueError):
    """Optional historical run metadata cannot authenticate this cache candidate."""


def require(value, message):
    if not value:
        raise ValueError(message)


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def read_json(path):
    path = Path(path)
    require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 4 * 1024**2,
            'Missing, nonregular or oversized reuse receipt')
    return json.loads(path.read_text())


def command(args, **kwargs):
    if args[0] == 'gh':
        limit = 30 if args[1:2] == ['api'] else 90
        if args[1:3] == ['run', 'download'] and '--name' in args and 'payload' in args[args.index('--name') + 1]:
            limit = 180
        return operations.run(args, capture_output=True, text=True, check=True, timeout=limit, **kwargs).stdout.strip()
    if args[1:3] == ['store', 'verify'] or 'eval' in args:
        return operations.run(args, capture_output=True, text=True, check=True, timeout=600, **kwargs).stdout.strip()
    return subprocess.check_output(args, text=True, **kwargs).strip()


def api(path):
    return json.loads(command(['gh', 'api', path]))


def git(root, *args):
    return command(['git', '-c', 'core.hooksPath=/dev/null', '-C', str(root), *args])


def trusted_cache_policy():
    """Read only the cache policy embedded in the protected packaged launcher."""
    source = os.environ.get('XO_NIXPKG_TRUSTED_CACHE_POLICY', '')
    require(isinstance(source, str) and STORE.fullmatch(source), 'Pinned trusted cache policy required')
    path = Path(source)
    require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 4096,
            'Missing, nonregular or oversized trusted cache policy')
    return validate_trusted_cache_policy(json.loads(path.read_text()))


def validate_trusted_cache_policy(policy):
    require(isinstance(policy, dict) and set(policy) == {'schema', 'name', 'url', 'publicKey'}
            and type(policy['schema']) is int and policy['schema'] == 1,
            'Invalid trusted cache policy schema')
    name, url, key = (policy[field] for field in ('name', 'url', 'publicKey'))
    require(isinstance(name, str) and re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', name),
            'Invalid trusted cache name')
    host = name + '.cachix.org'
    require(isinstance(url, str) and url in ('https://' + host, 'https://' + host + '/'),
            'Invalid trusted cache HTTPS URL')
    match = re.fullmatch(re.escape(host) + r'-1:([A-Za-z0-9+/]{43}=)', key) if isinstance(key, str) else None
    require(match is not None, 'Trusted cache key does not match its host')
    decoded = base64.b64decode(match[1], validate=True)
    require(len(decoded) == 32 and base64.b64encode(decoded).decode() == match[1],
            'Invalid trusted cache public key')
    return policy


def child_environment(directory):
    """Candidate evaluation cannot read inherited tokens, HOME or Nix settings."""
    cache = trusted_cache_policy()
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'nix').mkdir(exist_ok=True)
    (directory / 'nix/nix.conf').write_text('')
    environment = {key: os.environ[key] for key in
                   ('PATH', 'SSL_CERT_FILE', 'NIX_SSL_CERT_FILE', 'LANG', 'LC_ALL')
                   if key in os.environ}
    environment.update(HOME=str(directory), XDG_CONFIG_HOME=str(directory / 'config'),
                       XDG_CACHE_HOME=str(directory / 'cache'),
                       NIX_CONF_DIR=str(directory / 'nix'), NIX_USER_CONF_FILES='/dev/null',
                       NIX_CONFIG='experimental-features = nix-command flakes\n'
                                  'accept-flake-config = false\nsandbox = true\nbuilders =\n'
                                  'require-sigs = true\n'
                                  f'extra-substituters = {cache["url"]}\n'
                                  f'extra-trusted-public-keys = {cache["publicKey"]}\n',
                       GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                       GIT_TERMINAL_PROMPT='0')
    return environment


def nix_arguments(*args):
    binary = os.environ['XO_NIXPKG_TRUSTED_NIX']
    require(binary.startswith('/nix/store/') and binary.endswith('/bin/nix'), 'Pinned native Nix required')
    return [binary, *args, '--no-accept-flake-config', '--option', 'sandbox', 'true',
            '--option', 'builders', '', '--option', 'pure-eval', 'true',
            '--option', 'allow-unsafe-native-code-during-evaluation', 'false']


def nix(environment, *args):
    return command(nix_arguments(*args), env=environment)


def identities(candidate, environment, names):
    """Evaluate exactly the requested packages together in the protected evaluator."""
    if not names:
        return {}
    require(len(names) == len(set(names)) and set(names) <= ATTRIBUTES.keys(), 'Unknown or duplicate output')
    # Only trusted constant attribute names enter the Nix expression.
    attrs = ' '.join(json.dumps(ATTRIBUTES[name]) for name in names)
    expression = ('p: builtins.map (a: let pkg = builtins.getAttr a p; in '
                  '{ storePath = pkg.outPath; derivation = pkg.drvPath; }) [ ' + attrs + ' ]')
    results = json.loads(nix(environment, 'eval', '--json', '--no-write-lock-file',
                             'git+file://' + str(candidate) + '#packages.x86_64-linux',
                             '--apply', expression))
    require(isinstance(results, list) and len(results) == len(names), 'Incomplete evaluated output identities')
    outputs = {}
    for name, item in zip(names, results, strict=True):
        require(isinstance(item, dict) and set(item) == {'storePath', 'derivation'}
                and STORE.fullmatch(item['storePath']) and STORE.fullmatch(item['derivation'])
                and item['derivation'].endswith('.drv'), 'Invalid evaluated output identity')
        outputs[name] = dict(item, attribute='packages.x86_64-linux.' + ATTRIBUTES[name])
    return outputs


def built_outputs(candidate, environment, results):
    selected = [item for item in results if item['name'] in ATTRIBUTES]
    outputs = identities(candidate, environment, [item['name'] for item in selected])
    if not outputs:
        return {}, {}
    for item in selected:
        require(item['status'] == 'success' and item['outputs'] == [outputs[item['name']]['storePath']],
                'Built/evaluated output mismatch')
    paths = sorted({item['storePath'] for item in outputs.values()})
    metadata = json.loads(nix(environment, 'path-info', '--json', *paths))
    # Old Nix emits a list. Neither format guarantees the requested order.
    if isinstance(metadata, list):
        require(len(metadata) == len(paths), 'Wrong metadata count')
        metadata = {item['path']: item for item in metadata}
    require(isinstance(metadata, dict) and set(metadata) == set(paths), 'Unexpected output paths')
    for item in outputs.values():
        entry = metadata[item['storePath']]
        require(isinstance(entry, dict) and entry.get('path', item['storePath']) == item['storePath']
                and re.fullmatch(r'sha256-[A-Za-z0-9+/]{43}=', entry.get('narHash', '')),
                'Invalid output metadata')
        item['narHash'] = entry['narHash']
    return outputs, metadata


def queue_exports(environment, outputs, metadata):
    """Omit only XO-signed roots from optional queue transport, never from validation."""
    key = trusted_cache_policy()['publicKey']
    signer = key.split(':', 1)[0] + ':'
    signed = set()
    for item in outputs.values():
        path = item['storePath']
        entry = metadata[path]
        # Nix can trust content-addressed paths without a signature.
        if entry.get('ca') is not None or entry.get('ultimate') is True:
            continue
        signatures = entry.get('signatures')
        if isinstance(signatures, list) and any(isinstance(s, str) and s.startswith(signer) for s in signatures):
            signed.add(path)
    if not signed:
        return outputs
    # A signer name is only a hint. Check the local signatures in one offline
    # call, with the protected key alone. This chooses what NOT to upload.
    # Imported payloads still undergo separate recursive content verification.
    nix(environment, 'store', 'verify', '--offline', '--no-contents', '--sigs-needed', '1',
        '--option', 'trusted-public-keys', key, *sorted(signed))
    return {name: item for name, item in outputs.items() if item['storePath'] not in signed}


def transport():
    source = os.environ['XO_NIXPKG_DISTRIBUTION_CACHE_SOURCE']
    spec = importlib.util.spec_from_file_location('distribution_transport', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True, indent=2) + '\n')


def blob(repository, revision, path):
    value = api(f'repos/{repository}/contents/{path}?ref={revision}')
    require(value.get('type') == 'file' and value.get('encoding') == 'base64', 'Missing trusted source blob')
    return hashlib.sha256(base64.b64decode(value['content'], validate=False)).hexdigest()


def producer(receipt, controller, tree):
    """Validate historical provenance; a receipt never supplies its own authority."""
    require(isinstance(receipt, dict) and receipt.get('schema') == 2
            and receipt.get('repository') == REPOSITORY, 'Invalid reuse receipt identity')
    binding = receipt.get('repositorySecretPolicy')
    require(isinstance(binding, dict) and set(binding) == {'policyId', 'policySha256'}
            and isinstance(binding['policyId'], str)
            and re.fullmatch(r'[a-z][a-z0-9-]{0,127}', binding['policyId'])
            and isinstance(binding['policySha256'], str)
            and re.fullmatch(r'[0-9a-f]{64}', binding['policySha256']),
            'Invalid reuse policy binding')
    require(receipt.get('tree') == tree and receipt.get('system') == 'x86_64-linux', 'Reuse tree/platform mismatch')
    for key in ('source', 'controller'):
        require(isinstance(receipt.get(key), str) and SHA.fullmatch(receipt[key]), 'Invalid reuse revision')
    require(type(receipt.get('runId')) is int and receipt['runId'] > 0
            and type(receipt.get('runAttempt')) is int and receipt['runAttempt'] > 0,
            'Invalid reuse run identity')
    require(receipt.get('workflow') == WORKFLOW and receipt.get('event') in
            ('pull_request', 'merge_group', 'workflow_dispatch'), 'Invalid reuse workflow/event')
    ref = receipt.get('ref', '')
    patterns = {'pull_request': r'refs/pull/[0-9]+/merge',
                'merge_group': r'refs/heads/gh-readonly-queue/main/.+',
                'workflow_dispatch': r'refs/heads/main'}
    require(isinstance(ref, str) and re.fullmatch(patterns[receipt['event']], ref), 'Invalid reuse source ref')
    run = api(f'repos/{REPOSITORY}/actions/runs/{receipt["runId"]}/attempts/{receipt["runAttempt"]}')
    require(run.get('id') == receipt['runId'] and run.get('run_attempt') == receipt['runAttempt']
            and run.get('status') == 'completed' and run.get('conclusion') == 'success'
            and run.get('repository', {}).get('full_name') == REPOSITORY
            and run.get('head_repository', {}).get('full_name') == REPOSITORY
            and run.get('event') == receipt['event'] and run.get('path', '').split('@')[0] == WORKFLOW,
            'Untrusted/incomplete reuse producer')
    source = api(f'repos/{REPOSITORY}/git/commits/{receipt["source"]}')
    require(source.get('sha') == receipt['source'] and source.get('tree', {}).get('sha') == tree,
            'Reuse commit/tree mismatch')
    parents = [item['sha'] for item in source.get('parents', [])]
    require(run.get('head_sha') == receipt['source'] or
            (receipt['event'] == 'pull_request' and len(parents) == 2 and run.get('head_sha') in parents),
            'Reuse run does not identify the built commit')
    if receipt['event'] == 'pull_request':
        pulls = run.get('pull_requests', [])
        # GitHub may omit a merged PR's historical run association. Never infer
        # its protected base from today's mutable PR state; try another cache.
        if pulls == []:
            raise UnavailableProducer('Reuse run must identify one protected-base PR: historical association unavailable')
        require(isinstance(pulls, list) and len(pulls) == 1, 'Reuse run must identify one protected-base PR')
        base, head = pulls[0].get('base', {}), pulls[0].get('head', {})
        repo_url = f'https://api.github.com/repos/{REPOSITORY}'
        require(base.get('ref') == 'main' and base.get('sha') == receipt['controller']
                and base.get('repo', {}).get('url') == repo_url
                and head.get('repo', {}).get('url') == repo_url
                and head.get('sha') == run.get('head_sha')
                and parents == [receipt['controller'], head.get('sha')],
                'Reuse PR controller differs from the actual protected base')
    elif receipt['event'] == 'merge_group':
        require(run.get('head_branch') == ref.removeprefix('refs/heads/')
                and parents and parents[0] == receipt['controller']
                and ref.endswith('-' + receipt['controller']),
                'Reuse merge queue controller differs from its exact base')
    else:
        require(run.get('head_branch') == 'main' and receipt['controller'] == receipt['source'],
                'Reuse dispatch controller must be the exact main revision')
    current = api(f'repos/{REPOSITORY}/git/ref/heads/main')['object']['sha']
    ancestry = api(f'repos/{REPOSITORY}/compare/{receipt["controller"]}...{current}').get('status')
    if receipt['event'] == 'merge_group' and ancestry in ('behind', 'diverged'):
        # A speculative queue base can produce the exact tree through a
        # different merge order. Skip its receipt without importing any bytes.
        raise UnavailableProducer('Reuse queue controller is outside protected main ancestry')
    require(ancestry in ('ahead', 'identical'), 'Reuse controller was not protected main')
    historical_workflow = blob(REPOSITORY, receipt['controller'], WORKFLOW)
    require(receipt.get('workflowSha256') == historical_workflow
            and blob(REPOSITORY, receipt['source'], WORKFLOW) == historical_workflow,
            'Candidate workflow differs from historical protected controller')
    require(receipt.get('launcherSha256') == blob(REPOSITORY, receipt['controller'], 'ci/build-reuse.py'),
            'Reuse launcher differs from historical protected controller')
    return run


def compatible_producer(receipt, controller):
    # Apply only after historical provenance, signature and output validation.
    # Legitimate protected-controller upgrades make old bytes ineligible.
    if receipt['repositorySecretPolicy'] != repository_policy_binding(controller):
        raise UnavailableProducer('Authenticated historical repository policy differs from current policy')
    if receipt['workflowSha256'] != digest(controller / WORKFLOW) or receipt['launcherSha256'] != digest(Path(__file__)):
        raise UnavailableProducer('Authenticated historical controller differs from current trusted controller')


def verify_attestation(path, receipt):
    try:
        raw = command(['gh', 'attestation', 'verify', str(path), '--repo', REPOSITORY,
                                  '--signer-workflow', REPOSITORY + '/' + WORKFLOW,
                                  '--source-digest', receipt['source'], '--source-ref', receipt['ref'],
                                  '--deny-self-hosted-runners', '--format', 'json'])
    except subprocess.CalledProcessError as error:
        raise ValueError('Reuse attestation verification failed') from error
    results = json.loads(raw)
    expected = f'https://github.com/{REPOSITORY}/actions/runs/{receipt["runId"]}/attempts/{receipt["runAttempt"]}'
    statements = [result.get('verificationResult', {}).get('statement', {}) for result in results]
    require(any(statement.get('predicate', {}).get('runDetails', {}).get('metadata', {}).get('invocationId') == expected
                for statement in statements), 'Attestation is not from the exact reuse run/attempt')


def restore(candidate, controller, output, names):
    state = {'importStarted': False}
    started = time.monotonic()
    try:
        with operations.budget(300):
            return restore_available(candidate, controller, output, names, state)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        if state['importStarted'] or (isinstance(error, subprocess.CalledProcessError) and error.cmd[0] != 'gh'):
            raise
        result = {'schema': 1, 'status': 'miss',
                  'reason': 'optional-transport-timeout' if isinstance(error, subprocess.TimeoutExpired) else 'artifact discovery/transport unavailable',
                  'elapsedSeconds': round(time.monotonic() - started, 3), 'authorityClaim': False}
        write_json(output, result)
        return result


def discover_reuse_runs(controller):
    # A usable receipt must match this exact protected workflow in
    # compatible_producer(). The pinned contract cannot export/attest PR
    # receipts, so even historical PR artifacts cannot be usable under it.
    # This negative availability filter grants no reuse or admission authority.
    workflow_sha256 = digest(controller / WORKFLOW)
    runs = api(f'repos/{REPOSITORY}/actions/workflows/ci.yml/runs?status=success&per_page=30')['workflow_runs']
    if workflow_sha256 not in NO_PR_RECEIPT_WORKFLOWS:
        return runs  # Preserve full historical PR validation for unknown versions.
    return [run for run in runs if run.get('event') != 'pull_request']


def different_source_tree(run, tree):
    """Use the run listing only to discard impossible candidates.

    Only queue and protected dispatch producers require head_sha == source.
    For a PR the head tree need not be the tested merge tree. Missing or
    inconsistent metadata must keep the usual receipt verification path.
    """
    if run.get('event') not in ('merge_group', 'workflow_dispatch'):
        return False
    commit = run.get('head_commit')
    if not isinstance(commit, dict) or commit.get('id') != run.get('head_sha'):
        return False
    for sha in (tree, commit.get('id'), commit.get('tree_id')):
        if not isinstance(sha, str) or not SHA.fullmatch(sha):
            return False
    return commit['tree_id'] != tree


def restore_available(candidate, controller, output, names, state=None):
    state = state if state is not None else {'importStarted': False}
    """An authentic cache hit imports bytes, never a validation/admission verdict."""
    started = time.monotonic()
    reuse_builds = os.environ.get('XO_NIXPKG_REUSE_BUILDS', 'true')
    require(reuse_builds in ('true', 'false'), 'XO_NIXPKG_REUSE_BUILDS must be true or false')
    if reuse_builds == 'false':
        result = {'schema': 1, 'status': 'miss', 'reason': 'Actions artifact imports disabled',
                  'authorityClaim': False}
        write_json(output, result)
        return result
    if not os.environ.get('GH_TOKEN'):
        result = {'schema': 1, 'status': 'miss', 'reason': 'no read-only artifact credential', 'authorityClaim': False}
        write_json(output, result)
        return result
    tree = git(candidate, 'rev-parse', 'HEAD^{tree}')
    with tempfile.TemporaryDirectory(prefix='xo-reuse-') as temporary:
        temporary = Path(temporary)
        environment = child_environment(temporary / 'native')
        expected = {}
        preimport_deadline = operations.DEADLINE.get()
        operations.DEADLINE.set(min(preimport_deadline, time.monotonic() + 90))
        discovery_deadline = time.monotonic() + 90
        runs = discover_reuse_runs(controller)
        for run in runs:
            if time.monotonic() >= discovery_deadline:
                raise subprocess.TimeoutExpired(['optional-discovery'], 90)
            if run.get('event') not in ('pull_request', 'merge_group', 'workflow_dispatch'):
                continue
            if different_source_tree(run, tree):
                continue
            run_id, attempt = run['id'], run['run_attempt']
            artifact_name = f'xo-ci-reuse-receipt-{run_id}-{attempt}'
            artifacts = api(f'repos/{REPOSITORY}/actions/runs/{run_id}/artifacts')['artifacts']
            eligible = [item for item in artifacts if item.get('name') == artifact_name and not item.get('expired')]
            if not eligible:
                continue
            require(len(eligible) == 1 and eligible[0]['size_in_bytes'] <= 4 * 1024**2, 'Ambiguous/oversized reuse artifact')
            directory = temporary / str(run_id)
            command(['gh', 'run', 'download', str(run_id), '--repo', REPOSITORY,
                     '--name', artifact_name, '--dir', str(directory)])
            path = directory / 'receipt.json'
            receipt = read_json(path)
            if receipt.get('tree') != tree:
                continue
            require(receipt.get('runId') == run_id and receipt.get('runAttempt') == attempt, 'Artifact/run substitution')
            try:
                producer(receipt, controller, tree)
            except UnavailableProducer:
                continue
            verify_attestation(path, receipt)
            outputs = receipt.get('outputs')
            require(isinstance(outputs, dict) and outputs and set(outputs) <= ATTRIBUTES.keys(), 'Invalid reuse output set')
            for name, item in outputs.items():
                require(isinstance(item, dict) and set(item) == {'attribute', 'derivation', 'storePath', 'narHash'}
                        and STORE.fullmatch(item['storePath']) and STORE.fullmatch(item['derivation'])
                        and re.fullmatch(r'sha256-[A-Za-z0-9+/]{43}=', item['narHash']), 'Invalid authenticated output')
            try:
                compatible_producer(receipt, controller)
            except UnavailableProducer:
                continue
            # A cold miss needs no extra flake evaluations. On a possible
            # hit, independently resolve each requested identity once under
            # the original overall budget before downloading any payload.
            matched = []
            operations.DEADLINE.set(preimport_deadline)
            requested = sorted(set(names) & outputs.keys())
            missing = [name for name in requested if name not in expected]
            if missing:
                expected.update(identities(candidate, environment, missing))
            for name in requested:
                if all(outputs[name][key] == value for key, value in expected[name].items()):
                    matched.append(name)
            if not matched:
                operations.DEADLINE.set(min(preimport_deadline, discovery_deadline))
                continue
            payload = directory / 'payload'
            command(['gh', 'run', 'download', str(run_id), '--repo', REPOSITORY,
                     '--name', f'xo-ci-reuse-payload-{run_id}-{attempt}', '--dir', str(payload)])
            roots = [{'storePath': item['storePath'], 'narHash': item['narHash']} for item in outputs.values()]
            # Optional availability fallback ends before any store import.
            state['importStarted'] = True
            with operations.budget(600, inherit=False):
                transport().restore(payload, receipt['transport'], roots, recursive_verify=False)
                nix(environment, 'store', 'verify', '--no-trust', '--recursive', *sorted({root['storePath'] for root in roots}))
            result = {'schema': 1, 'status': 'hit', 'runId': run_id, 'runAttempt': attempt,
                      'source': receipt['source'], 'matchedOutputs': sorted(matched),
                      'elapsedSeconds': round(time.monotonic() - started, 3), 'authorityClaim': False}
            write_json(output, result)
            return result
    result = {'schema': 1, 'status': 'miss', 'reason': 'no authenticated exact-tree/output cache',
              'elapsedSeconds': round(time.monotonic() - started, 3), 'authorityClaim': False}
    write_json(output, result)
    return result


def validate_plan(plan):
    require(isinstance(plan, dict) and set(plan) == {'schemaVersion', 'name', 'targets'}
            and plan['schemaVersion'] == 2 and isinstance(plan['targets'], list) and plan['targets'], 'Invalid selected CI plan')
    names, attributes = set(), set()
    for item in plan['targets']:
        require(isinstance(item, dict) and set(item) == {'name', 'attribute'}
                and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', item.get('name', ''))
                and re.fullmatch(r'checks\.x86_64-linux\.[A-Za-z0-9][A-Za-z0-9._+-]*', item.get('attribute', ''))
                and '..' not in item['attribute'] and item['name'] not in names and item['attribute'] not in attributes,
                'Unsafe/duplicate selected target')
        names.add(item['name']); attributes.add(item['attribute'])


def repository_scope(candidate, controller):
    """Return public coverage provenance only: mode and validated commit IDs.

    Never include event bodies, credentials, or scanner findings in this receipt.
    """
    event = os.environ.get('GITHUB_EVENT_NAME')
    if event not in ('pull_request', 'merge_group'):
        require(event in ('schedule', 'workflow_dispatch'), 'Unsupported secret scan event')
        return {'mode': 'full'}
    data = read_json(Path(os.environ['GITHUB_EVENT_PATH']))
    if event == 'pull_request':
        base = data['pull_request']['base']['sha']
    else:
        base = data['merge_group']['base_sha']
    head = os.environ['GITHUB_SHA']
    require(isinstance(base, str) and SHA.fullmatch(base) and SHA.fullmatch(head),
            'Invalid secret scan event identities')
    require(git(controller, 'rev-parse', 'HEAD') == base
            and git(candidate, 'rev-parse', 'HEAD') == head,
            'Secret scan checkout differs from event identities')
    return {'mode': 'introduced', 'base': base, 'head': head}


def repository_policy_binding(controller):
    policy = read_json(controller / 'ci/native-secret-policy.json')
    require(policy.get('policyId') == 'github-native-secret-observation-v1'
            and policy.get('activation') == 'protected-main', 'Current native policy required')
    combined = {'nativePublication': policy, 'incoming': {
        'workflowSha256': digest(controller / '.github/workflows/repository-secret-scan.yml'),
        'configSha256': digest(controller / '.gitleaks.toml'),
        'installerSha256': digest(controller / '.github/actions/setup-gitleaks/action.yml')},
        'history': 'disabled-no-clean-history-claim'}
    return {'policyId': 'gitleaks-incoming-native-publication-v2', 'policySha256': hashlib.sha256(
        json.dumps(combined, sort_keys=True, separators=(',', ':')).encode()).hexdigest()}


def preflight_identity(candidate, controller, plan):
    source = git(candidate, 'rev-parse', 'HEAD')
    require(source == os.environ['GITHUB_SHA'], 'Preflight checkout differs from GitHub source identity')
    identity = {'schema': 2, 'repository': REPOSITORY, 'workflow': WORKFLOW,
                'source': source, 'tree': git(candidate, 'rev-parse', 'HEAD^{tree}'),
                'controller': git(controller, 'rev-parse', 'HEAD'),
                'workflowSha256': digest(controller / WORKFLOW), 'launcherSha256': digest(Path(__file__)),
                'planSha256': hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(',', ':')).encode()).hexdigest(),
                'runId': int(os.environ['GITHUB_RUN_ID']), 'runAttempt': int(os.environ['GITHUB_RUN_ATTEMPT']),
                'authorityClaim': False, 'repositoryScope': repository_scope(candidate, controller),
                'repositorySecretPolicy': repository_policy_binding(controller)}
    require(all(SHA.fullmatch(identity[key]) for key in ('source', 'tree', 'controller'))
            and identity['runId'] > 0 and identity['runAttempt'] > 0, 'Invalid preflight source or invocation')
    return identity


def verify_preflight(directory, candidate, controller, plan, targets):
    """Only same-execution successful preflight data can replace this phase."""
    binding = read_json(directory / 'preflight-binding.json')
    expected = preflight_identity(candidate, controller, plan)
    require(set(binding) == set(expected) | {'files', 'securityFixtures'}
            and all(binding[key] == value for key, value in expected.items())
            and binding['securityFixtures'] == 'success',
            'Preflight identity or required security coverage differs')
    names = {'preflight.json', 'preflight-timings.json'} if targets else set()
    require(isinstance(binding['files'], dict) and set(binding['files']) == names, 'Incomplete preflight evidence inventory')
    for name in names:
        path = directory / name
        read_json(path)  # Enforce bounded regular files before hashing.
        require(digest(path) == binding['files'][name], 'Preflight evidence hash differs')
    if targets:
        manifest = read_json(directory / 'preflight.json')
        timing = read_json(directory / 'preflight-timings.json')
        require(type(manifest.get('schemaVersion')) is int and manifest['schemaVersion'] == 2
                and type(manifest.get('targetCount')) is int and manifest['targetCount'] == len(targets)
                and type(manifest.get('failureCount')) is int and manifest['failureCount'] == 0
                and manifest.get('plan') == plan['name'] + '-preflight'
                and [(item.get('name'), item.get('attribute')) for item in manifest['results']]
                    == [(item['name'], item['attribute']) for item in targets]
                and all(item.get('status') == 'success' for item in manifest['results'])
                and type(timing.get('schemaVersion')) is int and timing['schemaVersion'] == 1
                and timing.get('plan') == plan['name'] + '-preflight'
                and [(item.get('name'), item.get('attribute')) for item in timing['results']]
                    == [(item['name'], item['attribute']) for item in targets]
                and all(item.get('status') == 'success' and type(item.get('elapsedSeconds')) is int
                        and item['elapsedSeconds'] >= 0 for item in timing['results']),
                'Preflight manifests or timings do not prove the complete selected phase')
    return binding


def export_profile(evidence, requested, reason, *, started=None, outputs=None, source=None,
                   archive_bytes=0, payload_bytes=0, omitted=()):
    require(reason in ('validation-incomplete', 'event-ineligible', 'repository-ineligible', 'workflow-mismatch',
                       'fork', 'unprotected-manual', 'no-runtime', 'no-outputs', 'disabled', 'exported', 'export-failed',
                       'already-signed'),
            'Invalid export transport reason')
    value = {'schema': 1, 'exportRequested': requested, 'exportSelected': reason in ('exported', 'export-failed'),
             'reason': reason, 'exportSeconds': round(time.monotonic() - started, 3) if started is not None else 0,
             'archiveBytes': archive_bytes, 'payloadBytes': payload_bytes, 'source': source,
             'outputs': outputs or {}, 'uploadSeconds': None, 'uploadedBytes': None, 'wireBytes': None}
    if omitted:
        value['omittedSignedRoots'] = sorted(omitted)
    require(len(json.dumps(value, allow_nan=False).encode()) <= 64 * 1024, 'Export profile exceeds bound')
    write_json(evidence / 'reuse-transport.json', value)
    return value


def validate(candidate, controller, evidence, phase='all', preflight=None):
    export_setting = os.environ.get('XO_NIXPKG_EXPORT_REUSE_PAYLOAD', 'true')
    require(export_setting in ('true', 'false'), 'XO_NIXPKG_EXPORT_REUSE_PAYLOAD must be true or false')
    export_requested = export_setting == 'true'
    prepared = json.loads(os.environ['PREPARED_CI_WORKFLOW'])
    plan = prepared['jobs']['validate']['plan']
    if plan is not None:
        validate_plan(plan)
    require(plan is not None or phase == 'preflight', 'Runtime validation requires a selected plan')
    wrapper = os.environ['XO_NIXPKG_TRUSTED_PLAN_NIX']
    require(wrapper.startswith('/nix/store/') and wrapper.endswith('/bin/xo-nixpkg-candidate-nix'),
            'Pinned sandboxed plan Nix required')
    contract = json.loads((controller / 'ci/classifier.json').read_text())
    cheap = set(contract['preflightTargets'])
    targets = plan['targets'] if plan else []
    preflight_targets = [item for item in targets if item['name'] in cheap]
    if phase == 'runtime':
        require(preflight is not None, 'Runtime-only validation requires same-run preflight evidence')
        verify_preflight(preflight, candidate, controller, plan, preflight_targets)
    evidence.mkdir(parents=True, exist_ok=True)
    if phase != 'preflight':
        export_profile(evidence, export_requested, 'validation-incomplete')
    if phase != 'runtime':
        for name in ('preflight-binding.json', 'preflight.json', 'preflight-timings.json'):
            (evidence / name).unlink(missing_ok=True)
    if phase != 'preflight':
        for name in ('runtime.json', 'runtime-timings.json'):
            (evidence / name).unlink(missing_ok=True)
    github_output = os.environ.get('GITHUB_OUTPUT')
    if github_output:
        with open(github_output, 'a') as stream: stream.write('cache_eligible=false\n')
    with tempfile.TemporaryDirectory(prefix='xo-trusted-build-') as temporary:
        temporary = Path(temporary)
        environment = child_environment(temporary / 'native')
        environment['FLAKE_PLAN_RUNNER_NIX'] = wrapper
        reference = 'git+file://' + str(candidate)
        if phase == 'preflight':
            repository_scope(candidate, controller)
            nix(environment, 'build', '--no-link', '--no-write-lock-file',
                reference + '#lib.ciSecurityFixtures.x86_64-linux')
        if phase != 'runtime':
            nix(environment, 'flake', 'check', '--no-build', '--no-write-lock-file', reference)
        for selected_phase, selected_targets in [('preflight', preflight_targets),
                                                ('runtime', [x for x in targets if x['name'] not in cheap])]:
            if phase not in ('all', selected_phase) or not selected_targets:
                continue
            if selected_phase == 'runtime':
                names = sorted({x['name'] for x in selected_targets} & ATTRIBUTES.keys())
                if names:
                    restore(candidate, controller, evidence / 'reuse-restore.json', names)
            phase_plan = dict(plan, name=plan['name'] + '-' + selected_phase, targets=selected_targets)
            plan_path = temporary / (selected_phase + '.json')
            write_json(plan_path, phase_plan)
            jobs = os.environ.get('XO_NIXPKG_BUILD_JOBS', '1') if selected_phase == 'runtime' else '1'
            require(jobs in ('1', '2'), 'Build concurrency must be 1 or 2')
            subprocess.run([os.environ['XO_NIXPKG_PLAN_RUNNER'], '--flake', reference,
                            '--plan-file', str(plan_path), '--manifest', str(evidence / (selected_phase + '.json')),
                            '--timings', str(evidence / (selected_phase + '-timings.json')), '--jobs', jobs],
                           env=environment, check=True)
        if phase == 'preflight':
            files = {name: digest(evidence / name) for name in
                     ('preflight.json', 'preflight-timings.json')} if preflight_targets else {}
            write_json(evidence / 'preflight-binding.json', dict(
                preflight_identity(candidate, controller, plan), files=files,
                securityFixtures='success'))
            binding = verify_preflight(evidence, candidate, controller, plan, preflight_targets)
            if (github_output and binding['repositoryScope']['mode'] == 'introduced'
                    and targets == preflight_targets):
                # Only an event-bound, complete protected preflight can omit
                # the runtime job. Bootstrap and full audit runs stay separate.
                require(prepared.get('schemaVersion') == 2
                        and prepared['jobs']['validate'].get('enabled') is bool(targets)
                        and digest(candidate / WORKFLOW) == binding['workflowSha256'],
                        'Invalid preflight-only workflow')
                selected = {target['name'] for target in targets}
                definitions = {item['name']: item for item in contract['validationTargets']}
                for target in targets:
                    definition = definitions.get(target['name'])
                    require(definition and definition['attribute'] == target['attribute']
                            and set(definition['requires']) <= selected,
                            'Incomplete protected preflight selection')
                with open(github_output, 'a') as stream:
                    stream.write('completed_plan={runId}/{runAttempt}/{source}/{controller}\n'.format(**binding))
            return
        event = os.environ.get('GITHUB_EVENT_NAME')
        if event not in ('pull_request', 'merge_group', 'workflow_dispatch'):
            export_profile(evidence, export_requested, 'event-ineligible')
            return
        if os.environ.get('GITHUB_REPOSITORY') != REPOSITORY:
            export_profile(evidence, export_requested, 'repository-ineligible')
            return
        if digest(candidate / WORKFLOW) != digest(controller / WORKFLOW):
            export_profile(evidence, export_requested, 'workflow-mismatch')
            return
        event_data = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
        if event == 'pull_request' and event_data['pull_request']['head']['repo']['full_name'] != REPOSITORY:
            export_profile(evidence, export_requested, 'fork')
            return
        if event == 'workflow_dispatch' and os.environ.get('GITHUB_REF') != 'refs/heads/main':
            export_profile(evidence, export_requested, 'unprotected-manual')
            return
        runtime = evidence / 'runtime.json'
        if not runtime.exists():
            export_profile(evidence, export_requested, 'no-runtime')
            return
        outputs, metadata = built_outputs(candidate, environment, read_json(runtime)['results'])
        if not outputs:
            export_profile(evidence, export_requested, 'no-outputs')
            return
        source = git(candidate, 'rev-parse', 'HEAD')
        require(source == os.environ['GITHUB_SHA'], 'Built checkout differs from GitHub source identity')
        if not export_requested:
            export_profile(evidence, export_requested, 'disabled', outputs=outputs, source=source)
            return
        started = time.monotonic()
        selected = queue_exports(environment, outputs, metadata) if event == 'merge_group' else outputs
        omitted = outputs.keys() - selected.keys()
        if not selected:
            export_profile(evidence, export_requested, 'already-signed', started=started, outputs=outputs,
                           source=source, omitted=omitted)
            return
        roots = [{'storePath': value['storePath'], 'narHash': value['narHash']} for value in selected.values()]
        payload = evidence / 'reuse-payload'
        try:
            manifest = transport().export(payload, roots)
        except BaseException:
            export_profile(evidence, export_requested, 'export-failed', started=started, outputs=outputs, source=source,
                           archive_bytes=None, payload_bytes=None, omitted=omitted)
            raise
        receipt = {'schema': 2, 'repository': REPOSITORY, 'workflow': WORKFLOW,
                   'repositorySecretPolicy': repository_policy_binding(controller),
                   'source': source, 'tree': git(candidate, 'rev-parse', 'HEAD^{tree}'),
                   'controller': git(controller, 'rev-parse', 'HEAD'),
                   'workflowSha256': digest(controller / WORKFLOW), 'launcherSha256': digest(Path(__file__)),
                   'system': 'x86_64-linux', 'event': event, 'ref': os.environ['GITHUB_REF'],
                   'runId': int(os.environ['GITHUB_RUN_ID']), 'runAttempt': int(os.environ['GITHUB_RUN_ATTEMPT']),
                   'outputs': selected, 'transport': manifest, 'authorityClaim': False,
                   'exportSeconds': round(time.monotonic() - started, 3)}
        write_json(evidence / 'reuse-receipt/receipt.json', receipt)
        export_profile(evidence, export_requested, 'exported', started=started, outputs=outputs, source=source,
                       archive_bytes=manifest['archiveSize'], omitted=omitted,
                       payload_bytes=sum(path.stat().st_size for path in payload.iterdir() if path.is_file()))
        if github_output:
            with open(github_output, 'a') as stream: stream.write('cache_eligible=true\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['validate', 'preflight', 'runtime', 'restore'])
    parser.add_argument('--preflight', type=Path, default=os.environ.get('XO_NIXPKG_PREFLIGHT_DIRECTORY'))
    parser.add_argument('--candidate', type=Path, default=os.environ.get('CI_CANDIDATE_ROOT', '.'))
    parser.add_argument('--controller', type=Path, default=os.environ.get('CI_CONTROLLER_ROOT', '.'))
    parser.add_argument('--output', type=Path)
    parser.add_argument('--names', nargs='+', choices=sorted(ATTRIBUTES), default=['xo-latest', 'xo-stable', 'xo-rolling', 'libvhdi'])
    args = parser.parse_args()
    if args.output is None:
        args.output = Path(os.environ.get('XO_NIXPKG_CI_EVIDENCE', 'ci-evidence'))
        if args.operation == 'restore':
            args.output /= 'reuse-restore.json'
    require(platform.system() == 'Linux' and platform.machine() == 'x86_64', 'Native x86_64 Linux required')
    if args.operation != 'restore':
        validate(args.candidate.resolve(), args.controller.resolve(), args.output.resolve(),
                 phase='all' if args.operation == 'validate' else args.operation,
                 preflight=args.preflight.resolve() if args.preflight else None)
    else:
        print(json.dumps(restore(args.candidate.resolve(), args.controller.resolve(), args.output.resolve(), args.names)))


if __name__ == '__main__':
    main()
