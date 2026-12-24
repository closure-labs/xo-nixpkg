#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Select the native build inputs from the verified Yarn v1 offline mirror."""
import json
from pathlib import Path
import re
import sys


def manifest(lock, resolutions):
    # Preserve the same node-gyp selected by node-gyp-build in the full workspace.
    # Reject absent, ambiguous and non-registry selectors on future updates.
    dependencies = {}
    for name in ('argon2', 'fuse-native', 'leveldown', 'node-gyp'):
        entries = [line for line in lock.splitlines() if line.startswith((name + '@', '"' + name + '@'))]
        if len(entries) != 1:
            raise ValueError('Expected a single locked Yarn entry for ' + name)
        selector = re.fullmatch(re.escape(name) + r'@(\^\d+\.\d+\.\d+):', entries[0])
        if not selector:
            raise ValueError('Unrecognized locked Yarn selector for ' + name)
        dependencies[name] = selector[1]
    return {'name': 'xo-native-addons', 'private': True, 'dependencies': dependencies, 'resolutions': resolutions}


if __name__ == '__main__':
    print(json.dumps(manifest(Path(sys.argv[1]).read_text(), json.loads(sys.argv[2])), sort_keys=True))
