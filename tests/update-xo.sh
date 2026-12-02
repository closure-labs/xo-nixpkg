#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
temporary=$(mktemp -d)
trap 'rm -rf "$temporary"' EXIT

old_stable_rev=0000000000000000000000000000000000000000
old_latest_rev=1111111111111111111111111111111111111111
latest_rev=3333333333333333333333333333333333333333
old_rolling_rev=4444444444444444444444444444444444444444
latest_yarn_hash=sha256-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=
latest_docs_yarn_hash=sha256-BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=

write_initial_state() {
  jq -n \
    --arg old_stable_rev "$old_stable_rev" \
    --arg old_latest_rev "$old_latest_rev" \
    --arg old_rolling_rev "$old_rolling_rev" \
    --arg latest_yarn_hash "$latest_yarn_hash" \
    --arg latest_docs_yarn_hash "$latest_docs_yarn_hash" '
    {
      schemaVersion: 2,
      owner: "vatesfr",
      repo: "xen-orchestra",
      excludedStableVersions: ["9.2"],
      channels: {
        latest: {
          version: "9.1.0", rev: $old_latest_rev,
          yarnHash: $latest_yarn_hash, docsYarnHash: $latest_docs_yarn_hash
        },
        stable: {
          version: "9.0.0", rev: $old_stable_rev,
          yarnHash: "sha256-CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC=",
          docsYarnHash: "sha256-DDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDD="
        },
        rolling: {
          version: "unstable-2026-08-01", rev: $old_rolling_rev,
          yarnHash: "sha256-EEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEE=",
          docsYarnHash: "sha256-FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF="
        }
      }
    }
  ' >"$temporary/xo.json"

  {
    printf '%s\n' '{' '  inputs = {'
    printf '    xo-latest = {\n      url = "github:vatesfr/xen-orchestra/%s";\n      flake = false;\n    };\n' "$old_latest_rev"
    printf '    xo-stable = {\n      url = "github:vatesfr/xen-orchestra/%s";\n      flake = false;\n    };\n' "$old_stable_rev"
    printf '    xo-rolling = {\n      url = "github:vatesfr/xen-orchestra/%s";\n      flake = false;\n    };\n' "$old_rolling_rev"
    printf '%s\n' '  };' '}'
  } >"$temporary/flake.nix"
}

mkdir -p "$temporary/current/docs" "$temporary/candidate/docs"
printf '%s\n' '"@turbo/linux-64@2.9.17":' '  version "2.9.17"' \
  >"$temporary/current/yarn.lock"
cp "$temporary/current/yarn.lock" "$temporary/candidate/yarn.lock"
printf '%s\n' docs-lock >"$temporary/current/docs/yarn.lock"
cp "$temporary/current/docs/yarn.lock" "$temporary/candidate/docs/yarn.lock"
printf '## **9.2.1** (2026-09-02)\n' >"$temporary/candidate/CHANGELOG.md"
write_initial_state
mkdir -p "$temporary/bin"
printf '## **9.2.1**\n<img id="latest" />\n## **9.1.0**\n<img id="stable" />\n' >"$temporary/channels.md"

printf '#!%s\n' "$BASH" >"$temporary/bin/git"
cat >>"$temporary/bin/git" <<'SH'
set -euo pipefail
[[ $1 == ls-remote && $2 == --heads ]]
printf '%s\trefs/heads/release-9.1\n' "$FIXTURE_STABLE_REV"
printf '%s\trefs/heads/release-9.2\n' "$FIXTURE_LATEST_REV"
SH

printf '#!%s\n' "$BASH" >"$temporary/bin/tack"
cat >>"$temporary/bin/tack" <<'SH'
set -euo pipefail
[[ "$*" == 'update xo' ]]
case $(cat .tack/pins.toml) in
  *'?ref=release-9.1"'*) rev=$FIXTURE_STABLE_REV ;;
  *'?ref=release-9.2"'*) rev=$FIXTURE_LATEST_REV ;;
  *) exit 2 ;;
esac
jq -n --arg rev "$rev"   '{xo:{type:"github",owner:"vatesfr",repo:"xen-orchestra",rev:$rev}}' >.tack/pins.lock.json
SH

printf '#!%s\n' "$BASH" >"$temporary/bin/curl"
cat >>"$temporary/bin/curl" <<'SH'
set -euo pipefail
case ${!#} in
  */"$FIXTURE_STABLE_REV"/CHANGELOG.md) printf '## **9.1.0**\n' ;;
  */"$FIXTURE_LATEST_REV"/CHANGELOG.md) printf '## **9.2.1**\n' ;;
  *) exit 2 ;;
esac
SH
chmod +x "$temporary/bin/"{git,tack,curl}

jq -cn --arg storePath "$temporary/candidate" \
  '{hash:"sha256-GGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGGG=",storePath:$storePath}' \
  >"$temporary/prefetch.json"

run_update() {
  PATH="$temporary/bin:$PATH" \
  FIXTURE_LATEST_REV="$latest_rev" \
  FIXTURE_STABLE_REV="$old_latest_rev" \
  XO_NIXPKG_SOURCE_ROOT="$root" \
  XO_NIXPKG_XO_PIN_FILE="$temporary/xo.json" \
  XO_NIXPKG_FLAKE_FILE="$temporary/flake.nix" \
  XO_NIXPKG_RELEASE_CHANNELS_FILE="$temporary/channels.md" \
  XO_NIXPKG_PREFETCH_JSON="${XO_NIXPKG_PREFETCH_JSON:-$temporary/prefetch.json}" \
  XO_NIXPKG_CURRENT_SOURCE="$temporary/current" \
    bash "$root/scripts/update.sh" "$@"
}

run_update --release
jq -e \
  --arg latest "$latest_rev" \
  --arg stable "$old_latest_rev" \
  --arg yarnHash "$latest_yarn_hash" \
  --arg docsYarnHash "$latest_docs_yarn_hash" '
  .schemaVersion == 2 and
  .excludedStableVersions == ["9.2"] and
  .channels.latest.version == "9.2.1" and
  .channels.latest.rev == $latest and
  .channels.stable.version == "9.1.0" and
  .channels.stable.rev == $stable and
  .channels.latest.yarnHash == $yarnHash and
  .channels.latest.docsYarnHash == $docsYarnHash and
  (.channels.latest | has("platformTools") | not) and
  (.channels.latest | has("hash") | not)
' "$temporary/xo.json" >/dev/null
grep -F "github:vatesfr/xen-orchestra/$latest_rev" "$temporary/flake.nix" >/dev/null
grep -F "github:vatesfr/xen-orchestra/$old_latest_rev" "$temporary/flake.nix" >/dev/null

# Exact current channels are no-ops and do not prefetch or build anything.
XO_NIXPKG_PREFETCH_JSON="$temporary/missing-prefetch.json" run_update --release >/dev/null

# The source archive must corroborate the version at the locked branch head.
write_initial_state
printf '## **9.2.2** (2026-09-03)\n' >"$temporary/candidate/CHANGELOG.md"
before_failure=$(sha256sum "$temporary/xo.json" "$temporary/flake.nix")
if run_update --release >/dev/null 2>&1; then
  echo 'Mismatched branch and archive changelogs were accepted' >&2
  exit 1
fi
[[ $(sha256sum "$temporary/xo.json" "$temporary/flake.nix") == "$before_failure" ]]

# Changed rolling lockfiles exercise both fixed-output hash calculations.
write_initial_state
printf '\n# root lock changed\n' >>"$temporary/candidate/yarn.lock"
printf '\n# docs lock changed\n' >>"$temporary/candidate/docs/yarn.lock"
printf '#!%s\n' "$(command -v bash)" >"$temporary/bin/nix-build"
cat >>"$temporary/bin/nix-build" <<'SH'
set -euo pipefail
printf '%s\n' "$*" >>"$PREFETCH_NIX_LOG"
case " $* " in
  *' --arg normalized true '*) hash='sha256-HHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHH=' ;;
  *' --arg normalized false '*) hash='sha256-IIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIII=' ;;
  *) echo 'missing normalized argument' >&2; exit 2 ;;
esac
printf 'error: hash mismatch\n  got:    %s\n' "$hash" >&2
exit 1
SH
chmod +x "$temporary/bin/nix-build"
: >"$temporary/prefetch-nix.log"

rolling_rev=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
PATH="$temporary/bin:$PATH" \
PREFETCH_NIX_LOG="$temporary/prefetch-nix.log" \
XO_NIXPKG_NIXPKGS_PATH=/nix/store/test-nixpkgs \
XO_NIXPKG_UPSTREAM_REV="$rolling_rev" \
XO_NIXPKG_UPSTREAM_DATE=2026-08-20 \
  run_update --rolling >/dev/null

jq -e --arg rev "$rolling_rev" '
  .channels.rolling.version == "unstable-2026-08-20" and
  .channels.rolling.rev == $rev and
  .channels.rolling.yarnHash == "sha256-HHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHH=" and
  .channels.rolling.docsYarnHash == "sha256-IIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIII="
' "$temporary/xo.json" >/dev/null
grep -F "github:vatesfr/xen-orchestra/$rolling_rev" "$temporary/flake.nix" >/dev/null
grep -F -- "$root/nix/prefetch-yarn-deps.nix" "$temporary/prefetch-nix.log" >/dev/null
grep -F -- '--argstr yarnLock' "$temporary/prefetch-nix.log" >/dev/null

printf 'XO channel update fixtures passed\n'
