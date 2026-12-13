"""Sprint 43 exit proof: operator endpoints require OPERATOR_TOKEN.

Launches a throwaway coordinator (temp DB, OPERATOR_TOKEN set) and proves:

    operator route without token -> 401
    operator route, wrong token -> 401
    operator route, correct token -> 200
    public surface (/health) stays open without any token

Exit code 0 only when every assertion holds.

    python scripts/operator_auth_demo.py
"""

from __future__ import annotations

import argparse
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
TOKEN = "demo-operator-secret"

DOCUMENTED_STEPS = [
    "coordinator started with OPERATOR_TOKEN set",
    "operator route without a token -> 401",
    "operator route with a wrong token -> 401",
    "operator route with the correct token -> 200",
    "public /health stays open without a token",
]


def summarize(*, no_token_401: bool, wrong_token_401: bool,
              correct_token_200: bool, public_open: bool) -> dict:
    """Verdict for the exit condition from the four live checks."""
    return {
        "no_token_401": no_token_401,
        "wrong_token_401": wrong_token_401,
        "correct_token_200": correct_token_200,
        "public_open": public_open,
        "ok": (no_token_401 and wrong_token_401 and correct_token_200
               and public_open),
    }


def render(summary: dict) -> str:
    def mark(ok: bool) -> str:
        return "yes" if ok else "NO"

    return "\n".join([
        "operator-auth proof (OPERATOR_TOKEN bearer)",
        f"  no token -> 401      : {mark(summary['no_token_401'])}",
        f"  wrong token -> 401   : {mark(summary['wrong_token_401'])}",
        f"  correct token -> 200 : {mark(summary['correct_token_200'])}",
        f"  public /health open  : {mark(summary['public_open'])}",
        f"  exit condition met   : {mark(summary['ok'])}",
    ])


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _get(url: str, token: str | None = None) -> int:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except Exception:  # noqa: BLE001 - connection failures count as failed checks
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sprint 43 operator-auth proof")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--work-dir", default=None)
    args = parser.parse_args(argv)
    port = args.port or _free_port()
    base = f"http://127.0.0.1:{port}"

    work_dir = Path(args.work_dir) if args.work_dir else Path(
        tempfile.mkdtemp(prefix="cc-opauth-"))
    work_dir.mkdir(parents=True, exist_ok=True)
    db = work_dir / "demo.db"
    print(f"coordinator: {base}")
    print(f"steps      : {' -> '.join(DOCUMENTED_STEPS)}")

    env = {**os.environ,
           "COORDINATOR_HOST": "127.0.0.1",
           "COORDINATOR_PORT": str(port),
           "DATABASE_URL": f"sqlite:///{db}",
           "OPERATOR_TOKEN": TOKEN}
    for key in ("COORDINATOR_SSL_CERTFILE", "COORDINATOR_SSL_KEYFILE",
                "ALLOW_INSECURE_HTTP"):
        env.pop(key, None)
    log_fh = (work_dir / "coordinator.log").open("w", encoding="utf-8")
    coord = subprocess.Popen(
        [sys.executable, str(REPO_ROOT / "scripts" / "serve_coordinator.py")],
        cwd=str(REPO_ROOT), env=env, stdout=log_fh,
        stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.time() + 30
        up = False
        while time.time() < deadline:
            if _get(f"{base}/health") == 200:
                up = True
                break
            time.sleep(0.5)
        if not up:
            print("coordinator never came up", file=sys.stderr)
            print((work_dir / "coordinator.log").read_text(
                encoding="utf-8", errors="replace")[-1500:])
            return 1

        no_token = _get(f"{base}/network/summary")
        wrong = _get(f"{base}/network/summary", token="wrong-token")
        correct = _get(f"{base}/network/summary", token=TOKEN)
        public = _get(f"{base}/health")
        summary = summarize(
            no_token_401=no_token == 401,
            wrong_token_401=wrong == 401,
            correct_token_200=correct == 200,
            public_open=public == 200,
        )
        print(f"\n[check] no-token={no_token} wrong={wrong} "
              f"correct={correct} public={public}")
        print(render(summary))
        if not summary["ok"]:
            print("\ncoordinator log tail:")
            print((work_dir / "coordinator.log").read_text(
                encoding="utf-8", errors="replace")[-1500:])
            return 1
        print("\nOperator auth works: gated when set, public surface open.")
        return 0
    finally:
        coord.terminate()
        try:
            coord.wait(timeout=10)
        except subprocess.TimeoutExpired:
            coord.kill()
        log_fh.close()


if __name__ == "__main__":
    raise SystemExit(main())
