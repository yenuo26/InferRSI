#!/usr/bin/env bash
set -euo pipefail

: "${INFERRSI_E2E_IMAGE_REPOSITORY:?Set the writable registry image repository}"
: "${BUILDKITE_BUILD_ID:?Buildkite build ID is required}"
image="$INFERRSI_E2E_IMAGE_REPOSITORY:$BUILDKITE_BUILD_ID"

revision=${INFERRSI_E2E_OMNI_COMMIT:-}
if [[ -z $revision ]]; then
  main_ref=$(git ls-remote --exit-code https://github.com/vllm-project/vllm-omni.git refs/heads/main)
  revision=${main_ref%%$'\t'*}
fi
if [[ ! $revision =~ ^[0-9a-fA-F]{40}$ ]]; then
  echo 'Expected a full vLLM-Omni commit SHA' >&2
  exit 2
fi
printf 'vLLM-Omni baseline: %s\n' "$revision"

args=(
  --build-arg "ASCEND_BASE_IMAGE=${ASCEND_BASE_IMAGE:-quay.io/ascend/vllm-omni:v0.34.0}"
  --build-arg "VLLM_OMNI_COMMIT=$revision"
)
if [[ -n ${PIP_INDEX_URL:-} ]]; then
  args+=(--build-arg "PIP_INDEX_URL=$PIP_INDEX_URL")
fi

docker build --platform linux/arm64 --file tests/e2e/Dockerfile "${args[@]}" \
  --label "org.inferrsi.qwen-e2e.build-id=$BUILDKITE_BUILD_ID" \
  --label "org.inferrsi.qwen-e2e.built-at=$(date -u +%s)" \
  --tag "$image" tests/e2e
docker push "$image"
