"""Expand hardware presets before sending the Nightly steps to Buildkite."""

import os
from pathlib import Path

import yaml

PIPELINE_DIR = Path(__file__).resolve().parent


def expand(steps, presets, approved_intake_build=None):
    for step in steps:
        hardware = step.pop("mirror_hardwares", None)
        if hardware is not None:
            preset = presets[hardware]
            conflicts = step.keys() & preset.keys()
            if conflicts:
                raise ValueError(f"Duplicate step settings for {hardware}: {sorted(conflicts)}")
            step.update(preset)
        if approved_intake_build and step.get("key") == "qwen-image-agent-a2":
            step["plugins"] = [
                {"artifacts#v1.11.0": {
                    "build": approved_intake_build,
                    "download": [{
                        "from": "buildkite-artifacts/approved-intake.json",
                        "to": "buildkite-input/approved-intake.json",
                    }],
                }},
                *step["plugins"],
            ]
            step["command"] = (
                "INFERRSI_E2E_APPROVED_INTAKE=buildkite-input/approved-intake.json "
                + step["command"]
            )
        if "steps" in step:
            expand(step["steps"], presets, approved_intake_build)


if __name__ == "__main__":
    pipeline = yaml.safe_load((PIPELINE_DIR / "test-nightly.yml").read_text(encoding="utf-8"))
    presets_path = PIPELINE_DIR / "common" / "ci_mirror_hardwares.yml"
    presets = yaml.safe_load(presets_path.read_text(encoding="utf-8"))
    approved_intake_build = os.environ.get("INFERRSI_E2E_APPROVED_INTAKE_BUILD")
    if os.environ.get("INFERRSI_E2E_PREPARE_INTAKE") == "1":
        approved_intake_build = None
    expand(pipeline["steps"], presets, approved_intake_build)
    print(yaml.safe_dump(pipeline, sort_keys=False, allow_unicode=True), end="")
