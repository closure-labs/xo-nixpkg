#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
temporary=$(mktemp -d "${TMPDIR:-/tmp}/classifier-test.XXXXXX")
trap 'rm -rf -- "$temporary"' EXIT

jq -e '
  .schemaVersion == 2 and
  [.publicationTargets[].name] == ["xo-latest", "xo-stable", "xo-rolling", "supply-protector-latest", "supply-protector-stable", "supply-protector-rolling", "automation-runtime"] and
  any(.validationTargets[]; .name == "libvhdi" and .attribute == "checks.x86_64-linux.libvhdi") and
  any(.pathRules[];
    .pattern as $pattern |
    ("flake.lock" | test($pattern)) and .validation == ["*"] and .publication == ["*"])
' "$root/ci/classifier.json" >/dev/null

fixture=$temporary/repository
mkdir -p "$fixture"
git -C "$fixture" init -q
git -C "$fixture" config user.name fixture
git -C "$fixture" config user.email fixture@example.invalid
printf 'base\n' >"$fixture/default.nix"
git -C "$fixture" add default.nix
git -C "$fixture" commit -qm base
base=$(git -C "$fixture" rev-parse HEAD)

mkdir -p "$fixture/docs"
printf 'documentation\n' >"$fixture/docs/index.md"
git -C "$fixture" add docs/index.md
git -C "$fixture" commit -qm docs
docs_head=$(git -C "$fixture" rev-parse HEAD)

classify() {
  XO_NIXPKG_SOURCE_ROOT="$fixture" \
  XO_NIXPKG_CLASSIFIER_CONTRACT="$root/ci/classifier.json" \
  GITHUB_EVENT_PATH="$temporary/event.json" \
  GITHUB_EVENT_NAME="$1" \
  GITHUB_REF="$2" \
  GITHUB_SHA="$3" \
  GITHUB_REPOSITORY=fixture/repository \
  GH_TOKEN=fixture \
  XO_NIXPKG_GH="$temporary/gh" \
    bash "$root/ci/classify.sh"
}

jq -n --arg base "$base" '{pull_request:{base:{sha:$base}}}' >"$temporary/event.json"
docs_plan=$(classify pull_request refs/pull/1/merge "$docs_head")
jq -e '
  .schemaVersion == 2 and
  .classification.mode == "paths" and
  .jobs.validate.enabled == false and
  .jobs.publish.enabled == false and
  .release.enabled == false
' <<<"$docs_plan" >/dev/null

# A failed diff may leave no output or a plausible partial list. Neither
# proves a docs-only change, even when the event ancestry itself is valid.
mkdir -p "$temporary/failing-bin"
export REAL_GIT
REAL_GIT=$(command -v git)
printf '#!%s\n' "$(command -v bash)" >"$temporary/failing-bin/git"
cat >>"$temporary/failing-bin/git" <<'EOF'
if [[ $3 == diff ]]; then
  if [[ $PARTIAL == true ]]; then printf 'docs/index.md\0'; fi
  exit 128
fi
exec "$REAL_GIT" "$@"
EOF
chmod +x "$temporary/failing-bin/git"
jq -n --arg base "$base" --arg head "$docs_head" \
  '{pull_request:{base:{sha:$base}},merge_group:{base_sha:$base,head_sha:$head}}' >"$temporary/event.json"
for event in pull_request merge_group; do
  for partial in true false; do
    failed_plan=$(PATH="$temporary/failing-bin:$PATH" PARTIAL=$partial classify "$event" refs/pull/1/merge "$docs_head")
    jq -e --slurpfile contract "$root/ci/classifier.json" '
      .classification.mode == "full" and
      .jobs.validate.enabled and
      .jobs.validate.plan.targets == [$contract[0].validationTargets[] | del(.requires)]
    ' <<<"$failed_plan" >/dev/null
  done
done

mkdir -p "$fixture/nix"
printf 'runtime composition\n' >"$fixture/nix/applications.nix"
git -C "$fixture" add nix/applications.nix
git -C "$fixture" commit -qm runtime
runtime_head=$(git -C "$fixture" rev-parse HEAD)
jq -n --arg base "$docs_head" '{pull_request:{base:{sha:$base}}}' >"$temporary/event.json"
runtime_plan=$(classify pull_request refs/pull/2/merge "$runtime_head")
jq -e '
  .schemaVersion == 2 and
  any(.jobs.validate.plan.targets[]; .name == "automation-runtime") and
  [.jobs.publish.plan.targets[].name] == ["automation-runtime"]
' <<<"$runtime_plan" >/dev/null

printf 'runtime crypto change\n' >"$fixture/nix/runtime-node.nix"
git -C "$fixture" add nix/runtime-node.nix
git -C "$fixture" commit -qm package
package_head=$(git -C "$fixture" rev-parse HEAD)
jq -n --arg base "$runtime_head" '{pull_request:{base:{sha:$base}}}' >"$temporary/event.json"
package_plan=$(classify pull_request refs/pull/3/merge "$package_head")
jq -e '
  [.jobs.validate.plan.targets[].name] ==
    ["native-runtime-cleanup", "yarn-cache-fixtures", "xo-latest", "xo-stable", "xo-rolling", "supply-protector-latest", "supply-protector-stable", "supply-protector-rolling", "xo-fuse-linkage", "xo-server-service"]
' <<<"$package_plan" >/dev/null

# The generated fixture expands this variable when it runs.
# shellcheck disable=SC2016
printf '#!%s\nprintf "%%s\\n" "$FAKE_MERGE_GROUP_SHA"\n' "$(command -v bash)" >"$temporary/gh"
chmod +x "$temporary/gh"
jq -n --arg before "$runtime_head" '{before:$before}' >"$temporary/event.json"
FAKE_MERGE_GROUP_SHA="$package_head" export FAKE_MERGE_GROUP_SHA
push_plan=$(classify push refs/heads/main "$package_head")
jq -e '
  .classification.mode == "reused-merge-group" and
  .jobs.validate.enabled == false and
  .jobs.publish.enabled == true and
  [.jobs.publish.plan.targets[].name] == ["xo-latest", "xo-stable", "xo-rolling", "supply-protector-latest", "supply-protector-stable", "supply-protector-rolling"] and
  .release.enabled == true
' <<<"$push_plan" >/dev/null

printf 'more docs\n' >>"$fixture/docs/index.md"
git -C "$fixture" add docs/index.md
git -C "$fixture" commit -qm docs-delta
delta_head=$(git -C "$fixture" rev-parse HEAD)
jq -n --arg before "$runtime_head" '{before:$before}' >"$temporary/event.json"
delta_plan=$(classify push refs/heads/main "$delta_head")
jq -e '
  .classification.reason == "merge-group-ancestor-plus-delta" and
  .jobs.validate.enabled == false and
  [.jobs.publish.plan.targets[].name] == ["xo-latest", "xo-stable", "xo-rolling", "supply-protector-latest", "supply-protector-stable", "supply-protector-rolling"]
' <<<"$delta_plan" >/dev/null

git -C "$fixture" checkout -q --orphan unrelated
git -C "$fixture" rm -q -rf .
printf 'unrelated\n' >"$fixture/unrelated"
git -C "$fixture" add unrelated
git -C "$fixture" commit -qm unrelated
unrelated=$(git -C "$fixture" rev-parse HEAD)
jq -n --arg base "$unrelated" --arg head "$delta_head" \
  '{merge_group:{base_sha:$base,head_sha:$head}}' >"$temporary/event.json"
invalid_plan=$(classify merge_group refs/heads/gh-readonly-queue/main/pr-1 "$delta_head")
jq -e '
  .classification.reason == "invalid-merge-group-ancestry" and
  (.jobs.validate.plan.targets | length) == 19
' <<<"$invalid_plan" >/dev/null

printf '{}\n' >"$temporary/event.json"
dispatch_plan=$(classify workflow_dispatch refs/heads/main "$delta_head")
jq -e '
  .classification.reason == "event-does-not-classify-paths" and
  (.jobs.validate.plan.targets | length) == 19 and
  .jobs.publish.enabled == false and
  .release.enabled == false
' <<<"$dispatch_plan" >/dev/null

# A generated XO pin/flake/lock cohort is classified by changed channel, not
# merely by the three shared file paths. This rolling-only fixture must avoid
# rebuilding latest and stable.
semantic=$temporary/semantic-repository
mkdir -p "$semantic/nix/sources"
git -C "$semantic" init -q
git -C "$semantic" config user.name fixture
git -C "$semantic" config user.email fixture@example.invalid
cp "$root/flake.nix" "$semantic/flake.nix"
cp "$root/flake.lock" "$semantic/flake.lock"
cp "$root/nix/sources/xen-orchestra.json" "$semantic/nix/sources/xen-orchestra.json"
git -C "$semantic" add .
git -C "$semantic" commit -qm base
semantic_base=$(git -C "$semantic" rev-parse HEAD)
new_rolling=4444444444444444444444444444444444444444
jq --arg rev "$new_rolling" '
  .channels.rolling.rev = $rev |
  .channels.rolling.version = "unstable-2026-08-21"
' "$semantic/nix/sources/xen-orchestra.json" >"$temporary/semantic-pin.json"
mv "$temporary/semantic-pin.json" "$semantic/nix/sources/xen-orchestra.json"
awk -v rev="$new_rolling" '
  $0 ~ /^    xo-rolling = \{/ { inInput = 1 }
  inInput && $0 ~ /url = "github:vatesfr\/xen-orchestra\/[a-f0-9]+";/ {
    sub(/[a-f0-9]{40}";/, rev "\";")
    inInput = 0
  }
  { print }
' "$semantic/flake.nix" >"$temporary/semantic-flake.nix"
mv "$temporary/semantic-flake.nix" "$semantic/flake.nix"
jq --arg rev "$new_rolling" '
  .nodes["xo-rolling"].locked.rev = $rev |
  .nodes["xo-rolling"].original.rev = $rev
' "$semantic/flake.lock" >"$temporary/semantic-lock.json"
mv "$temporary/semantic-lock.json" "$semantic/flake.lock"
git -C "$semantic" add .
git -C "$semantic" commit -qm rolling
semantic_head=$(git -C "$semantic" rev-parse HEAD)
fixture=$semantic
jq -n --arg base "$semantic_base" '{pull_request:{base:{sha:$base}}}' >"$temporary/event.json"
semantic_plan=$(classify pull_request refs/pull/4/merge "$semantic_head")
jq -e '
  .classification.reason == "semantic-xo-channel-update" and
  [.jobs.validate.plan.targets[].name] ==
    ["native-runtime-cleanup", "yarn-cache-fixtures", "xo-rolling", "supply-protector-rolling", "source-update-fixtures"] and
  [.jobs.publish.plan.targets[].name] ==
    ["xo-rolling", "supply-protector-rolling"]
' <<<"$semantic_plan" >/dev/null

# Security sources select their cheap evidence fixtures and packaged helpers,
# without compiling all three XO channels or adding a required network scan.
mkdir -p "$semantic/nix"
printf 'reviewed security source\n' >"$semantic/nix/security-normalize.py"
git -C "$semantic" add nix/security-normalize.py
git -C "$semantic" commit -qm security
security_head=$(git -C "$semantic" rev-parse HEAD)
jq -n --arg base "$semantic_head" '{pull_request:{base:{sha:$base}}}' >"$temporary/event.json"
security_plan=$(classify pull_request refs/pull/5/merge "$security_head")
jq -e '
  [.jobs.validate.plan.targets[].name] ==
    ["repository-policy", "application-composition", "automation-runtime", "automation-fixtures"] and
  [.jobs.publish.plan.targets[].name] == ["automation-runtime"] and
  .jobs.publish.enabled == false
' <<<"$security_plan" >/dev/null

# Scanner configuration and repository fixture definitions run the complete
# repository contract; they do not alter the XO application derivations.
for path in .gitleaks.toml tests/test_secret_inventory.py nix/repository-checks.nix ci/decisions/check.py tests/decisions/test_check.py automation/decisions/security/fixture.json; do
  parent=$(git -C "$semantic" rev-parse HEAD)
  mkdir -p "$(dirname "$semantic/$path")"
  printf 'reviewed repository contract change\n' >"$semantic/$path"
  git -C "$semantic" add "$path"
  git -C "$semantic" commit -qm repository-contract
  fixture_head=$(git -C "$semantic" rev-parse HEAD)
  jq -n --arg base "$parent" '{pull_request:{base:{sha:$base}}}' >"$temporary/event.json"
  fixture_plan=$(classify pull_request refs/pull/6/merge "$fixture_head")
  jq -e --arg path "$path" '
    any(.jobs.validate.plan.targets[]; .name == "repository-policy") and
    any(.jobs.validate.plan.targets[]; .name == "automation-fixtures") and
    (if $path == "nix/repository-checks.nix" then
       any(.jobs.validate.plan.targets[]; .name == "native-runtime-cleanup")
     else true end) and
    all(.jobs.validate.plan.targets[]; (.name | startswith("xo-")) | not) and
    .jobs.publish.enabled == false
  ' <<<"$fixture_plan" >/dev/null
done

# Discovery always runs in preflight. Group the unit tests into one diff,
# and check that the installed runtime and Node fixtures keep their owners.
mkdir -p "$fixture/tests/fixtures/reuse"
for group in discovery installed generators; do
  parent=$(git -C "$fixture" rev-parse HEAD)
  case "$group" in
    discovery)
      paths=(tests/test_{gate_overhead,controller_wakeups,gitleaks_setup,dependency_update,workflow_contracts,publication_result}.py
             tests/fixtures/reuse/ci-pr-export-disabled.yml)
      targets='[]' ;;
    installed)
      paths=(tests/installed-publication-runtime.py)
      targets='["application-composition"]' ;;
    generators)
      paths=(tests/reproducible-generators.cjs tests/isolated-file-restore-patch.mjs)
      targets='["automation-fixtures"]' ;;
  esac
  for path in "${paths[@]}"; do printf 'fixture\n' >"$fixture/$path"; done
  git -C "$fixture" add "${paths[@]}"
  git -C "$fixture" commit -qm known-fixtures
  fixture_head=$(git -C "$fixture" rev-parse HEAD)
  jq -n --arg base "$parent" --arg head "$fixture_head" \
    '{pull_request:{base:{sha:$base}},merge_group:{base_sha:$base,head_sha:$head}}' >"$temporary/event.json"
  for event in pull_request merge_group; do
    selected=$(classify "$event" refs/pull/7/merge "$fixture_head")
    jq -e --argjson targets "$targets" '
      [.jobs.validate.plan.targets[]?.name] == $targets and
      .jobs.validate.enabled == ($targets != []) and
      .jobs.publish.plan == null and .jobs.publish.enabled == false and
      .release.enabled == false
    ' <<<"$selected" >/dev/null
  done
done

# Similar names, unknown paths, and a package change cannot hide behind a unit
# fixture. Exercise the production classifier on both PR and queue events.
for path in tests/test_unreviewed_fixture.py tests/test_gate_overhead.py.extra tests/test-xo-generation-config.mjs nix/runtime-node.nix nix/sources/node-lts.json nix/workspace-deps.nix nix/filter-yarn-platforms.mjs; do
  parent=$(git -C "$fixture" rev-parse HEAD)
  mkdir -p "$(dirname "$fixture/$path")"
  printf 'changed real or unknown contract\n' >"$fixture/$path"
  printf 'pure fixture edit\n' >>"$fixture/tests/test_gate_overhead.py"
  git -C "$fixture" add "$path" tests/test_gate_overhead.py
  git -C "$fixture" commit -qm mixed-fixture-contract
  fixture_head=$(git -C "$fixture" rev-parse HEAD)
  jq -n --arg base "$parent" --arg head "$fixture_head" \
    '{pull_request:{base:{sha:$base}},merge_group:{base_sha:$base,head_sha:$head}}' >"$temporary/event.json"
  for event in pull_request merge_group; do
    selected=$(classify "$event" refs/pull/8/merge "$fixture_head")
    jq -e --arg path "$path" '
      any(.jobs.validate.plan.targets[]; .name == "xo-server-service") and
      any(.jobs.validate.plan.targets[]; .name == "xo-fuse-linkage") and
      (if $path == "nix/runtime-node.nix" then
        any(.jobs.validate.plan.targets[]; .name == "xo-latest")
       elif ($path == "nix/workspace-deps.nix" or $path == "nix/filter-yarn-platforms.mjs") then
        (["xo-latest","xo-stable","xo-rolling","yarn-cache-fixtures","supply-protector-latest"]
          - [.jobs.validate.plan.targets[].name]) == []
       elif $path == "nix/sources/node-lts.json" then
        (["xo-latest","xo-stable","xo-rolling","automation-fixtures","yarn-cache-fixtures"]
          - [.jobs.validate.plan.targets[].name]) == []
       else (.jobs.validate.plan.targets | length) == 19 end) and
      .jobs.publish.enabled == false
    ' <<<"$selected" >/dev/null
  done
done

# Mandatory pure preflight validates the request itself. An exact data-only
# change needs no additional fixture builds. Mixed diffs keep their own checks.
mkdir -p "$fixture/.github"
jq -e '
  .pathRules[0].pattern as $request |
  all([".github/release-request.json.bak", ".github/release-request.json\n",
       "other\n.github/release-request.json"][]; test($request) | not)
' "$root/ci/classifier.json" >/dev/null
parent=$(git -C "$fixture" rev-parse HEAD)
for path in .github/release-request.json nix/runtime-node.nix; do
  printf 'fixture\n' >>"$fixture/$path"
  git -C "$fixture" add "$path"
  git -C "$fixture" commit -qm release
  head=$(git -C "$fixture" rev-parse HEAD)
  jq -n --arg base "$parent" --arg head "$head" \
    '{pull_request:{base:{sha:$base}},merge_group:{base_sha:$base,head_sha:$head}}' >"$temporary/event.json"
  for event in pull_request merge_group; do
    selected=$(classify "$event" refs/pull/9/merge "$head")
    jq -e --arg path "$path" '
      .jobs.publish.enabled == false and .release.enabled == false and
      (if $path == ".github/release-request.json" then
         .jobs.validate == {enabled:false,plan:null} and .jobs.publish.plan == null
       else
         .jobs.validate.enabled and
         any(.jobs.validate.plan.targets[]; .name == "xo-server-service") and
         any(.jobs.validate.plan.targets[]; .name == "supply-protector-rolling")
       end)
    ' <<<"$selected" >/dev/null
  done
done

printf 'Classifier fixtures passed\n'
