#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Resolve announced XO channels against Vates's public release branch heads."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

SHA = re.compile(r'[a-f0-9]{40}')
HEADING = re.compile(r'^## \*\*([0-9]+(?:\.[0-9]+)+)\*\*', re.M)
BADGE = re.compile(r'<img\b[^>]*\bid=["\'](latest|stable)["\'][^>]*>')
REPO = 'vatesfr/xen-orchestra'
ROOT = 'https://api.github.com/repos/' + REPO
RAW = 'https://raw.githubusercontent.com/' + REPO
MAX_BYTES = 16 * 1024**2


def version_key(version):
    parts = list(map(int, version.split('.')))
    while len(parts) > 2 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def channel_versions(text):
    channels, current = {}, None
    for line in text.splitlines():
        if line.startswith('## '):
            heading = HEADING.match(line)
            current = heading[1] if heading else None
        for badge in BADGE.finditer(line):
            channel = badge[1]
            if current is None or channel in channels:
                raise ValueError('Missing release heading or duplicate root changelog channel badge')
            channels[channel] = current
    if channels.keys() != {'latest', 'stable'}:
        raise ValueError('Root changelog lacks required official channel badges')
    if version_key(channels['latest']) <= version_key(channels['stable']):
        raise ValueError('Root changelog latest/stable ordering is invalid')
    return channels


def fetch(url, *, api=False):
    args = ['curl', '--fail', '--location', '--silent', '--show-error', '--retry', '2',
            '--retry-all-errors', '--retry-delay', '1', '--connect-timeout', '10',
            '--max-time', '45', '--max-filesize', str(MAX_BYTES)]
    if api:
        args += ['--header', 'Accept: application/vnd.github+json',
                 '--header', 'X-GitHub-Api-Version: 2022-11-28']
        if os.environ.get('GITHUB_TOKEN'):
            args += ['--header', 'Authorization: Bearer ' + os.environ['GITHUB_TOKEN']]
    try:
        result = subprocess.run([*args, url], capture_output=True, timeout=150)
    except (OSError, subprocess.SubprocessError):
        # Exception strings may include the authenticated command arguments.
        raise ValueError('Bounded upstream request could not complete') from None
    if result.returncode:
        raise ValueError('Bounded upstream request failed (curl exit ' + str(result.returncode)
                         + '); check connectivity, API rate limits and token permissions')
    if len(result.stdout) > MAX_BYTES:
        raise ValueError('Upstream response exceeds discovery byte bound')
    return result.stdout.decode('utf-8')


def rolling_metadata(revision):
    if not SHA.fullmatch(revision):
        raise ValueError('Rolling revision must be an immutable 40-character commit')
    value = json.loads(fetch(ROOT + '/commits/' + revision, api=True))
    if not isinstance(value, dict) or value.get('sha') != revision:
        raise ValueError('Upstream commit metadata disagrees with requested immutable identity')
    try:
        date = value['commit']['committer']['date']
    except (KeyError, TypeError) as error:
        raise ValueError('Rolling commit metadata lacks committer date') from error
    if not isinstance(date, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z', date):
        raise ValueError('Invalid rolling commit date')
    return {'rev': revision, 'date': date[:10]}


def public_refs():
    try:
        refs = subprocess.check_output(
            ['git', 'ls-remote', '--heads', 'https://github.com/' + REPO + '.git',
             'refs/heads/master', 'refs/heads/release-*'],
            text=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError('Could not list public Vates release branches') from None
    result = {}
    for line in refs.splitlines():
        rev, ref = line.split('\t', 1)
        if not SHA.fullmatch(rev) or ref in result:
            raise ValueError('Invalid or duplicate public Vates branch revision')
        result[ref] = rev
    return result


def branch_revision(branch):
    with tempfile.TemporaryDirectory(prefix='xo-release-') as directory:
        tack_dir = Path(directory) / '.tack'
        tack_dir.mkdir()
        (tack_dir / 'pins.toml').write_text(
            '[inputs.xo]\n'
            f'url = "github:{REPO}?ref={branch}"\n'
            'type = "fetch"\n'
        )
        try:
            subprocess.run(['tack', 'update', 'xo'], cwd=directory, timeout=150,
                           stdout=sys.stderr, check=True)
        except (OSError, subprocess.SubprocessError):
            raise ValueError(f'Tack could not resolve public Vates branch {branch}') from None
        lock = json.loads((tack_dir / 'pins.lock.json').read_text())
        pin = lock.get('xo', {}) if isinstance(lock, dict) else {}
        rev = pin.get('rev') if isinstance(pin, dict) else None
        if (not isinstance(rev, str) or not SHA.fullmatch(rev)
                or (pin.get('type'), pin.get('owner'), pin.get('repo')) != ('github', *REPO.split('/'))):
            raise ValueError(f'Invalid Tack lock for public Vates branch {branch}')
        return rev


def changelog(rev):
    return fetch(f'{RAW}/{rev}/CHANGELOG.md')


def discover(pin):
    fixture = os.environ.get('XO_NIXPKG_RELEASE_CHANNELS_FILE')
    refs = None
    if fixture:
        announcement = Path(fixture).read_text()
    else:
        refs = public_refs()
        if 'refs/heads/master' not in refs:
            raise ValueError('Upstream master is missing from the public Vates refs')
        announcement = changelog(refs['refs/heads/master'])
    channels = channel_versions(announcement)
    excluded = {version_key(version) for version in pin.get('excludedStableVersions', [])}
    minimum = version_key(pin.get('minimumSecureVersion', '0.0'))
    if version_key(channels['stable']) in excluded:
        raise ValueError('Upstream stable channel conflicts with excluded stable version policy')

    releases = []
    for channel in ('latest', 'stable'):
        announced = channels[channel]
        current = pin['channels'][channel]
        version, rev = current['version'], current['rev']
        announced_key = version_key(announced)
        current_key = version_key(version)
        using_latest = channel == 'stable' and current.get('fallbackToLatest', False)
        if announced_key < current_key and not using_latest:
            raise ValueError(f'Refusing to downgrade {channel} XO from {version} to {announced}')
        if channel == 'stable' and announced_key >= version_key(releases[0]['version']):
            print(f'Stable XO {announced} is awaiting the new latest release.',
                  file=sys.stderr)
        elif announced_key >= minimum and (announced_key > current_key or using_latest):
            branch = 'release-' + '.'.join(announced.split('.')[:2])
            if refs is None:
                refs = public_refs()
            advertised = refs.get(f'refs/heads/{branch}')
            if advertised is not None:
                candidate = branch_revision(branch)
                if candidate != advertised:
                    raise ValueError(f'Tack and Git disagree on the public Vates branch {branch}; retry discovery')
                # A branch can be public before the announced patch reaches it.
                # Check its first section at the exact SHA that Tack resolved.
                first_section = next((line for line in changelog(candidate).splitlines()
                                      if line.startswith('## ')), '')
                heading = HEADING.match(first_section)
                if heading and version_key(heading[1]) == version_key(announced):
                    if candidate == rev and not using_latest:
                        raise ValueError(f'New {channel} XO {announced} reuses the existing pinned revision')
                    releases.append({'version': announced, 'sha': candidate})
                    continue
            print(f'{channel.capitalize()} XO {announced} is awaiting publication on {branch}.', file=sys.stderr)
        if channel == 'stable' and (using_latest or current_key < minimum or current_key in excluded):
            latest = releases[0]
            if version_key(latest['version']) in excluded:
                raise ValueError(f"Latest XO {latest['version']} is excluded from use as stable")
            print(f"Stable XO is unavailable at a supported version; using latest {latest['version']}.", file=sys.stderr)
            releases.append({**latest, 'fallbackToLatest': True})
        elif current_key < minimum:
            raise ValueError(f'Latest XO {version} is below the security minimum {pin["minimumSecureVersion"]}')
        else:
            releases.append({'version': version, 'sha': rev})
    latest, stable = releases
    if not stable.get('fallbackToLatest') and version_key(latest['version']) <= version_key(stable['version']):
        raise ValueError('Resolved XO latest/stable ordering is invalid')
    return releases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--pin')
    modes.add_argument('--rolling-rev')
    args = parser.parse_args()
    try:
        if args.rolling_rev:
            result = rolling_metadata(args.rolling_rev)
        else:
            pin = json.loads(Path(args.pin).read_text())
            result = discover(pin)
        print(json.dumps(result, separators=(',', ':')))
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print('XO release resolution failed: ' + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
