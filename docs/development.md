<!-- SPDX-License-Identifier: Apache-2.0 -->
# Development Guide

## Setup

XO uses Devenv's non-flake configuration: `devenv.yaml`, `devenv.lock`, and
`devenv.nix`. The repository flake exposes the Nixpkgs-provided Devenv CLI and the
small commands called by tasks; it does not define a Devenv flake shell.

```bash
git clone https://github.com/closure-labs/xo-nixpkg.git
cd xo-nixpkg
nix run --accept-flake-config .#devenv -- shell
nix run --accept-flake-config .#devenv -- test
```

The CLI follows the repository's Nixpkgs input, with no separate Devenv release
pin or upstream CLI build graph. Native modules use the CLI's default rolling
source. Native Dependabot owns the branch-tracked `nixpkgs` input in
`flake.lock`. Its PR receives a deterministic, exact-identity `devenv.lock`
synchronization from an hourly (minute 17 UTC) or manually dispatched
protected-main workflow; the synchronizer never resolves a
second upstream revision or evaluates candidate Nix. Normal exact-head human
review and all required checks remain necessary after that additional commit.

Generated paired-lock commits include `[dependabot skip]` so Dependabot can continue
rebasing its PR. Dependabot may overwrite that generated commit; the protected-base
synchronizer deterministically recreates the paired lock on its next hourly run.
There is no privileged pull-request event trigger. Idle discovery mints no App
token; incomplete or ambiguous discovery fails closed. A changed main snapshot
requires a new run rather than using a stale controller. Scheduled runs may be
delayed by GitHub; manual dispatch on main is available when needed. Each resulting head
still requires normal validation and current-head human approval. A failed commit
receipt check never retries the write automatically; inspect the live PR first.

Native Devenv module inputs are not supported by Dependabot. Refresh them
explicitly with `nix run .#update-devenv-modules`; this changes only the native
module lock and refuses changes to either shared nixpkgs identity. Review and
publish that local maintenance diff normally. There is no second scheduled
nixpkgs updater. The queue observer retains its old `Refresh flake inputs`
workflow name solely for already-existing legacy updater PRs; this does not
create or automatically queue native Dependabot PRs. The CLI already comes from Nixpkgs (currently Devenv 2.4.0),
not a separate old Devenv release pin. Both project lockfiles remain reproducible.
XO channel sources retain their separate upstream release-commit detector,
which checks at 06:00 and 18:00 UTC; these are not Nix dependency versions.

With a compatible Devenv already installed, use `devenv shell` and `devenv test`.
`nix develop --accept-flake-config` remains a plain `mkShellNoCC` alternative.
The toolchain includes Node.js LTS, Yarn Classic, Valkey, native Node build
helpers, update tools, Nix linters, actionlint, ShellCheck, and zizmor.

### Updating Node.js LTS

[Check for a new Node.js LTS line](../.github/workflows/update-node-lts.yml)
reads the [official release index](https://nodejs.org/dist/index.json) daily
at 07:23 UTC. It also accepts manual dispatch on protected `main`.
XO stays on Node 24 (Krypton) through its
[scheduled end of life](https://github.com/nodejs/Release/blob/main/schedule.json)
on April 30, 2028. The `holdThrough` date in the selection is inclusive and
uses UTC. Both automatic and manual runs report the latest LTS during the
hold and skip PR creation. Dependabot continues to handle minor and patch
releases through the Nixpkgs lock.

Starting May 1, 2028, only a newer major with a published LTS release qualifies.
The workflow waits until the locked full and slim Node packages match the
same upstream LTS release. It verifies the runtime version and codename,
then uses the existing Decider App to open one PR per major against `main`
from `automation/node-lts-<major>`. The check skips existing proposals,
including closed PRs. Reopen the original PR to reconsider a declined
upgrade. The workflow never merges the change.

The only proposed edit is [the LTS selection](../nix/sources/node-lts.json).
The new selection drops the expired hold. A maintainer can set a new
`holdThrough` date when reviewing the upgrade.
The build, native headers, Yarn, development shell and tests use
`nodejs_<major>`. The runtime uses `nodejs-slim_<major>`. Before merging,
review all three XO builds and the service test. The install check also
verifies the Node LTS name and the version and mapped libraries of
`openssl_3_5`. A change to the supported OpenSSL series needs separate review.

To check for a newer line locally without modifying the selection, run

```bash
index=$(mktemp)
curl --fail --silent --show-error https://nodejs.org/dist/index.json -o "$index"
python3 ci/update-node-lts.py "$index"
```

### Public cache and optional local token prompt

Public development and CI pull from `https://xen-orchestra-ce.cachix.org` with
`xen-orchestra-ce.cachix.org-1:WAOajkFLXWTaFiwMbLidlGa5kWB7Icu29eJnYbeMG7E=`.
The shell exports the same trust root through `NIX_CONFIG` for nested commands.
No token is needed to enter the shell or run validation.

To test a Cachix token locally, create a token restricted to the
`xen-orchestra-ce` cache in Cachix, with write permission if you want the
read-only diagnostic to confirm that permission. Then:

```bash
cp devenv.local.yaml.example devenv.local.yaml
unset CACHIX_AUTH_TOKEN
nix run --accept-flake-config .#devenv -- shell
# Devenv prompts privately for CACHIX_XO_DEVENV_TOKEN when it is missing.
# Inside the shell:
devenv tasks run cache:doctor
```

The ignored override enables SecretSpec's `keyring` provider. An unlocked
system keyring and an interactive terminal are required; headless runners
should use environment-backed runtime credentials instead. Devenv stores its
built-in Cachix secret under project `devenv-cachix`, profile `default`, with
name `CACHIX_XO_DEVENV_TOKEN`. This differs from XO's project manifest and the
legacy publication credential `CACHIX_AUTH_TOKEN`. The local `development`
profile contains no credential declarations, including inherited defaults.
Never put the token value in YAML, Nix, a command argument, or a committed file.

`cache:doctor` reads Cachix metadata and prints only the expected cache identity,
signing-key match, and effective `Read`, `Write`, or `Admin` permission. It exits
successfully only for `Write` or `Admin`; public read access cannot prove token
validity. It never uploads, authorizes publication, or proves that public cache
bytes are available. Remove `devenv.local.yaml` to return to token-free startup.

Automatic `cachix.push` is not enabled: Devenv observes realized toolchain paths,
while this repository publishes only exact admitted products through separately
credentialed commands. Local token setup does not change those gates. The
explicit SecretSpec `runtime` and `github-*` profiles remain runtime contracts;
do not select them for Devenv's Nix evaluation.

See the upstream [binary cache guide](https://devenv.sh/binary-caching/) for the
native SecretSpec integration and [GitHub Actions guide](https://devenv.sh/integrations/github-actions/)
for running commands on ordinary hosted runners.

```bash
valkey-server --bind 127.0.0.1
```

The XO updater runs as a packaged Nix application with its own declared runtime tools.

CI output reuse, scanner database sharing, compression measurements and the
bounded concurrency pilot are documented in [Build performance](ci-build-performance.md).

## Build and Evaluate

```bash
# Build the default/latest XO package, or an explicit channel
nix build .#xen-orchestra-ce
nix build .#stable
nix build .#rolling
nix build .#supply-protector-latest

# Validate the shared FUSE 3 libvhdi package and fixed VHD read
nix eval --raw .#packages.x86_64-linux.libvhdi.name
nix eval --raw .#packages.x86_64-linux.libvhdi.fuseBackend
nix build --no-link .#libvhdi .#packages.x86_64-linux.libvhdi.tests.fixed-vhd

# Execute the full repository pipeline used by CI
nix run .#ci

# Pure CI-style evaluation
nix eval --accept-flake-config --json .#checks.x86_64-linux --apply builtins.attrNames
```

## CI preflight and trusted prewarming

`nix run .#ci` evaluates the complete flake, then runs all selected cheap
contracts before selected runtime, VM, linkage and supply checks. The classifier
contract declares `preflightTargets`; each selected target runs once. A failed
preflight emits its evidence and stops the runtime stage. Selection and required
CI verdicts retain their existing behavior.

For PR and merge-group events, the separate **Repository security audit** Actions
job runs pinned upstream Gitleaks against the exact introduced-commit range,
including side histories and explicit merge diffs. It is read-only and executes
no repository scripts. The **Repository preflight** job owns pure fixtures and
selected preflight targets; runtime keeps the same run/attempt-bound evidence.

For a change confined to `.github/release-request.json`, mandatory preflight
already checks the actual file against the publication policy, product digest
and complete finding counts in `tests/test_native_approvals.py`. Removal is
allowed for revocation. No extra shell, Yarn or mock release fixtures apply to
this data file, so the runtime job has no plan. Other files in a mixed change
still select their own checks. Native review and publication independently
verify the qualified product before signing.

The classifier also lists reviewed Python test modules and their YAML
fixtures that run in mandatory discovery. Editing those files alone needs
no extra build plan. The installed publication harness selects
`application-composition`. Node restore and generator fixtures select
`automation-fixtures`. These rules name individual files. Unknown paths
still select the full plan, as does the generation-config test consumed
by the XO package build. Independent workflow triggers remain in force.

Daily/manual full-history scans are visible unresolved debt, not a release blocker
or evidence that historical secrets are absent. No files, commits or findings are
baselined away. Publication requires a successful exact-source merge-group scanner
job under the current policy, plus the existing fresh repository-wide native
zero-open-alert observation. Grype, provenance, exact product review and signing
remain required. See [the scanner workflow policy](gitleaks-workflow.md).

A proposed CI workflow that differs from its protected controller uses complete
bootstrap validation with Actions build imports and reuse certification disabled.
Temporary bootstrap duplication is intentional. Default `ci:validate` still runs
both phases; complete plans retain all nine preflight and ten runtime targets
with corresponding timings. For a hosted complete audit, dispatch CI with
`reuse_builds=false` and `export_reuse_payload=false`; no local Nix evaluation or builds are needed.

Validation and publication retain schema-v2 manifests plus separate schema-v1
per-target timing receipts. Set `XO_NIXPKG_CI_EVIDENCE` for an explicit directory;
the default is `$RUNNER_TEMP/xo-nixpkg-ci-evidence` in Actions and
`${TMPDIR:-/tmp}/xo-nixpkg-ci-evidence` locally. Each invocation clears its own
previous receipts. CI uploads evidence after success or failure. Timing includes
Nix startup, realization and substitution; it does not isolate compilation.

Official-release and flake-lock automation prewarm changed package/supply roots
and the stock cached runtime respectively before opening update PRs. A failed prewarm
preserves a draft PR and fails the updater. The manual **Prewarm protected
runtime** workflow can realize the current protected-main runtime locally without changing
pins or publishing a release. Its packaged app is `.#prewarm-runtime`; official
release automation calls `.#prewarm-release-candidate -- latest,stable` with only
the channels actually changed.

Hosted prewarming requires the protected default branch at the exact event SHA,
a schedule or manual event, and only the declared updater pin changes. It checks
GitHub's current branch identity and protection before realizing candidates.
Candidate realization has no cache write credential. Public cache publication
occurs only after live security admission in the publication controller.

Review approvals first trigger an observer with no checkout or credentials.
Privileged queue reconciliation runs from default-branch-owned workflow code and
checks out the default branch; it then revalidates candidate identity, approval,
paths and current SHA. The observer event carries no authority to merge by itself.
See [pilot measurements](ci-pilot-benchmarks-2026-10-14.md) for validation and
performance limits.

## Updating xen-orchestra-ce

The release updater reads the `latest` and `stable` badges from the root
`CHANGELOG.md` at a public `master` revision. For each newer announced version,
Tack resolves Vates’s `release-MAJOR.MINOR` branch to an immutable commit. The
first changelog section at that commit must name the announced version. A branch
that is missing or still shows a different version leaves the channel at its
existing pin if it remains eligible. `minimumSecureVersion` guards both official
pins, and `excludedStableVersions` also guards the stable pin. When no eligible
stable source is available, the updater records `fallbackToLatest` and gives
`stable` the verified `latest` pin. The next eligible Vates stable cut restores
the independent pin, even when its version is lower than the temporary fallback.
An already pinned official version keeps its original commit when the release
branch advances. If `latest` has no eligible pin, the updater fails before writing.

```bash
nix run .#update-xo-release

# Validate after update
nix run .#ci
```

The script atomically updates only the affected channel entries in
`nix/sources/xen-orchestra.json`, their matching immutable flake inputs, and
their lock nodes. Existing Yarn dependency hashes are reused when their lock
files did not change. A source verification failure precedes pin writes, and
unchanged channels require no package build. CI recognizes this generated
pin, flake, and lock change and builds only the changed channels.

Each newly detected release gets a version-specific pull request with a review
request. An approval on the current head commit from a maintainer with write,
maintain, or admin repository permission is required before trusted automation
enrolls it in the merge queue. A native-approved versioned publication advances
the `latest` and `stable` Git tags and both active `xo-MAJOR.MINOR` branches
in one operation. These refs point to the exact qualified and published
xo-nixpkg commit. During a security fallback, both channels share the `latest`
series and publication advances one series branch. An inactive branch retains
the series' last published snapshot. With 6.12 on `latest` and 6.11 on `stable`,
select `/xo-6.12#latest` and `/xo-6.11#stable`. The flake default is `latest`
on either branch. The floating tag URLs use `/latest#latest` and
`/stable#stable`.

Project release tags come from `VERSION`. A newly published upstream `latest`
version can also get its own XO package tag. Both kinds of versioned tag are
immutable. Maestro selects a project release tag and verifies its exact handoff
evidence. See [delivery and versioned releases](rolling-publication.md).

To refresh `rolling` to upstream HEAD for troubleshooting, run:

```bash
nix run .#update-xo-rolling
```

The rolling workflow realizes the exact `rolling-candidate` closure locally
before opening its candidate pull request. Realization failure retains a draft
candidate, records it as broken, and fails the run. Candidate preparation does
not distribute packages; publication remains behind the native authority gate.
The `update-xo-upstream` app remains as a compatibility alias.

## Updating libvhdi

The standalone flake owns the libvhdi derivation and tracks upstream releases.
XO re-exports its FUSE 3 package using the same locked Nixpkgs input as the rest
of the project. Choose a reviewed standalone commit and replace the full commit
ID in the `libvhdi-nixpkg` archive URL in `flake.nix`. The archive URL supports
the standalone repository's SHA-256 Git history. [Standalone libvhdi](https://github.com/closure-labs/libvhdi-nixpkg)

```bash
nix flake lock --accept-flake-config
nix build --accept-flake-config --no-link .#libvhdi .#packages.x86_64-linux.libvhdi.tests.fixed-vhd
```

## Upstream monitoring

The [organization registry](https://github.com/closure-labs/.github/blob/main/registry.toml)
tracks upstream work. XO tests the actual locked sources before proposing
edits. Run one worker at a time in a clean checkout on Linux with Git,
authenticated read-only GitHub CLI access, Python 3.11+ and Nix.

```bash
python3 tests/test_upstream.py
python3 .github/upstream/prepare.py xo-libvhdi
python3 .github/upstream/prepare.py xo-permissions
python3 .github/upstream/prepare.py xo-fuse
```

A successful worker can leave a tested diff for a draft PR. An ineligible
candidate leaves the checkout unchanged. The workflow does not publish
packages or approve changes.

- **libvhdi** follows a strictly newer release on the standalone main
  branch. Only the SHA-256 archive URL and its lock entry may change.
  The candidate must pass FUSE 3 linkage, fixed VHD and the fixed and
  dynamic VHDX tests at the 4 GiB and 32 GiB boundaries.
- **Backup permissions** require all three channel pins to use
  `fs.constants.R_OK | fs.constants.W_OK`. The local patch can coexist
  with mixed pins. Before retiring it, each channel must pass the check
  on the actual access mode sent by the compiled handler.
- **FUSE** requires a registry `fuse-native` 3.x candidate compatible
  with our Yarn selector and addon interface on all three channels.
  [XO #10609](https://github.com/vatesfr/xen-orchestra/pull/10609) alone
  does not establish this. A fork, rename or different interface needs a
  reviewed port. The proposed cleanup removes the private package, checks
  system FUSE 3 linkage in each build, exercises mount, read and unmount
  in a KVM guest, and runs the isolated restore fixtures.
- **Node** uses the organization's LTS observation for reporting.
  `update-node-lts.yml` independently applies the hold in
  `nix/sources/node-lts.json` through 2028-04-30 UTC and verifies matching
  full and slim Nixpkgs runtimes before proposing a new major.

## Testing

```bash
# Smoke test XO binary
nix build .#xen-orchestra-ce
./result/bin/xo-server --help

# Validate libvhdi and its FUSE3 linkage
nix eval --raw .#packages.x86_64-linux.libvhdi.name
nix eval --raw .#packages.x86_64-linux.libvhdi.fuseBackend
nix build --no-link .#libvhdi
```

## Syncing with Maestro

When syncing package changes with Maestro:

```bash
# In the Maestro repository
git log --oneline pkgs/xen-orchestra-ce/

# Compare package definitions
diff -u /path/to/maestro/pkgs/xen-orchestra-ce/default.nix \
        /path/to/xen-orchestra-ce-nix/default.nix
```

Then:
1. Merge relevant package changes.
2. Re-run checks and smoke tests.
3. Update `CHANGELOG.md` and `VERSION-SYNC.md`.

## Release Workflow

Repository releases and packaged upstream versions are independent:

```bash
nix eval --raw .#lib.projectVersion
nix eval --raw .#xen-orchestra-ce.version
```

To prepare a project release:

1. Set the semantic version in `VERSION`.
2. Add the dated release entry to `CHANGELOG.md`.
3. Confirm `nix run --accept-flake-config .#ci` passes.
4. Commit and push through the protected `main` workflow.

Qualification builds and scans exact immutable XO, supply and libvhdi outputs
without publication credentials. A separate controller runs only after the
qualification workflow has completed successfully. It authenticates the signed
evidence, checks live policy and human security decisions, restores the retained
NAR transport without builders, and pushes only the admitted store paths.
A project release additionally requires an independent approval of the complete
product identity; publication never treats a generated receipt as authority.

Project and upstream package tags remain independent and immutable. The project
tag comes from `VERSION` and its GitHub Release uses that tag's matching
changelog section. Upstream package tags normalize two-component versions
(`6.8` becomes `v6.8.0`); they do not create GitHub Release objects. The XO
`latest`, `stable`, and `rolling` names remain flake package outputs.

Protected-main publication retains pending requests in its FIFO group and
rechecks live admission before each cache, tag or release side effect. Private
review packets retain the complete candidate evidence and transport for delayed
approval and recovery. Public downstream handoff packets are independently
signed and bind the exact channel, source revision, store path and NAR hash.
Each channel's `supply-protector` output retains its package closure and
SPDX, CycloneDX, closure graph, checksums and assertion files.

## Organization merge queue

Build one queue entry at a time. A speculative second entry has the first
entry's unmerged commit as its base. CodeQL cannot use that commit as a
protected main baseline. Within each entry, language analyses and independent
builds can still run in parallel.

After review, a ruleset administrator should edit the active main ruleset in
GitHub Settings → Rules → Rulesets. Set merge queue **Build concurrency** to
`1` (`max_entries_to_build`). Keep all other live protections, including the
300-minute response timeout. The checked-in examples do not update GitHub.
Verify the live value with `gh api repos/closure-labs/xo-nixpkg/rules/branches/main --jq '.[] | select(.type=="merge_queue") | .parameters'`.

The new main scan may still be uploading when the next queue scan finishes.
The gate gives only a missing exact main-tip analysis up to three minutes,
including requests. Missing candidate uploads, speculative ancestry, failed
analyses and blocking findings remain failures. If the exact baseline stays
unavailable, inspect the protected push scan before requeueing.

The public `closure-labs/xo-nixpkg` repository requires GitHub's merge queue.
Pull requests and synthetic merge groups must pass `CI gate`, and review
conversations must be resolved. Successful rolling candidates are created ready
for the trusted automation queue without human approval; versioned release
candidates require an exact-head maintainer approval. Failed rolling prewarming
leaves the candidate draft for diagnosis. Protected-main publication retains
every pending request in its FIFO concurrency group and requires fresh live
admission of the exact signed product.

Rolling pull requests use the existing Decider App identity (`cl-decider[bot]`,
user ID `344936881`, type `Bot`) so their native author and triggering actor match
CI admission. The workflow prepares its immutable publisher from the protected
main event revision before source discovery. Discovery and sandboxed candidate
realization use no write token. Only a changed candidate mints a short-lived
`xo-nixpkg` installation token with Contents and Pull requests write permissions;
only the fixed publisher receives it. No candidate Nix is evaluated afterward.
Git network operations use GitHub CLI's command-scoped credential helper, never
a token-bearing remote URL or persisted credential. The token action retains its
automatic job-completion revocation. This is not branch- or path-scoped GitHub
permission: protected-main enforcement and the publisher's explicit path list
remain necessary.

The queue recognizes that exact identity only for the rolling branch/title and
three-file cohort. Other updater families keep their existing built-in-token
identity and approval policies. The CI admission policy, exact-head human
authority, required checks and publication gates are unchanged.

Before activating this workflow, resolve any existing rolling PR authored by
`github-actions[bot]`: either complete it through the existing human-authorized
process or have a maintainer close it so the next changed candidate creates a
new App-authored PR. Editing an existing PR with an App token cannot change its
author. The old identity is deliberately not added to admission or the new
rolling queue rule. Verify the first new PR's native author, current-head CI
runs and required human authority before treating the rollout as complete.

Other updater pull requests use job-scoped built-in GitHub tokens. Queue reconciliation
mints a short-lived repository-scoped token from the Decider App with Actions,
Contents and Pull requests write permissions; `DECIDER_CLIENT` is a repository
variable and `DECIDER_KEY` is a runtime secret. The separate read-only audit App
uses the `SECAUDIT_CLIENTID` variable and `SECAUDIT_PEM` secret, with its token
passed as `REPOSITORY_READ_TOKEN`. Approval authority is revalidated against
current human maintain/admin access and exact decision heads.

Cache publication, project tags and releases require fresh admitted evidence
and live policy checks. Release approval binds the complete immutable product
identity independently of security acceptance. Runtime credentials never enter
Nix evaluation or derivations. The cache name, URL and key remain flake data.

### Open a Decider PR from Codex Cloud

After **Open a Decider PR from staging** reaches protected `main`, push the
candidate to a same-repository branch under `codex/staging/` and dispatch the
workflow on `main` with its full tip SHA. Use lowercase letters, digits and
hyphens for the staging name. Rebase onto current `main` if protected workflow
definitions have changed since the candidate branched.

```bash
stage_branch=codex/staging/example-change
stage_sha=$(git rev-parse HEAD)
git push origin "HEAD:refs/heads/$stage_branch"
gh workflow run open-staged-pr.yml --repo closure-labs/xo-nixpkg --ref main \
  --raw-field "stage_branch=$stage_branch" \
  --raw-field "stage_sha=$stage_sha" \
  --raw-field 'title=Summarize the proposed change'
```

Use `--field body=@pr-body.md` to include a description. The run summary links
to the verified `cl-decider[bot]` pull request. A retry with the same SHA returns
the existing PR, including after it closes or merges. A different SHA produces
a different bot branch. Code-owner review, required checks and merge-queue
admission apply as usual.

Scope the Cloud credential to this repository with Contents write to push and
Actions write to dispatch. Actions write applies across the repository. Keep
Workflows write and the Decider private key out of Cloud. The workflow reads
the staged Git objects through the GitHub API and checks the exact branch tip
and the workflow tree throughout the proposed history. Staging rejects workflow
edits and histories over 100 commits. Prepare those changes on a trusted workstation.
Actions uses `DECIDER_CLIENT` and `DECIDER_KEY` to mint a short-lived XO-only
Contents and Pull requests writer after validation. The workstation bootstrap
uses a separate installation token with Contents, Pull requests and Workflows
write access. [Manual dispatch](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow) · [Installation tokens](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app)

### Hand off an existing PR for independent review

An XO maintainer or administrator can hand off their own open, ready PR from
an ordinary branch in this repository to `main`. Use this before formal review.
Inline review comments, approvals, change requests and dismissed reviews block
handoff. Plain comments are allowed. Release requests, decision records and
PRs with over 100 commits, over 300 files or 100 or more reviews are excluded.

In **Actions → Open a Decider PR from staging → Run workflow**, choose `main`.
For an existing PR, enter `refs/pull/<number>/head` in `stage_branch`, the full
current head SHA in `stage_sha` and `Review handoff for #<number>` in `title`.
Leave `body` empty. Alternatively, run this once with Bash, GitHub CLI and jq.

```bash
repo=closure-labs/xo-nixpkg
read -rp 'Your source PR number ' pr &&
[[ $pr =~ ^[1-9][0-9]{0,9}$ ]] &&
actor=$(gh api user --jq .id) &&
sha=$(gh api "repos/$repo/pulls/$pr" | jq -er --arg actor "$actor" --arg repo "$repo" '
  select((.user.id | tostring) == $actor and .state == "open" and .draft == false
         and .head.repo.full_name == $repo and .base.ref == "main") | .head.sha') &&
[[ $sha =~ ^[0-9a-f]{40}$ ]] &&
gh workflow run open-staged-pr.yml --repo "$repo" --ref main \
  -f "stage_branch=refs/pull/$pr/head" -f "stage_sha=$sha" -f "title=Review handoff for #$pr"
```

After a successful CLI dispatch and run, verify the review URL in the same shell.

```bash
branch=decider/pr-$pr
[[ $(gh api "repos/$repo/pulls/$pr" --jq .head.sha) == "$sha" ]] &&
gh api --method GET "repos/$repo/pulls" -f state=all -f "head=closure-labs:$branch" |
  jq -er --arg branch "$branch" --arg sha "$sha" --arg repo "$repo" '
    select(length == 1) | .[0] | select(.state == "open" and .draft == false
      and .user.login == "cl-decider[bot]" and .user.id == 344936881 and .user.type == "Bot"
      and .base.ref == "main" and .head.repo.full_name == $repo
      and .head.ref == $branch and .head.sha == $sha) | .html_url'
```

The reserved selector verifies an existing PR using GitHub metadata on
protected `main`. The handoff never runs proposed code or grants workflow
write access. Staging still rejects workflow edits because a staging branch
alone cannot establish PR ownership or review history. On HTTP 403, an orphan
branch or a verification mismatch, stop and inspect the run, branch and PRs.
Do not repeat the dispatch or overwrite the branch.

The source PR stays open. Reviews do not transfer. GitHub still enforces
independent code-owner review, last-push and attribution rules, required checks
and the merge queue. A handoff cannot guarantee the original author is eligible
to approve.

## Security inventory review

Run `nix run .#security-scan -- latest` to review one immutable channel. `stable`
and `rolling` are also supported; `CHANNEL` supplies the default when there is
no argument. The app realizes only that channel's supply protector, verifies
its checksums, asserted package/source/channel and CycloneDX bindings, and scans
with a fresh age-validated Grype database. Native and npm canaries must both
match before the actual scan proceeds. No write credential is needed.

Reports default to `security-report/<channel>`, with `SECURITY_OUTPUT` available
for an explicit destination. `raw.grype.json` preserves original matches;
`findings.json` binds normalized matches to immutable component identities;
`context.json` describes a **package** profile, not a consuming NixOS host.
`critical-applicability.json` contains classifications and exact dispositions,
plus inventory/rules/evaluator digests. `unresolved-critical.json` and
`summary.json` expose unresolved critical counts. Native components without
curated source/patch evidence remain unresolved rather than disappearing.

The main-only daily and manual workflow reviews latest, stable and rolling
independently, retaining reports after failures. It adds no required PR scan.
Cheap evaluator, normalization and scan fixtures run in ordinary CI when their
sources or rules change. `SECURITY_MODE=report` is the default: unresolved
findings do not fail it, while scanner/database, identity and malformed evidence
errors do. `SECURITY_MODE=enforce` fails on unresolved critical findings; keep
production reporting until the existing remediation and deployment acceptance
gates have passed.

`nix run .#security-applicability -- --help` exposes the standalone evaluator.
Its package also exposes `security-applicability.source` for consumers to bind
the exact shared Python implementation. Rules in
`nix/security-applicability-rules.json` start empty. A reviewed decision requires
an exact advisory/component/source binding, actual code hashes and applicable
runtime guards, with an owner, evidence and an expiry of at most 30 days. Changed,
missing or expired evidence yields unresolved findings. Manifest hashes alone,
NixOS, private networks and missing process observations are insufficient
evidence. The five reviewed npm findings remain unresolved: immutable built-in
callers suggest narrow future Handlebars guards, but dynamic plugin/config
exposure must first be established. See
[the npm triage](security-triage-2026-10-14.md).

Workflow command bodies use declared `devenv tasks` backed by flake-packaged leaf
commands. The existing pinned Determinate Nix setup runs on ephemeral GitHub
hosted runners. `nix run .#devenv -- tasks run --mode single --option
'packages:pkgs!' '' <task>` bootstraps the Nixpkgs-provided CLI and evaluates the
non-flake configuration with the minimal controller profile. Ordinary validation
uses public caches and needs no Cachix token, local override, or interactive
prompt. The committed configuration disables implicit SecretSpec resolution.
Only protected authority/publication steps receive their declared, scoped runtime
credentials. Keep them out of Devenv evaluation and derivations; adding a local
token or using the upstream integration does not enable automatic publication.

Cache permission diagnostics identify their HTTP client explicitly so Cachix's
edge service does not reject Python's default user-agent. A Cloudflare non-JSON
403 reports `cache-request-blocked`, rather than implying the stored token was
rejected. Credential and API response bodies remain withheld.

### Bounded proposal JSON formatting

Decision proposals retain one JSON value per line while omitting unnecessary
structural indentation. The canonical finding-key lines keep the exact spelling
required by the existing secret-inventory policy. This is whitespace-only: the
canonical proposal identity, actual UTF-8 16 MiB publication bound, reader bound,
and scanner policy are unchanged. Individual string values are not truncated.

This prevents future proposals from becoming multi-megabyte single-line scanner
inputs. It does not rewrite or exempt already-published compact history, repair
its scanner findings, or remove the need for exact-head approval on a new commit.

Repository secret policy migration: see [native-secret-migration-proposal.md](native-secret-migration-proposal.md). The draft separates pure PR checks from protected-main native observation and requires staged bootstrap; it makes no exact-head/full-history completion claim.

### Independent public source smoke

`Build public sources` is a bounded weekly/manual hosted smoke, separate from
`Public consumer verification` (cache availability). It builds the default XO
channel and libvhdi; it is not qualification of all production profiles or a
replacement for runtime security/release decisions. It uses no App credentials,
persisted checkout credentials or private package/cache access. The build process
has a fresh home and allowlisted environment. Public dependencies may substitute
only from cache.nixos.org; flake cache configuration and fetch access tokens are
disabled. Product outputs must be absent before realization, and substitution is
disabled for their final source build. An existing output is an explicit failure,
not a claimed independent build. The hosted job is limited to 120 minutes, one
concurrent Nix build and two cores. Initial hosted source realization is pending;
a timeout remains a failure and must be diagnosed rather than called a pass.
