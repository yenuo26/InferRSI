"""Remove registry tags for Qwen E2E images older than two days."""

import argparse
import json
import os
import re
import subprocess
import time

BUILD_ID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--delete", action="store_true", help="Apply the cleanup; default previews")
    args = parser.parse_args()
    repository = os.environ.get("INFERRSI_E2E_IMAGE_REPOSITORY", "")
    if not repository or "@" in repository or ":" in repository.rsplit("/", 1)[-1]:
        parser.error("Set INFERRSI_E2E_IMAGE_REPOSITORY to a repository without a tag or digest")

    cutoff = int(time.time()) - 2 * 24 * 60 * 60
    tags = subprocess.check_output(["regctl", "tag", "ls", repository], text=True).splitlines()
    for tag in sorted(set(tags)):
        if not re.fullmatch(BUILD_ID, tag):
            continue
        image = f"{repository}:{tag}"
        config = json.loads(subprocess.check_output(
            ["regctl", "image", "inspect", "--platform", "linux/arm64",
             "--format", "raw-body", image],
            text=True,
        ))
        labels = config.get("config", {}).get("Labels") or {}
        timestamp = labels.get("org.inferrsi.qwen-e2e.built-at", "")
        if labels.get("org.inferrsi.qwen-e2e.build-id") != tag or not timestamp.isdecimal():
            continue
        if int(timestamp) >= cutoff:
            continue
        if args.delete:
            subprocess.run(["regctl", "tag", "delete", "--ignore-missing", image], check=True)
            print(f"Deleted {image}", flush=True)
        else:
            print(f"Would delete {image}", flush=True)


if __name__ == "__main__":
    main()
