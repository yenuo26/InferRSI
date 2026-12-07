"""Freeze the latest matching Buildkite performance artifacts."""

import hashlib
import json
import math
import os
import subprocess
from pathlib import Path, PurePosixPath
from urllib.parse import quote

import requests

API = "https://api.buildkite.com/v2"


def _get(client, url, **params):
    response = client.get(url, params=params, timeout=60)
    response.raise_for_status()
    return response


def freeze_latest(project: Path, destination: Path, config: dict, *, model_id: str):
    organization = quote(config["organization"], safe="")
    pipeline = quote(config["pipeline"], safe="")
    pipeline_url = f"{API}/organizations/{organization}/pipelines/{pipeline}"
    step = config["step"]
    loads = {int(load): count for load, count in config["loads"].items()}
    if not loads or any(load <= 0 or type(count) is not int or count <= 0
                        for load, count in loads.items()):
        raise ValueError("nightly_reference.loads requires positive concurrency and request counts")
    required_metric = config["required_metric"]
    token = os.environ.get("BUILDKITE_API_TOKEN")
    if not token:
        raise ValueError("Set BUILDKITE_API_TOKEN with Buildkite build and artifact read access")
    with requests.Session() as client:
        client.headers["Authorization"] = f"Bearer {token}"
        page = 1
        while True:
            response = _get(
                client, f"{pipeline_url}/builds", branch=config["branch"],
                per_page=100, page=page,
            )
            scheduled = [
                build for build in response.json() if build["source"] == config["build_source"]
                and build["message"].partition("\n")[0].strip() == config["build_message"]
                and build["finished_at"]
            ]
            if scheduled or "next" not in response.links:
                break
            page += 1
        if not scheduled:
            raise ValueError("No completed Buildkite build matches nightly_reference configuration")
        latest = max(scheduled, key=lambda build: build["number"])
        url = f"{pipeline_url}/builds/{latest['number']}"
        build = _get(client, url).json()
        jobs = [job for job in build["jobs"] if job.get("step_key") == step]
        job = max(jobs, key=lambda item: item.get("created_at") or "", default={})
        if job.get("state") != "passed":
            raise ValueError(
                f"Latest matching build has no passing {step} step: {build['web_url']}"
            )
        commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=project, text=True,
        ).strip()
        changes = subprocess.check_output(
            ["git", "status", "--porcelain", "--", *config["source_paths"]], cwd=project, text=True,
        )
        if commit != build["commit"] or changes:
            raise ValueError(
                f"Use a clean source checkout at {build['commit']} for {build['web_url']}"
            )
        artifact_url = f"{url}/jobs/{job['id']}/artifacts"
        artifacts = _get(client, artifact_url, per_page=100).json()
        destination.mkdir()
        retained = {}
        for artifact in artifacts:
            path = PurePosixPath(artifact["path"])
            if (path.parent.as_posix() != config["artifact_directory"] or path.suffix != ".json"
                    or artifact["state"] != "finished"):
                continue
            data = _get(client, f"{artifact_url}/{artifact['id']}/download").content
            if artifact.get("sha1sum") and hashlib.sha1(data).hexdigest() != artifact["sha1sum"]:
                raise ValueError(f"Buildkite artifact checksum mismatch: {path.name}")
            report = json.loads(data)
            concurrency = report.get("max_concurrency")
            if concurrency not in loads:
                continue
            prompts = loads[concurrency]
            metric = report.get(required_metric)
            if (report.get("model_id") != model_id or report.get("num_prompts") != prompts
                    or report.get("completed") != prompts or report.get("failed") != 0
                    or type(metric) not in (int, float) or not math.isfinite(metric) or metric <= 0
                    or concurrency in retained):
                raise ValueError(f"Invalid or ambiguous upstream performance report: {path.name}")
            (destination / f"c{concurrency}.json").write_bytes(data)
            retained[concurrency] = {
                "path": artifact["path"], "sha256": hashlib.sha256(data).hexdigest(),
            }
        if retained.keys() != loads.keys():
            raise ValueError(
                f"Latest matching build lacks configured performance reports: {build['web_url']}"
            )
        (destination / "origin.json").write_text(json.dumps({
            "build": build["number"], "url": build["web_url"], "commit": build["commit"],
            "finished_at": build["finished_at"], "job": job["id"], "step": step,
            "artifacts": retained, "loads": loads,
        }), encoding="utf-8")
