"""Start an Omni server from a Harness snapshot and record its source."""

import json
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

SERVER = """
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

snapshot, receipt, *args = sys.argv[1:]
snapshot = Path(snapshot).resolve()
spec = importlib.util.find_spec("vllm_omni")
if not spec or not spec.origin:
    raise RuntimeError("vllm_omni is not importable")
source = Path(spec.origin).resolve()
if not source.is_relative_to(snapshot):
    raise RuntimeError("vllm_omni did not resolve to the requested snapshot")
Path(receipt).write_text(json.dumps({
    "snapshot": str(snapshot),
    "module": source.relative_to(snapshot).as_posix(),
    "module_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
}))
from vllm_omni.entrypoints.cli.main import main
sys.argv = ["vllm", *args]
main()
"""


@contextmanager
def snapshot_service(snapshot: Path, output: Path, protocol: Path, *, args=()):
    snapshot = snapshot.resolve(strict=True)
    config = json.loads((protocol / "serve.json").read_text(encoding="utf-8"))
    extra_args = config["serve_args"]
    if not isinstance(extra_args, list) or not all(isinstance(arg, str) for arg in extra_args):
        raise ValueError("serve_args must be a list of strings")
    forbidden = {"--host", "--port", "--model", "--task-type"}
    if any(arg.split("=", 1)[0] in forbidden for arg in extra_args):
        raise ValueError("serve_args must not override the model, task or endpoint")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    opener = build_opener(ProxyHandler({}))
    receipt = output / "service-source.json"
    argv = [
        sys.executable, "-c", SERVER, str(snapshot), str(receipt),
        "serve", os.environ["INFERRSI_E2E_MODEL_SNAPSHOT"], "--omni",
        "--host", "127.0.0.1", "--port", str(port), *extra_args, *args,
    ]
    environment = {
        **os.environ,
        "PYTHONPATH": str(snapshot),
        "PYTHONDONTWRITEBYTECODE": "1",
        "HF_HUB_OFFLINE": "1",
    }
    with (output / "service.log").open("wb") as log:
        process = subprocess.Popen(argv, cwd=snapshot, env=environment, stdout=log,
                                   stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + config["startup_timeout_seconds"]
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(f"Omni service exited before readiness; see {log.name}")
                try:
                    with opener.open(f"{url}/health", timeout=2) as response:
                        if response.status == 200 and receipt.is_file():
                            break
                except (URLError, TimeoutError):
                    pass
                time.sleep(1)
            else:
                raise TimeoutError(f"Omni service did not become ready; see {log.name}")
            yield url
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
