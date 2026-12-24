{
  lib,
  stdenv,
  fetchYarnDeps,
  openssl_3_5,
  yarn,
  yarnConfigHook,
  writableTmpDirAsHomeHook,
  nodejs_22,
  python3,
  node-gyp,
  pkg-config,
  makeWrapper,
  libpng,
  zlib,
  fuse2,
  channel,
  docsYarnHash,
  source,
  sourceRev,
  version,
  yarnHash,
}:

let
  runtimeNode = import ./nix/runtime-node.nix {
    inherit
      lib
      nodejs_22
      openssl_3_5
      ;
  };
  platformToolTarballs = import ./nix/yarn-platform-tools.nix {
    inherit lib;
    yarnLock = source + "/yarn.lock";
  };
  platformToolTarballsForHost = platformToolTarballs.${stdenv.hostPlatform.system} or null;

  mkYarnCacheBinary =
    yarnOfflineCache:
    {
      pname,
      version,
      tarball,
      path,
      binaryName,
    }:
    stdenv.mkDerivation {
      inherit pname version;
      src = "${yarnOfflineCache}/${tarball}";
      dontUnpack = true;
      installPhase = ''
        runHook preInstall

        mkdir -p "$out/bin"
        tar -xzf "$src" -O "${path}" > "$out/bin/${binaryName}"
        chmod +x "$out/bin/${binaryName}"

        runHook postInstall
      '';
    };

  mkYarnCacheFile =
    yarnOfflineCache:
    {
      pname,
      version,
      tarball,
      path,
      fileName,
    }:
    stdenv.mkDerivation {
      inherit pname version;
      src = "${yarnOfflineCache}/${tarball}";
      dontUnpack = true;
      installPhase = ''
        runHook preInstall

        mkdir -p "$out"
        tar -xzf "$src" -O "${path}" > "$out/${fileName}"

        runHook postInstall
      '';
    };

  mkPlatformTools =
    yarnOfflineCache:
    if platformToolTarballsForHost == null then
      { }
    else
      let
        mkBinary = mkYarnCacheBinary yarnOfflineCache;
        mkFile = mkYarnCacheFile yarnOfflineCache;
      in
      (lib.optionalAttrs ((platformToolTarballsForHost.esbuild or null) != null) {
        esbuild = mkBinary {
          pname = "esbuild-xen-orchestra";
          binaryName = "esbuild";
          inherit (platformToolTarballsForHost.esbuild) version tarball path;
        };
      })
      // (lib.optionalAttrs ((platformToolTarballsForHost.turbo or null) != null) {
        turbo = mkBinary {
          pname = "turbo-xen-orchestra";
          binaryName = "turbo";
          inherit (platformToolTarballsForHost.turbo) version tarball path;
        };
      })
      // (lib.optionalAttrs ((platformToolTarballsForHost.rollup or null) != null) {
        rollupPackageBase = platformToolTarballsForHost.rollup.packageBase;
        rollupNative = mkFile {
          pname = "rollup-native-xen-orchestra";
          fileName = "rollup.${platformToolTarballsForHost.rollup.packageBase}.node";
          inherit (platformToolTarballsForHost.rollup) version tarball path;
        };
      });

  fetchNormalizedYarnDeps = import ./nix/fetch-normalized-yarn-deps.nix {
    inherit fetchYarnDeps;
  };
  # Keep Yarn classic on the same Node major as Xen Orchestra. nixpkgs' default
  # yarn may be shebanged to a newer Node, which emits DEP0169 during install.
  yarn' = yarn.override {
    nodejs = runtimeNode.nodejs;
  };
  yarnConfigHook' = yarnConfigHook.override {
    yarn = yarn';
  };

  yarnInputs = [
    writableTmpDirAsHomeHook
    yarn'
    yarnConfigHook'
    runtimeNode.nodejs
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
    npm_config_nodedir = "${runtimeNode.nodejs}";
    npm_config_node_gyp = "${node-gyp}/bin/node-gyp";
    npm_config_python = "${python3}/bin/python3";
    LD_LIBRARY_PATH = lib.makeLibraryPath [ fuse2 ];
  };

  # Keep the native build and the shipped JS loader on the same FUSE 2 ABI.
  patchFuse = ''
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
      "const include = " + q + "${lib.getDev fuse2}/include/fuse" + q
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
assert lib.assertMsg (lib.versions.major fuse2.version == "2")
  "XO upstream fuse-native requires the explicit FUSE 2 compatibility dependency";
stdenv.mkDerivation (
  finalAttrs:
  let
    platformTools = mkPlatformTools finalAttrs.yarnOfflineCache;

    # Project only the documentation subtree out of the locked flake input.
    # Application-only edits should leave the docs path and search ID unchanged.
    docsSource = builtins.path {
      path = "${finalAttrs.src}/docs";
      name = "xo-docs-source";
    };
    embeddedDocs = stdenv.mkDerivation {
      name = "xo-embedded-docs";
      src = docsSource;
      nativeBuildInputs = yarnInputs;
      yarnOfflineCache = finalAttrs.docsYarnOfflineCache;
      env = {
        CI = "1";
        DO_NOT_TRACK = "1";
        SCARF_ANALYTICS = "false";
      };
      postPatch = ''
        cp ${finalAttrs.docsYarnOfflineCache}/yarn.lock yarn.lock
      '';
      buildPhase = ''
        runHook preBuild
        echo '792c072bf2923791252b10c3dfc9dd6eee5cbd85d80429143fcdd433ef7bad1c  node_modules/docusaurus-lunr-search/src/index.js' | sha256sum --check --status
        patch --batch --fuzz=0 -p1 -d node_modules/docusaurus-lunr-search < ${./nix/patches/docusaurus-lunr-search-reproducible.patch}
        # Rehash the docs output identity so the copied HTML cannot create
        # a runtime reference to another copy of all documentation.
        # Map hex e to g to fit the search plugin's Nix alphabet.
        XO_DOCS_BUILD_ID="$(printf '%s' "$out" | sha256sum | cut -c1-32 | tr e g)"
        export XO_DOCS_BUILD_ID
        yarn --offline run build:xo-server
        runHook postBuild
      '';
      installPhase = ''
        runHook preInstall
        test -s build-embed/index.html
        mkdir -p "$out"
        cp -a build-embed "$out/"
        runHook postInstall
      '';
    };

    # The native dependency graph depends on the normalized lock, root Yarn
    # resolutions and toolchain, independently of application/release metadata.
    resolutions = (builtins.fromJSON (builtins.readFile "${finalAttrs.src}/package.json")).resolutions or { };
    nativeAddons = stdenv.mkDerivation {
      name = "xo-native-addons";
      dontUnpack = true;
      nativeBuildInputs = nativeBuildTools;
      buildInputs = nativeLibraries;
      inherit (finalAttrs) yarnOfflineCache disallowedRequisites;
      env = buildEnvironment;
      preConfigure = ''
        install -m644 "$yarnOfflineCache/yarn.lock" yarn.lock
        python3 ${./nix/native-addon-manifest.py} yarn.lock ${lib.escapeShellArg (builtins.toJSON resolutions)} > package.json
      '';
      buildPhase = ''
        runHook preBuild
        ${patchFuse}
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
            npm_config_nodedir="${runtimeNode.nodejs}" \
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
      yarnLock = "${docsSource}/yarn.lock";
      hash = docsYarnHash;
    };

    patches = [
      ./nix/patches/xo-server-immutable-source.patch
      ./nix/patches/xo-isolated-file-restore.patch
      ./nix/patches/xo-server-generation-config.patch
    ];

    nativeBuildInputs =
      nativeBuildTools
      ++ [ makeWrapper ]
      ++ lib.optionals (platformTools ? esbuild) [ platformTools.esbuild ]
      ++ lib.optionals (platformTools ? turbo) [ platformTools.turbo ];

    buildInputs = nativeLibraries;

    # Generated node-gyp metadata must not retain its build-only toolchain.
    disallowedRequisites = [
      python3
      node-gyp
    ];

    env =
      buildEnvironment
      // lib.optionalAttrs (platformTools ? esbuild) {
        ESBUILD_BINARY_PATH = "${platformTools.esbuild}/bin/esbuild";
      }
      // lib.optionalAttrs (platformTools ? turbo) {
        TURBO_BINARY_PATH = "${platformTools.turbo}/bin/turbo";
      };

    postPatch = ''
      cp ${./nix/isolated-file-restore.mjs} @xen-orchestra/backups/_isolatedFileRestore.mjs
      cp ${./nix/xo-generation-config.mjs} packages/xo-server/src/_nixGenerationConfig.mjs
      # Keep yarnConfigHook's source/cache lockfile validation aligned with the
      # normalized tarball checksums above.
      cp ${finalAttrs.yarnOfflineCache}/yarn.lock yarn.lock

      # Build the root workspaces and documentation from their independent
      # Yarn lockfiles/caches.
      substituteInPlace package.json \
        --replace-fail " && yarn build:doc" ""

      # Provide the immutable source revision without synthesizing a partial
      # Git repository for xo-web's build script.
      substituteInPlace packages/xo-web/package.json \
        --replace-fail 'GIT_HEAD=$(git rev-parse HEAD)' \
                       'GIT_HEAD=${sourceRev}'
      substituteInPlace packages/xo-server/.babelrc.cjs \
        --replace-fail "const { execFileSync } = require('node:child_process')" "" \
        --replace-fail "execFileSync('git', ['rev-parse', '--short', 'HEAD']).toString().trim()" \
                       "'${builtins.substring 0 7 sourceRev}'"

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

      # Preserve concurrency for metadata reads, then emit sorted module records.
      head -n1 node_modules/index-modules/index.js | grep -Eq '^#!/(usr/bin/env node|nix/store/[0123456789abcdfghijklmnpqrsvwxyz]{32}-[A-Za-z0-9._+-]+/bin/node)$'
      tail -n+2 node_modules/index-modules/index.js | sha256sum | grep -q '^014a05f3a78fee6bf5f7f01acc181222268bc39bea3da3bbd19a831b9aa93970  -$'
      patch --batch --fuzz=0 -p1 -d node_modules/index-modules < ${./nix/patches/index-modules-deterministic.patch}

      vue_tsc_target="$(readlink -f node_modules/.bin/vue-tsc 2>/dev/null || true)"
      if [ -z "$vue_tsc_target" ]; then
        echo "ERROR: Cannot find vue-tsc in node_modules/.bin" >&2
        exit 1
      fi

      mkdir -p @xen-orchestra/web/node_modules/.bin
      rm -f @xen-orchestra/web/node_modules/.bin/vue-tsc
      makeWrapper ${runtimeNode.nodejs}/bin/node @xen-orchestra/web/node_modules/.bin/vue-tsc \
        --add-flags "$vue_tsc_target"

      ${lib.optionalString (platformTools ? rollupNative) ''
        if [ -d node_modules/rollup/dist ]; then
          cp ${platformTools.rollupNative}/rollup.${platformTools.rollupPackageBase}.node \
            node_modules/rollup/dist/
        fi
      ''}

      ${patchFuse}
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
      TURBO_CONCURRENCY=1 yarn --offline run build

      runHook postBuild
    '';

    installPhase = ''
      runHook preInstall

      mkdir -p $out/libexec/xen-orchestra
      mkdir -p $out/bin

      cp -a packages node_modules package.json yarn.lock $out/libexec/xen-orchestra/

      for dir in @xen-orchestra @vates scripts; do
        if [ -d "$dir" ]; then
          cp -a "$dir" $out/libexec/xen-orchestra/
        fi
      done

      mkdir -p $out/libexec/xen-orchestra/docs
      cp -a ${embeddedDocs}/build-embed $out/libexec/xen-orchestra/docs/
      chmod -R u+w "$out/libexec/xen-orchestra/docs/build-embed"

      # Turbo task logs contain per-build timing/cache state and have no runtime role.
      bash ${./nix/cleanup-turbo-logs.sh} "$out/libexec/xen-orchestra"

      # All native compilation is complete. Keep runtime addons/assets while
      # removing verified generated metadata that otherwise captures Python,
      # node-gyp and its unrelated Node runtime in the shipped closure.
      ${python3}/bin/python3 ${./nix/cleanup-native-build-metadata.py} "$out/libexec/xen-orchestra"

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
        assert.equal(process.versions.openssl, "${runtimeNode.openssl.version}");
        const maps = fs.readFileSync("/proc/self/maps", "utf8");
        for (const name of ["crypto", "ssl"]) {
          assert(maps.includes("${lib.getLib runtimeNode.openssl}/lib/lib" + name + ".so."), maps);
        }
      '

      xo_root="$out/libexec/xen-orchestra"
      XO_GENERATION_CONFIG_MODULE="$xo_root/packages/xo-server/dist/_nixGenerationConfig.mjs" \
      XO_GENERATION_MIXIN_MODULE="$xo_root/@xen-orchestra/mixins/Config.mjs" \
      XO_GENERATION_APP_DIR="$xo_root/packages/xo-server" \
        ${runtimeNode.nodejs}/bin/node --test ${./tests/test-xo-generation-config.mjs}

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
      # Check the directory entry first. Only symlinks need a target lookup.
      find "$out/libexec/xen-orchestra" -type l -xtype l -delete || true
      source ${./nix/strip-exclusions.sh}
    '';

    passthru = {
      inherit channel sourceRev embeddedDocs nativeAddons;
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
      license = lib.licenses.agpl3Only;
      maintainers = [
        {
          name = "Dale Morgan";
          email = "mail@dalemorgan.us";
        }
      ];
      platforms = lib.platforms.linux;
      mainProgram = "xo-server";
    };
  }
)
