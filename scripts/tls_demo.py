"""Sprint 41 exit proof: TLS everywhere on the serving path, fail-closed.

    dev cert -> coordinator serves HTTPS (scripts/serve_coordinator.py)
    -> worker registers over HTTPS trusting the cert (--ca-bundle)
    -> plaintext HTTP to the TLS port fails
    -> non-loopback bind without TLS is refused at startup (exit 2)

Exit code 0 only when every assertion holds.

    python scripts/tls_demo.py [--port 8443]
"""

from __future__ import annotations

import argparse
import os
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

DOCUMENTED_STEPS = [
    "generate a dev cert (scripts/gen_dev_cert.py)",
    "coordinator serves HTTPS via scripts/serve_coordinator.py",
    "worker registers over HTTPS with --ca-bundle trust",
    "plaintext HTTP to the TLS port fails",
    "non-loopback bind without TLS is refused at startup",
]


def summarize(*, https_ok: bool, worker_ok: bool, plaintext_failed: bool,
              refusal_ok: bool) -> dict:
    """Verdict for the exit condition from the four live checks."""
    return {
        "https_ok": https_ok,
        "worker_ok": worker_ok,
        "plaintext_failed": plaintext_failed,
        "refusal_ok": refusal_ok,
        "ok": https_ok and worker_ok and plaintext_failed and refusal_ok,
    }


def render(summary: dict) -> str:
    def mark(ok: bool) -> str:
        return "yes" if ok else "NO"

    return "\n".join([
        "tls proof (fail-closed serving)",
        f"  https health ok      : {mark(summary['https_ok'])}",
        f"  worker over https    : {mark(summary['worker_ok'])}",
        f"  plaintext rejected   : {mark(summary['plaintext_failed'])}",
        f"  non-loopback refused : {mark(summary['refusal_ok'])}",
        f"  exit condition met   : {mark(summary['ok'])}",
    ])


def _https_health_ok(url: str, cert: Path) -> bool:
    ctx = ssl.create_default_context(cafile=str(cert))
    try:
        with urllib.request.urlopen(url, timeout=5, context=ctx) as resp:
            return resp.status == 200
    except Exception:  # noqa: BLE001 - any failure is a failed check
        return False


def _plaintext_fails(url: str) -> bool:
    try:
        urllib.request.urlopen(url, timeout=5)
    except Exception:  # noqa: BLE001 - HTTPError/URLError/SSLError all count
        return True
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sprint 41 TLS proof")
    parser.add_argument("--port", type=int, default=8443)
    parser.add_argument("--work-dir", default=None)
    parser.add_argument("--worker-exe", default=None)
    args = parser.parse_args(argv)

    work_dir = Path(args.work_dir) if args.work_dir else Path(
        tempfile.mkdtemp(prefix="cc-tls-"))
    work_dir.mkdir(parents=True, exist_ok=True)
    cert_stem = work_dir / "dev-tls"
    base = f"https://127.0.0.1:{args.port}"
    print(f"work dir: {work_dir}")
    print(f"steps   : {' -> '.join(DOCUMENTED_STEPS)}")

    print("\n[1/5] generate dev cert")
    gen = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "gen_dev_cert.py"),
         "--out", str(cert_stem), "--host", "127.0.0.1"],
        capture_output=True, text=True, timeout=120, check=False)
    cert = Path(f"{cert_stem}.pem")
    key = Path(f"{cert_stem}.key")
    if gen.returncode != 0 or not cert.exists() or not key.exists():
        print(gen.stdout[-1000:], gen.stderr[-1000:], file=sys.stderr)
        print(render(summarize(https_ok=False, worker_ok=False,
                               plaintext_failed=False, refusal_ok=False)))
        return 1
    print(f"      cert {cert} + key ready")

    print(f"[2/5] coordinator over HTTPS on {base}")
    env = {**os.environ,
           "COORDINATOR_HOST": "127.0.0.1",
           "COORDINATOR_PORT": str(args.port),
           "COORDINATOR_SSL_CERTFILE": str(cert),
           "COORDINATOR_SSL_KEYFILE": str(key)}
    log_fh = (work_dir / "coordinator.log").open("w", encoding="utf-8")
    coord = subprocess.Popen(
        [sys.executable, str(REPO_ROOT / "scripts" / "serve_coordinator.py")],
        cwd=str(REPO_ROOT), env=env, stdout=log_fh, stderr=subprocess.STDOUT,
        text=True)
    https_ok = False
    try:
        deadline = time.time() + 30
        while time.time() < deadline and not https_ok:
            https_ok = _https_health_ok(f"{base}/health", cert)
            if not https_ok:
                time.sleep(0.5)
        print(f"      https health: {'ok' if https_ok else 'FAILED'}")

        print("[3/5] worker registers over HTTPS (--ca-bundle)")
        worker_cmd = ([args.worker_exe] if args.worker_exe else
                      [sys.executable,
                       str(REPO_ROOT / "apps" / "worker" / "worker" / "main.py")])
        worker = subprocess.run(
            worker_cmd + ["--once", "--coordinator-url", base,
                          "--ca-bundle", str(cert), "--no-capabilities",
                          "--worker-id-file", str(work_dir / ".worker_id")],
            cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=120,
            check=False)
        worker_ok = (worker.returncode == 0
                     and "registered" in worker.stdout)
        print(f"      worker exit {worker.returncode}: "
              f"{'ok' if worker_ok else 'FAILED'}")

        print("[4/5] plaintext HTTP to the TLS port must fail")
        plaintext_failed = _plaintext_fails(f"http://127.0.0.1:{args.port}/health")
        print(f"      plaintext rejected: {plaintext_failed}")
    finally:
        coord.terminate()
        try:
            coord.wait(timeout=10)
        except subprocess.TimeoutExpired:
            coord.kill()
        log_fh.close()

    print("[5/5] non-loopback bind without TLS must be refused")
    refusal_env = {k: v for k, v in env.items()
                   if k not in ("COORDINATOR_SSL_CERTFILE",
                                "COORDINATOR_SSL_KEYFILE")}
    refusal_env["COORDINATOR_HOST"] = "0.0.0.0"
    refusal = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "serve_coordinator.py")],
        cwd=str(REPO_ROOT), env=refusal_env, capture_output=True, text=True,
        timeout=30, check=False)
    refusal_ok = (refusal.returncode == 2
                  and "refusing to serve plain HTTP" in refusal.stderr)
    print(f"      serve exit {refusal.returncode}: "
          f"{'refused' if refusal_ok else 'FAILED'}")

    summary = summarize(https_ok=https_ok, worker_ok=worker_ok,
                        plaintext_failed=plaintext_failed,
                        refusal_ok=refusal_ok)
    print("\n" + render(summary))
    if not summary["ok"]:
        print("\ncoordinator log tail:")
        print((work_dir / "coordinator.log").read_text(
            encoding="utf-8", errors="replace")[-1500:])
        return 1
    print("\nTLS works: HTTPS serving, verified worker, plaintext refused.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
