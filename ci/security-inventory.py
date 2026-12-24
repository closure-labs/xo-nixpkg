#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Inventory installed npm packages and exact versioned native closure outputs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import quote


def command(*args):
    return subprocess.check_output(args, text=True).strip()


def installed_entries(root, *, package=False):
    """Walk immutable store entries without following child links or hiding scan errors."""
    pending = [root]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                # Discover nested packages and ELF files globally. A package's own
                # installed paths stop at its nested dependency boundaries.
                if entry.is_symlink() or (package and entry.name == 'node_modules'):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
                yield entry


def native_files(root):
    result = []
    if root.is_file():
        paths = () if root.is_symlink() else (str(root),)
    else:
        paths = (entry.path for entry in installed_entries(root) if entry.is_file(follow_symlinks=False))
    for path in paths:
        # Check every regular file, including extensionless binaries, without
        # reading a full filesystem block into Python for a four-byte signature.
        with open(path, 'rb', buffering=4) as handle:
            if handle.read(4) == b'\x7fELF':
                result.append(path)
    return sorted(result)


def npm_components(root):
    components = []
    manifests = sorted(Path(entry.path) for entry in installed_entries(root) if entry.name == 'package.json')
    for manifest in manifests:
        relative = manifest.relative_to(root)
        parts = relative.parts
        if 'node_modules' in parts:
            tail = parts[len(parts) - 1 - parts[::-1].index('node_modules') + 1:]
            if not ((len(tail) == 2 and not tail[0].startswith('@')) or
                    (len(tail) == 3 and tail[0].startswith('@'))):
                continue
        elif not (len(parts) == 3 and parts[0] in {'packages', '@xen-orchestra', '@vates'}):
            continue
        if not manifest.is_file():
            raise ValueError(f'invalid installed npm manifest: {manifest}')
        data = json.loads(manifest.read_text())
        name, version = data.get('name'), data.get('version')
        # Fixture/package metadata with no package identity is not installed code.
        if not name and not version:
            continue
        if not isinstance(name, str) or not name or not isinstance(version, str) or not version:
            raise ValueError(f'incomplete installed npm identity: {manifest}')
        purl = f'pkg:npm/{quote(name, safe="/")}@{quote(version, safe="")}'
        components.append({'type': 'library', 'name': name, 'version': version,
                           'purl': purl, 'bom-ref': 'npm:' + str(manifest),
                           'properties': [{'name': 'xo-nixpkg:manifestPath', 'value': str(manifest)},
                               *({'name': 'xo-nixpkg:installedPath', 'value': str(path)}
                                 for path in sorted(Path(entry.path)
                                                    for entry in installed_entries(manifest.parent, package=True)
                                                    if entry.is_file(follow_symlinks=False)))]})
    if not components:
        raise ValueError('no installed npm packages found')
    return components


def exact_output(record, output, info):
    path = info.get('path')
    if path and not path.startswith('/'):
        path = '/nix/store/' + path
    declared = record.get('env', {}).get(output)
    if path and declared and path != declared:
        raise ValueError('inconsistent exact derivation output paths')
    return path or declared


def output_binding(path, derivations):
    candidates = []
    for drv, record in derivations.items():
        outputs = [name for name, info in record.get('outputs', {}).items()
                   if exact_output(record, name, info) == path]
        if len(outputs) > 1:
            raise ValueError(f'multiple derivation outputs map to {path}')
        if not outputs:
            continue
        env = record.get('env', {})
        attrs = {**env, **record.get('structuredAttrs', json.loads(env.get('__json', '{}')))}
        identity = (attrs.get('pname'), attrs.get('version'), outputs[0])
        if any(not isinstance(value, str) or not value.strip() for value in identity):
            raise ValueError(f'unversioned shipped native code or invalid output identity: {path}')
        candidates.append((drv, identity))
    if not candidates:
        raise ValueError(f'no exact output producer for {path}')
    identities = {identity for _, identity in candidates}
    if len(identities) != 1:
        raise ValueError(f'conflicting exact output producer identities for {path}')
    identity, = identities
    producers = sorted({drv if drv.startswith('/') else '/nix/store/' + drv
                        for drv, _ in candidates})
    return identity, producers


def inventory(root, closure, derivations, xo=True):
    components = npm_components(root / 'libexec/xen-orchestra') if xo else []
    for path in sorted(closure):
        shipped = native_files(Path(path))
        if not shipped:
            continue
        (name, version, output_name), producers = output_binding(path, derivations)
        components.append({'type': 'library', 'name': name, 'version': version,
                           'purl': f'pkg:nix/{quote(name, safe="")}@{quote(version, safe="")}',
                           'bom-ref': path, 'properties': [
                               {'name': 'nix:storePath', 'value': path},
                               *({'name': 'nix:derivation', 'value': drv} for drv in producers),
                               {'name': 'xo-nixpkg:outputName', 'value': output_name},
                               *({'name': 'xo-nixpkg:installedPath', 'value': file} for file in shipped)]})
    if not components:
        raise ValueError('empty runtime inventory')
    npm = [component for component in components if component['purl'].startswith('pkg:npm/')]
    if npm:
        try:
            (_, _, output_name), producers = output_binding(str(root), derivations)
        except ValueError as error:
            raise ValueError(f'ambiguous installed npm output producer: {error}') from error
        for component in npm:
            component['properties'] += [{'name': 'nix:storePath', 'value': str(root)},
                                        {'name': 'xo-nixpkg:outputName', 'value': output_name},
                                        *({'name': 'nix:derivation', 'value': drv} for drv in producers)]
    return {'bomFormat': 'CycloneDX', 'specVersion': '1.5', 'version': 1,
            'components': components,
            'properties': [{'name': 'xo:coverage', 'value': 'installed-npm-and-native-closure'}]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--profile', required=True, choices=['xo-latest', 'xo-stable', 'xo-rolling', 'libvhdi'])
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--additional-root', action='append', default=[])
    args = parser.parse_args()
    closure = json.loads(command('nix', 'path-info', '--recursive', '--json', str(args.root), *args.additional_root))
    if isinstance(closure, list):
        closure = {record['path']: record for record in closure}
    closure = {path: {key: info[key] for key in ('narHash', 'references') if key in info}
               for path, info in closure.items()}
    # A cached output's primary deriver may no longer exist locally. Query all
    # existing producers instead; literal store sources have no such record.
    # Keep every closure/NAR identity and producer. inventory() still requires
    # one consistent versioned output identity for each native output and npm root.
    drvs = sorted(set(command('nix-store', '--query', '--valid-derivers', *closure).splitlines()))
    if any(not drv.endswith('.drv') for drv in drvs):
        raise ValueError('closure derivation metadata is missing')
    records = {}
    for start in range(0, len(drvs), 64):
        batch = json.loads(command('nix', 'derivation', 'show', *drvs[start:start + 64]))
        records.update(batch.get('derivations', batch))
    args.output.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0,os.environ.get('XO_FINGERPRINTS_CORE',str(Path(__file__).with_name('decisions'))))
    import fingerprints
    raw_inputs={'root':str(args.root),'closure':fingerprints.digest(closure),'derivations':fingerprints.digest(records),
                'kind':'native' if args.profile=='libvhdi' else 'xo', 'generator':fingerprints.file_identity(Path(__file__))}
    raw=fingerprints.raw_inventory(raw_inputs,lambda: (json.dumps(inventory(args.root,closure,records,args.profile!='libvhdi'),sort_keys=True,indent=2)+'\n').encode())
    sbom=json.loads(raw)
    for name, value in [('runtime.cdx.json', sbom), ('closure.json', closure), ('derivations.json', records)]:
        (args.output / name).write_text(json.dumps(value, sort_keys=True, indent=2) + '\n')
    manifest = {name: hashlib.sha256((args.output / name).read_bytes()).hexdigest()
                for name in ('runtime.cdx.json', 'closure.json', 'derivations.json')}
    (args.output / 'inventory-fingerprints.json').write_text(json.dumps(fingerprints.bindings(raw_inputs,
        {'generator':fingerprints.file_identity(Path(__file__))},{'profile':args.profile},{},{}),sort_keys=True)+'\n')
    (args.output / 'inventory.json').write_text(json.dumps({'schemaVersion': 1, 'profile': args.profile,
        'root': str(args.root), 'coverage': 'complete', 'documents': manifest}, sort_keys=True) + '\n')


if __name__ == '__main__':
    main()
