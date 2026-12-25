#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Stage the installed, patched Yarn tree without changing Node's lookup order."""
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import sys


REST = "@xen-orchestra/rest-api"
TSOA_EXPORTS = set("""
    Body Controller Delete Deprecated Example Extension Get Hidden Middlewares Patch
    Path Post Put Query Request Response Route Security SuccessResponse Tags ValidateError
    fetchMiddlewares
""".split())
# Omit only these dependencies of the audited versions. Other consumers
# can still pull in any of these packages, even at the same version.
OMIT_DEPENDENCIES = {
    # The Node client is plain JS. Babel is for the browser and JSX tooling.
    ("@xmpp/client", "0.13.6"): {
        "@babel/cli", "@babel/core", "@babel/node", "@babel/plugin-transform-react-jsx",
        "babel-plugin-jsx-pragmatic",
    },
    # streams.cjs only falls back to the polyfill if both global ReadableStream
    # and node:stream/web are missing. Node 24 provides both.
    ("fetch-blob", "3.2.0"): {"web-streams-polyfill"},
}


def write_staged(file, text):
    if file.is_symlink():
        raise ValueError(f"cannot patch linked file {file}")
    file.chmod(file.stat().st_mode | 0o200)
    file.write_text(text)


def rewrite_rest_imports(directory):
    # Keep the CLI during route generation. The tsoa entry point also loads
    # TypeScript, whereas the generated routes already use @tsoa/runtime.
    imports = re.compile(r"""^import \{([\w, ]+)\} from ['"]tsoa['"];""", re.MULTILINE)
    changed = 0
    if (directory / "dist").is_symlink():
        raise ValueError("cannot patch linked REST API dist")
    for file in (directory / "dist").rglob("*"):
        if file.suffix not in (".mjs", ".js", ".cjs"):
            continue
        source = file.read_text()
        for match in imports.finditer(source):
            names = {n.strip() for n in match[1].rstrip(", ").split(",")}
            if not names <= TSOA_EXPORTS:
                raise ValueError(f"unexpected tsoa exports in {file}: {sorted(names - TSOA_EXPORTS)}")
        result = imports.sub(r"import {\1} from '@tsoa/runtime';", source)
        if re.search(r"""['"`](?:tsoa|@tsoa/cli)(?:['"`/])""", result):
            raise ValueError(f"unexpected tsoa import in {file}")
        if result != source:
            write_staged(file, result)
            changed += 1
    if not changed:
        raise ValueError("expected compiled REST API imports from tsoa")


# Reviewed Node entry points and redundant builds, relative to each package.
# Keep the normal locale files, full timezone data, Handlebars CJS tree and
# both OpenPGP Node entry points (including their source maps).
REDUNDANT_BUILDS = {
    "xml2js": (("0.6.2", "./lib/xml2js", None), {"lib": {"xml2js.bc.js"}}),
    "moment": (("2.30.1", "./moment.js", None), {".": {"min"}}),
    "moment-timezone": (("0.5.48", "./index.js", None), {".": {"builds"}}),
    "handlebars": (("4.7.9", "lib/index.js", None), {
        "dist": {base + suffix for base in ("handlebars", "handlebars.runtime")
                 for suffix in (".js", ".min.js", ".amd.js", ".amd.min.js")},
    }),
    "openpgp": (("5.11.3", "dist/node/openpgp.min.js", "dist/node/openpgp.min.mjs"), {
        ".": {"lightweight"},
        "dist": {"lightweight", "openpgp.js", "openpgp.mjs", "openpgp.min.js",
                 "openpgp.min.mjs", "openpgp.min.js.map", "openpgp.min.mjs.map"},
        "dist/node": {"openpgp.js", "openpgp.mjs"},
    }),
}


def omit_platform_variants(manifest):
    """Remove matching browser exports and return paths to skip while staging."""
    name = manifest["name"]
    if name in REDUNDANT_BUILDS:
        expected, omitted = REDUNDANT_BUILDS[name]
        entry = manifest.get("version"), manifest.get("main"), manifest.get("module")
        if entry != expected or "exports" in manifest or "imports" in manifest:
            return {}
        if name == "openpgp":
            manifest.pop("browser", None)
        return omitted
    if name.startswith("@azure/") or name == "@typespec/ts-http-runtime":
        exports = manifest.get("exports")
        if not isinstance(exports, dict) or "." not in exports:
            return {}
        variants = {"import": "esm", "require": "commonjs", "browser": "browser",
                    "react-native": "react-native"}
        entries = [entry for key, entry in exports.items() if key != "./package.json"]
        for entry in entries:
            if not isinstance(entry, dict) or entry.keys() != variants.keys():
                return {}
            for condition, subdir in variants.items():
                branch = entry[condition]
                if (not isinstance(branch, dict) or "default" not in branch
                        or not branch.keys() <= {"types", "default"}
                        or any(not isinstance(path, str) or not path.startswith(f"./dist/{subdir}/")
                               for path in branch.values())):
                    return {}
        for platform in ("browser", "react-native"):
            manifest.pop(platform, None)
            for entry in entries:
                del entry[platform]
        return {"dist": {"browser", "react-native"}}
    return {}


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
    seen, links = {}, set()
    while pending:
        directory = pending.pop()
        if directory in seen:
            continue
        manifest = json.loads((directory / "package.json").read_text())
        seen[directory] = manifest
        deps = manifest.get("dependencies", {})
        for dep in OMIT_DEPENDENCIES.get((manifest["name"], manifest.get("version")), ()):
            deps.pop(dep, None)
        replace_tsoa = manifest["name"] == REST and "tsoa" in deps
        if replace_tsoa:
            if deps["tsoa"] != "^6.6.0" or "@tsoa/runtime" in deps:
                raise ValueError("review updated REST API tsoa dependencies")
            deps["@tsoa/runtime"] = deps.pop("tsoa")
        optional = set(manifest.get("optionalDependencies", {}))
        peers = set(manifest.get("peerDependencies", {}))
        peer_meta = manifest.get("peerDependenciesMeta", {})
        required = set(deps) - optional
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
                if replace_tsoa and name == "@tsoa/runtime":
                    runtime = json.loads((target / "package.json").read_text())
                    if runtime["name"] != name or runtime["version"] != "6.6.0":
                        raise ValueError("review updated @tsoa/runtime exports")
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
    common = shutil.ignore_patterns("node_modules", ".turbo", "*.tsbuildinfo")
    for directory, manifest in sorted(seen.items()):
        relative = directory.relative_to(root)
        target = out / relative
        exclude = omit_platform_variants(manifest)

        def ignore(path, files):
            return common(path, files) | exclude.get(str(Path(path).relative_to(directory)), set())

        shutil.copytree(directory, target, symlinks=True, dirs_exist_ok=True, ignore=ignore if exclude else common)
        target.chmod(target.stat().st_mode | 0o700)
        original = json.loads((directory / "package.json").read_text())
        if manifest != original:
            if manifest["name"] == REST:
                rewrite_rest_imports(target)
            write_staged(target / "package.json", json.dumps(manifest, indent=2) + "\n")
        if "node_modules" not in relative.parts:
            alias = root / "node_modules" / manifest["name"]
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
