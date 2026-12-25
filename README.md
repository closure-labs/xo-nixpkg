<!-- SPDX-License-Identifier: Apache-2.0 -->
# xo-nixpkg

Reproducible Nix packages for Xen Orchestra Community Edition and libvhdi.
The project version is recorded in [`VERSION`](VERSION); each package keeps its own
upstream version.

## Quick start

Build either package directly from GitHub:

```bash
nix build --accept-flake-config \
  github:closure-labs/xo-nixpkg#xen-orchestra-ce
nix build --accept-flake-config \
  github:closure-labs/xo-nixpkg#libvhdi
```

Or add the flake as an input:

```nix
{
  inputs.xo-nixpkg.url = "github:closure-labs/xo-nixpkg";

  outputs = { nixpkgs, xo-nixpkg, ... }: {
    nixosConfigurations.example = nixpkgs.lib.nixosSystem {
      system = "x86_64-linux";
      modules = [{
        environment.systemPackages = [
          xo-nixpkg.packages.x86_64-linux.xen-orchestra-ce
          xo-nixpkg.packages.x86_64-linux.libvhdi
        ];
      }];
    };
  };
}
```

## Develop

```bash
git clone https://github.com/closure-labs/xo-nixpkg.git
cd xo-nixpkg
nix develop --accept-flake-config
nix run --accept-flake-config .#ci
```

The same toolchain uses the non-flake [Devenv](https://devenv.sh/) configuration.
Bootstrap the Nixpkgs-provided CLI through the package output, or use a
compatible installed CLI. Public Cachix pulls need no token:

```bash
nix run --accept-flake-config .#devenv -- shell
nix run --accept-flake-config .#devenv -- test
```

For an optional private keyring prompt and a read-only token permission check,
see the [development guide](docs/development.md#public-cache-and-optional-local-token-prompt).

Inspect the project and package versions independently:

```bash
nix eval --raw .#lib.projectVersion
nix eval --raw .#xen-orchestra-ce.version
```

## Browser debugging

The default package keeps the server's Node.js source maps for stack traces.
XO5 and Swagger UI browser maps are separate. To get the matching files from
the same checkout, run `nix build .#latest.browserSourceMaps`. The paths under
`result/libexec/xen-orchestra` mirror the installed package. Use the same
channel and revision as the server when loading maps in browser developer tools.

To serve maps alongside the bundles and keep their original source map
comments, use this override in a consuming flake.

```nix
xo-nixpkg.packages.x86_64-linux.latest.override { withBrowserSourceMaps = true; }
```

This only changes final assembly. Both configurations reuse the same compiled
web apps, server, plugins and embedded documentation.

## TypeScript declarations

Run `nix build .#latest.typeScriptDeclarations` to get the third-party
declarations and declaration maps separately. Their paths under
`result/libexec/xen-orchestra` match the corresponding dependencies, including
nested `node_modules` directories. Use the same channel and revision as XO.

To keep the declarations alongside their packages for development, use
the following override. It reuses the compiled server and web apps. Both
configurations retain XO's own declarations and JavaScript source maps.

```nix
xo-nixpkg.packages.x86_64-linux.latest.override { withTypeScriptDeclarations = true; }
```

## Generation-owned XO configuration

Appliance builders can launch `xo-server --nix-generation-config=ABSOLUTE_FILE`
to use the packaged defaults and one Nix store configuration. The package
advertises this contract as `nixGenerationConfigVersion = 1`. The JSON file
contains `version: 1`, a `config` object with XO settings, and an optional
`sessionSecretFile` naming a private runtime file outside the Nix store. The
`config` object takes precedence over vendor defaults and replaces arrays.

This mode loads packaged plugins and holds the configuration for the lifetime
of the service. Restart XO to use another generation. XO can still generate
and reuse its session secret in its normal writable `config.z-auto.json` state
file. With `sessionSecretFile`, XO uses the operator-managed secret from that
file. Keep secret contents outside the Nix store. Launching without the flag
continues to use XO's usual config and plugin discovery.

## Xen Orchestra channels

Each xo-nixpkg revision provides three channel outputs:

- `latest` is the newest verified official Xen Orchestra release.
- `stable` is the newest eligible preceding official Xen Orchestra release
  that meets the minimum secure version. If the existing stable pin becomes
  ineligible before a verified stable replacement is available, `stable`
  temporarily uses `latest`.
- `rolling` follows the newest upstream `master` commit that has passed this
  repository's pull-request CI. It is intended for troubleshooting and
  development.

**Security update for `stable` users.** Release `v0.10.3` pins affected XO 6.9.1.
Update your locked input to `v0.10.4` when available, or select the XO 6.11.0
`latest` build now. The patched `stable` output temporarily uses XO 6.11.0
while the public Vates stable branch catches up.
[Vates advisory VSA-2026-062](https://docs.vates.tech/security-advisories/advisories/2026/vates-sa-2026-062/#resolution)

`xen-orchestra-ce`, `xen-orchestra-ce-latest`,
`xen-orchestra-ce-stable`, and `xen-orchestra-ce-rolling` are descriptive
aliases. `latest-upstream` is a compatibility output alias for `rolling`.
Automation also exposes `rolling-candidate` as an exact alias used to prewarm
the rolling closure in the existing `xen-orchestra-ce` Cachix.
`automation-runtime` contains the packaged CI, publication, trusted-queue, and
updater commands and is published to the same cache when its composition
changes. After versioned publication advances the channel refs, select the
package output explicitly:

```bash
nix build --accept-flake-config github:closure-labs/xo-nixpkg/latest#latest
nix build --accept-flake-config github:closure-labs/xo-nixpkg/stable#stable
nix build --accept-flake-config github:closure-labs/xo-nixpkg#rolling
nix build --accept-flake-config \
  github:closure-labs/xo-nixpkg/latest#supply-protector-latest
```

Native-approved versioned publication advances the floating Git tags `latest`
and `stable` and both active `xo-MAJOR.MINOR` branches atomically to the exact
qualified xo-nixpkg commit. If `latest` is on 6.12 and `stable` is on 6.11,
select `xo-6.12#latest` and `xo-6.11#stable` respectively. The flake defaults to
`latest` on either branch, so use `#stable` for the stable series. When the
security fallback makes both channels use the latest series, publication
advances one series branch. Inactive series branches retain their last
published snapshots.

As a flake input, keep one locked input and select its output:

```nix
inputs.xo-nixpkg.url = "github:closure-labs/xo-nixpkg";

environment.systemPackages = [
  inputs.xo-nixpkg.packages.x86_64-linux.stable
];
```

Project release tags such as `v0.10.4` come from `VERSION`. XO package tags
such as `v6.11.0` identify the published `latest` upstream version. Both types
are immutable and point to downstream commits in this repository. Maestro
tracks the immutable project release tags. Commit the resolved `flake.lock`
to reproduce a build from a floating ref or the rolling channel.

Each channel has a matching `supply-protector-<channel>` output containing a
reproducible closure assertion, the exported Nix reference graph, and SPDX 2.3
and CycloneDX 1.5 documents. `supply-protector` selects `latest`. Protected
main publishes these outputs through the signed public Cachix cache alongside
the packages they describe.

## Documentation

- [Documentation index](docs/index.md)
- [Advanced package and flake configuration](docs/configuration.md)
- [Development and source updates](docs/development.md)
- [Testing and CI contracts](docs/testing.md)
- [Long-term Nixpkgs considerations for XO](docs/nixpkgs-submission.md)

Licensed under [Apache-2.0](LICENSE).

The supply protector inventories the full installed JavaScript tree, including
workspace links and nested dependency versions, alongside the Nix runtime
closure. It includes hashes of installed native addons. Installed development
dependencies are retained in this conservative inventory; it does not claim
that every installed package or bundled native function is reached at runtime.

## Isolated file restore integration

Services may set `XO_FILE_RESTORE_HELPER` to a trusted absolute executable. XO
passes protocol v1 JSON on stdin with `operation` (`partitions`, `files`, or
`archive`), the raw FUSE `disk` path, optional `partition`, and the requested
`path` or `paths`/`format`. Listing operations return JSON; archives stream binary
`tgz` or `zip` output. The helper must provide read-only guest-kernel isolation;
XO never uses its legacy host loop/LVM path when a helper is configured. Missing
helpers and nonzero exits fail the operation. The manual host partition-mount
API is disabled while this backend is configured. Client cancellation stops the
helper and releases the underlying VHD mount. The helper should also enforce
its own resource and runtime limits. Maestro provides this backend.

## Supported platforms and public builds

The flake and XO package metadata target `x86_64-linux`. Other architectures,
macOS and cross-compilation are untested.

Ordinary package builds use public upstream sources and need no Decider key,
organization membership or Cachix write token. Organization release-review and
publication workflows are separate maintenance services. The public cache probe
checks download/signature availability; it does not prove an independent source
build. See [development](docs/development.md) and the
[Nixpkgs porting checklist](docs/nixpkgs-submission.md).
