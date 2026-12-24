<!-- SPDX-License-Identifier: Apache-2.0 -->
# Build performance and output reuse

The CI gate still runs all selected contracts. A cache hit restores authenticated
build bytes; it does not restore a test result, scanner verdict, security baseline,
product approval, publication permission, tag or release.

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
Node 22.23.3 and OpenSSL 3.5.9 remain the declared stock Nixpkgs runtime.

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
