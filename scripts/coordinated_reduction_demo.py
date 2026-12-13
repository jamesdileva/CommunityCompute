"""Sprint 39 exit proof: a W2 coordinated workload with measured overhead.

`distributed_linreg` shards one deterministic dataset across workers; each
worker returns exact integer sufficient statistics (O(1) payload), and the
coordinator barrier-reduces them into regression coefficients. This proof
measures the coordination cost end to end on a live coordinator:

    baseline:     the whole dataset as ONE unit, ONE worker process
    distributed:  the same dataset as N shard units, N worker processes

    assert: both runs complete with identical coefficients,
            speedup >= 1.25x, coordination overhead <= 60% of the
            distributed wall time (overhead = wall_fast - wall_slow / N).

Operator (free-pool) jobs are used so the proof is not bounded by the
prototype per-customer unit quotas; the paid path for this workload is
covered by coordinator tests. Exit code 0 only when every assertion holds.

    python scripts/coordinated_reduction_demo.py --coordinator-url http://127.0.0.1:8000
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

DOCUMENTED_STEPS = [
    "operator submits distributed_linreg jobs (free pool; paid path is test-covered)",
    "baseline: one worker computes the whole dataset as a single unit",
    "distributed: N workers compute one shard each (exact partials)",
    "coordinator barrier-reduces partials into identical coefficients",
    "overhead = distributed wall - baseline wall / N stays acceptable",
]

MIN_SPEEDUP = 1.25
MAX_OVERHEAD_PCT = 60.0


def _auth(token: str | None) -> dict:
    return {"Authorization": f"Bearer {token}"} if token else {}


def _request(method: str, url: str, payload: dict | None = None,
             token: str | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json", **_auth(token)}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read())


def _try_get(url: str, token: str | None = None) -> dict | None:
    try:
        return _request("GET", url, token=token)
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError):
        return None


def _final(job: dict | None) -> dict:
    if not job or job.get("status") != "completed":
        return {}
    return (job.get("aggregate") or {}).get("final") or {}


def summarize(baseline_job: dict | None, dist_job: dict | None,
              baseline_s: float, dist_s: float, shards: int) -> dict:
    """Verdict for the exit condition from the two job views + timings."""
    base_final, dist_final = _final(baseline_job), _final(dist_job)
    same = bool(base_final) and all(
        abs(float(base_final.get(k, 0)) - float(dist_final.get(k, 0))) < 1e-9
        for k in ("slope", "intercept")
    ) and base_final.get("n") == dist_final.get("n")
    speedup = baseline_s / dist_s if dist_s > 0 else 0.0
    ideal_s = baseline_s / shards if shards else baseline_s
    overhead_s = max(0.0, dist_s - ideal_s)
    overhead_pct = (overhead_s / dist_s * 100.0) if dist_s > 0 else 100.0
    return {
        "baseline_completed": bool(base_final),
        "distributed_completed": bool(dist_final),
        "same_result": same,
        "slope": dist_final.get("slope"),
        "intercept": dist_final.get("intercept"),
        "baseline_s": round(baseline_s, 3),
        "dist_s": round(dist_s, 3),
        "speedup": round(speedup, 2),
        "overhead_s": round(overhead_s, 3),
        "overhead_pct": round(overhead_pct, 1),
        "ok": (
            bool(base_final) and bool(dist_final) and same
            and speedup >= MIN_SPEEDUP and overhead_pct <= MAX_OVERHEAD_PCT
        ),
    }


def render(summary: dict, shards: int, total_points: int) -> str:
    def mark(ok: bool) -> str:
        return "yes" if ok else "NO"

    return "\n".join([
        "coordinated-reduction proof (W2, simulated money)",
        f"  dataset            : {total_points} points in {shards} shards",
        (
            f"  baseline (1 worker): {summary['baseline_s']}s "
            f"completed={mark(summary['baseline_completed'])}"
        ),
        (
            f"  distributed ({shards}): {summary['dist_s']}s "
            f"completed={mark(summary['distributed_completed'])}"
        ),
        (
            f"  identical result   : {mark(summary['same_result'])} "
            f"(slope={summary['slope']}, intercept={summary['intercept']})"
        ),
        f"  speedup            : {summary['speedup']}x (need >= {MIN_SPEEDUP})",
        (
            f"  coordination       : overhead {summary['overhead_s']}s "
            f"({summary['overhead_pct']}%, need <= {MAX_OVERHEAD_PCT}%)"
        ),
        f"  exit condition met : {mark(summary['ok'])}",
    ])


def _worker_cmd(worker_exe: str | None) -> list[str]:
    if worker_exe:
        return [worker_exe]
    return [sys.executable, str(REPO_ROOT / "apps" / "worker" / "worker" / "main.py")]


def _start_workers(base: str, count: int, work_dir: Path, tag: str,
                   worker_exe: str | None) -> list[subprocess.Popen]:
    procs: list[subprocess.Popen] = []
    for i in range(count):
        sub = work_dir / f"{tag}-{i}"
        sub.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "WORKER_ID_FILE": str(sub / ".worker_id")}
        log_fh = (sub / "worker.log").open("w", encoding="utf-8")
        procs.append(subprocess.Popen(
            _worker_cmd(worker_exe) + [
                "--coordinator-url", base, "--loop", "--interval", "0.5",
                "--heartbeat-interval", "30", "--no-ws",
                "--worker-id-file", str(sub / ".worker_id"),
                "--work-root", str(sub / "work"),
            ],
            env=env, stdout=log_fh, stderr=subprocess.STDOUT, text=True,
        ))
    return procs


def _stop(procs: list[subprocess.Popen]) -> None:
    for proc in procs:
        proc.terminate()
    for proc in procs:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def _run_phase(base: str, *, total: int, chunk: int, params: dict,
               workers: int, work_dir: Path, tag: str,
               worker_exe: str | None, duration: float,
               repeats: int = 2) -> tuple[dict | None, float]:
    """Launch workers, submit, and time until completion (best of repeats).

    Best-of-N walls are the standard microbenchmark methodology here: the
    coordinator's exact-verification recompute is serial CPU work shared by
    both arms, and single-shot walls on a shared desktop host vary too much
    to judge coordination overhead from one sample.
    """
    best_state, best_s = None, float("inf")
    for run in range(repeats):
        procs = _start_workers(base, workers, work_dir, f"{tag}{run}",
                               worker_exe)
        try:
            time.sleep(2.0)  # let workers register + report before clock
            job = _request("POST", f"{base}/jobs", {
                "workload_type": "distributed_linreg",
                "params": params,
                "total_units": total,
                "chunk_size": chunk,
            })
            started = time.perf_counter()
            deadline = started + duration
            state = None
            while time.perf_counter() < deadline:
                state = _try_get(f"{base}/jobs/{job['id']}")
                if state and state.get("status") == "completed":
                    break
                time.sleep(0.1)
            wall = time.perf_counter() - started
            if state and state.get("status") == "completed" and wall < best_s:
                best_state, best_s = state, wall
            elif best_state is None:
                best_state = state
                best_s = wall
        finally:
            _stop(procs)
            time.sleep(1.0)
    return best_state, best_s


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sprint 39 coordinated-reduction proof")
    parser.add_argument("--coordinator-url", default="http://127.0.0.1:8000")
    parser.add_argument("--shards", type=int, default=3)
    parser.add_argument("--points-per-shard", type=int, default=120_000)
    parser.add_argument("--rounds", type=int, default=16)
    parser.add_argument("--duration", type=float, default=180.0,
                        help="max seconds per phase")
    parser.add_argument("--worker-exe", default=None)
    parser.add_argument("--work-dir", default=None)
    args = parser.parse_args(argv)
    if args.shards < 2 or args.points_per_shard <= 0:
        print("ERROR: --shards must be >= 2 and --points-per-shard positive",
              file=sys.stderr)
        return 2

    base = args.coordinator_url.rstrip("/")
    total = args.shards * args.points_per_shard
    params = {"seed": 7, "rounds": args.rounds}
    work_dir = Path(args.work_dir) if args.work_dir else Path(
        tempfile.mkdtemp(prefix="cc-linreg-"))
    work_dir.mkdir(parents=True, exist_ok=True)

    print(f"coordinator: {base}")
    print(f"work dir   : {work_dir}")
    print(f"steps      : {' -> '.join(DOCUMENTED_STEPS)}")

    print(f"\n[1/4] baseline: {total} points, one unit, one worker")
    base_job, base_s = _run_phase(
        base, total=total, chunk=total, params=params, workers=1,
        work_dir=work_dir, tag="base", worker_exe=args.worker_exe,
        duration=args.duration)
    print(f"      wall {base_s:.2f}s status={(base_job or {}).get('status')}")

    print(f"\n[2/4] distributed: {total} points, {args.shards} shards/workers")
    dist_job, dist_s = _run_phase(
        base, total=total, chunk=args.points_per_shard, params=params,
        workers=args.shards, work_dir=work_dir, tag="dist",
        worker_exe=args.worker_exe, duration=args.duration)
    print(f"      wall {dist_s:.2f}s status={(dist_job or {}).get('status')}")

    summary = summarize(base_job, dist_job, base_s, dist_s, args.shards)
    print("\n[3/4] verify identical reduction + acceptable overhead")
    print(render(summary, args.shards, total))
    if not summary["ok"]:
        for log_path in sorted(work_dir.glob("*/worker.log")):
            print(f"\n{log_path} tail:")
            print(log_path.read_text(encoding="utf-8", errors="replace")[-1200:])
        return 1
    print("\nW2 works: same coefficients, distributed faster, overhead bounded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
