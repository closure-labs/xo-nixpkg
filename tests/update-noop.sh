#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
temporary=$(mktemp -d)
trap 'rm -rf "$temporary"' EXIT
mkdir -p "$temporary/bin"
cp "$root/nix/sources/xen-orchestra.json" "$temporary/xo.json"
cp "$root/flake.nix" "$temporary/flake.nix"

xo_version=$(jq -er .channels.latest.version "$temporary/xo.json")
stable_version=$(jq -er 'if .channels.stable.fallbackToLatest then "0.0" else .channels.stable.version end' \
  "$temporary/xo.json")
printf '## **%s**\n<img id="latest" />\n## **%s**\n<img id="stable" />\n' \
  "$xo_version" "$stable_version" >"$temporary/channels.md"

printf '#!%s\n' "$(command -v bash)" >"$temporary/bin/nix"
cat >>"$temporary/bin/nix" <<'SH'
set -euo pipefail
printf '%s\n' "$*" >>"$NOOP_NIX_LOG"
echo "No-change updater unexpectedly invoked Nix: $*" >&2
exit 99
SH
chmod +x "$temporary/bin/nix"
: >"$temporary/nix.log"

xo_command=(bash "$root/ci/update-xo.sh")
if [[ -n ${XO_NIXPKG_UPDATE_XO_WRAPPER:-} ]]; then
  xo_command=("$XO_NIXPKG_UPDATE_XO_WRAPPER")
fi
PATH="$temporary/bin:$PATH" \
NOOP_NIX_LOG="$temporary/nix.log" \
XO_NIXPKG_SOURCE_ROOT="$root" \
XO_NIXPKG_UPDATE_IN_DEV_SHELL=1 \
XO_NIXPKG_UPDATE_XO_SOURCE_COMMAND="$root/scripts/update.sh" \
XO_NIXPKG_XO_PIN_FILE="$temporary/xo.json" \
XO_NIXPKG_FLAKE_FILE="$temporary/flake.nix" \
XO_NIXPKG_RELEASE_CHANNELS_FILE="$temporary/channels.md" \
  "${xo_command[@]}" --release "$temporary/xo-output"
grep -Fx 'changed=false' "$temporary/xo-output" >/dev/null
if [[ -s $temporary/nix.log ]]; then
  echo 'No-change XO updater invoked Nix' >&2
  exit 1
fi
