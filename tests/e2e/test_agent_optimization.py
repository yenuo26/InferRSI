"""Run a real optimization agent against an approved project task."""

import hashlib
import json
import math
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[2]


def _model_environment(model, output_dir):
    if model is None:
        return {}
    from huggingface_hub import snapshot_download
    from huggingface_hub.errors import LocalEntryNotFoundError

    repo_id = model["repo_id"]
    revision = model.get("revision")
    try:
        weights = snapshot_download(repo_id, revision=revision, local_files_only=True)
    except LocalEntryNotFoundError:
        weights = snapshot_download(repo_id, revision=revision)
    snapshot = Path(weights).resolve(strict=True)
    (output_dir / "model-snapshot.json").write_text(
        json.dumps({"model": repo_id, "snapshot": snapshot.name}), encoding="utf-8"
    )
    return {"INFERRSI_E2E_MODEL_SNAPSHOT": str(snapshot)}


def test_agent_optimization(tmp_path):
    config_path = os.environ.get("INFERRSI_TEST_AGENT_TASK")
    if not config_path:
        pytest.skip("set INFERRSI_TEST_AGENT_TASK to an approved task JSON")
    config_path = Path(config_path).resolve(strict=True)
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if platform := config.get("platform"):
        assert sys.platform == platform, f"this task requires platform {platform}"
    project = (config_path.parent / config["repository"]).resolve(strict=True)
    benchmark_name = config["benchmark"]
    task_prompt = config["prompt"]
    assert isinstance(task_prompt, str) and task_prompt.strip()
    start_args = config["session_start_args"]
    agent_command = config["agent_command"]
    timeout = config["agent_timeout_seconds"]
    assert isinstance(start_args, list) and all(isinstance(arg, str) for arg in start_args)
    managed = {"--repo", "--directory", "--measure-command", "--quality-command"}
    assert not any(arg.split("=", 1)[0] in managed for arg in start_args)
    assert isinstance(agent_command, list) and agent_command
    assert all(isinstance(arg, str) and arg for arg in agent_command)
    assert type(timeout) in (int, float) and math.isfinite(timeout) and timeout > 0
    omni = benchmark_name == "vllm-omni"
    nightly_config = config.get("nightly_reference")
    if omni:
        omni_config = config["omni_bench"]
        loads = (nightly_config or omni_config)["loads"]
        assert omni_config["dataset_id"], "Set omni_bench.dataset_id to the approved dataset ID"
        tolerance = omni_config["performance_gate"]["max_regression_pct"]
        assert type(tolerance) in (float, int) and math.isfinite(tolerance) and tolerance >= 0
        assert omni_config["metrics"] and set(omni_config["metrics"].values()) <= {
            "minimize", "maximize",
        }
        assert str(omni_config["quality"]["concurrency"]) in loads
        assert all(
            type(gate["limit"]) in (int, float) and math.isfinite(gate["limit"])
            for gate in omni_config["quality"]["gates"].values()
        ), "Set the approved quality gate limits in omni_bench.quality.gates"
    baseline_prompt = "Run the baseline, diagnose the measured bottleneck,"
    if omni or nightly_config is not None:
        start_args = start_args.copy()
        protocol_index = start_args.index("--protocol") + 1
        protocol = (config_path.parent / start_args[protocol_index]).resolve(strict=True)
        staged = tmp_path / "protocol"
        shutil.copytree(protocol, staged)
        if omni:
            omni_config = {
                **omni_config, "loads": loads, "use_nightly_reference": nightly_config is not None,
            }
            documents = {"omni-bench.json": omni_config, "serve.json": omni_config["serve"]}
            for file, data in documents.items():
                (staged / file).write_text(json.dumps(data), encoding="utf-8")
        start_args[protocol_index] = str(staged)
    if nightly_config is not None:
        from nightly_reference import freeze_latest

        freeze_latest(project, staged / "nightly-reference", nightly_config,
                      model_id=config["model"]["repo_id"])
        baseline_prompt = (
            "Register the frozen upstream Nightly reference with the session baseline command. "
            "Use its reports and candidate measurements to diagnose the bottleneck,"
        )

    campaign = tmp_path / "campaign"
    export = tmp_path / "delivery"
    cli = [sys.executable, "-X", "utf8", "-m", "inferrsi"]
    pythonpath = [str(REPOSITORY / "src")]
    if inherited := os.environ.get("PYTHONPATH"):
        pythonpath.append(inherited)
    environment = {
        **{key: value for key, value in os.environ.items() if key != "BUILDKITE_API_TOKEN"},
        **{
            name: str((config_path.parent / path).resolve(strict=True))
            for name, path in config.get("path_environment", {}).items()
        },
        **_model_environment(config.get("model"), tmp_path),
        "PYTHONPATH": os.pathsep.join(pythonpath),
    }
    if omni:
        benchmark = [sys.executable, str(Path(__file__).with_name("omni_bench_trial.py"))]
        benchmark_options = ["--campaign", str(campaign)]
    else:
        benchmark = [*cli, "benchmarks", "run", benchmark_name]
        benchmark_options = []
    measure = shlex.join([
        *benchmark, "measure-snapshot", "{result}", "--snapshot", "{candidate}",
        "--protocol", "{protocol}", *benchmark_options,
        *(["--reference", "{baseline}"] if omni else []),
    ])
    quality = shlex.join([
        *benchmark, "validate-snapshot", "{result}", "--snapshot", "{candidate}",
        "--reference", "{baseline}", "--protocol", "{protocol}", *benchmark_options,
    ])
    subprocess.run(
        [
            *cli, "session", "start", "project", "--repo", str(project),
            "--directory", str(campaign), "--measure-command", measure,
            "--quality-command", quality, *start_args,
        ],
        cwd=config_path.parent,
        env=environment,
        check=True,
    )
    if omni and nightly_config is None:
        subprocess.run(
            [*cli, "session", "baseline", "--directory", str(campaign)],
            cwd=config_path.parent, env=environment, check=True,
        )
        baseline_prompt = "Use the committed local baseline to diagnose the measured bottleneck,"
    prompt = (
        f"{task_prompt.strip()}\n\n"
        f"Campaign directory: {campaign}\n"
        f"{baseline_prompt} and edit the project within "
        "the frozen source scope. Submit your own candidate with inferrsi session round "
        "and a hypothesis. Use recorded feedback to iterate within the approved budget. "
        "Finish with inferrsi session final for independent retesting. Keep the frozen "
        "protocol, request inputs and gates intact. Report evidence even if the goal is missed.\n"
    )
    (tmp_path / "agent-prompt.txt").write_text(prompt, encoding="utf-8")
    with (tmp_path / "agent.log").open("wb") as log:
        subprocess.run(
            agent_command, input=prompt.encode("utf-8"), cwd=project, env=environment,
            stdout=log, stderr=subprocess.STDOUT, timeout=timeout, check=True,
        )

    subprocess.run(
        [*cli, "export", "--input", str(campaign), "--output", str(export)],
        cwd=config_path.parent,
        env=environment,
        check=True,
    )
    report = json.loads((export / "campaign-result.json").read_text(encoding="utf-8"))
    selected = report["selected_candidate"]
    assert selected and selected.get("kind") == "candidate", report["acceptance"]
    assert report["final"] and report["final"]["binding"]["verified"], report["acceptance"]
    assert report["acceptance"]["delivery_accepted"], report["acceptance"]
    if omni:
        primary = next(
            metric for metric in report["metrics"]
            if metric["phase"] == "final" and metric["name"] == "performance_gate.score"
        )
        assert primary["comparability"]["comparable"] and primary["baseline"] == 1.0, primary
        assert primary["direction"] == "maximize" and primary["candidate"] > 1.0, primary
        assessment = next(
            check["observation"] for check in report["checks"]
            if check["phase"] == "final" and check["name"] == "frozen_assessment"
        )
        attempt = (campaign / report["final"]["assessment_ref"].removeprefix("source:")).parent
        receipts = {
            name: digest for name, digest in assessment["evidence_files"].items()
            if name.startswith("execution/measurement-") and name.endswith("-candidate/result.json")
        }
        assert receipts, "Final retest has no candidate measurement receipts"
        for name, digest in receipts.items():
            raw = (attempt / name).read_bytes()
            assert hashlib.sha256(raw).hexdigest() == digest
            gate = json.loads(raw)["performance_gate"]
            assert gate["max_regression_pct"] == tolerance and gate["passed"], gate
        assert report["baseline"]["verified"] and selected["verified"]
        pr_source = tmp_path / "upstream-pr"
        pr_source.mkdir()
        for name, entry in (("baseline", report["baseline"]), ("candidate", selected)):
            snapshot = (campaign / entry["path"]).resolve(strict=True)
            assert snapshot.is_relative_to(campaign.resolve())
            shutil.copytree(snapshot, pr_source / name)
        patch = subprocess.run(
            ["git", "-c", "core.quotePath=false", "diff", "--no-index", "--binary",
             "--no-ext-diff", "--no-textconv", "--", "baseline", "candidate"],
            cwd=pr_source, capture_output=True,
        )
        assert patch.returncode == 1 and patch.stdout, patch.stderr
        subprocess.run(
            ["git", "apply", "--check", "-p2", "-"], input=patch.stdout,
            cwd=pr_source / "baseline",
            env={**environment, "GIT_CEILING_DIRECTORIES": str(pr_source.resolve())},
            check=True,
        )
        (export / "vllm-omni-optimization.patch").write_bytes(patch.stdout)
