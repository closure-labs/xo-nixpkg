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
  # Simulate the tree after yarnConfigHook's --ignore-platform install.
  # Keep this fixture offline and exercise the production archive and restore.
  workspace =
    source:
    (mkDeps {
      src = source;
      inherit yarnOfflineCache;
    }).overrideAttrs
      {
        preInstall = ''
          # Same compiler version, different workspace paths. Preserve all
          # files except for sharing identical library contents in the tar.
          for modules in node_modules packages/client/node_modules @fixture/tool/node_modules; do
            mkdir -p "$modules/typescript/lib" "$modules/@types/node"
            echo '{"name":"typescript","version":"5.9.3"}' > "$modules/typescript/package.json"
            echo '{"name":"@types/node","version":"22.0.0"}' > "$modules/@types/node/package.json"
            echo 'compiler' > "$modules/typescript/lib/typescript.js"
            echo 'declaration' > "$modules/@types/node/index.d.ts"
            echo 'executable' > "$modules/typescript/lib/start.js"
            chmod +x "$modules/typescript/lib/start.js"
            echo 'AB' > "$modules/typescript/lib/different.js"
            ln -s typescript.js "$modules/typescript/lib/alias.js"
          done
          echo 'CD' > packages/client/node_modules/typescript/lib/different.js
          echo '{"name":"typescript","version":"5.2.2"}' > @fixture/tool/node_modules/typescript/package.json
          mkdir -p node_modules/{loader/node_modules/arm,consumer,foreign-bin} \
            node_modules/@native/{linux,musl,mac,required} packages/client/node_modules/win
          cat > node_modules/loader/package.json <<'JSON'
          {"name":"loader","optionalDependencies":{
            "@native/linux":"1","@native/musl":"1","@native/mac":"1","@native/required":"1",
            "arm":"1","win":"1","foreign-bin":"1"
          }}
          JSON
          echo '{"name":"consumer","dependencies":{"@native/required":"1"}}' > node_modules/consumer/package.json
          echo '{"name":"@native/linux","os":["linux"],"cpu":["x64"],"libc":["glibc"]}' > node_modules/@native/linux/package.json
          echo '{"name":"@native/musl","libc":["musl"]}' > node_modules/@native/musl/package.json
          echo '{"name":"@native/mac","os":["darwin"]}' > node_modules/@native/mac/package.json
          echo '{"name":"@native/required","os":["!linux"]}' > node_modules/@native/required/package.json
          echo '{"name":"arm","cpu":["arm64"]}' > node_modules/loader/node_modules/arm/package.json
          echo '{"name":"win","os":["!linux"]}' > packages/client/node_modules/win/package.json
          echo '{"name":"foreign-bin","os":"win32","bin":"cli"}' > node_modules/foreign-bin/package.json
          # Simulate nested, workspace-local tsc launchers from Yarn Classic.
          for workspace in packages/client @fixture/tool; do
            modules="$workspace/node_modules"
            mkdir -p "$modules"/{.bin,typescript/bin}
            printf '%s\n' '#!/usr/bin/env node' 'console.log("workspace compiler")' > "$modules/typescript/bin/tsc"
            chmod +x "$modules/typescript/bin/tsc"
            ln -s ../typescript/bin/tsc "$modules/.bin/tsc"
          done
          touch node_modules/foreign-bin/cli
          ln -s ../foreign-bin/cli node_modules/.bin/foreign-bin
        '';
      };
  deps = workspace src;
  # A derivation source follows the ordinary unpack path. Both installs
  # should produce exactly the same lock, links and writable dependencies.
  unfiltered = workspace (pkgs.runCommand "xo-workspace-test-source" { } ''cp -R ${src} "$out"'');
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
    # Restore must preserve symlinks, file modes and version boundaries.
    root=node_modules/typescript/lib
    nested=packages/client/node_modules/typescript/lib
    test "$root/typescript.js" -ef "$nested/typescript.js"
    test node_modules/@types/node/index.d.ts -ef packages/client/node_modules/@types/node/index.d.ts
    test ! "$root/typescript.js" -ef @fixture/tool/node_modules/typescript/lib/typescript.js
    test ! "$root/start.js" -ef "$nested/start.js"
    test -x "$nested/start.js"
    test -L "$nested/alias.js"
    test "$(cat "$nested/different.js")" = CD
    test "$(cat "$root/different.js")" = AB
    cmp package.json ${src}/package.json
    test node_modules/client -ef packages/client
    test node_modules/@fixture/tool -ef @fixture/tool
    test ! -L node_modules/.bin/generated
    test -e node_modules/.bin/foreign-bin
    test -f node_modules/@native/linux/package.json
    test -f node_modules/@native/required/package.json
    test ! -e node_modules/@native/musl
    test ! -e node_modules/@native/mac
    test ! -e node_modules/loader/node_modules/arm
    test ! -e packages/client/node_modules/win
    for link in node_modules/.bin/tool packages/client/node_modules/.bin/tool; do
      test -L "$link"
      test -x "$link"
      test "$link" -ef @fixture/tool/cli.js
      test "$(node "$link")" = 'original workspace'
    done
    for workspace in packages/client @fixture/tool; do
      compiler="$workspace/node_modules/.bin/tsc"
      test -L "$compiler"
      test "$(head -1 "$compiler")" = '#!${buildNode}/bin/node'
      test "$("$compiler")" = 'workspace compiler'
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
