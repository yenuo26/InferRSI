#!/usr/bin/env bash
set -euo pipefail

: "${INFERRSI_E2E_IMAGE_REPOSITORY:?Set the writable registry image repository}"
: "${BUILDKITE_BUILD_ID:?Buildkite build ID is required}"
image="$INFERRSI_E2E_IMAGE_REPOSITORY:$BUILDKITE_BUILD_ID"
omni_git_url=${INFERRSI_E2E_OMNI_GIT_URL:-https://github.com/vllm-project/vllm-omni.git}

revision=${INFERRSI_E2E_OMNI_COMMIT:-}
if [[ -z $revision ]]; then
  main_ref=$(git -c http.version=HTTP/1.1 ls-remote --exit-code "$omni_git_url" refs/heads/main)
  revision=${main_ref%%$'\t'*}
fi
revision=${revision,,}
if [[ ! $revision =~ ^[0-9a-fA-F]{40}$ ]]; then
  echo 'Expected a full vLLM-Omni commit SHA' >&2
  exit 2
fi
printf 'vLLM-Omni baseline: %s\n' "$revision"

args=(
  --build-arg "ASCEND_BASE_IMAGE=${ASCEND_BASE_IMAGE:-quay.io/ascend/vllm-omni:v0.34.0}"
  --build-arg "VLLM_OMNI_COMMIT=$revision"
  --build-arg "VLLM_OMNI_GIT_URL=$omni_git_url"
)
if [[ -n ${PIP_INDEX_URL:-} ]]; then
  args+=(--build-arg "PIP_INDEX_URL=$PIP_INDEX_URL")
fi

docker build --progress=plain --platform linux/arm64 --file tests/e2e/Dockerfile "${args[@]}" \
  --tag "$image" tests/e2e
docker push "$image"
