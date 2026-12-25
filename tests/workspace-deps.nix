# SPDX-License-Identifier: Apache-2.0
{ pkgs }:
let
  inherit (pkgs.callPackage ../nix/runtime-node.nix { }) buildNode;
  src = ./fixtures/workspace-deps;
  yarn = pkgs.yarn.override { nodejs = buildNode; };
  yarnInputs = [
    pkgs.writableTmpDirAsHomeHook
    yarn
    (pkgs.yarnConfigHook.override { inherit yarn; })
    buildNode
  ];
  yarnOfflineCache = pkgs.runCommand "xo-workspace-test-mirror" { } ''
    mkdir "$out"
    echo '# yarn lockfile v1' > "$out/yarn.lock"
  '';
  mkDeps = import ../nix/workspace-deps.nix {
    inherit (pkgs) lib stdenv;
    inherit yarnInputs;
  };
  deps = mkDeps { inherit src yarnOfflineCache; };
  # A derivation source follows the ordinary unpack path. Both installs
  # should produce exactly the same lock, links and writable dependencies.
  unfiltered = mkDeps {
    src = pkgs.runCommand "xo-workspace-test-source" { } ''cp -R ${src} "$out"'';
    inherit yarnOfflineCache;
  };
  docs = mkDeps {
    src = src + "/@fixture/tool";
    inherit yarnOfflineCache;
    docs = true;
  };
in
pkgs.runCommand "xo-workspace-deps-test"
  {
    inherit yarnOfflineCache;
    nativeBuildInputs = yarnInputs;
    dontYarnInstallDeps = true;
  }
  ''
    cmp ${deps} ${unfiltered}
    cp -R ${src} work
    chmod -R u+w work
    cd work
    ${deps.restore}
    cmp package.json ${src}/package.json
    test node_modules/client -ef packages/client
    test node_modules/@fixture/tool -ef @fixture/tool
    test ! -L node_modules/.bin/generated
    for link in node_modules/.bin/tool packages/client/node_modules/.bin/tool; do
      test -L "$link"
      test -x "$link"
      test "$link" -ef @fixture/tool/cli.js
      test "$(node "$link")" = 'original workspace'
    done
    echo test >> node_modules/.yarn-integrity
    mkdir docs
    cd docs
    ${docs.restore}
    test -e node_modules/.yarn-integrity
    test ! -e packages
    test ! -e @fixture
    touch "$out"
  ''
