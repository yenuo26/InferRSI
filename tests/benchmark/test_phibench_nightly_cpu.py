"""Run one upstream Φ-Bench CPU task per Nightly matrix job."""

import json
import math
import os
import subprocess
import sys
from pathlib import Path

import pytest

from inferrsi.benchmark.external.phibench import get_task


def test_phibench_nightly_cpu_task(tmp_path):
    checkout = os.environ.get("INFERRSI_NIGHTLY_PHIBENCH_ROOT")
    task_id = os.environ.get("INFERRSI_NIGHTLY_PHIBENCH_TASK")
    if not checkout and not task_id:
        pytest.skip("enable through the Φ-Bench Nightly matrix")
    assert checkout and task_id, "provide both the Φ-Bench checkout and task ID"
    assert sys.platform == "linux", "the Φ-Bench Docker job requires Linux"
    root = Path(checkout).resolve()
    task = get_task(root, task_id)
    assert task.gpus == 0
    modes = ("noop", "oracle") if task.has_oracle else ("noop",)
    if not task.has_oracle:
        print(f"{task_id}: upstream provides no oracle; grading the baseline only")

    for mode in modes:
        completed = subprocess.run(
            [
                sys.executable, "-m", "inferrsi", "benchmarks", "external", "run",
                "--root", str(root), "--task", task_id, "--executor", "docker",
                "--mode", mode, "--output", str(tmp_path),
            ],
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 0, (completed.stdout, completed.stderr)
        mode_dir = tmp_path / mode
        result = json.loads((mode_dir / "result.json").read_text(encoding="utf-8"))
        assert result["status"] == "graded", result
        assert result["grade"]["exit_code"] == 0, result
        assert result["task"]["task"] == task_id
        assert result["task"]["gpus"] == 0
        assert result["mode"] == mode
        verifier_dir = Path(result["verifier_dir"]).resolve()
        artifacts_dir = Path(result["artifacts"]).resolve()
        assert verifier_dir.is_relative_to(mode_dir.resolve())
        assert artifacts_dir.is_relative_to(mode_dir.resolve())
        reward_file = verifier_dir / "reward.json"
        assert reward_file.resolve() == reward_file
        raw_reward = json.loads(reward_file.read_text(encoding="utf-8"))
        assert math.isfinite(result["score"]["reward"]), result
        assert raw_reward["reward"] == result["score"]["reward"]
        patch_file = artifacts_dir / "model.patch"
        assert patch_file.resolve() == patch_file
        assert result["model_patch_bytes"] == patch_file.stat().st_size
        if mode == "noop":
            assert result["model_patch_bytes"] == 0, result
        else:
            assert result["model_patch_bytes"] > 0, result
