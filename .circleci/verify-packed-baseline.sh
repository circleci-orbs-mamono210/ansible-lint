#!/bin/bash
# Verify this pack job's ./orb.yml after its own self-test for the selected release.
set -euo pipefail

archive=${1:?archive path required}
purpose=${2:?injection or publication required}
case "$purpose" in injection|publication) ;; *) exit 1 ;; esac
target_release=${3:-2.0.0}
result_file="baseline-${purpose}.json"
case "$target_release" in
  2.0.0) baseline_version=1.1.0 ;;
  2.1.0) baseline_version=2.0.0 ;;
  3.0.0)
    baseline_version=2.1.0
    result_file="baseline-${target_release}-${purpose}.json"
    if [ "$archive" != dist/orb_source.tar.gz ]; then
      echo "expected this job's dist/orb_source.tar.gz" >&2
      exit 1
    fi
    ;;
  *) echo "unsupported target release: $target_release" >&2; exit 1 ;;
esac
record="tests/baseline/orbss-ansible-lint-${baseline_version}.json"
compare=.circleci/compare-baseline.sh
suite=.circleci/test-compare-baseline.sh
evidence=/tmp/ansible-lint-pack-evidence
self_test_file="baseline-self-test-${target_release}-${purpose}.json"
job_url=${CIRCLE_BUILD_URL:?pack job URL required}
pipeline_id=${PACK_PIPELINE_ID:?CircleCI pipeline ID required}

test "$(git rev-parse HEAD)" = "${CIRCLE_SHA1:?candidate commit required}"
git diff --exit-code HEAD -- src tests/baseline "$compare" "$suite" \
  .circleci/baseline-policy.jq .circleci/verify-packed-baseline.sh \
  .circleci/config.yml .circleci/test-deploy.yml
temporary=$(mktemp -d)
trap 'rm -rf "$temporary"' EXIT
comparison_sha256=$(sha256sum "$compare" | cut -d ' ' -f 1)
suite_sha256=$(sha256sum "$suite" | cut -d ' ' -f 1)
plan='[]'
prototype='null'
policy_sha256=''
if [ "$target_release" = 3.0.0 ]; then
  git diff --exit-code HEAD -- tests/fixtures/v3-prototype
  plan=$(bash "$suite" --v3-plan)
  prototype=$(jq -c '{archive,member}' tests/fixtures/v3-prototype/build.json)
  policy_sha256=$(sha256sum .circleci/baseline-policy.jq | cut -d ' ' -f 1)
fi

# The preceding run step writes the report in this job's filesystem.
cp "$evidence/$self_test_file" "$temporary/self-test.json"
if ! jq -es --arg commit "$CIRCLE_SHA1" --arg job_url "$job_url" --arg purpose "$purpose" \
  --arg target "$target_release" --arg baseline "$baseline_version" --arg pipeline "$pipeline_id" \
  --argjson plan "$plan" --argjson prototype "$prototype" --arg policy "$policy_sha256" \
  --arg comparison "$comparison_sha256" --arg suite "$suite_sha256" '
    length == 1 and (.[0] |
    .result == "passed" and .target_release == $target and .baseline_version == $baseline and
    ($target == "2.0.0" or .pipeline_id == $pipeline) and
    .commit == $commit and .job_url == $job_url and .purpose == $purpose and
    .comparison_sha256 == $comparison and .self_test_sha256 == $suite and
    .failed_cases == 0 and .skipped_cases == 0 and .cases > 0 and
    .cases == (.results | length) and all(.results[]; .result == "passed") and
    ($target != "3.0.0" or (
      .policy_sha256 == $policy and .prototype == $prototype and
      .comparison == ".circleci/compare-baseline.sh" and .self_test == ".circleci/test-compare-baseline.sh" and
      (.results | type) == "array" and .planned_cases == ($plan | map(.id)) and
      ($plan | unique_by(.id) | length) == .cases and
      (.results | map({id,exit_status:.actual.exit_status})) == $plan and
      all(.results[]; (.expected | type) == "object" and .actual == .expected and
        (.actual.exit_status | type) == "number" and (.actual.paths | type) == "array")
    )))
  ' "$temporary/self-test.json" > /dev/null; then
  echo "Expected a successful $target_release self-test from this $purpose pack job and commit: $self_test_file" >&2
  exit 1
fi

# Read the archive that orb-tools packed in this job.
status=0
bash "$compare" . "$record" "$archive" "$temporary/result.json" || status=$?
if [ "$status" -eq 0 ]; then
  jq -e --arg baseline "$baseline_version" --arg target "$target_release" '
    .result == "passed" and .baseline.version == $baseline and .target_release == $target and
    ($target != "3.0.0" or (
      .category == "adopted-differences" and
      .baseline.record_sha256 == "69bee23a37594c552a222f4e06605a111dc1e0b63a44afe2c5b2dd94c8f3cf9c" and
      .expected_differences.sha256 == "c3b0242228c6ffc2b036be995896f9c7d1b0169c6eafa74ba88ef44c7b7ee12c"
    ))
  ' "$temporary/result.json" > /dev/null
fi
if jq -e '.comparison == "run"' "$temporary/result.json" > /dev/null; then
  copy=$(jq -er '.baseline.stored_copy' "$temporary/result.json")
  list=$(jq -er '.expected_differences.path' "$temporary/result.json")
  record_blob=$(git rev-parse --verify "HEAD:$record")
  copy_blob=$(git rev-parse --verify "HEAD:$copy")
  list_blob=$(git rev-parse --verify "HEAD:$list")
  jq --arg record_blob "$record_blob" --arg copy_blob "$copy_blob" --arg list_blob "$list_blob" '
    .baseline += {record_git_blob:$record_blob, stored_copy_git_blob:$copy_blob}
    | .expected_differences.git_blob = $list_blob
  ' "$temporary/result.json" > "$temporary/identified.json"
else
  cp "$temporary/result.json" "$temporary/identified.json"
fi
source_tree=$(git rev-parse --verify HEAD:src)
archive_sha256=''
if [ -f "$archive" ]; then archive_sha256=$(sha256sum "$archive" | cut -d ' ' -f 1); fi
report_sha256=$(sha256sum "$temporary/self-test.json" | cut -d ' ' -f 1)

# Retain all findings of the comparator and link the two steps in one record.
jq --slurpfile test_report "$temporary/self-test.json" \
  --arg purpose "$purpose" --arg commit "$CIRCLE_SHA1" --arg job_url "$job_url" --arg pipeline_id "$pipeline_id" \
  --arg source_tree "$source_tree" --arg archive "$archive" --arg archive_sha256 "$archive_sha256" \
  --arg baseline_version "$baseline_version" --arg target_release "$target_release" \
  --arg comparison "$compare" --arg comparison_sha256 "$comparison_sha256" \
  --arg report_file "$self_test_file" --arg report_sha256 "$report_sha256" '
    . + {purpose:$purpose, commit:$commit, job_url:$job_url, pipeline_id:$pipeline_id,
         baseline_version:$baseline_version, target_release:$target_release,
         input_source:"src", source_tree:$source_tree, archive:$archive, archive_sha256:$archive_sha256,
         comparison_status:.comparison, comparison:$comparison, comparison_sha256:$comparison_sha256,
         self_test: ($test_report[0] | {file:$report_file, report_sha256:$report_sha256,
           script:.self_test, script_sha256:.self_test_sha256, comparison_sha256,
           result, cases, failed_cases, skipped_cases})}
  ' "$temporary/identified.json" > "$temporary/evidence.json"
mv "$temporary/evidence.json" "$evidence/$result_file"
cat "$evidence/$result_file"
exit "$status"
