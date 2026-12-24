#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Exercise the actual locked Nixpkgs hook with recording tools.
set -eo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
temporary=$(mktemp -d)
trap 'rm -rf -- "$temporary"' EXIT
export TMPDIR="$temporary" NIX_BUILD_CORES=1
prefix=$temporary/out
mkdir -p "$prefix/libexec/node_modules/pkg" "$prefix/bin"
touch "$prefix/libexec/node_modules/pkg/"{app.js,chunk.js.map,bundle.mjs,types.d.ts,package.json,native.node,addon.so,lib.a,existing.ignore}
touch "$prefix/libexec/node_modules/pkg/"{LICENSE,license,LICENCE,LICENSE-MIT,.npmignore,.eslintrc,.nycrc,.editorconfig,yarn.lock,Makefile}
touch "$prefix/libexec/node_modules/pkg/"{index.js.flow,api.h,api.cc,api.c,app.tsx,binding.gyp,form.hbs}
touch "$prefix/libexec/node_modules/pkg/"{LICENSE.node,lib.so.2,addon.bare,unknown,turbo}
touch "$prefix/bin/tool"
export STRIP=$temporary/record RANLIB=$temporary/ranlib
{
  printf '#!%s\n' "$BASH"
  # shellcheck disable=SC2016 # Expand in the recording tool.
  echo 'basename "${!#}" >> "$TMPDIR/seen"'
} > "$STRIP"
cp "$STRIP" "$RANLIB"
chmod +x "$STRIP" "$RANLIB"
# shellcheck disable=SC1090
source "${1:?pass the pinned strip.sh}"
# shellcheck disable=SC2034 # Read by the upstream hook.
stripExclude=('*.ignore')
# shellcheck disable=SC1091
source "$root/nix/strip-exclusions.sh"
_doStrip
# Archives go through both strip and ranlib.
diff -u <(printf '%s\n' LICENSE.node addon.bare addon.so lib.a lib.a lib.so.2 native.node tool turbo unknown) \
  <(LC_ALL=C sort "$temporary/seen")
