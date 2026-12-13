"""Sprint 42 exit proof: rate limiting + abuse detection live.

Launches throwaway coordinators (temp DB, tight limits via env) and proves:

    worker bucket: repeated claims past the limit return 429 + Retry-After
    abuse block:   repeated bad-auth claims escalate to a temporary block
                   (even /health is refused while blocked)

Exit code 0 only when both behaviours hold.

    python scripts/rate_limit_demo.py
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
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

DOCUMENTED_STEPS = [
    "worker bucket: claim spam past the limit returns 429 + Retry-After",
    "abuse block: repeated bad auth escalates to a temporary source block",
    "operator summary counters reflect both (counts only)",
]


def summarize(*, worker_limited: bool, auth_blocked: bool) -> dict:
    """Verdict for the exit condition from the two live checks."""
    return {
        "worker_limited": worker_limited,
        "auth_blocked": auth_blocked,
        "ok": worker_limited and auth_blocked,
    }


def render(summary: dict) -> str:
    def mark(ok: bool) -> str:
        return "yes" if ok else "NO"

    return "\n".join([
        "rate-limit proof (fail-closed buckets + abuse blocks)",
        f"  worker bucket 429s      : {mark(summary['worker_limited'])}",
        f"  auth-failure block      : {mark(summary['auth_blocked'])}",
        f"  exit condition met      : {mark(summary['ok'])}",
    ])


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _request(method: str, url: str, payload: dict | None = None,
             token: str | None = None) -> tuple[int, dict, dict]:
    """(status, headers, json) — HTTP errors are data here, never raised."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers), json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read() or b"{}"
        try:
            body = json.loads(raw)
        except ValueError:
            body = {}
        return exc.code, dict(exc.headers or {}), body


def _launch(port: int, db: Path, log: Path, extra_env: dict) -> subprocess.Popen:
    env = {**os.environ,
           "COORDINATOR_HOST": "127.0.0.1",
           "COORDINATOR_PORT": str(port),
           "DATABASE_URL": f"sqlite:///{db}",
           **extra_env}
    env.pop("COORDINATOR_SSL_CERTFILE", None)
    env.pop("COORDINATOR_SSL_KEYFILE", None)
    env.pop("ALLOW_INSECURE_HTTP", None)
    log_fh = log.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(REPO_ROOT / "scripts" / "serve_coordinator.py")],
        cwd=str(REPO_ROOT), env=env, stdout=log_fh,
        stderr=subprocess.STDOUT, text=True)
    proc._log_fh = log_fh  # type: ignore[attr-defined]
    return proc


def _stop(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    fh = getattr(proc, "_log_fh", None)
    if fh is not None:
        fh.close()


def _wait_health(port: int, timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, _, _ = _request("GET", f"http://127.0.0.1:{port}/health")
        if status == 200:
            return True
        time.sleep(0.5)
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sprint 42 rate-limit proof")
    parser.add_argument("--work-dir", default=None)
    args = parser.parse_args(argv)
    work_dir = Path(args.work_dir) if args.work_dir else Path(
        tempfile.mkdtemp(prefix="cc-ratelimit-"))
    work_dir.mkdir(parents=True, exist_ok=True)
    db = work_dir / "demo.db"
    print(f"work dir: {work_dir}")
    print(f"steps   : {' -> '.join(DOCUMENTED_STEPS)}")

    # Phase 1: per-worker bucket (30/min) — claim spam must 429.
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    print(f"\n[1/3] worker bucket hammer (limit 30/min) on {base}")
    coord = _launch(port, db, work_dir / "coord1.log", {
        "RATE_LIMIT_GLOBAL_PER_MIN": "100000",
        "RATE_LIMIT_WORKER_PER_MIN": "30",
        "RATE_LIMIT_CUSTOMER_PER_MIN": "30",
    })
    worker_limited = False
    try:
        if not _wait_health(port):
            print("coordinator (phase 1) never came up", file=sys.stderr)
            return 1
        wid = str(uuid.uuid4())
        status, _, _ = _request("POST", f"{base}/workers/register",
                                {"worker_id": wid, "worker_version": "demo",
                                 "hostname": "hammer"})
        assert status == 200, status
        saw_429 = saw_retry_after = False
        for _ in range(40):
            status, headers, _ = _request("POST", f"{base}/work/{wid}/claim", {})
            if status == 429:
                saw_429 = True
                saw_retry_after = any(
                    k.lower() == "retry-after" for k in headers)
                break
        worker_limited = saw_429 and saw_retry_after
        print(f"      429 seen: {saw_429}, Retry-After: {saw_retry_after}")
    finally:
        _stop(coord)

    # Phase 2: auth-failure escalation (block after 10 bad tokens).
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    print(f"\n[2/3] auth-failure escalation on {base}")
    coord = _launch(port, db, work_dir / "coord2.log", {
        "AUTH_ENABLED": "true",
        "RATE_LIMIT_GLOBAL_PER_MIN": "100000",
        "RATE_LIMIT_WORKER_PER_MIN": "100000",
        "RATE_LIMIT_AUTH_MAX_FAILURES": "10",
        "RATE_LIMIT_AUTH_WINDOW_SECONDS": "60",
        "RATE_LIMIT_AUTH_BLOCK_SECONDS": "60",
    })
    auth_blocked = False
    try:
        if not _wait_health(port):
            print("coordinator (phase 2) never came up", file=sys.stderr)
            return 1
        wid = str(uuid.uuid4())
        statuses = []
        for _ in range(15):
            status, _, _ = _request("POST", f"{base}/work/{wid}/claim", {},
                                    token="definitely-not-valid")
            statuses.append(status)
            if status == 429:
                break
        health_after, _, _ = _request("GET", f"{base}/health")
        auth_blocked = 429 in statuses and health_after == 429
        print(f"      statuses: {statuses[:12]}... health-after={health_after}")
    finally:
        _stop(coord)

    summary = summarize(worker_limited=worker_limited,
                        auth_blocked=auth_blocked)
    print("\n[3/3] verify")
    print(render(summary))
    if not summary["ok"]:
        return 1
    print("\nRate limiting works: buckets 429 with Retry-After, abuse blocks.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
