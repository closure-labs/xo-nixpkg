<!-- SPDX-License-Identifier: Apache-2.0 -->
# Xen Orchestra and Nixpkgs

The immediate goal is to keep the three XO channels fast to rebuild and small
to install. A single-release Xen Orchestra package for Nixpkgs is a longer-term
goal. Keep the release controller, cache publication and private review
services in this repository.

[libvhdi-nixpkg](https://github.com/closure-labs/libvhdi-nixpkg) owns the
library, tools and fixed-VHD test. XO pins its packaging archive and reuses
the XO Nixpkgs input. It is a separate package. Installing or compiling the
XO server does not require building libvhdi. See the
[pin update instructions](development.md#updating-libvhdi).

## What still needs work

- Resolve the upstream `fuse-native` dependency on the end-of-life FUSE 2 ABI.
  XO uses a [private compatibility package](../nix/fuse2-compat/README.md).
  Replacing it with FUSE 3 without porting the binding would break file
  restore. Keep libvhdi on FUSE 3 throughout.
- Port one immutable release to a Nixpkgs source fetcher. The flake projects
  files from already available inputs. A `fetchFromGitHub` result is a
  derivation. Move source projection, reading root resolutions, selecting
  lockfiles and isolating the Vectura crate into builders or provide
  separately hashed inputs. Keep import from derivation disabled.
- Review the normalized Yarn mirror and every carried patch. Document why
  native addons must be rebuilt, how the upstream Rust tool pins its TLS
  dependencies and how their security updates will be tracked. Recheck
  license metadata against the shipped workspaces.
- Keep the tested `x86_64-linux` scope. Use a registered Nixpkgs maintainer
  and an update script for a single release. Verify stable Node, OpenSSL,
  Yarn Classic and Rust availability on the target revision.

## Validation for a future port

Start with the [current package tests](testing.md) and the
[build and closure measurements](ci-build-performance.md#xo-workspace-builds).
In a Nixpkgs checkout, evaluate and build the package under
`pkgs/by-name/xe/xen-orchestra-ce` with import from derivation disabled,
run its installed-runtime and service tests, and use `nixpkgs-review wip`.
Compare the result with the same XO release built here. Check both web
interfaces, embedded docs, all packaged plugins, the VMware helper, backup
and restore, the NAR size and the full runtime closure.

See the [Nixpkgs contributing guide](https://github.com/NixOS/nixpkgs/blob/master/CONTRIBUTING.md)
and [by-name conventions](https://github.com/NixOS/nixpkgs/blob/master/pkgs/by-name/README.md).
