# SPDX-License-Identifier: Apache-2.0
{
  lib,
  stdenv,
  makeWrapper,
  nodejs,
  yarnInputs,
  workspaceDeps,
  yarnOfflineCache,
  src,
  concurrency,
}:
let
  # Keep the workspace manifests in every projection. Turbo needs them for
  # dependency ordering even when the corresponding sources are not compiled.
  project =
    part:
    let
      prefix = "${src}/";
      include =
        path: type:
        let
          rel = lib.removePrefix prefix path;
          owner =
            if builtins.match "packages/xo-server[^/]*(/.*)?" rel != null then
              "server"
            else if builtins.match "packages/xo-web(/.*)?" rel != null then
              "xo5"
            else if builtins.match "@xen-orchestra/web(-core)?(/.*)?" rel != null then
              "xo6"
            else if builtins.match "@xen-orchestra/(lite|qa-test)(/.*)?" rel != null then
              "unused"
            else
              null;
        in
        !(builtins.elem rel [
          "docs"
          ".github"
          "@xen-orchestra/vmware-explorer/vectura"
        ])
        && (owner == null || owner == part || builtins.match "[^/]+/[^/]+(/package\\.json)?" rel != null);
    in
    builtins.path {
      path = "${src}";
      name = "xo-${part}-source";
      filter = include;
    };

  base = {
    nativeBuildInputs = yarnInputs;
    inherit yarnOfflineCache;
    dontYarnInstallDeps = true;
    postConfigure = workspaceDeps.restore;
    dontFixup = true;
    env = {
      HUSKY = "0";
      CI = "1";
      DO_NOT_TRACK = "1";
      TURBO_TELEMETRY_DISABLED = "1";
      TURBO_CONCURRENCY = toString concurrency;
    };
  };
  # Yarn already installed the lock-matched static executable. Invoke it
  # directly to prevent the npm shim from ever falling back to a download.
  turbo = ''
    turbo="$PWD/node_modules/@turbo/linux-64/bin/turbo"
    test "$("$turbo" --version)" = "$(node -p "require('./node_modules/turbo/package.json').version")"
  '';
  indexModules = ''
    head -n1 node_modules/index-modules/index.js | grep -Eq '^#!/(usr/bin/env node|nix/store/[0123456789abcdfghijklmnpqrsvwxyz]{32}-[A-Za-z0-9._+-]+/bin/node)$'
    tail -n+2 node_modules/index-modules/index.js | sha256sum | grep -q '^014a05f3a78fee6bf5f7f01acc181222268bc39bea3da3bbd19a831b9aa93970  -$'
    patch --batch --fuzz=0 -p1 -d node_modules/index-modules < ${./patches/index-modules-deterministic.patch}
  '';
  # The ^... selectors compile the dependencies of the five upstream filters.
  # Include the backup archive itself. Its dist/ is used by the server.
  shared = stdenv.mkDerivation (
    base
    // {
      name = "xo-shared-workspaces";
      src = project "shared";
      postPatch = ''
        # XO imports fs-extra, which omits the direct flags on Node 24.
        # Undefined | undefined would silently check existence only.
        # The three locked channels can adopt the fix independently.
        if grep -Fq 'fs.R_OK' @xen-orchestra/fs/src/local.js || ! grep -Fq 'fs.constants.R_OK | fs.constants.W_OK' @xen-orchestra/fs/src/local.js; then
          substituteInPlace @xen-orchestra/fs/src/local.js \
            --replace-fail 'fs.R_OK | fs.W_OK' 'fs.constants.R_OK | fs.constants.W_OK'
        fi
      '';
      buildPhase = ''
        runHook preBuild
        ${turbo}
        "$turbo" run build --cache=local: --filter='xo-server^...' --filter='xo-server-*^...' \
          --filter='@xen-orchestra/backup-archive...' --filter='xo-web^...' --filter='@xen-orchestra/web^...'
        runHook postBuild
      '';
      installPhase = ''
        runHook preInstall
        test -s @xen-orchestra/backup-archive/dist/index.mjs
        test -s @xen-orchestra/rest-api/open-api/spec/swagger.json
        mkdir -p "$out"
        shopt -s nullglob
        cp -a --parents @*/*/dist packages/*/dist @xen-orchestra/rest-api/open-api/spec \
          @xen-orchestra/fs/src/local.js "$out/"
        runHook postInstall
      '';
    }
  );

  useShared = ''
    cp -R --no-preserve=mode ${shared}/. .
  '';
  # A same-width placeholder keeps source map offsets stable and allows
  # revision-only updates to reuse the XO5 bundle.
  revisionMarker = "XO_REVISION_0000000000000000000000000000";
  web =
    part: directory: prepare:
    stdenv.mkDerivation (
      base
      // {
        name = "xo-${part}-web";
        src = project part;
        nativeBuildInputs = yarnInputs ++ [ makeWrapper ];
        buildPhase = ''
          runHook preBuild
          ${useShared}
          ${prepare}
          yarn --offline --cwd ${directory} run build
          runHook postBuild
        '';
        installPhase = ''
          runHook preInstall
          test -s ${directory}/dist/index.html
          mkdir -p "$out"
          cp -a --parents ${directory}/dist ${directory}/package.json "$out/"
          runHook postInstall
        '';
      }
    );
in
{
  inherit shared revisionMarker;
  xo5 = web "xo5" "packages/xo-web" ''
    ${indexModules}
    substituteInPlace packages/xo-web/package.json \
      --replace-fail 'GIT_HEAD=$(git rev-parse HEAD)' 'GIT_HEAD=${revisionMarker}'
  '';
  xo6 = web "xo6" "@xen-orchestra/web" ''
    vue_tsc_target="$(readlink -e node_modules/.bin/vue-tsc)"
    mkdir -p @xen-orchestra/web/node_modules/.bin
    rm -f @xen-orchestra/web/node_modules/.bin/vue-tsc
    makeWrapper ${nodejs}/bin/node @xen-orchestra/web/node_modules/.bin/vue-tsc \
      --add-flags "$vue_tsc_target"
  '';
  serverSource = project "server";
  buildServer = ''
    ${useShared}
    ${indexModules}
    ${turbo}
    "$turbo" run build --cache=local: --only --filter=xo-server --filter='xo-server-*'
  '';
}
