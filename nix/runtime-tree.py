#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Stage the installed, patched Yarn tree without changing Node's lookup order."""
import json
import os
from pathlib import Path
import runpy
import shutil
import sys


def supports(values, target):
    if isinstance(values, str):
        values = [values]
    return "!" + target not in values and (
        target in values or all(v.startswith("!") for v in values)
    )


def stage(root, out, candidates):
    root = root.resolve()
    out.mkdir(parents=True, exist_ok=True)
    # Plugins are loaded by directory scan. Some are absent from every manifest.
    pending = [root / "packages/xo-server", root / "@xen-orchestra/backup-archive",
               *sorted(root.glob("packages/xo-server-*")),
               *sorted(root.glob("@xen-orchestra/server-*"))]
    seen, links = set(), set()
    while pending:
        directory = pending.pop()
        if directory in seen:
            continue
        seen.add(directory)
        manifest = json.loads((directory / "package.json").read_text())
        optional = set(manifest.get("optionalDependencies", {}))
        peers = set(manifest.get("peerDependencies", {}))
        peer_meta = manifest.get("peerDependenciesMeta", {})
        required = set(manifest.get("dependencies", {})) - optional
        required.update(p for p in peers if not peer_meta.get(p, {}).get("optional"))
        for name in sorted(required | peers | optional):
            # tar-stream imports Node's built-in fs. Its alternative Bare
            # runtime implementation carries platform-specific .bare binaries.
            if (manifest["name"] == "tar-stream" and name == "bare-fs"
                    and manifest.get("imports", {}).get("fs") == {"bare": "bare-fs", "default": "fs"}):
                continue
            # This loader switches on os.platform() and os.arch() at runtime.
            if manifest["name"] == "fuse-shared-library" and name in (
                "fuse-shared-library-darwin", "fuse-shared-library-linux-arm"
            ):
                continue
            for candidate in candidates(root, directory, name):
                if not (candidate / "package.json").is_file():
                    continue
                target = candidate.resolve(strict=True)
                if not target.is_relative_to(root):
                    raise ValueError(f"dependency escapes workspace: {candidate}")
                if name in optional:
                    data = json.loads((target / "package.json").read_text())
                    if any(not supports(data.get(key, []), value)
                           for key, value in (("os", "linux"), ("cpu", "x64"), ("libc", "glibc"))):
                        break
                if candidate.is_symlink():
                    links.add(candidate)
                pending.append(target)
                break
            else:
                if name in required:
                    raise ValueError(f"{directory.relative_to(root)} requires missing {name}")

    # Do not follow links into the build tree or accidentally copy nested dev deps.
    for directory in sorted(seen):
        relative = directory.relative_to(root)
        target = out / relative
        shutil.copytree(directory, target, symlinks=True, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("node_modules", ".turbo", "*.tsbuildinfo"))
        target.chmod(target.stat().st_mode | 0o700)
        if "node_modules" not in relative.parts:
            alias = root / "node_modules" / json.loads((directory / "package.json").read_text())["name"]
            if alias.is_symlink() and alias.resolve() == directory:
                links.add(alias)

    for link in sorted(links):
        destination = out / link.relative_to(root)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.symlink_to(os.path.relpath(link.resolve(), link.parent))

    # Preserve upstream's workspace metadata, shared configuration and licenses.
    for name in ("package.json", "yarn.lock", "AGPL.txt", "ISC.txt", "LICENSE.md"):
        if (root / name).is_file():
            shutil.copyfile(root / name, out / name)
    if (root / "scripts").is_dir():
        shutil.copytree(root / "scripts", out / "scripts", symlinks=True)
    print(f"Staged {len(seen)} runtime packages and {len(links)} workspace links")


if __name__ == "__main__":
    inventory, output = sys.argv[1:]
    stage(Path.cwd(), Path(output), runpy.run_path(inventory)["module_candidates"])
