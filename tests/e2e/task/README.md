# Agent optimization E2E

The test starts an InferRSI project session from the configured baseline.
A real agent diagnoses the baseline, submits candidates and requests
an independent final retest. Pytest requires a verified binding between the
selected candidate and the final result, and requires the frozen gates to pass.
The agent submits `round` and `final` requests through a local relay. The pytest
process runs those InferRSI commands with access to the NPU, while Codex edits
the candidate in its workspace sandbox.

Use the checked-in `qwen-image-21-turbo-agent.json` directly. The runner
provides the checkout and a persistent run directory. The test generates
`intake.json`, `acceptance.yaml`, the protocol, and the reference guard in that
directory. The local acceptance file supplies the gates without a GitHub Issue.

| Key | Value |
|---|---|
| `reference_guard` | Reference freshness policy staged by the driver. |
| `omni_bench` | Dataset identity, upstream pytest case names, metric directions and performance gate. The driver freezes these settings with the protocol. |
| `prompt` | Task-specific instructions sent to the optimization agent. |
| `platform` | Optional required Python platform, such as `linux`. |
| `session_start_args` | Campaign comparison, metric, and proposed budget options. The driver supplies the checkout, campaign directory, intake, protocol, reference guard, and measurement commands. |
| `agent_command` | Argv for a real agent that reads the prompt from stdin and runs in the editable checkout. |
| `agent_timeout_seconds` | Outer time limit for the agent process. |
| `model` | Hugging Face `repo_id` and optional `revision`. The test reuses or downloads one snapshot and supplies it as `INFERRSI_E2E_MODEL_SNAPSHOT`. |

## Qwen-Image 2.1 Turbo on one Ascend A2 card

The task uses the two NPU cases on [vLLM-Omni main](https://github.com/vllm-project/vllm-omni/blob/main/tests/dfx/perf/tests/test_qwen_image_21_turbo_vllm_omni.json)
for the [issue #192](https://github.com/JiusiServe/vllm-omni-project-manage/issues/192)
910C scenario. Both cases use the default Turbo weights, 1024?1024 output,
the native eight-step schedule and true CFG scale 1.0. Both enable eager
execution, step execution, VAE tiling and the upstream diffusion profiler.
The task selects both upstream cases through `omni_bench.upstream_cases`.
The driver freezes the original upstream tests and case definitions and
runs their `run_benchmark.py` directly. The upstream runner generates inputs,
starts and stops each server, and writes the raw Omni Bench JSON.

| Scenario | API | Slots | C1 measured requests | Warmups |
| --- | --- | ---: | ---: | ---: |
| Text-to-image (`random`) | `/v1/images/generations` | 8 | 20 | 8 per load |
| Single-image edit (`random-mm`, one 1024?1024 image) | `/v1/images/edits` | 4 | 20 | 8 per load |

Use a clean vLLM-Omni checkout and a compatible A2 runtime. Start the baseline
and candidates on the same reserved card. Use the configured protocol
directory to retain frozen task settings. There is no external benchmark
dataset to stage. Keep the weights and the `gpt2` tokenizer available through
the Hugging Face cache. Set `INFERRSI_E2E_MODEL_REVISION` to use an exact cached
revision. The upstream case names retain their `a3` suffix.
The task freezes `--enable-cpu-offload` for both the baseline and candidate
servers on A2.

Each performance evaluation compares the measured mean end-to-end latency
and request throughput with the verified local baseline. Across the four
scenario/load/metric combinations, at least one must improve and every
regression must stay within the configured 5% tolerance. The quality phase checks that the frozen pytest cases collect. The
measurement phase requires complete, successful requests at both scenarios.
Image quality requires a separately approved evaluation.

```bash
export INFERRSI_TEST_AGENT_TASK=tests/e2e/task/qwen-image-21-turbo-agent.json
export INFERRSI_E2E_PROJECT=/work/vllm-omni
export INFERRSI_E2E_RUN_DIRECTORY=/work/qwen-run
INFERRSI_E2E_PREPARE_INTAKE=1 python -m pytest -sv tests/e2e/test_agent_optimization.py
# Review the prepared launch and approve its question against /work/qwen-run/intake.json.
python -m pytest -sv tests/e2e/test_agent_optimization.py
```

After the independent retest passes, the test writes
`delivery/vllm-omni-optimization.patch`. Apply it with
`git apply -p2 <patch>` from a clean engine checkout at the recorded baseline
revision. Include the hardware, runtime, both scenarios and final evidence
in any upstream PR.

To publish automatically, set `INFERRSI_E2E_PR_FORK` to a writable
`OWNER/vllm-omni` fork and provide `INFERRSI_PR_GIT_NAME`, `INFERRSI_PR_GIT_EMAIL`,
authenticated `gh`, and Git HTTPS
credentials on the runner. After the independent retest and patch check pass,
pytest pushes a signed-off commit from the measured baseline to the fork and
opens a draft PR against `vllm-project/vllm-omni:main`. The delivery directory
retains the PR URL. Runs without `INFERRSI_E2E_PR_FORK` export the patch locally.

## Ascend A2 test container

Build the [E2E Dockerfile](../Dockerfile) from the repository root. The image
installs Codex, pytest and benchmark dependencies. Use `ASCEND_BASE_IMAGE` and `CODEX_VERSION` build args
when the approved task requires a different runtime.

```bash
docker build --build-arg ASCEND_BASE_IMAGE=<a2-runtime-image> -t inferrsi-agent-e2e:a2 tests/e2e
```

If the runner's PyPI downloads time out, pass an approved mirror via
`--build-arg PIP_INDEX_URL=<mirror-url>`.

Run on an Ascend A2 host with a compatible driver and one reserved NPU.
Set `A2_DEVICE_IDS` to the reserved device ID. The device and driver
mounts follow the [vLLM-Omni NPU container guide](https://docs.vllm.ai/projects/vllm-omni/en/latest/getting_started/installation/npu/).
Mount the InferRSI checkout, a writable task checkout and protocol, plus a
persistent Hugging Face cache. Use container paths in the task configuration.
Provide agent authentication through the runner environment without storing
credentials in the image or task JSON.
The per-container seccomp and AppArmor options below allow Bubblewrap to create
its user and mount namespaces on the trusted A2 runner. Codex still applies its
workspace sandbox to agent commands.

```bash
: "${A2_DEVICE_IDS:?Set the reserved Ascend A2 device IDs}"
IFS=, read -r -a ids <<< "$A2_DEVICE_IDS"
devices=()
for id in "${ids[@]}"; do
  devices+=(--device "/dev/davinci$id")
done
docker run --rm --shm-size=64g "${devices[@]}" \
  --security-opt seccomp=unconfined \
  --security-opt apparmor=unconfined \
  -e CANHAZGPU_HOST_SOCKET=/run/canhazgpu/host.sock \
  --mount type=bind,src=/run/canhazgpu,dst=/run/canhazgpu \
  --device /dev/davinci_manager --device /dev/devmm_svm --device /dev/hisi_hdc \
  -v /usr/local/dcmi:/usr/local/dcmi:ro \
  -v /usr/local/bin/npu-smi:/usr/local/bin/npu-smi:ro \
  -v /usr/local/Ascend/driver/lib64:/usr/local/Ascend/driver/lib64:ro \
  -v /usr/local/Ascend/driver/version.info:/usr/local/Ascend/driver/version.info:ro \
  -v /etc/ascend_install.info:/etc/ascend_install.info:ro \
  --mount "type=bind,src=$PWD,dst=/workspace/inferrsi,readonly" \
  --mount "type=bind,src=$E2E_WORKSPACE,dst=/workspace/task" \
  --mount "type=volume,src=inferrsi-hf-cache,dst=/opt/hf-cache" \
  -e HF_HOME=/opt/hf-cache -e CODEX_API_KEY \
  -e INFERRSI_TEST_AGENT_TASK=/workspace/inferrsi/tests/e2e/task/qwen-image-21-turbo-agent.json \
  -e INFERRSI_E2E_PROJECT=/workspace/task/vllm-omni \
  -e INFERRSI_E2E_RUN_DIRECTORY=/workspace/task/run-output \
  -e INFERRSI_E2E_PREPARE_INTAKE -e INFERRSI_E2E_MODEL_REVISION \
  inferrsi-agent-e2e:a2 \
  python3 -m pytest -sv tests/e2e/test_agent_optimization.py
```

CI can execute the same command against a prebuilt image. The image uses the
mounted InferRSI source so each job tests its own checkout. Task model weights
are resolved at runtime and reused through the mounted cache.

## Buildkite Nightly

Set the pipeline's upload command to
`buildkite-agent pipeline upload .buildkite/pipeline.yml` and set
`NIGHTLY=1` for the scheduled or manually triggered build. Register a trusted
Linux A2 agent with Python 3 and PyYAML under queue `910B4_1`. The entry
pipeline expands the presets in `.buildkite/common/ci_mirror_hardwares.yml`
and uploads the Nightly steps. The `cpu` queue builds an ARM64 image from
`tests/e2e/Dockerfile`. Its runner needs native ARM64 or Docker ARM64 emulation.
The build step pushes an image tagged
with the Buildkite build ID. The test step waits for that push and pulls the
same tag through the Docker plugin and executes pytest directly. Configure
registry authentication on the agents. Set the image repository, workspace,
cache, model revision and device variables in the build environment so they
are available when the pipeline is uploaded. Device and mount paths must match
the assigned `910B4_1` test agent.

| Variable | Value |
| --- | --- |
| `INFERRSI_E2E_IMAGE_REPOSITORY` | Writable registry repository without a tag, such as `registry.example.com/inference/inferrsi-a2-e2e`. |
| `ASCEND_BASE_IMAGE` | Optional approved base image override. The Buildkite build defaults to `quay.io/ascend/vllm-omni:v0.34.0`. |
| `INFERRSI_E2E_WORKSPACE` | Persistent host directory for intake, campaign evidence, and optional Codex configuration. Use a fresh workspace for each new campaign. The build puts the vLLM-Omni checkout in the image. |
| `INFERRSI_E2E_HF_CACHE` | Persistent host directory for the Hugging Face cache. |
| `INFERRSI_E2E_MODEL_REVISION` | Approved model revision. |
| `INFERRSI_E2E_OMNI_COMMIT` | Optional full 40-character vLLM-Omni commit SHA. If unset, the build resolves the latest upstream `main`. The Dockerfile fetches and checks out the resolved SHA. |
| `A2_DEVICE_ID` | One reserved Ascend 910B4 device ID. |
| `CODEX_API_KEY` | Codex credential supplied by the runner when using the default provider. |
| `INFERRSI_CODEX_BASE_URL`, `INFERRSI_CODEX_MODEL` | API base URL and model ID for a custom Responses API provider. Set both to select the provider at runtime. |
| `INFERRSI_CODEX_API_KEY` or `YIBU_API_KEY` | Custom provider credential injected as a runner secret. The driver passes the variable name in the Codex configuration. |
| `INFERRSI_E2E_PR_FORK` | Optional fork, as `OWNER/vllm-omni`. When unset, the job exports a patch. |
| `GH_TOKEN`, `INFERRSI_PR_GIT_NAME`, `INFERRSI_PR_GIT_EMAIL` | Publishing credentials and Git identity. Inject the three values as runner Secrets. The identity supplies Author, Committer and DCO sign-off in the resulting commit. |

Run the job once with `INFERRSI_E2E_PREPARE_INTAKE=1` to generate the launch
brief. Review the output and record approval with `inferrsi task intake answer`
inside the image from that build, mounting the workspace at `/workspace/task` and using
`/workspace/task/run-output/intake.json` as the record. Run the job again with
`INFERRSI_E2E_OMNI_COMMIT` set to the SHA printed by the preparation build, the
same image inputs and workspace, and preparation mode unset. The
job uploads the accepted patch and the PR URL, if generated, as Buildkite
artifacts. Baseline changes require preparation and approval for the new campaign.

### Daily registry cleanup

Create a daily Buildkite schedule with `CLEAN=1` and the same
`INFERRSI_E2E_IMAGE_REPOSITORY` as the image build. With `CLEAN=1`, the entry
pipeline uploads only `clean.yml`, even if `NIGHTLY=1` is also set. The cleanup job runs on the
`cpu` queue. Install Python 3 and `regctl` on that runner and configure registry
credentials with tag deletion access. The job deletes tagged Qwen E2E images
older than 48 hours by their build labels. Existing images without the build
labels and other tags are retained. Storage reclamation follows the registry's
garbage collection policy.

To preview without deleting, set `INFERRSI_E2E_IMAGE_REPOSITORY` and run:

```bash
python3 .buildkite/cleanup-qwen-agent-images.py
```
