# SPDX-License-Identifier: Apache-2.0
{
  lib,
  stdenv,
  yarnInputs,
}:
{
  src,
  yarnOfflineCache,
  docs ? false,
}:
let
  # The locked flake inputs already exist at evaluation time. A downstream
  # fetchFromGitHub source must instead be unpacked by the builder (no IFD).
  # Interpolating a local path would first copy it into the store. A
  # read-only flake check cannot read back a copy it only calculated.
  root = toString src;
  fetched = lib.any (context: context ? outputs) (lib.attrValues (builtins.getContext root));
  directories =
    path: lib.attrNames (lib.filterAttrs (_: type: type == "directory") (builtins.readDir path));
  scopes = lib.filter (name: name == "packages" || lib.hasPrefix "@" name) (directories root);
  workspaces = lib.concatMap (
    scope:
    map (name: "${scope}/${name}") (
      lib.filter (name: builtins.pathExists "${root}/${scope}/${name}/package.json") (
        directories "${root}/${scope}"
      )
    )
  ) scopes;

  # yarnConfigHook installs with --ignore-scripts. Keep all other fields,
  # including workspace versions and resolutions, in the cache identity.
  manifestFiles =
    dir:
    let
      pkg = builtins.fromJSON (builtins.readFile "${root}/${dir}/package.json");
      expected = lib.optionals (!docs && dir == ".") [
        "@*/*"
        "packages/*"
      ];
      bins = if builtins.isString (pkg.bin or null) then [ pkg.bin ] else lib.attrValues (pkg.bin or { });
      # Yarn links existing workspace executables, but skips generated ones
      # such as xo-server/dist/cli.mjs, which do not exist until compilation.
      binPaths = map (
        bin:
        lib.path.subpath.join [
          dir
          bin
        ]
      ) bins;
    in
    assert lib.assertMsg (
      (pkg.workspaces or [ ]) == expected
    ) "Unexpected workspaces in ${dir}/package.json, review the XO Yarn installation";
    lib.genAttrs (lib.filter (path: builtins.pathExists "${root}/${path}") binPaths) (_: "")
    // {
      "${dir}/package.json" = builtins.toJSON (removeAttrs pkg [ "scripts" ]);
    };
  inputFiles =
    manifestFiles "."
    // lib.mergeAttrsList (map manifestFiles (lib.optionals (!docs) workspaces))
    // lib.genAttrs (lib.filter (path: builtins.pathExists "${root}/${path}") [
      ".npmrc"
      ".yarnrc"
    ]) (path: builtins.readFile "${root}/${path}");
in
stdenv.mkDerivation (
  finalAttrs:
  {
    name = if docs then "xo-docs-deps.tar" else "xo-workspace-deps.tar";
    inherit yarnOfflineCache;
    nativeBuildInputs = yarnInputs;
    dontBuild = true;
    dontFixup = true;
    preConfigure = ''
      # The mirror includes the normalized FUSE tarball checksums. The hook
      # validates this lock, rewrites it for offline use, then installs once.
      install -m644 "$yarnOfflineCache/yarn.lock" yarn.lock
    '';
    installPhase = ''
      runHook preInstall
      shopt -s nullglob
      # yarnConfigHook patches only the root node_modules. A workspace tsc
      # left with /usr/bin/env can fall through to a different compiler on
      # PATH when the sandbox has no env. Patch the real files, not links.
      for compiler in {packages,@*}/*/node_modules/typescript/bin/tsc; do
        patchShebangs --build "$compiler"
      done
      modules=(node_modules packages/*/node_modules @*/*/node_modules)
      node ${./filter-yarn-platforms.mjs} ${stdenv.buildPlatform.libc} "''${modules[@]}" > "$TMPDIR/excluded"
      # An archive retains relative workspace and .bin links, as well as
      # writable modes, without importing the complete source into the cache.
      tar --sort=name --mtime=@1 --owner=0 --group=0 --numeric-owner \
        --anchored --no-wildcards --exclude-from="$TMPDIR/excluded" \
        --format=gnu --mode=u+rwX,go-w -cf "$out" \
        yarn.lock "''${modules[@]}"
      runHook postInstall
    '';
    passthru.restore = ''
      tar -xf ${finalAttrs.finalPackage}
      yarn config --offline set yarn-offline-mirror "$yarnOfflineCache"
    '';
  }
  // (
    if fetched then
      { inherit src; }
    else
      {
        passAsFile = [ "installFiles" ];
        installFiles = builtins.toJSON inputFiles;
        unpackPhase = ''
          runHook preUnpack
          node - "$installFilesPath" <<'JS'
          const fs = require('node:fs')
          const path = require('node:path')
          for (const [file, content] of Object.entries(JSON.parse(fs.readFileSync(process.argv[2], 'utf8')))) {
            fs.mkdirSync(path.dirname(file), { recursive: true })
            fs.writeFileSync(file, content)
          }
          JS
          runHook postUnpack
        '';
      }
  )
)
