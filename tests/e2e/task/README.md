# Agent optimization E2E

The test starts an InferRSI project session from the configured baseline.
A real agent diagnoses the baseline, submits candidates and requests
an independent final retest. Pytest requires a verified binding between the
selected candidate and the final result, and requires the frozen gates to pass.

Copy `qwen-image-21-turbo-agent.json` to a local task file and fill in the
approved campaign settings.

| Key | Value |
|---|---|
| `repository` | Editable target checkout, relative to the configuration or absolute. |
| `omni_bench` | Dataset identity, upstream pytest case names, metric directions and performance gate. The driver freezes these settings with the protocol. |
| `prompt` | Task-specific instructions sent to the optimization agent. |
| `platform` | Optional required Python platform, such as `linux`. |
| `session_start_args` | Approved argv following `inferrsi session start project`. Include intake, protocol, gates and budget options. The driver supplies the repository, run directory and measurement/quality commands. Use the metric key declared by the task and quality key `quality.passed`. |
| `agent_command` | Argv for a real agent that reads the prompt from stdin and runs in the editable checkout. |
| `agent_timeout_seconds` | Outer time limit for the agent process. |
| `model` | Hugging Face `repo_id` and optional `revision`. The test reuses or downloads one snapshot and supplies it as `INFERRSI_E2E_MODEL_SNAPSHOT`. |

## Qwen-Image 2.1 Turbo on one Ascend A3 card

The task uses the two NPU cases on [vLLM-Omni main](https://github.com/vllm-project/vllm-omni/blob/main/tests/dfx/perf/tests/test_qwen_image_21_turbo_vllm_omni.json)
for the [issue #192](https://github.com/JiusiServe/vllm-omni-project-manage/issues/192)
910C scenario. Both cases use the default Turbo weights, 1024?1024 output,
the native eight-step schedule and true CFG scale 1.0. Both enable eager
execution, step execution, VAE tiling and the upstream diffusion profiler.
The task selects both upstream cases through `omni_bench.upstream_cases`.
The driver freezes the original upstream tests and case definitions and
runs their `run_benchmark.py` directly. The upstream runner generates inputs,
starts and stops each server, and writes the raw Omni Bench JSON.

| Scenario | API | Slots | C1 / C8 measured requests | Warmups |
| --- | --- | ---: | ---: | ---: |
| Text-to-image (`random`) | `/v1/images/generations` | 8 | 20 / 160 | 8 per load |
| Single-image edit (`random-mm`, one 1024?1024 image) | `/v1/images/edits` | 4 | 20 / 160 | 8 per load |

Use a pinned vLLM-Omni checkout and a compatible A3 runtime. Start the baseline
and candidates on the same reserved card. Use the configured protocol
directory to retain frozen task settings. There is no external benchmark
dataset to stage. Keep the weights and the `gpt2` tokenizer available through
the Hugging Face cache. Fill in the approved intake, search and final
performance goals, budget and reference guard in `session_start_args`.

Each performance evaluation compares the measured mean end-to-end latency
and request throughput with the verified local baseline. Across the eight
scenario/load/metric combinations, at least one must improve and every
regression must stay within the configured 5% tolerance. The quality phase checks that the frozen pytest cases collect. The
measurement phase requires complete, successful requests at all four loads.
Image quality requires a separately approved evaluation.

```bash
INFERRSI_TEST_AGENT_TASK=tests/e2e/task/qwen-image-21-turbo-agent-local.json \
  python -m pytest tests/e2e/test_agent_optimization.py -v \
  --basetemp runs/qwen-image-21-turbo-agent-e2e
```

After the independent retest passes, the test writes
`delivery/vllm-omni-optimization.patch`. Apply it with
`git apply -p2 <patch>` from a clean engine checkout at the recorded baseline
revision. Include the hardware, runtime, all four loads and final evidence
in any upstream PR.

## Ascend A3 test container

Build the [E2E Dockerfile](../Dockerfile) from the repository root. The image
installs Codex, pytest and benchmark dependencies. Use `ASCEND_BASE_IMAGE` and `CODEX_VERSION` build args
when the approved task requires a different runtime.

```bash
docker build -t inferrsi-agent-e2e:a3 tests/e2e
```

If the runner's PyPI downloads time out, pass an approved mirror via
`--build-arg PIP_INDEX_URL=<mirror-url>`.

Run on an Ascend A3 host with a compatible driver and one reserved NPU.
Set `A3_DEVICE_IDS` to the reserved device ID. The device and driver
mounts follow the [vLLM-Omni NPU container guide](https://docs.vllm.ai/projects/vllm-omni/en/latest/getting_started/installation/npu/).
Mount the InferRSI checkout, a writable task checkout and protocol, plus a
persistent Hugging Face cache. Use container paths in the task configuration.
Provide agent authentication through the runner environment without storing
credentials in the image or task JSON.
The per-container seccomp option below permits the user namespaces used by
Codex's Bubblewrap sandbox on the runner. Keep the Codex sandbox enabled.

```bash
: "${A3_DEVICE_IDS:?Set the reserved Ascend A3 device IDs}"
IFS=, read -r -a ids <<< "$A3_DEVICE_IDS"
devices=()
for id in "${ids[@]}"; do
  devices+=(--device "/dev/davinci$id")
done
docker run --rm --shm-size=64g "${devices[@]}" \
  --security-opt seccomp=unconfined \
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
  -e INFERRSI_TEST_AGENT_TASK=/workspace/task/agent-run.json \
  inferrsi-agent-e2e:a3 \
  python3 -m pytest -v tests/e2e/test_agent_optimization.py \
  --basetemp /workspace/task/run-output
```

CI can execute the same command against a prebuilt image. The image uses the
mounted InferRSI source so each job tests its own checkout. Task model weights
are resolved at runtime and reused through the mounted cache.
