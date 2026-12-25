#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check the locked XO inputs. Leave only a tested candidate in this checkout."""
import argparse
from contextlib import contextmanager
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import quote

CHANNELS = ("latest", "stable", "rolling")
XO = "vatesfr/xen-orchestra"
VHDI = "closure-labs/libvhdi-nixpkg"
ARCHIVES = f"https://github.com/{VHDI}/archive/"
CHECKS = ".#checks.x86_64-linux."
PACKAGES = ".#packages.x86_64-linux."
LOCK = Path("flake.lock")
FLAKE = Path("flake.nix")
LEAF = Path("nix/fuse2-compat")
RECIPES = Path(".github/upstream")


def api(endpoint):
    return subprocess.check_output(
        ["gh", "api", "-H", "Accept: application/vnd.github.raw+json", "repos/" + endpoint],
        text=True,
    )


def contents(repo, rev, path):
    return api(f"{repo}/contents/{quote(path)}?ref={rev}")


def run(*command):
    env = os.environ.copy()
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "WATCH_RECORD"):
        env.pop(name, None)
    subprocess.run(command, check=True, env=env)


def build(*targets):
    run("nix", "build", "--no-write-lock-file", "--no-link", "-L",
        "--option", "allow-import-from-derivation", "false", *targets)


@contextmanager
def candidate(files):
    """Restore the checkout on a failed validation, including removed files."""
    if any(path.is_symlink() or not path.is_file() for path in files):
        raise ValueError("Expected regular files for all edits")
    before = {path: path.read_bytes() for path in files}
    try:
        yield
    except BaseException:
        for path, data in before.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        raise


def locked(lock, name):
    nodes = lock["nodes"]
    return nodes[nodes[lock["root"]]["inputs"][name]]


def pinned_sources(path):
    pins = json.loads(Path("nix/sources/xen-orchestra.json").read_text())
    lock = json.loads(LOCK.read_text())
    if f"{pins['owner']}/{pins['repo']}" != XO or set(pins["channels"]) != set(CHANNELS):
        raise ValueError("Unexpected XO source or channels")
    sources = []
    for channel in CHANNELS:
        rev = pins["channels"][channel]["rev"]
        src = locked(lock, "xo-" + channel)["locked"]
        if (not re.fullmatch("[a-f0-9]{40}", rev) or src["rev"] != rev
                or src["type"] != "github" or f"{src['owner']}/{src['repo']}" != XO):
            raise ValueError(f"Unexpected locked input for {channel}")
        sources.append(contents(XO, rev, path))
    return sources


def libvhdi_head():
    rev = json.loads(api(f"{VHDI}/commits/main"))["sha"]
    if not re.fullmatch("[a-f0-9]{64}", rev):
        raise ValueError("Expected a SHA-256 libvhdi commit")
    return rev


def release_version(source):
    version, = re.findall(r'^  version = "([0-9]{8})";$', source, re.M)
    return datetime.strptime(version, "%Y%m%d").date()


def libvhdi():
    lock = json.loads(LOCK.read_text())
    node = locked(lock, "libvhdi-nixpkg")
    url = node["locked"]["url"]
    match = re.fullmatch(re.escape(ARCHIVES) + r"([a-f0-9]{64})\.tar\.gz", url)
    spec = f'"tarball+{url}"'
    flake = FLAKE.read_text()
    if (not match or flake.count(spec) != 1 or node["locked"]["type"] != "tarball"
            or node["original"] != {"type": "tarball", "url": url}
            or node["inputs"] != {"nixpkgs": ["nixpkgs"]}):
        raise ValueError("Unexpected standalone archive pin")
    head = libvhdi_head()
    if head == match[1]:
        print("Standalone archive is current")
        return
    current = release_version(contents(VHDI, match[1], "default.nix"))
    proposed = release_version(contents(VHDI, head, "default.nix"))
    if proposed <= current:
        print(f"Standalone archive has no release newer than {current}")
        return
    new_url = f"{ARCHIVES}{head}.tar.gz"
    with candidate([LOCK, FLAKE]):
        FLAKE.write_text(flake.replace(spec, f'"tarball+{new_url}"'))
        run("nix", "flake", "lock")
        updated = json.loads(LOCK.read_text())
        new = locked(updated, "libvhdi-nixpkg")["locked"]
        if (new["narHash"] == node["locked"]["narHash"]
                or not re.fullmatch(r"sha256-[A-Za-z0-9+/]{43}=", new["narHash"])):
            raise ValueError("Expected a fresh archive hash")
        node["original"]["url"] = node["locked"]["url"] = new_url
        for key in ("narHash", "lastModified"):
            node["locked"][key] = new[key]
        if updated != lock:
            raise ValueError("Unrelated lock changes")
        build(CHECKS + "libvhdi", PACKAGES + "libvhdi.tests.fixed-vhd",
              PACKAGES + "libvhdi.tests.vhdx-boundary")
        if libvhdi_head() != head:
            raise ValueError("Standalone archive changed during validation")
    print(f"Verified standalone release {proposed} at {head}")


def permissions():
    if "fs.R_OK" not in Path("nix/compile-workspaces.nix").read_text():
        print("Permission workaround already absent")
        return
    sources = pinned_sources("@xen-orchestra/fs/src/local.js")
    if not all("fs.constants.R_OK | fs.constants.W_OK" in src and "fs.R_OK" not in src
               for src in sources):
        print("Waiting for read/write flags in all three pinned XO channels")
        return
    validate_patch("permissions")


def fuse():
    if not LEAF.exists():
        print("Private FUSE 2 package already absent")
        return
    manifests = pinned_sources("@vates/fuse-vhd/package.json")
    selectors = [json.loads(src)["dependencies"].get("fuse-native", "") for src in manifests]
    # The native build manifest supports a single registry selector. Forks
    # and renamed modules require a reviewed port. A major alone proves no ABI.
    if not all(re.fullmatch(r"\^3\.\d+\.\d+", value) for value in selectors):
        print("Waiting for a supported FUSE 3 candidate across all three XO channels")
        return
    files = sorted(LEAF.iterdir())
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    if digest.hexdigest() != "46e56a087c9dd09b4f35cbadf49237176c9d4c43a6e4af127c7e70ea930d0a90":
        raise ValueError("Private FUSE package changed. Review the removal first.")
    validate_patch("fuse3", files)


def validate_patch(name, removals=()):
    patch = RECIPES / (name + ".patch")
    files = [Path(path) for path in re.findall(r"^\+\+\+ b/(.+)$", patch.read_text(), re.M)]
    targets = [CHECKS + "xo-" + c for c in CHANNELS]
    with candidate([*files, *removals]):
        run("git", "apply", "--whitespace=error", patch)
        if removals:
            for path in removals:
                path.unlink()
            LEAF.rmdir()
            run("python3", "tests/test_fuse_compat.py")
            targets += [CHECKS + "xo-server-service", CHECKS + "automation-fixtures"]
        build(*targets)
    print(f"Verified {name} against all three pinned XO channels")


def observe():
    record = json.loads(os.environ["WATCH_RECORD"])
    if record["id"] != "xo-node":
        raise ValueError("Expected xo-node evidence")
    version, = [item["value"] for item in record["evidence"]
                if item["ref"] == "node:lts" and item["status"] == "VERSION"]
    if not re.fullmatch(r"v[1-9][0-9]*\.[0-9]+\.[0-9]+", version):
        raise ValueError("Invalid LTS version")
    current = json.loads(Path("nix/sources/node-lts.json").read_text())
    print(f"Newest upstream LTS {version}. XO selects Node {current['major']}.")
    hold = current.get("holdThrough")
    if hold and datetime.now(timezone.utc).date() <= date.fromisoformat(hold):
        print(f"Hold active through {hold} UTC.")
    else:
        print("The Node LTS updater owns Nixpkgs eligibility and proposals.")


if __name__ == "__main__":
    monitors = {"xo-libvhdi": libvhdi, "xo-permissions": permissions, "xo-fuse": fuse,
                "observe": observe}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("monitor", choices=monitors)
    monitors[parser.parse_args().monitor]()
