# Agent optimization E2E

The test starts an InferRSI project session from the configured baseline.
A real agent diagnoses the baseline, submits candidates and requests
an independent final retest. Pytest requires a verified binding between the
selected candidate and the final result, and requires the frozen gates to pass.

Copy `minicpmo-4-5-seed-tts-agent.json` to a local task file and fill in the
approved campaign settings.

| Key | Value |
|---|---|
| `repository` | Editable target checkout, relative to the configuration or absolute. |
| `benchmark` | `vllm-omni` for the official Omni Bench client, or a registered benchmark with snapshot measurement and validation. |
| `omni_bench` | Dataset path and ID, deployment and server arguments, client options, metric directions, performance gate, optional Prometheus counter, and quality fields and limits. The driver freezes these settings with the protocol. |
| `nightly_reference` | Optional Buildkite organization, pipeline, branch, build source and message, step key, artifact directory, checkout paths, concurrency-to-request-count map, and required report metric. The model ID comes from `model.repo_id`. |
| `prompt` | Task-specific instructions sent to the optimization agent. |
| `platform` | Optional required Python platform, such as `linux`. |
| `path_environment` | Optional task resource paths, resolved relative to the configuration and passed as environment variables. |
| `session_start_args` | Approved argv following `inferrsi session start project`. Include intake, protocol, gates and budget options. The driver supplies the repository, run directory and measurement/quality commands. Use the metric key declared by the task and quality key `quality.passed`. |
| `agent_command` | Argv for a real agent that reads the prompt from stdin and runs in the editable checkout. |
| `agent_timeout_seconds` | Outer time limit for the agent process. |
| `model` | Optional Hugging Face `repo_id` and `revision`. The test reuses or downloads one snapshot and supplies it as `INFERRSI_E2E_MODEL_SNAPSHOT`. |

## MiniCPM-o 4.5 on two Ascend A2 cards

The English Seed-TTS request shape follows [issue #192](https://github.com/JiusiServe/vllm-omni-project-manage/issues/192)
and the [upstream two-card performance case](https://github.com/vllm-project/vllm-omni/blob/main/tests/dfx/perf/tests/test_minicpmo_4_5_a3_2card.json).
Run both the original and optimized source on the same A2 allocation
with the same runtime, model weights, deployment and requests.
The test uses the two-card NPU deployment shipped by the engine checkout
and checks that the Thinker accepts speculative tokens at each load.
The A2 scenario has no Buildkite artifact or token dependency.

Materialize the English
split of `zhaochenyang20/seed-tts-eval` as regular files under the approved
protocol directory, with `en/meta.lst` and `en/prompt-wavs/`. The protocol
freezes the request text and reference audio. In the task JSON, fill in
`omni_bench.dataset_id` and the approved limits at
`omni_bench.quality.gates.wer.limit` and `omni_bench.quality.gates.sim.limit`.
Set `--quality-benchmark` to the same dataset ID and include the approved
intake, performance target, experiment budget and sequential
`--reference-guard` in `session_start_args`. Use a guard with an approved
age or round limit. The driver measures and commits the original snapshot before the agent starts.
Each performance evaluation runs one sweep. Candidate search and the final
independent retest use those same verified baseline receipts. Quality scoring
runs separately from performance measurement.

Omni Bench sends voice-cloning requests to `/v1/chat/completions`. Each
request uses a reference WAV and text, requests audio and text, and
enables the TTS template with thinking disabled.

| Concurrency | Requests | Purpose |
| --- | --- | --- |
| 1 | 32 English utterances | Low-concurrency performance |
| 64 | 1088 English utterances | High-concurrency performance and quality |

Each performance receipt compares the five issue #192 metrics against the
local baseline report at the same concurrency. It retains baseline, candidate and
signed percentage change for mean TTFT, mean audio RTF, mean time to first
audio packet (TTFP), request throughput and mean audio inter-chunk latency
(ICL). Across both loads, at least one of the ten comparisons must improve.
A metric can regress by up to 5%, inclusive, and count as unchanged for
acceptance. Set that tolerance in `omni_bench.performance_gate.max_regression_pct`.
The session uses `performance_gate.score`, with the local baseline at 1.0 and any
qualifying improvement scoring above 1.0. Each independent final measurement
must satisfy the configured gate.
The baseline and candidate quality passes each runs all 1088 utterances and scores WER with
Whisper and speaker similarity with WavLM on CPU. Use the boolean
`quality.passed` gate in intake to represent this combined contract and
record both candidate thresholds in the frozen protocol. Make scorer
weights available through the runner's Hugging Face cache. Record the A2 runner and runtime with the comparison.

```bash
INFERRSI_TEST_AGENT_TASK=tests/e2e/task/minicpmo-4-5-seed-tts-agent-local.json \
  python -m pytest tests/e2e/test_agent_optimization.py -v \
  --basetemp runs/minicpmo-agent-e2e
```

After the independent retest meets the frozen performance and quality gates,
the test writes `delivery/vllm-omni-optimization.patch`.
Apply the verified diff with `git apply -p2 <patch>` in a clean vLLM-Omni
checkout at the recorded original commit. Use that change for the upstream PR
and include the source revision, hardware and runtime, both loads,
quality results and the final candidate evidence. Track the upstream PR in
[InferRSI #1080](https://github.com/InferMatrixLab/InferRSI/issues/1080).

## Ascend A2 test container

Build the [E2E Dockerfile](../Dockerfile) from the repository root. The image
installs Codex, pytest, FFmpeg and Seed-TTS scoring dependencies. Use `ASCEND_BASE_IMAGE` and `CODEX_VERSION` build args
when the approved task requires a different runtime.

```bash
docker build -t inferrsi-agent-e2e:a2 tests/e2e
```

If the runner's PyPI downloads time out, pass an approved mirror via
`--build-arg PIP_INDEX_URL=<mirror-url>`.

Run on an Ascend A2 host with a compatible driver and a reserved NPU allocation.
Set `A2_DEVICE_IDS` to its comma-separated device IDs. The device and driver
mounts follow the [vLLM-Omni NPU container guide](https://docs.vllm.ai/projects/vllm-omni/en/latest/getting_started/installation/npu/).
Mount the InferRSI checkout, a writable task checkout and protocol, plus a
persistent Hugging Face cache. Use container paths in the task configuration.
Provide agent authentication through the runner environment without storing
credentials in the image or task JSON.
The per-container seccomp option below permits the user namespaces used by
Codex's Bubblewrap sandbox on `my_a2`. Keep the Codex sandbox enabled.

```bash
: "${A2_DEVICE_IDS:?Set the reserved Ascend A2 device IDs}"
IFS=, read -r -a ids <<< "$A2_DEVICE_IDS"
devices=()
for id in "${ids[@]}"; do
  devices+=(--device "/dev/davinci$id")
done
docker run --rm --shm-size=64g "${devices[@]}" \
  --security-opt seccomp=unconfined \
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
  inferrsi-agent-e2e:a2 \
  python3 -m pytest -v tests/e2e/test_agent_optimization.py \
  --basetemp /workspace/task/run-output
```

CI can execute the same command against a prebuilt image. The image uses the
mounted InferRSI source so each job tests its own checkout. Task model weights
are resolved at runtime and reused through the mounted cache.
