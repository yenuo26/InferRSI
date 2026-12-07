"""Run configured Omni Bench trials against a Harness source snapshot."""

import argparse
import hashlib
import json
import math
import operator
import os
import shutil
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from statistics import median
from urllib.request import ProxyHandler, build_opener

import yaml
from prometheus_client.parser import text_string_to_metric_families

from inferrsi.benchmark.omni_service import snapshot_service

COMPARATORS = {"at_most": operator.le, "at_least": operator.ge, "equal": operator.eq}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def finite_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def compare_metrics(current, baseline, directions):
    comparison = {}
    for key, direction in directions.items():
        before, after = baseline[key], current[key]
        if any(not finite_number(value) or value < 0 for value in (before, after)):
            raise ValueError(f"Missing or invalid comparison value for {key}")
        comparison[key] = {
            "baseline": before, "candidate": after,
            "change_pct": float((Decimal(str(after)) / Decimal(str(before)) - 1) * 100)
            if before else None,
            "direction": direction,
        }
    return comparison


def performance_gate(comparisons, max_regression_pct):
    gains = []
    regressions = []
    for load, metrics in comparisons.items():
        for metric, row in metrics.items():
            direction = 1 if row["direction"] == "maximize" else -1
            change = row["change_pct"]
            if change is not None:
                gain = change * direction
                gains.append(gain)
                if gain < -max_regression_pct:
                    regressions.append(f"{load}.{metric}")
            elif (row["candidate"] - row["baseline"]) * direction < 0:
                regressions.append(f"{load}.{metric}")
    best = max([0.0, *gains])
    return {
        "score": 1.0 if regressions else 1.0 + best / 100,
        "passed": not regressions and best > 0,
        "best_improvement_pct": best,
        "regressions": regressions,
        "max_regression_pct": max_regression_pct,
    }


def protocol_path(root, path):
    resolved = (root / path).resolve(strict=True)
    if not resolved.is_relative_to(root.resolve()):
        raise ValueError(f"Omni Bench input must stay inside its declared root: {path}")
    return resolved


def deployment(snapshot, output, deploy):
    source = protocol_path(snapshot, deploy["path"])
    config = yaml.safe_load(source.read_text(encoding="utf-8"))
    for name in deploy.get("companions", ()):
        companion = protocol_path(source.parent, name)
        shutil.copyfile(companion, output / companion.name)
    if updates := deploy.get("stage_updates"):
        stages = config["platforms"][deploy["platform"]]["stages"]
        by_id = {str(stage["stage_id"]): stage for stage in stages}
        for stage_id, fields in updates.items():
            for field, value in fields.items():
                target = by_id[stage_id]
                *parents, key = field.split(".")
                for parent in parents:
                    target = target[parent]
                target[key] = value
    destination = output / source.name
    destination.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return destination


def counter_value(url, counter):
    with build_opener(ProxyHandler({})).open(f"{url}/metrics", timeout=10) as response:
        metrics = response.read().decode()
    return sum(
        sample.value
        for family in text_string_to_metric_families(metrics)
        for sample in family.samples
        if sample.name == counter["name"] and counter["labels"].items() <= sample.labels.items()
    )


def run_benchmark(url, dataset, output, concurrency, prompts, config, *, score):
    raw = output / f"omni-bench-c{concurrency}.json"
    client = config["client"]
    quality = config["quality"]
    environment = {**os.environ, **quality.get("env" if score else "measurement_env", {})}
    counter = config.get("required_counter")
    before = counter_value(url, counter) if counter else None
    with raw.with_suffix(".log").open("wb") as log:
        subprocess.run([
            sys.executable, "-I", "-m", "vllm_omni.entrypoints.cli.main",
            "bench", "serve", "--omni", "--base-url", url,
            "--backend", client["backend"], "--endpoint", client["endpoint"],
            "--model", os.environ["INFERRSI_E2E_MODEL_SNAPSHOT"],
            "--dataset-name", client["dataset_name"], "--dataset-path", str(dataset),
            "--num-prompts", str(prompts), "--max-concurrency", str(concurrency),
            "--extra-body", json.dumps(client.get("extra_body", {})),
            "--percentile-metrics", ",".join(client["percentile_metrics"]),
            *client.get("args", []),
            "--save-result", "--result-dir", str(raw.parent), "--result-filename", raw.name,
        ], cwd=output, env=environment, stdout=log, stderr=subprocess.STDOUT, check=True)
    report = read_json(raw)
    if report["completed"] != prompts or report["failed"]:
        raise ValueError(f"Incomplete Omni Bench run; see {raw}")
    if counter:
        increase = counter_value(url, counter) - before
        raw.with_name(f"{raw.stem}-counter.json").write_text(
            json.dumps({**counter, "increase": increase}), encoding="utf-8",
        )
        if not finite_number(increase) or increase <= 0:
            raise ValueError(f"Required counter did not increase: {counter['name']}; see {raw}")
    return report


def assess_quality(report, gates, prompts):
    result = {"passed": True}
    for name, gate in gates.items():
        value = report[gate["metric"]]
        if report[gate["coverage"]] != prompts or not finite_number(value):
            raise ValueError(f"Quality metric {name} must cover all {prompts} requests")
        result[name] = value
        result["passed"] &= COMPARATORS[gate["comparator"]](value, gate["limit"])
    return result


def measured_reference(campaign, metrics):
    state = read_json(campaign / "state.json")
    reference = state["initial_reference"]
    record = next(attempt for attempt in state["attempts"]
                  if attempt["attempt_id"] == reference["attempt_id"])
    observation = protocol_path(campaign, reference["observation"])
    raw = observation.read_bytes()
    if hashlib.sha256(raw).hexdigest() != record["observation_sha256"]:
        raise ValueError("Local baseline observation changed")
    documents = []
    for name, digest in json.loads(raw)["assessment"]["evidence_files"].items():
        if name.startswith("execution/measurement-") and name.endswith("-baseline/result.json"):
            receipt = protocol_path(observation.parent, name).read_bytes()
            if hashlib.sha256(receipt).hexdigest() != digest:
                raise ValueError("Local baseline measurement changed")
            documents.append(json.loads(receipt)["metrics"])
    if not documents:
        raise ValueError("No committed local baseline measurements")
    return {
        load: {key: median(doc[load][key] for doc in documents) for key in metrics}
        for load in documents[0]
    }


def run_trial(snapshot, result, protocol, *, score, reference=None, campaign=None):
    config = read_json(protocol / "omni-bench.json")
    retained = protocol / "nightly-reference"
    origin = read_json(retained / "origin.json") if config["use_nightly_reference"] else None
    loads = {int(load): prompts for load, prompts in config["loads"].items()}
    metrics = config["metrics"]
    is_baseline = reference is not None and snapshot.resolve() == reference.resolve()
    baseline = None
    if origin is not None:
        baseline = {f"c{load}": read_json(retained / f"c{load}.json") for load in loads}
    elif not is_baseline:
        if campaign is None:
            raise ValueError("Candidate measurement requires its campaign's local baseline")
        baseline = measured_reference(campaign, metrics)
    document = {"dataset": config["dataset_id"]}
    if is_baseline and origin is not None:
        document.update(
            metrics={load: {key: report[key] for key in metrics}
                     for load, report in baseline.items()},
            quality={"passed": True, "basis": "upstream_request_coverage"},
            reference=origin,
            performance_gate={"score": 1.0},
        )
    else:
        dataset = protocol_path(protocol, config["dataset"])
        for path in config.get("dataset_required_files", ()):
            if not protocol_path(dataset, path).is_file():
                raise ValueError(f"Required dataset file is missing: {path}")
        quality_load = config["quality"]["concurrency"]
        gates = config["quality"]["gates"]
        if score and (not gates or any(not finite_number(gate["limit"])
                                      or gate["comparator"] not in COMPARATORS
                                      for gate in gates.values())):
            raise ValueError("Configure the approved Omni Bench quality gates")
        deploy = deployment(snapshot, result.parent, config["deploy"])
        trial_loads = ((quality_load, loads[quality_load]),) if score else loads.items()
        with snapshot_service(
            snapshot, result.parent, protocol, args=("--deploy-config", str(deploy)),
        ) as url:
            reports = {
                f"c{load}": run_benchmark(url, dataset, result.parent, load, prompts, config,
                                         score=score)
                for load, prompts in trial_loads
            }
        document["metrics"] = {
            load: {key: report[key] for key in metrics} for load, report in reports.items()
        }
        if baseline is not None:
            document["comparison"] = {
                load: compare_metrics(report, baseline[load], metrics)
                for load, report in reports.items()
            }
        if score:
            document["quality"] = assess_quality(reports[f"c{quality_load}"], gates,
                                                 loads[quality_load])
        elif baseline is not None:
            document["performance_gate"] = performance_gate(
                document["comparison"], config["performance_gate"]["max_regression_pct"],
            )
        else:
            for report in reports.values():
                compare_metrics(report, report, metrics)
            document["performance_gate"] = {"score": 1.0}
    result.write_text(json.dumps(document), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("measure-snapshot", "validate-snapshot"))
    parser.add_argument("result", type=Path)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--protocol", type=Path, required=True)
    parser.add_argument("--campaign", type=Path)
    args = parser.parse_args()
    run_trial(
        args.snapshot, args.result.resolve(), args.protocol,
        score=args.phase == "validate-snapshot", reference=args.reference, campaign=args.campaign,
    )
