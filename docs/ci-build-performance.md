<!-- SPDX-License-Identifier: Apache-2.0 -->
# Build performance and output reuse

The CI gate still runs all selected contracts. A cache hit restores authenticated
build bytes; it does not restore a test result, scanner verdict, security baseline,
product approval, publication permission, tag or release.

## XO workspace builds

XO 6.11, 6.12 and the pinned master revision use Yarn Classic 1.22.22.
The upstream [CI job](https://github.com/vatesfr/xen-orchestra/blob/abebeb4ff191b6507e7b52f5d1c74bdf6e200894/.github/workflows/ci.yml#L28)
accepts Node `>=22.12`. The [source guide](https://github.com/vatesfr/xen-orchestra/blob/abebeb4ff191b6507e7b52f5d1c74bdf6e200894/docs/docs/getting-started/installation/install-from-sources.md#nodejs)
recommends the current LTS. The separate QA suite requires Node 24 or newer.
[The LTS selection](../nix/sources/node-lts.json) controls the Node major.
Keep the build headers, Yarn
interpreter, native addons and slim runtime on the
same Node major when changing the pin. Rebuild and test all three channels
before migrating.

[Partial evaluation](https://fzakaria.com/2026/12/21/minifying-nix-builds-with-partial-evaluation)
helps when the build inputs tell us which work is reusable. Here the inputs
are locked source files and the output of Yarn's offline install. The
separate libvhdi package uses upstream flags to skip probes for external
libraries when it will use bundled copies. Neither build needs a machine's
recorded compiler commands or a pre-generated configure cache.

| Package attribute | Input boundary |
| --- | --- |
| `workspaceDeps`, `docsDeps` | Respective offline mirrors, Yarn configuration, manifests without scripts, workspace bin locations and build tools |
| `nativeAddons` | Normalized lock, root resolutions, Node headers, compiler and native libraries |
| `shared` | Upstream dependencies of the server, plugins, both web apps and the backup archive, including generated OpenAPI data |
| `server`, `xo5`, `xo6` | Shared build, workspace cache and each part's own source projection |
| `embeddedDocs` | Documentation subtree, docs cache and search patch |
| `vectura` | VMware helper source, locked Cargo dependencies and Rust toolchain |

The dependency archives keep relative workspace links and nested versions so
changing an application file does not require another install. They stay out
of the runtime closure. Nixpkgs' Yarn hook installs with `--ignore-platform`.
Before archiving, [the platform filter](../nix/filter-yarn-platforms.mjs)
checks the installed manifests against the builder's OS, CPU and libc. It
skips an incompatible package only if it is optional, no consumer requires
its name and it has no executable links to preserve. The frozen lock and
offline mirror still cover all platforms.

On XO 6.12.0 with Node 24 on x86_64 Linux, the workspace archive fell from
1,684.9 to 1,120.3 MiB. Excluding 66 optional packages saved 564.5 MiB per
restore, or 2.2 GiB of archive reads across the shared, server, XO5 and XO6
builds. All 113,714 retained entries matched in content, mode and link target.
The tar remains uncompressed so Nix can see embedded store references.

After the platform filter, GNU tar records repeated TypeScript library files
and declaration files from TypeScript and `@types` packages as hard links.
The archive builder requires matching names, versions, package-relative
paths, modes and contents. It skips executable files and symlinks. The
compiler launchers, Yarn metadata and workspace links remain independent.
Treat linked files as immutable after restore. Replace a file before writing
to it if a future build patch needs to change a linked input.

Keep the channel-specific manifests in the derivation identity. Stable and
latest have different local dependency edges even when their current installs
produce the same compiler files. The optimization reduces archive and restore
I/O without changing dependency resolution or the runtime closure.

A docs-only source revision can reuse the server and both web builds. Final
assembly supplies the short revision to the server and the full revision to
XO5. Changes to common workspace sources may rebuild all three
application parts. Inspect the output paths to see which stages actually match.

```bash
nix eval --option allow-import-from-derivation false --json .#packages.x86_64-linux \
  --apply 'ps: builtins.mapAttrs (_: p: builtins.mapAttrs (_: d: d.outPath) {
    inherit (p) workspaceDeps docsDeps nativeAddons shared server xo5 xo6 embeddedDocs vectura;
    package = p;
  }) { inherit (ps) latest stable rolling; }' | jq
```

The installed server keeps all discovered plugin roots and the backup
archive. Dependencies, present peers and compatible optional packages follow
Node's lookup order. Missing required dependencies and dangling links fail
the build. XO5, XO6 and Docusaurus contribute their compiled assets. Vectura
is built from Rust source so the helper uses a Nix-compatible ELF loader.
The runtime keeps the addon checks for FUSE 2, Argon2 and Leveldown.

### Repeatable comparison

Compare the same release, Nixpkgs revision, machine and substitution policy
on both sides. Start from independent stores for a cold comparison. Repeat
with the dependency derivations already present for a warm comparison.
Measure a real source edit separately from a no-op cache hit. Record peak
memory, wall time, worker counts and CPU load. Use `--rebuild` on a specific
stage to compare its result with an existing local build.

```bash
time nix build --no-link --cores 2 --max-jobs 1 -L .#latest
out=$(nix path-info .#latest)
nix path-info -S --json "$out"
nix path-info -r "$out" | wc -l
nix-store --dump "$out" | zstd -3 -c | wc -c
du -s -B1 --apparent-size "$out/libexec/xen-orchestra/node_modules"
nix build --no-link .#supply-protector-latest .#checks.x86_64-linux.xo-server-service
```

`turboConcurrency` defaults to 2. On memory-constrained builders, use
`packages.x86_64-linux.latest.override { turboConcurrency = 1; }` in a
flake consumer. Turbo workers are separate from the number of concurrent
Nix builders. The service test needs a KVM-capable Linux builder.

### XO 6.12.0 with Node 24

These runs used the filtered archive, Node 24.22.3 and two CPUs on a shared
x86_64 Linux builder. Timings cover the Turbo tasks only. Installation,
native compilation, archive extraction and final packaging are excluded.
The second run used warm dependencies and reversed the order of the builds.

| Run | Shared, 1 worker | Shared, 2 workers | Server, 1 worker | Server, 2 workers |
| --- | ---: | ---: | ---: | ---: |
| First | 100.4 s | 82.2 s | 51.9 s | 50.0 s |
| Offline rebuild | 84.4 s | 62.4 s | 44.0 s | 26.2 s |

Both stages produced identical NAR hashes across worker counts and rebuilds.
In the offline rebuild the highest sampled sum of process RSS rose from
1,012 to 1,127 MiB with two workers. Sampling can double-count shared pages
and miss short peaks. Hosted independent builds enforce a 4 GiB daemon limit.
Other jobs shared the local machine, so measure again on the target builder.

### Historical XO 6.12.0 packaging experiment

Both builds used XO `c694c368` and Nixpkgs `a349d4b3` on x86_64 Linux.
This experiment included a trial upgrade to Node 26. The package now
selects Node 24 (Krypton), so measure the current closure separately.

| Measure | Previous package, Node 22.24.0 | Trial package, Node 26.14.0 | Reduction |
| --- | ---: | ---: | ---: |
| Root `node_modules`, apparent size | 1,353.7 MiB | 211.3 MiB | 84.4% |
| Package NAR | 1,743.8 MiB | 333.7 MiB | 80.9% |
| Package NAR compressed with zstd -3 | 468.6 MiB | 83.7 MiB | 82.1% |
| Full runtime closure, uncompressed | 1,988.0 MiB | 605.5 MiB | 69.5% |

The closure counts all referenced store paths, including Node and the
separate Vectura executable. It grew from 54 to 59 paths while shrinking
in bytes. Building Vectura from source took about 19 minutes on a cold
two-core build. All three channel pins currently reuse that output.

The cloud run used four shared CPU cores, 16 GiB of memory and two Nix build
cores per derivation. The two cases used the same frozen Yarn archive. These
are Turbo task times from a single comparison under varying concurrent load.
They exclude dependency installation, extraction, packaging and Rust compilation.
The timing comparison preceded the final packaging change to exclude Bare
runtime binaries. Compilation stayed the same.

| Turbo build | One worker | Two workers | NAR comparison |
| --- | ---: | ---: | --- |
| Shared workspaces, 15 tasks | 223.947 s | 156.167 s | Identical |
| Server and plugins, 20 tasks | 194.286 s | 86.154 s | Identical |

This historical run did not isolate peak memory across parallel hosted CI
jobs. Repeating evaluation with a revision-only change invalidated
only final assembly. Removing a single source file in each of the docs, XO5
and server trees invalidated only that component and final assembly.

## Exact build reuse

The protected base checkout supplies classification, setup and build-controller
code. Candidate sources are data for pinned Nix evaluation and sandboxed builders.
Candidate evaluation has an empty HOME, no inherited credentials or Nix config,
no remote builders, pure evaluation, and forced sandboxing. A workflow bootstrap
whose workflow differs from its protected base uses ordinary validation and emits
no reusable build certification.

The controller resolves the selected package paths and derivations in one
pure evaluation. During restore it waits for a compatible, authenticated
receipt and evaluates only requested identities still missing from the local
comparison. After building, it evaluates the selected outputs again and
matches every build result before querying NAR hashes together. Each hash is
bound by store path, independent of response order. The same comparisons
apply to audit-only runs with export disabled.

After merge-queue validation, the controller checks local Nix signatures
offline against the protected XO cache key. It omits a root from the optional
Actions export only if that check succeeds. Unsigned roots, roots signed only
by other keys, content-addressed paths and locally trusted builds remain in
the export. A failed signature check stops the job. Explicit manual exports
still include every selected root.

The transport profile lists all validated outputs and records any omitted
names in `omittedSignedRoots`. If every root qualifies, the reason is
`already-signed` and there is no payload, receipt or attestation. For a mixed
set, the receipt covers the exported roots and the payload includes their
complete closures. A signature proves provenance, not current availability.
If a cache entry expires, normal Nix resolution can build the output again.

The builder exports one deduplicated union of selected application, library and
supporting output closures. A fresh job, with no checkout or candidate execution,
attests only the receipt. The build job has read credentials; only the attesting
job receives OIDC and attestation write permissions.

A consumer checks the successful producer run and attempt, repository, exact tree,
source commit and immutable protected main base, unchanged workflow and launcher,
exact signed invocation and source ref. It independently evaluates current output
and derivation paths before accepting any matching output. It authenticates the
chunk manifest before safe extraction/import, checks each expected NAR identity,
and physically verifies the recursive store contents. Current builds, VM/runtime
contracts, inventories and fresh native scans still run. Missing credentials or
unavailable/expired artifacts produce an explicit cold-build miss; invalid proofs
or altered bytes fail closed.

PR caches require a same-repository PR targeting main and the actual run-associated
base/head and merge parents. GitHub may omit the PR association from historical
run metadata after merge; those candidates are unavailable and the consumer tries
another cache or builds cold. It never reconstructs historical authority from a
current PR response. Supplied but invalid or ambiguous provenance still fails
closed. Queue caches bind their protected base to both the source parent and
exact queue ref. Manual producer runs must be on exact main.
The receipt must match its historical protected workflow and launcher blobs;
the source workflow must match that protected workflow too. After verifying the
exact signed invocation and output structure, a consumer treats authenticated
historical bytes that differ from its current trusted controller as an unavailable
cache candidate. Forged historical hashes, source-workflow changes and invalid
signatures remain hard failures. Controller changes still require a new reviewed
bootstrap before their output bytes can be reused.

### Avoiding unnecessary discovery work

The current workflow disables PR payload export and attestation. An exact
reviewed workflow digest lets discovery omit those producers. A workflow
change restores historical PR discovery until the new version is reviewed.
For queue and manual producers only, GitHub's run listing can also rule out a
different tree when the listed commit ID agrees with the run's head SHA.
Missing or inconsistent metadata keeps the ordinary verification path. PR
head metadata cannot rule out a matching synthetic merge tree.

Only an authenticated, compatible receipt triggers extra Nix identity
evaluations, once per requested output present in that receipt. Every selected
build and runtime check still runs. A listing alone can never authorize a hit.
If the classification diff fails even after partial output, CI selects the
full plan. The required gate rejects missing preflight results and malformed
job flags.

### Keeping validation on one controller revision

Classification resolves the protected checkout once. PRs and queue runs use
their event base. Scheduled runs and dispatches on main use the event SHA.
For a dispatch elsewhere, classification resolves protected main separately
from the candidate. Preflight, runtime and the gate all check out that same
commit. A missing controller output makes checkout fail.

Only the protected PR or queue preflight can report that it covered the
entire selection. It runs the security fixtures and flake check, verifies
the manifest and timings, and checks each selected attribute and dependency
against the protected classifier. The runtime job and required gate both
compare the resulting marker to the current run, attempt, candidate and
controller. Missing or stale markers require runtime validation. Workflow
bootstrap and full audits cannot issue the marker. Independent builds still
run on both fresh runners, including for native manifest, metadata cleanup
and strip helper changes.

Reusable payloads and receipts expire after seven days; timing metadata remains
for 30 days. Qualified release evidence retains its existing durable policy.
Actions artifact transport in this public repository is separate from the private
GHCR decision registry and from admitted public Cachix/release publication.

For cache-service incidents or controller upgrades, manual CI dispatch accepts
`reuse_builds=false` to build without importing Actions artifacts. A complete
audit also sets `export_reuse_payload=false`:

```bash
gh workflow run ci.yml --repo closure-labs/xo-nixpkg --ref main -f reuse_builds=false -f export_reuse_payload=false
```

The packaged restore leaf also accepts `XO_NIXPKG_REUSE_BUILDS=false`; other than
the default `true`, only literal `false` is valid. This selects an explicit cache
miss before artifact discovery or imports. All selected validation and runtime
builds still run, and normal Nix substituters remain available. Fully validated
matching-controller builds still export newly authenticated output receipts when
`export_reuse_payload` keeps its default `true`.
A proposed workflow update uses the existing bootstrap path described above;
its ordinary complete validation grants no reusable build certification.

## Fresh scanner database

Qualification and retained-product refresh each prepare one new online Grype DB
and retain its scanner version, schema, build timestamp, preparation timestamp and
all file hashes under a caller-anchored receipt. Every profile verifies the same
snapshot before and after scanning, disables updates, and retains its own native
OpenSSL and npm lodash canaries, inventory, raw report and normalized findings.
Database age remains bounded to 48 hours and preparation age to four hours.

The scanner reads the verified snapshot directly. Copying a multi-GiB database per
profile exhausted temporary disk during native acceptance; zero-copy scanning
preserves byte verification without that disk or copy cost.

## Native packaging and transport measurements

On the local acceptance host, removing verified generated addon metadata and the
installed npm node-gyp tool reduced latest XO from 74 store paths / 2,270,465,672
NAR bytes to 55 paths / 2,010,110,608 bytes: 248.3 MiB fewer runtime bytes and 19
fewer paths. Native Argon2, Leveldown and FUSE checks and the XO service VM passed.
That run used stock Node 22.23.3 and OpenSSL 3.5.9 from Nixpkgs.

For the same original 74-path closure, the old XZ exporter took 1,378.87 seconds
and produced 451,860,480 archive bytes. Zstandard level 3 took 15.51 seconds and
produced 645,171,200 bytes, about 43% more compressed storage. A separate real
empty-store Zstandard round trip imported all 74 paths without builds, preserved
every NAR hash, and passed physical verification: 7.652 seconds export, 9.430
seconds import and 6.616 seconds verification. These are local measurements;
network upload/download, hosted runner load and whole-job savings are unmeasured.
Artifact ZIP compression is disabled for already compressed NAR payloads.

The local acceptance receipts are retained in
[`ci-performance-local-2026-10-20.json`](benchmarks/ci-performance-local-2026-10-20.json).
They identify measured bytes and scopes; they are not release admission.

## Hosted concurrency

Hosted CI defaults to two concurrent runtime builds. Workflow dispatch accepts
`build_jobs=1` to run serially or `2` to use the default. Native CLI execution and
cheap preflight checks remain serial.

One matched pair of successful Ubuntu 24.04 hosted runs used the same source,
`e7516001aacf0248eadb727086495b8451634405`, and produced identical successful
result arrays for all nine preflight and ten runtime targets:

| Runtime build slots | Validation run | Validation job elapsed |
| --- | --- | --- |
| 1 | [39400904119](https://github.com/closure-labs/xo-nixpkg/actions/runs/39400904119) | 37m 53s |
| 2 | [39401010290](https://github.com/closure-labs/xo-nixpkg/actions/runs/39401010290) | 32m 24s |

Two slots reduced the measured validation job by 329 seconds (14.47%). This is
one paired cold bootstrap measurement; it does not establish a repeated-run
average or an artifact-reuse saving. CPU, peak RAM and disk use were not measured.
The larger individual target times in the parallel run also show contention;
future runner or dependency changes may change the tradeoff. The hosted receipt
retains job intervals, all matched outputs and hashes of the eight raw evidence
files in
[`ci-performance-hosted-2026-10-20.json`](benchmarks/ci-performance-hosted-2026-10-20.json).

The runner refills the first completed slot, preserves plan-ordered diagnostics,
runs every target on failure, and promotes result links only after full success.
Cancellation terminates its own build children. The bound remains two. A branch
benchmark cannot certify cache output until its producer workflow is reviewed;
the measured runs are performance evidence, without release or cache authority.

### Hosted decision byte observations

Authority, reconciliation, publication and disposable consumer jobs retain
`xo-decision-byte-reuse-<job>` artifacts. Each `observations.jsonl` row records a
verified public Git object identity, byte count, whether the job reused bytes,
and whether fresh Contents metadata supplied inline bytes. They contain no
review, membership or authorization results. Corrupt bytes still block; current
main, reviews, membership and every write gate are rechecked. These observations
can establish production use of reuse, but do not establish a throughput or
percentage saving without equivalent hosted samples.

Unsuccessful workflow callbacks skip queue startup. Successful callbacks and
the repair schedule still run ordinary live queue validation. Keep
`XO_AUTHORITY_WAKEUPS_VALIDATED` disabled until an eligible updater has actually
reached the queue through authority completion; a decision-record PR or a
successful empty reconciliation is insufficient proof.

### Publication operation evidence

The existing native publisher retains `xo-publication-result` after successful
remote verification. It binds the exact product, source, producer and checked
out controller revision to operation counters, independently of journal bytes.
Counters record entry into closure-packet fetching, cache publication, OCI
copy/push, project-tag/release publication and journal-save branches. Counts
are conservative attempts or leaf invocations; a positive count does not prove
a remote write occurred. XO tag reconciliation records both its leaf invocation
and whether the before/after official pins require a tag. An unchanged pin pair
retains the existing leaf's explicit no-tag route and live authority check.

For a verified no-op, require a retained packet source, zero closure fetches,
zero cache publication invocations, zero OCI copy/push attempts, zero journal
saves, and no required tag/release operation. Read back current destination
identities as well. Journal equality alone cannot rule out repairing an absent
OCI object to its original identity. These observations exclude setup tools,
metadata reads, registry login and diagnostic artifact uploads, and do not
measure network bytes or establish a production percentage saving. A failed
run removes any stale success artifact and produces no successful result.


The default-enabled manual `export_reuse_payload` input controls export separately
from `reuse_builds`. For a complete audit, disable both as shown above. To warm
future Actions reuse from freshly built outputs, disable imports and leave
exports enabled. All four import/export combinations retain normal preflight,
selected runtime validation, source binding and output identity checks.
`XO_NIXPKG_EXPORT_REUSE_PAYLOAD` is a non-secret runtime contract accepting only
`true` or `false`; it never enters candidate evaluation. Automatic event defaults
and existing manual defaults are preserved. When no export is produced,
`cache_eligible=false` prevents payload and receipt uploads. The independently
credentialed attestation job still runs whenever an export receipt exists.

`reuse-transport.json` records bounded export selection, reason, validated output
identities, export duration, archive bytes and serialized payload bytes. Upload
bytes/duration and wire bytes remain null in that native profile because the
separate pinned artifact action owns uploads; compare original completed job
metadata and artifact sizes separately. Receipt formats are unchanged. For
matched export-on/off audits, keep the protected controller, selected plan,
build concurrency and disabled imports identical; report raw measurements and
verify matching validated output identities before making any comparison.

## Reusing native addons and embedded documentation

The application still installs its entire locked workspace. The native builder
uses the same verified Yarn mirror and resolutions to compile Argon2, Leveldown
and FUSE from source. Before copying the binaries, the application compares the
installed package manifests with the builder's manifests. Native install checks,
FUSE ABI checks, the service VM and supply-protector checks still apply.

The documentation builder uses the locked docs subtree, its own offline mirror
and a search index ID derived from the documentation output identity. Changes to
application files outside that subtree can now leave the index and docs unchanged.
A change to a shared build tool can invalidate both intermediate outputs.

To compare the evaluated derivations for all three channels, run:

```bash
for part in nativeAddons embeddedDocs; do
  for channel in latest stable rolling; do
    nix eval --raw --no-write-lock-file ".#$channel.$part.drvPath"
    printf '\n'
  done
done
```

Equal paths mean one build can serve multiple channels in a shared store.
Different hosted jobs need the corresponding signed cache entries or their own
builds. These intermediate outputs are build inputs. Splitting them creates no
new distribution roots or publication permissions.

Before fixup, the package checks for dangling targets only on symlink entries.
It extends Nixpkgs' strip exclusions with known source and asset extensions and
exact names for license files and developer settings. These files remain in the
installation. A name such as `LICENSE.node`, an extensionless tool such as
`turbo`, and native libraries and archives still reach the standard hook.
To test the selection logic alone,
pass the locked Nixpkgs `pkgs/build-support/setup-hooks/strip.sh` path to
`bash tests/strip-exclusions.sh`. The native cleanup check does this automatically.
For a timing comparison, restore identical copies of a single unmodified NAR,
use the same toolchain and core count, then time the locked hook's `_doStrip`
with and without sourcing `nix/strip-exclusions.sh`. Compare `nix hash path`
for the complete resulting trees. This measures strip overhead only. For
end-to-end comparisons, retain the runtime timings from CI and report which
channels, substitutions, and authenticated imports each run actually used.
