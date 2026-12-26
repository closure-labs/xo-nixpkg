{
  lib,
  stdenv,
  callPackage,
  turboConcurrency ? 2,
  fetchYarnDeps,
  yarn,
  yarnConfigHook,
  writableTmpDirAsHomeHook,
  python3,
  node-gyp,
  pkg-config,
  makeWrapper,
  runCommand,
  libpng,
  zlib,
  fuse2,
  channel,
  docsYarnHash,
  source,
  sourceRev,
  version,
  withBrowserSourceMaps ? false,
  withTypeScriptDeclarations ? false,
  yarnHash,
}:

let
  runtimeNode = callPackage ./nix/runtime-node.nix { };
  inherit (runtimeNode) buildNode;
  mkWorkspaceDeps = import ./nix/workspace-deps.nix { inherit lib stdenv yarnInputs; };
  fetchNormalizedYarnDeps = import ./nix/fetch-normalized-yarn-deps.nix {
    inherit fetchYarnDeps;
  };
  # Keep Yarn classic on the same Node major as Xen Orchestra. nixpkgs' default
  # yarn may otherwise run with a different Node major than the build tools.
  yarn' = yarn.override {
    nodejs = buildNode;
  };
  yarnConfigHook' = yarnConfigHook.override {
    yarn = yarn';
  };

  yarnInputs = [
    writableTmpDirAsHomeHook
    yarn'
    yarnConfigHook'
    buildNode
  ];
  nativeBuildTools = yarnInputs ++ [
    python3
    node-gyp
    pkg-config
  ];
  nativeLibraries = [
    # Upstream fuse-native 2.2.6 requires the FUSE 2 ABI; never pkgs.fuse
    # (which now denotes FUSE 3). This dependency is scoped to XO only.
    fuse2
    zlib
    libpng
    stdenv.cc.cc.lib
  ];
  buildEnvironment = {
    HUSKY = "0";
    CI = "1";
    DO_NOT_TRACK = "1";
    SCARF_ANALYTICS = "false";
    TURBO_TELEMETRY_DISABLED = "1";
    YARN_PRODUCTION = "false";
    NPM_CONFIG_PRODUCTION = "false";
    npm_config_nodedir = "${buildNode}";
    npm_config_node_gyp = "${node-gyp}/bin/node-gyp";
    npm_config_python = "${python3}/bin/python3";
    LD_LIBRARY_PATH = lib.makeLibraryPath [ fuse2 ];
  };

  # Keep the native build and the shipped JS loader on the same FUSE 2 ABI.
  patchFuse = building: ''
    if [ -f node_modules/fuse-shared-library-linux/index.js ]; then
      node -e '
    const fs = require("node:fs")
    const q = String.fromCharCode(39)

    const file = "node_modules/fuse-shared-library-linux/index.js"
    let source = fs.readFileSync(file, "utf8")

    function replace(needle, replacement) {
      if (!source.includes(needle)) {
        throw new Error("cannot find expected fuse-shared-library-linux text: " + needle)
      }
      source = source.replace(needle, replacement)
    }

    replace(
      "const FUSE = path.join(__dirname, " + q + "libfuse" + q + ")",
      "const FUSE = " + q + "${lib.getBin fuse2}" + q
    )
    replace(
      "const lib = path.join(FUSE, " + q + "lib/libfuse.so" + q + ")",
      "const lib = " + q + "${lib.getLib fuse2}/lib/libfuse.so" + q
    )
    replace(
      "const include = path.join(FUSE, " + q + "include" + q + ")",
      "const include = " + q + "${lib.optionalString building "${lib.getDev fuse2}/include/fuse"}" + q
    )

    source = source.replace(
      /function beforeMount \(cb\) {[\s\S]*?\n}\n\nfunction beforeUnmount/,
      "function beforeMount (cb) {\n  if (!cb) cb = noop\n  process.nextTick(cb)\n}\n\nfunction beforeUnmount"
    )
    source = source.replace(
      /function configure \(cb\) {[\s\S]*?\n}\n\nfunction isConfigured/,
      "function configure (cb) {\n  if (!cb) cb = noop\n  process.nextTick(cb)\n}\n\nfunction isConfigured"
    )
    source = source.replace(
      /function isConfigured \(cb\) {[\s\S]*?\n}\n\nfunction runAll/,
      "function isConfigured (cb) {\n  process.nextTick(cb, null, true)\n}\n\nfunction runAll"
    )

    fs.writeFileSync(file, source)
    '
    fi
  '';

in
assert lib.assertMsg (builtins.elem turboConcurrency [
  1
  2
]) "Use one or two Turbo workers";
assert lib.assertMsg (
  lib.versions.major fuse2.version == "2"
) "XO upstream fuse-native requires the explicit FUSE 2 compatibility dependency";
stdenv.mkDerivation (
  finalAttrs:
  let
    workspaceDeps = mkWorkspaceDeps {
      inherit (finalAttrs) src yarnOfflineCache;
    };
    # A read-only flake check can compute the projected store path without
    # creating it. Read manifests and yarn.lock from the locked input itself.
    docsRoot = "${finalAttrs.src}/docs";
    docsDeps = mkWorkspaceDeps {
      src = docsRoot;
      yarnOfflineCache = finalAttrs.docsYarnOfflineCache;
      docs = true;
    };
    compilation = import ./nix/compile-workspaces.nix {
      inherit
        lib
        stdenv
        makeWrapper
        yarnInputs
        workspaceDeps
        ;
      inherit (finalAttrs) src yarnOfflineCache;
      nodejs = buildNode;
      concurrency = turboConcurrency;
    };
    vectura = callPackage ./nix/vectura.nix {
      src = builtins.path {
        path = "${finalAttrs.src}/@xen-orchestra/vmware-explorer/vectura";
        name = "vectura-source";
      };
    };

    # Project only the documentation subtree out of the locked flake input.
    # Application-only edits should leave the docs path and search ID unchanged.
    embeddedDocs = stdenv.mkDerivation {
      name = "xo-embedded-docs";
      src = builtins.path {
        path = docsRoot;
        name = "xo-docs-source";
      };
      nativeBuildInputs = yarnInputs;
      yarnOfflineCache = finalAttrs.docsYarnOfflineCache;
      env = {
        CI = "1";
        DO_NOT_TRACK = "1";
        SCARF_ANALYTICS = "false";
      };
      dontYarnInstallDeps = true;
      postConfigure = docsDeps.restore;
      buildPhase = ''
        runHook preBuild
        echo '792c072bf2923791252b10c3dfc9dd6eee5cbd85d80429143fcdd433ef7bad1c  node_modules/docusaurus-lunr-search/src/index.js' | sha256sum --check --status
        patch --batch --fuzz=0 -p1 -d node_modules/docusaurus-lunr-search < ${./nix/patches/docusaurus-lunr-search-reproducible.patch}
        # Docusaurus serializes the site config into the browser bundle. Let
        # it resolve these modules from the site directory at build time.
        for module in docusaurus-lunr-search ./src/clientModules/{matomo,movedAnchors}.ts; do
          substituteInPlace docusaurus.config.ts --replace-fail "require.resolve('$module')" "'$module'"
        done
        # Webpack hashes the inline image loader query verbatim. Use the
        # package name only if url-loader resolves the same fallback file.
        node <<'JS'
        const assert = require('node:assert/strict')
        const fs = require('node:fs')
        const { createRequire } = require('node:module')
        const utils = require.resolve('./node_modules/@docusaurus/utils/lib/webpackUtils.js')
        const fromUtils = createRequire(utils)
        const fromUrlLoader = createRequire(fromUtils.resolve('url-loader'))
        assert.equal(fromUrlLoader.resolve('file-loader'), fromUtils.resolve('file-loader'))
        const query = "&fallback=''${(0, pathUtils_1.escapePath)(require.resolve('file-loader'))}"
        const parts = fs.readFileSync(utils, 'utf8').split(query)
        assert.equal(parts.length, 2, 'Expected one inline image loader fallback')
        fs.writeFileSync(utils, parts.join('&fallback=file-loader'))
        JS
        # Nix can redirect $out during --rebuild. Hash the docs source,
        # dependency archive and build instructions (including the patch)
        # instead. Map hex e to g to fit the search plugin's Nix alphabet.
        XO_DOCS_BUILD_ID="$(
          printf '%s\0' "$src" '${docsDeps}' "$buildPhase" | sha256sum | cut -c1-32 | tr e g
        )"
        export XO_DOCS_BUILD_ID
        yarn --offline run build:xo-server
        runHook postBuild
      '';
      installPhase = ''
        runHook preInstall
        test -s build-embed/index.html
        for module in matomo movedAnchors; do
          grep -Fq "/src/clientModules/$module.ts" .docusaurus/client-modules.js
        done
        if grep -rFl -- "$(pwd -P)/" build-embed; then
          echo 'Embedded docs contain the absolute build directory' >&2
          exit 1
        fi
        # Docusaurus exposes both stable and cache-busted URLs. Only link
        # byte-identical files within this tree so both URLs survive copying.
        (
          cd build-embed
          for name in lunr-index search-doc; do
            cmp "$name.json" "$name-$XO_DOCS_BUILD_ID.json"
            ln -sf "$name-$XO_DOCS_BUILD_ID.json" "$name.json"
          done
          for image in assets/images/mcp-workflow-*.png; do
            if cmp -s "$image" img/xo5/mcp-workflow.png; then
              ln -sf ../../img/xo5/mcp-workflow.png "$image"
            fi
          done
        )
        mkdir -p "$out"
        cp -a build-embed "$out/"
        runHook postInstall
      '';
    };

    # The native dependency graph depends on the normalized lock, root Yarn
    # resolutions and toolchain, independently of application/release metadata.
    resolutions =
      (builtins.fromJSON (builtins.readFile "${finalAttrs.src}/package.json")).resolutions or { };
    nativeAddons = stdenv.mkDerivation {
      name = "xo-native-addons";
      dontUnpack = true;
      # These custom directories are outside stdenv's default strip list.
      stripDebugList = [
        "argon2"
        "fuse-native"
        "leveldown"
      ];
      nativeBuildInputs = nativeBuildTools;
      buildInputs = nativeLibraries;
      inherit (finalAttrs) yarnOfflineCache;
      disallowedRequisites = [
        python3
        node-gyp
      ];
      env = buildEnvironment;
      preConfigure = ''
        install -m644 "$yarnOfflineCache/yarn.lock" yarn.lock
        python3 ${./nix/native-addon-manifest.py} yarn.lock ${lib.escapeShellArg (builtins.toJSON resolutions)} > package.json
      '';
      buildPhase = ''
        runHook preBuild
        ${patchFuse true}
        node_gyp_build="$PWD/node_modules/.bin/node-gyp-build"
        if [ ! -x "$node_gyp_build" ]; then
          echo "ERROR: Cannot find node-gyp-build in node_modules/.bin" >&2
          exit 1
        fi

        rebuildNodeModuleFromSource() {
          local modulePath="$1"
          test -d "$modulePath" && test ! -L "$modulePath" || exit 1

          echo "rebuilding $modulePath from source"
          (
            cd "$modulePath"
            rm -rf build
            npm_config_build_from_source=true \
            npm_config_nodedir="${buildNode}" \
            npm_config_node_gyp="${node-gyp}/bin/node-gyp" \
            npm_config_python="${python3}/bin/python3" \
              "$node_gyp_build"
          )
        }

        rebuildNodeModuleFromSource node_modules/fuse-native
        rebuildNodeModuleFromSource node_modules/argon2
        rebuildNodeModuleFromSource node_modules/leveldown
        rm -rf node_modules/fuse-native/build/Release/{.deps,build,obj.target}
        rm -f node_modules/fuse-native/build/Release/libfuse.so
        python3 ${./nix/cleanup-native-build-metadata.py} "$PWD"
        runHook postBuild
      '';
      installPhase = ''
        runHook preInstall
        for name in argon2 fuse-native leveldown; do
          mkdir -p "$out/$name"
          cp -a "node_modules/$name/"{package.json,build} "$out/$name/"
        done
        runHook postInstall
      '';
    };
    # Match nested dependencies too. Do not follow workspace links or split
    # XO's own exported declarations (for example @vates/types/xo).
    findDeclarations = ''find . -regextype posix-extended -regex '.*/node_modules/.*\.d\.[cm]?ts(\.map)?' -type f'';
    # Both developer configurations preserve the original paths and contents.
    checkDeclarations = ''
      (
        set -o pipefail
        (cd ${server} && ${findDeclarations} -exec sha256sum {} +) \
          | (cd "$xo_root" && sha256sum --check --status)
      )
    '';

    server = stdenv.mkDerivation {
      name = "xo-server-runtime";
      patches = [
        ./nix/patches/xo-server-immutable-source.patch
        ./nix/patches/xo-isolated-file-restore.patch
        ./nix/patches/xo-server-generation-config.patch
      ];

      src = compilation.serverSource;
      nativeBuildInputs = yarnInputs ++ [ python3 ];
      inherit (finalAttrs) yarnOfflineCache;
      dontYarnInstallDeps = true;
      dontFixup = true;
      postConfigure = workspaceDeps.restore;
      env = {
        HUSKY = "0";
        CI = "1";
        TURBO_TELEMETRY_DISABLED = "1";
        TURBO_CONCURRENCY = toString turboConcurrency;
      };
      postPatch = ''
        cp ${./nix/isolated-file-restore.mjs} @xen-orchestra/backups/_isolatedFileRestore.mjs
        cp ${./nix/xo-generation-config.mjs} packages/xo-server/src/_nixGenerationConfig.mjs
        substituteInPlace packages/xo-server/.babelrc.cjs \
          --replace-fail "const { execFileSync } = require('node:child_process')" "" \
          --replace-fail "execFileSync('git', ['rev-parse', '--short', 'HEAD']).toString().trim()" \
                         "'XOREV00'"

        # TypeScript in newer toolchains infers `Object.entries()` values as unknown.
        # Coerce labels to string for xo-server-openmetrics build compatibility.
        if [ -f packages/xo-server-openmetrics/src/openmetric-formatter.mts ] \
          && grep -q "labels\\[key\\] = value" packages/xo-server-openmetrics/src/openmetric-formatter.mts; then
          substituteInPlace packages/xo-server-openmetrics/src/openmetric-formatter.mts \
            --replace-fail "labels[key] = value" \
                           "labels[key] = typeof value === 'string' ? value : String(value)"
        fi

      '';

      preBuild = ''
        set -euo pipefail

        ${patchFuse false}
        for name in argon2 fuse-native leveldown; do
          module="node_modules/$name"
          built="${nativeAddons}/$name"
          test -d "$module" && test ! -L "$module" || exit 1
          cmp "$module/package.json" "$built/package.json"
          rm -rf "$module/build"
          cp -a "$built/build" "$module/"
          chmod -R u+w "$module/build"
        done

        rm -rf \
          node_modules/argon2/prebuilds \
          node_modules/fuse-native/prebuilds \
          node_modules/leveldown/prebuilds \
          node_modules/fuse-shared-library-linux*/example/build \
          node_modules/fuse-shared-library-linux*/libfuse

        if [ -f node_modules/http-proxy/lib/http-proxy/index.js ] \
          && grep -q "require('util')._extend" node_modules/http-proxy/lib/http-proxy/index.js; then
            substituteInPlace node_modules/http-proxy/lib/http-proxy/index.js \
              --replace-fail "extend    = require('util')._extend," \
                             "extend    = Object.assign,"
        fi
      '';

      buildPhase = ''
        runHook preBuild
        ${compilation.buildServer}
        runHook postBuild
      '';
      installPhase = ''
        runHook preInstall
        python3 ${./nix/runtime-tree.py} ${./nix/supply-inventory.py} "$out"
        bash ${./nix/cleanup-turbo-logs.sh} "$out"
        python3 ${./nix/cleanup-native-build-metadata.py} "$out"
        # yarnConfigHook patches npm executables to the full build-time Node.
        # Only replace that exact interpreter in retained scripts.
        find "$out" -type f -perm /111 -exec grep -IlZ '^#!${buildNode}/bin/node' {} \; \
          | xargs -0 -r sed -i '1s|^#!${buildNode}/bin/node|#!${runtimeNode.nodejs}/bin/node|'
        runHook postInstall
      '';
    };
  in
  {
    pname = "xen-orchestra-ce";
    inherit version;

    # The flake input owns the immutable source revision and NAR hash.
    src = source;

    yarnOfflineCache = fetchNormalizedYarnDeps {
      yarnLock = builtins.path {
        name = "xo-yarn.lock";
        path = "${finalAttrs.src}/yarn.lock";
      };
      hash = yarnHash;
    };

    docsYarnOfflineCache = fetchYarnDeps {
      yarnLock = builtins.path {
        name = "xo-docs-yarn.lock";
        path = "${docsRoot}/yarn.lock";
      };
      hash = docsYarnHash;
    };

    dontUnpack = true;
    dontConfigure = true;
    dontBuild = true;
    nativeBuildInputs = [
      makeWrapper
      runtimeNode.nodejs
    ];
    disallowedRequisites = [
      python3
      node-gyp
      buildNode
      (lib.getDev fuse2)
      workspaceDeps
      docsDeps
      yarn'
    ];

    installPhase = ''
      runHook preInstall
      xo_root="$out/libexec/xen-orchestra"
      mkdir -p "$xo_root/docs" "$out/bin"
      # Preserve executable bits on the server CLI and dependency scripts.
      cp -a --no-preserve=ownership ${server}/. "$xo_root/"
      chmod -R u+w "$xo_root"
      ${lib.optionalString (!withTypeScriptDeclarations) ''
        (cd "$xo_root" && ${findDeclarations} -delete)
      ''}
      # Keep the Rust dependency independent of the JS compilation.
      mkdir -p "$xo_root/@xen-orchestra/vmware-explorer/vectura"
      ln -s ${lib.getExe vectura} "$xo_root/@xen-orchestra/vmware-explorer/vectura/vectura"
      cp -R --no-preserve=mode ${compilation.xo5}/. ${compilation.xo6}/. "$xo_root/"
      cp -R --no-preserve=mode ${embeddedDocs}/build-embed "$xo_root/docs/"
      # Inject both revision strings only here so a tag or docs-only change
      # can reuse the server and both web bundles without moving map offsets.
      for file in dist/index.mjs .babelrc.cjs; do
        substituteInPlace "$xo_root/packages/xo-server/$file" \
          --replace-fail XOREV00 "${builtins.substring 0 7 sourceRev}"
      done
      for file in dist/index.js package.json; do
        substituteInPlace "$xo_root/packages/xo-web/$file" \
          --replace-fail "${compilation.revisionMarker}" "${sourceRev}"
      done

      ${lib.optionalString (!withBrowserSourceMaps) ''
        # Only browser bundles. XO's Node CLI uses its maps for stack traces.
        for map in "$xo_root"/{packages/xo-web/dist/index.*,node_modules/swagger-ui-dist/*}.map; do
          test -s "$map"
          asset="''${map%.map}"
          test -s "$asset"
          sed -i -E '/^(\/\/#|\/\*#) sourceMappingURL=[^ ]+\.map( *\*\/)?$/d' "$asset"
          rm "$map"
        done
      ''}

      makeWrapper ${runtimeNode.nodejs}/bin/node $out/bin/xo-server \
        --chdir $out/libexec/xen-orchestra \
        --prefix LD_LIBRARY_PATH : ${lib.makeLibraryPath [ fuse2 ]} \
        --prefix PATH : ${lib.makeBinPath [ (lib.getBin fuse2) ]} \
        --add-flags "packages/xo-server/dist/cli.mjs"

      runHook postInstall
    '';

    doInstallCheck = true;
    installCheckPhase = ''
      runHook preInstallCheck

      ${runtimeNode.nodejs}/bin/node -e '
        const assert = require("node:assert/strict");
        const fs = require("node:fs");
        assert.equal(process.release.lts, ${builtins.toJSON runtimeNode.codename});
        assert.equal(process.versions.node, "${buildNode.version}");
        assert.equal(process.versions.openssl, "${runtimeNode.openssl.version}");
        const maps = fs.readFileSync("/proc/self/maps", "utf8");
        for (const name of ["crypto", "ssl"]) {
          assert(maps.includes("${lib.getLib runtimeNode.openssl}/lib/lib" + name + ".so."), maps);
        }
      '

      xo_root="$out/libexec/xen-orchestra"
      test -x "$xo_root/packages/xo-server/dist/cli.mjs"
      test -s "$xo_root/packages/xo-web/dist/index.html"
      test -s "$xo_root/@xen-orchestra/web/dist/index.html"
      test -s "$xo_root/docs/build-embed/index.html"
      test -s "$xo_root/@xen-orchestra/rest-api/open-api/spec/swagger.json"
      test -s "$xo_root/packages/xo-server/dist/cli.mjs.map"
      test -s "$xo_root/@vates/types/dist/xo.d.mts"
      ${
        if withTypeScriptDeclarations then
          checkDeclarations
        else
          ''test -z "$(cd "$xo_root" && ${findDeclarations} -print -quit)"''
      }
      for asset in packages/xo-web/dist/index.js packages/xo-web/dist/index.css node_modules/swagger-ui-dist/swagger-ui.css; do
        ${if withBrowserSourceMaps then "test -s" else "test ! -e"} "$xo_root/$asset.map"
      done
      test ! -e "$xo_root/node_modules/@tsoa/cli"
      test ! -e "$xo_root/node_modules/@turbo"
      test ! -e "$xo_root/node_modules/@rolldown"
      test -z "$(find "$xo_root" -name '*.bare' -print -quit)"
      (cd "$xo_root" && node --input-type=module <<'JS'
      import assert from 'node:assert/strict'
      import fs from 'node:fs'
      import { createRequire } from 'node:module'
      import os from 'node:os'
      import path from 'node:path'
      import { checkDependencies } from './@xen-orchestra/vmware-explorer/checks.mjs'
      const { vectura } = await checkDependencies()
      assert.equal(vectura.status, 'success', vectura.error)

      // Exercise the retained Node entry points offline, including both
      // Azure export conditions and the native stream path in fetch-blob.
      const require = createRequire(path.resolve('package.json'))
      const azure = await import('@azure/storage-blob')
      assert.equal(typeof azure.BlobServiceClient, 'function')
      assert.equal(typeof require('@azure/storage-blob').BlobServiceClient, 'function')
      assert.equal(typeof (await import('openpgp')).readMessage, 'function')

      // Exercise XO's installed consumers of the trimmed dependency builds.
      const { default: ConfigManagement } = await import('./packages/xo-server/dist/xo-mixins/config-management.mjs')
      const config = new ConfigManagement({ config: { getOptional: () => false }, hooks: { clean() {} } })
      let imported
      config.addConfigManager('fixture', () => 'XO', data => { imported = data })
      const options = { compress: true, passphrase: crypto.randomUUID() }
      await config.importConfig(await config.exportConfig(options), options)
      assert.equal(imported, 'XO')

      const { parseOVF } = require('./packages/xo-vmdk-to-vhd/dist/ova-read')
      const ovf = '<ovf:Envelope xmlns:ovf="urn:ovf"><References/><DiskSection/>' +
        '<VirtualSystem><VirtualHardwareSection><System><VirtualSystemIdentifier>XO</VirtualSystemIdentifier>' +
        '</System></VirtualHardwareSection></VirtualSystem></ovf:Envelope>'
      assert.equal((await parseOVF({ read: () => ovf }, String)).nameLabel, 'XO')
      const { mjml } = require('./packages/xo-server-backup-reports/templates')
      assert(mjml.$vmSubject({ jobName: 'fixture', log: { status: 'success' } }).includes('fixture'))
      const moment = require('moment-timezone')
      const paris = moment.tz('2025-03-30T00:30:00Z', 'Europe/Paris').add(1, 'hour')
      assert.equal(paris.locale('fr').format('MMMM HH:mm'), 'mars 03:30')

      const { Blob } = await import('fetch-blob')
      assert.equal(await new Response(new Blob(['fixture']).stream()).text(), 'fixture')
      const { client, xml } = require('@xmpp/client')
      assert.equal(typeof client({ service: 'xmpp://localhost' }).send, 'function')
      assert.equal(xml('body', {}, 'fixture').toString(), '<body>fixture</body>')

      const { pack, extract } = require('tar-stream')
      const archive = pack()
      const reader = extract()
      archive.pipe(reader)
      archive.entry({ name: 'backup.txt' }, 'XO fixture')
      archive.finalize()
      const files = []
      for await (const entry of reader) {
        const chunks = []
        for await (const chunk of entry) chunks.push(chunk)
        files.push([entry.header.name, Buffer.concat(chunks).toString()])
      }
      assert.deepEqual(files, [['backup.txt', 'XO fixture']])

      // Even root can pass an existence-only check on a read-only directory.
      // Check the mode sent by the actual compiled backup handler as well.
      const load = createRequire(path.resolve('@xen-orchestra/fs/dist/local.js'))
      const Local = load('./local.js').default
      const extra = load('fs-extra')
      const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'xo-backup-'))
      const access = extra.access
      let mode
      try {
        extra.access = (file, flags) => {
          mode = flags
          return access(file, flags)
        }
        await new Local({ url: 'file://' + directory })._sync()
        assert.equal(mode, fs.constants.R_OK | fs.constants.W_OK)
      } finally {
        extra.access = access
        fs.rmSync(directory, { recursive: true, force: true })
      }
      JS
      )

      XO_GENERATION_CONFIG_MODULE="$xo_root/packages/xo-server/dist/_nixGenerationConfig.mjs" \
      XO_GENERATION_MIXIN_MODULE="$xo_root/@xen-orchestra/mixins/Config.mjs" \
      XO_GENERATION_APP_DIR="$xo_root/packages/xo-server" \
        ${runtimeNode.nodejs}/bin/node --test ${./tests/test-xo-generation-config.mjs}

      # The rolling controller tests exercise tsoa middleware metadata on
      # restore routes. Older stable snapshots predate this test module.
      controller_test="$xo_root/@xen-orchestra/rest-api/dist/backup-archives/backup-archive.controller.test.mjs"
      if [ -f "$controller_test" ]; then
        ${runtimeNode.nodejs}/bin/node --test --test-isolation=none "$controller_test"
      fi

      XO_INSTALL_ROOT="$xo_root" ${runtimeNode.nodejs}/bin/node <<'JS'
      const assert = require("node:assert/strict");
      const fs = require("node:fs");
      const os = require("node:os");
      const path = require("node:path");
      const root = process.env.XO_INSTALL_ROOT;
      async function checkNativeAddons() {
        const argon2 = require(root + "/node_modules/argon2");
        const hash = await argon2.hash("xo-native-install-check", { memoryCost: 8192, timeCost: 2, parallelism: 1 });
        assert(await argon2.verify(hash, "xo-native-install-check"));
        assert.equal(await argon2.verify(hash, "incorrect-password"), false);
        const temporary = fs.mkdtempSync(path.join(os.tmpdir(), "xo-leveldown-check-"));
        const db = require(root + "/node_modules/leveldown")(path.join(temporary, "db"));
        const call = (method, ...args) => new Promise((resolve, reject) => {
          db[method](...args, (error, value) => error ? reject(error) : resolve(value));
        });
        let opened = false;
        try {
          await call("open", { createIfMissing: true });
          opened = true;
          await call("put", "native-check", "installed-runtime");
          assert.equal((await call("get", "native-check")).toString(), "installed-runtime");
        } finally {
          if (opened) await call("close");
          fs.rmSync(temporary, { recursive: true, force: true });
        }
        require(root + "/node_modules/fuse-native");
        for (const name of ["argon2", "fuse-native", "leveldown"]) {
          assert.equal(fs.existsSync(path.join(root, "node_modules", name, "build/config.gypi")), false);
        }
      }
      checkNativeAddons().catch(error => { console.error(error); process.exitCode = 1; });
      JS

      fuse_native_root="$xo_root/node_modules/fuse-native"
      test -d "$fuse_native_root"

      mapfile -t fuse_addons < <(
        find "$fuse_native_root/build/Release" -maxdepth 1 -type f -name '*.node' -print
      )
      if [ "''${#fuse_addons[@]}" -ne 1 ]; then
        printf 'Expected exactly one rebuilt fuse-native addon, found %s\n' "''${#fuse_addons[@]}" >&2
        printf '%s\n' "''${fuse_addons[@]}" >&2
        exit 1
      fi

      addon_deps="$(ldd "''${fuse_addons[0]}")"
      printf '%s\n' "$addon_deps"
      printf '%s\n' "$addon_deps" | grep -q 'libfuse\.so\.2'
      if printf '%s\n' "$addon_deps" | grep -q 'libfuse3\.so'; then
        echo 'fuse-native unexpectedly links libfuse3' >&2
        exit 1
      fi

      if find "$fuse_native_root" -path '*/prebuilds/*' -print -quit | grep -q .; then
        echo 'fuse-native binary prebuilds remain in the package output' >&2
        exit 1
      fi
      if find "$fuse_native_root" \( -type f -o -type l \) \
        -name 'libfuse*.so*' -print -quit | grep -q .; then
        echo 'fuse-native bundled libfuse remains in the package output' >&2
        exit 1
      fi
      if find "$xo_root/node_modules" \
        -path '*/fuse-shared-library-linux*/libfuse/*' \
        -print -quit | grep -q .; then
        echo 'bundled npm libfuse files remain in the package output' >&2
        exit 1
      fi

      runHook postInstallCheck
    '';

    preFixup = ''
      dangling="$(find "$out/libexec/xen-orchestra" -type l -xtype l -print -quit)"
      if [ -n "$dangling" ]; then
        echo "Broken runtime symlink: $dangling" >&2
        exit 1
      fi
      source ${./nix/strip-exclusions.sh}
    '';

    passthru = {
      # Keep the package's single-output contract used by the independent
      # build proof. These detached maps do not enter the runtime closure.
      browserSourceMaps = runCommand "xo-browser-source-maps-${version}" { } ''
        root="$out/libexec/xen-orchestra"
        install -Dm644 -t "$root/packages/xo-web/dist" ${compilation.xo5}/packages/xo-web/dist/index.*.map
        install -Dm644 -t "$root/node_modules/swagger-ui-dist" ${server}/node_modules/swagger-ui-dist/*.map
      '';
      typeScriptDeclarations = runCommand "xo-typescript-declarations-${version}" { } ''
        set -o pipefail
        xo_root="$out/libexec/xen-orchestra"
        mkdir -p "$xo_root"
        cd ${server}
        ${findDeclarations} -print0 | tar -cf - --null -T - | tar -C "$xo_root" -xf -
        test ! -e "$xo_root/@vates/types/dist/xo.d.mts"
        ${checkDeclarations}
      '';
      inherit
        channel
        sourceRev
        embeddedDocs
        nativeAddons
        workspaceDeps
        docsDeps
        server
        vectura
        ;
      inherit (compilation) shared xo5 xo6;
      inherit (runtimeNode) nodejs openssl;
      nixGenerationConfigVersion = 1;
      updateScript = ./scripts/update.sh;
    };

    meta = {
      description = "Web interface for Xen Orchestra - XenServer/XCP-ng management";
      longDescription = ''
        Xen Orchestra provides a web-based interface for managing XenServer and
        XCP-ng infrastructure. It offers VM lifecycle management, backup solutions,
        continuous replication, and disaster recovery features.

        This package builds the Community Edition from source.
      '';
      homepage = "https://xen-orchestra.com";
      changelog = "https://github.com/vatesfr/xen-orchestra/commits/master";
      license = with lib.licenses; [
        agpl3Plus
        isc
        mit
      ];
      maintainers = [
        {
          name = "Dale Morgan";
          email = "mail@dalemorgan.us";
        }
      ];
      platforms = [ "x86_64-linux" ];
      mainProgram = "xo-server";
    };
  }
)
