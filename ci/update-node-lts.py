#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Select a newer Node LTS line from the official release index and the XO lock."""
import argparse
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess

PIN = Path("nix/sources/node-lts.json")
VERSION = re.compile(r"v([1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
CODENAME = re.compile(r"[A-Za-z]{1,40}")


def latest_lts(index):
    """Ignore Current, prereleases and the order of the upstream response."""
    releases = {}
    for entry in index:
        if entry["lts"] is False:
            continue
        match = VERSION.fullmatch(entry["version"])
        if not match:
            if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+-[0-9A-Za-z.-]+", entry["version"]):
                continue
            raise ValueError("Invalid Node.js LTS version")
        name = entry["lts"]
        if not isinstance(name, str) or not CODENAME.fullmatch(name):
            raise ValueError("Invalid Node.js LTS codename")
        version = tuple(map(int, match.groups()))
        if version in releases:
            raise ValueError("Duplicate Node.js LTS release")
        releases[version] = name

    if not releases:
        raise ValueError("No stable LTS releases in Node.js index")
    latest = max(releases)
    major = latest[0]
    versions = {".".join(map(str, v)) for v in releases if v[0] == major}
    if any(name != releases[latest] for v, name in releases.items() if v[0] == major):
        raise ValueError("Inconsistent Node.js LTS codenames")
    return {"major": major, "codename": releases[latest]}, versions, ".".join(map(str, latest))


def locked_versions(major):
    # Use only the flake's locked Nixpkgs, even when the runner has its own registry.
    expression = (f"p: [ (p.nodejs_{major}.version or null) "
                  f"(p.nodejs-slim_{major}.version or null) ]")
    return json.loads(subprocess.check_output([
        "nix", "eval", "--json", "--no-write-lock-file", "--option", "allow-import-from-derivation",
        "false", "--inputs-from", ".", "nixpkgs#legacyPackages.x86_64-linux", "--apply", expression,
    ]))


def report(message):
    print(message)
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
            print(message, file=summary)


def update(index, prepare=False, *, today=None):
    current = json.loads(PIN.read_text())
    candidate, versions, latest = latest_lts(index)
    major = candidate["major"]
    if major <= current["major"]:
        if major == current["major"] and candidate["codename"] != current["codename"]:
            raise ValueError("Upstream LTS name disagrees with the selected Node line")
        report(f"Latest upstream LTS is v{latest}. XO already selects Node {current['major']}.")
        return {}
    if "holdThrough" in current:
        end = date.fromisoformat(current["holdThrough"])
        if (today or datetime.now(timezone.utc).date()) <= end:
            report(f"Latest upstream LTS is v{latest}. XO keeps Node {current['major']} "
                   f"through {end} UTC. No upgrade proposed.")
            return {}
    if not prepare:
        report(f"New Node.js LTS line {major} ({candidate['codename']}). Latest release is v{latest}.")
        return candidate

    full, slim = locked_versions(major)
    if full != slim or full not in versions:
        report(f"Waiting for Nixpkgs to supply matching Node {major} LTS packages. "
               f"Full is {full}, slim is {slim}. The next run will check again.")
        return {}
    PIN.write_text(json.dumps(candidate, indent=2) + "\n")
    report(f"Selected Nixpkgs Node.js {full} ({candidate['codename']}) for review.")
    return {"version": full}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index", type=Path, help="Downloaded nodejs.org/dist/index.json")
    parser.add_argument("--prepare", action="store_true", help="Update the pin if Nixpkgs is ready")
    args = parser.parse_args()
    outputs = update(json.loads(args.index.read_text()), args.prepare)
    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            for key, value in outputs.items():
                print(f"{key}={value}", file=output)
