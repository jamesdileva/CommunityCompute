"""Sprint 44 exit proof: real workload, network-isolated sandbox.

    coordinator (temp DB) -> worker --loop --sandbox
    -> kdf_batch job completes (real scrypt work, exact verification)
    -> canary probe job (probe_network) fails closed inside the sandbox

Exit code 0 only when both behaviours hold. Single-host proof: no second
machine is involved.

    python scripts/kdf_isolation_demo.py
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

DOCUMENTED_STEPS = [
    "worker runs with --sandbox (network guard + scrubbed child env)",
    "kdf_batch job completes with exact scrypt digests",
    "canary probe_network unit fails closed (outbound connect blocked)",
]


def summarize(*, kdf_completed: bool, probe_blocked: bool) -> dict:
    """Verdict for the exit condition from the two job outcomes."""
    return {
        "kdf_completed": kdf_completed,
        "probe_blocked": probe_blocked,
        "ok": kdf_completed and probe_blocked,
    }


def render(summary: dict) -> str:
    def mark(ok: bool) -> str:
        return "yes" if ok else "NO"

    return "\n".join([
        "kdf isolation proof (real workload, network-blocked sandbox)",
        f"  kdf job completed      : {mark(summary['kdf_completed'])}",
        f"  canary probe blocked   : {mark(summary['probe_blocked'])}",
        f"  exit condition met     : {mark(summary['ok'])}",
    ])


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _request(method: str, url: str, payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"{}")
        except ValueError:
            return exc.code, {}


def _wait_job(base: str, job_id: str, want: str, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, body = _request("GET", f"{base}/jobs/{job_id}")
        if status == 200 and body.get("status") == want:
            return True
        if status == 200 and body.get("status") in ("failed", "completed"):
            return body.get("status") == want
        time.sleep(0.5)
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sprint 44 kdf isolation proof")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--duration", type=float, default=120.0,
                        help="max seconds per job phase")
    parser.add_argument("--work-dir", default=None)
    parser.add_argument("--worker-exe", default=None)
    args = parser.parse_args(argv)
    port = args.port or _free_port()
    base = f"http://127.0.0.1:{port}"

    work_dir = Path(args.work_dir) if args.work_dir else Path(
        tempfile.mkdtemp(prefix="cc-kdf-"))
    work_dir.mkdir(parents=True, exist_ok=True)
    db = work_dir / "demo.db"
    print(f"coordinator: {base}")
    print(f"steps      : {' -> '.join(DOCUMENTED_STEPS)}")

    env = {**os.environ,
           "COORDINATOR_HOST": "127.0.0.1",
           "COORDINATOR_PORT": str(port),
           "DATABASE_URL": f"sqlite:///{db}"}
    for key in ("COORDINATOR_SSL_CERTFILE", "COORDINATOR_SSL_KEYFILE",
                "ALLOW_INSECURE_HTTP", "OPERATOR_TOKEN"):
        env.pop(key, None)
    coord_log = (work_dir / "coordinator.log").open("w", encoding="utf-8")
    coord = subprocess.Popen(
        [sys.executable, str(REPO_ROOT / "scripts" / "serve_coordinator.py")],
        cwd=str(REPO_ROOT), env=env, stdout=coord_log,
        stderr=subprocess.STDOUT, text=True)

    worker_cmd = ([args.worker_exe] if args.worker_exe else
                  [sys.executable,
                   str(REPO_ROOT / "apps" / "worker" / "worker" / "main.py")])
    worker_log_path = work_dir / "worker.log"
    worker_log = worker_log_path.open("w", encoding="utf-8")
    worker_env = {**os.environ,
                  "WORKER_ID_FILE": str(work_dir / ".worker_id")}
    worker = subprocess.Popen(
        worker_cmd + ["--coordinator-url", base, "--loop", "--interval", "0.5",
                      "--heartbeat-interval", "10", "--no-ws", "--sandbox",
                      "--worker-id-file", str(work_dir / ".worker_id"),
                      "--work-root", str(work_dir / "work")],
        cwd=str(REPO_ROOT), env=worker_env, stdout=worker_log,
        stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.time() + 30
        up = False
        while time.time() < deadline:
            status, _ = _request("GET", f"{base}/health")
            if status == 200:
                up = True
                break
            time.sleep(0.5)
        if not up:
            print("coordinator never came up", file=sys.stderr)
            return 1
        time.sleep(2.0)  # let the sandboxed worker register

        print("\n[1/3] kdf_batch job (real scrypt work, sandbox-only)")
        status, job = _request("POST", f"{base}/jobs", {
            "workload_type": "kdf_batch",
            "params": {"seed": "cc", "cost": 12},
            "total_units": 6, "chunk_size": 3,
        })
        if status != 201:
            print(f"submit failed: {status} {job}", file=sys.stderr)
            return 1
        kdf_completed = _wait_job(base, job["id"], "completed", args.duration)
        print(f"      completed: {kdf_completed}")

        print("[2/3] canary probe job (must fail closed in the sandbox)")
        status, probe_job = _request("POST", f"{base}/jobs", {
            "workload_type": "kdf_batch",
            "params": {"seed": "cc", "cost": 10, "probe_network": True},
            "total_units": 1, "chunk_size": 1,
        })
        if status != 201:
            print(f"submit failed: {status} {probe_job}", file=sys.stderr)
            return 1
        probe_blocked = _wait_job(base, probe_job["id"], "failed", args.duration)
        print(f"      blocked (job failed): {probe_blocked}")
    finally:
        worker.terminate()
        coord.terminate()
        for proc in (worker, coord):
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        worker_log.close()
        coord_log.close()

    summary = summarize(kdf_completed=kdf_completed,
                        probe_blocked=probe_blocked)
    print("\n[3/3] verify")
    print(render(summary))
    if not summary["ok"]:
        print("\nworker log tail:")
        print(worker_log_path.read_text(
            encoding="utf-8", errors="replace")[-2000:])
        return 1
    print("\nIsolation works: real work completes, egress is blocked.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
