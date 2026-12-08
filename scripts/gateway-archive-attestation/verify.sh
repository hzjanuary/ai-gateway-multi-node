#!/usr/bin/env bash
# Exact one-campaign provenance; no package, tag, release or build mutation.
set -euo pipefail
umask 077
die() { printf '%s\n' "$1" >&2; exit 1; }
repo=hzjanuary/ai-gateway-multi-node
repo_id=1177380861
source_sha=a8e49d7e8b6431e7466be7e567917b2eaa769e1a
source_tree=04ed3d662aaf09075050385d13f0de5d72bdb182
workflow=.github/workflows/attest-container-archives.yml
retention=48015147935
predicate_type=https://github.com/$repo/attestation/verified-container-archive/v1
case "${LANE:-}" in
  headless)
    artifact_id=16146343895
    zip_hash=172f924b9540b066861039b211eb19ffafcddc9f21047b0ae44839ac96394baf
    tar_hash=7b82fdeade7a477d3374bb37892aa0342c1a47065f0e1e6137436973b41e0fe2
    tar_size=166775296
    manifest=2dd027b45bd8986c4c5d4bda64d51e4182236d23a3de7f6bcbec327f4b63191e
    config=bebdcfbb4f6bc9235d7730ea0a220995fde5d7861b2d796bef02b8b0d9f6aa90
    ;;
  ui)
    artifact_id=16147521346
    zip_hash=1f67a3d9a2ddbad7f65bc051c2d877701eac353ba699c2403a07e3be30c0ce81
    tar_hash=e0669c4f19f850234d883d44f263fb9a477fcf795ce37f18ea29fd3593b5e10b
    tar_size=552510976
    manifest=173b925ea19fc2c805a58ae30de0704c98cca88d1a86f1a1483c1d8a9c05058b
    config=9593cde71bfa8c142a665940aee7672e5fc8f5b3165712a9d7ca739e230ef9c3
    ;;
  *) die "wrong variant";;
esac
asset="ai-gateway-multi-node-al2023-rc1-$LANE-linux-amd64.tar"
sha256() { shasum -a 256 "$1" | cut -d' ' -f1; }
validate_local_archive() {
  local zip="$1" out="$2"
  [[ "$(sha256 "$zip")" == "$zip_hash" ]] || die "GitHub archive ZIP SHA-256 mismatch"
  [[ "$(unzip -Z1 "$zip")" == image.tar ]] || die "archive ZIP not exactly one approved member"
  # Stream only to an explicit private path, never trusting ZIP paths or modes.
  unzip -p "$zip" image.tar >"$out"
  [[ "$(wc -c <"$out" | tr -d '[:space:]')" == "$tar_size" && "$(sha256 "$out")" == "$tar_hash" ]] \
    || die "exact uploaded Docker TAR identity mismatch"
}

mode="${1:-}"
if [[ "$mode" == offline-test ]]; then
  work=$(mktemp -d "${TMPDIR:-/tmp}/gateway-archive-local.XXXXXXXX")
  trap 'rm -rf -- "$work"' EXIT
  validate_local_archive "$2" "$work/$asset"
  exit
fi
[[ "$mode" == preflight || "$mode" == prepare || "$mode" == verify-signature ]] || die "unknown operation"
[[ "${GITHUB_ACTIONS:-}" == true && "${GITHUB_EVENT_NAME:-}" == workflow_dispatch \
  && "${GITHUB_REPOSITORY:-}" == "$repo" && "${GITHUB_REPOSITORY_ID:-}" == "$repo_id" \
  && "${GITHUB_REPOSITORY_OWNER_ID:-}" == 155146535 \
  && "${GITHUB_ACTOR:-}" == hzjanuary && "${GITHUB_TRIGGERING_ACTOR:-}" == hzjanuary \
  && "${GITHUB_RUN_ATTEMPT:-}" == 1 && "${GITHUB_REF:-}" == refs/heads/main \
  && "${GITHUB_WORKFLOW_REF:-}" == "$repo/$workflow@refs/heads/main" \
  && "${REVIEWED_SIGNER:-}" =~ ^[a-f0-9]{40}$ && "${GITHUB_SHA:-}" == "$REVIEWED_SIGNER" \
  && "${GITHUB_WORKFLOW_SHA:-}" == "$REVIEWED_SIGNER" && "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ \
  && "${PREDICATE_TYPE:-}" == "$predicate_type" ]] || die "unauthorized actor/ref/commit/attempt"
jq -e '.inputs.approve_public_archive_metadata == true or .inputs.approve_public_archive_metadata == "true"' \
  "$GITHUB_EVENT_PATH" >/dev/null || die "owner disclosure approval not present"

[[ "$(gh api "repos/$repo/git/ref/heads/main" --jq .object.sha)" == "$REVIEWED_SIGNER" \
    && "$(git rev-parse HEAD)" == "$REVIEWED_SIGNER" \
    && "$(git rev-parse "$source_sha^{tree}")" == "$source_tree" ]] || die "reviewed main/source identity mismatch"
git merge-base --is-ancestor "$source_sha" HEAD
expected_delta=$'A\t.github/workflows/attest-container-archives.yml\nA\tscripts/gateway-archive-attestation/verify.sh'
[[ "$(git diff --no-renames --name-status "$source_sha" HEAD)" == "$expected_delta" ]] \
  || die "nonattestation changes between vetted source and signing commit"

jobs() {
  gh api "repos/$repo/actions/runs/$1/jobs?per_page=100" | jq -e '
    (.jobs|length)==5 and (.jobs|map(.name)|sort)==
    (["source (3.12)","source (3.13)","image (headless)","image (ui)","source"]|sort) and
    all(.jobs[];.status=="completed" and .conclusion=="success")
  ' >/dev/null
}
signer_ci=$(gh api "repos/$repo/actions/workflows/verify.yml/runs?event=push&branch=main&head_sha=$REVIEWED_SIGNER&per_page=30" | jq -er \
  --arg sha "$REVIEWED_SIGNER" --argjson r "$repo_id" \
  '[.workflow_runs[]|select(.head_sha==$sha and .head_repository.id==$r and .workflow_id==399488820 and
    .path==".github/workflows/verify.yml" and .event=="push" and .head_branch=="main" and
    .status=="completed" and .conclusion=="success")]|select(length==1)|.[0].id')
jobs "$signer_ci"
gh api "repos/$repo/actions/runs/$retention" | jq -e --arg sha "$source_sha" --argjson r "$repo_id" '
  .workflow_id==399488820 and .path==".github/workflows/verify.yml" and .event=="workflow_dispatch" and
  .head_branch=="main" and .head_sha==$sha and .head_repository.id==$r and
  .status=="completed" and .conclusion=="success"
' >/dev/null
jobs "$retention"

if [[ "$mode" == verify-signature ]]; then
  [[ "$(sha256 "$ARCHIVE")" == "$tar_hash" && "$(basename "$ARCHIVE")" == "$asset" ]]
  work="$(dirname "$ARCHIVE")"
  [[ "$work" == "$RUNNER_TEMP"/gateway-archive.* && "$PREDICATE" == "$work/predicate.json" ]]
  trap 'rm -rf -- "$work"' EXIT
  # Verify GitHub index rather than trusting the bundle advertised by the signing step.
  gh attestation verify "$ARCHIVE" --repo "$repo" --predicate-type "$predicate_type" \
    --signer-workflow "$repo/$workflow" --signer-digest "$REVIEWED_SIGNER" \
    --source-ref refs/heads/main --source-digest "$REVIEWED_SIGNER" \
    --deny-self-hosted-runners --format json >"$work/verified.json"
  jq -e --arg asset "$asset" --arg digest "$tar_hash" --arg type "$predicate_type" \
    --slurpfile p "$PREDICATE" '
    any(.[].verificationResult.statement; .predicateType==$type and .predicate==$p[0] and
    .subject==[{name:$asset,digest:{sha256:$digest}}])
  ' "$work/verified.json" >/dev/null
  exit
fi

work=$(mktemp -d "$RUNNER_TEMP/gateway-archive.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
gh api "repos/$repo/actions/runs/$retention/artifacts?per_page=100" | jq -e \
  --arg name "verified-image-$LANE" --arg sha "$source_sha" --arg digest "sha256:$zip_hash" \
  --argjson aid "$artifact_id" --argjson run "$retention" --argjson r "$repo_id" '
    [.artifacts[]|select(.name==$name)] | length==1 and all(.[];
      .id==$aid and .digest==$digest and .expired==false and
      .workflow_run.id==$run and .workflow_run.head_sha==$sha and .workflow_run.head_branch=="main" and
      .workflow_run.repository_id==$r and .workflow_run.head_repository_id==$r)
  ' >/dev/null
gh api "repos/$repo/actions/artifacts/$artifact_id/zip" >"$work/artifact.zip"
validate_local_archive "$work/artifact.zip" "$work/$asset"
if [[ "$mode" == prepare ]]; then
  # Public payload contains only the reviewed release/CI/OCI identifiers. No machine path or logs.
  jq -n --arg asset "$asset" --arg tar "sha256:$tar_hash" --arg repo "$repo" \
    --arg source "$source_sha" --arg signer "$REVIEWED_SIGNER" \
    --argjson signingRun "$GITHUB_RUN_ID" --argjson originRun "$retention" \
    --argjson originArtifact "$artifact_id" --arg artifactZip "sha256:$zip_hash" --arg lane "$LANE" \
    --arg manifest "sha256:$manifest" --arg config "sha256:$config" '
    {claim:"CI-verified archive identity; copied exactly, not rebuilt",
     origin:{repository:$repo, sourceCommit:$source, workflow:".github/workflows/verify.yml",
             workflowRunId:$originRun, artifactId:$originArtifact, artifactZip:$artifactZip},
     subject:{name:$asset, archive:$tar, platform:"linux/amd64", variant:$lane,
              manifest:$manifest, config:$config},
     attestor:{workflowCommit:$signer, workflowRunId:$signingRun}}
    ' >"$work/predicate.json"
  printf 'subject=%s\ndigest=sha256:%s\narchive=%s\npredicate=%s\n' \
    "$asset" "$tar_hash" "$work/$asset" "$work/predicate.json" >>"$GITHUB_OUTPUT"
  rm -- "$work/artifact.zip"
  trap - EXIT
fi
