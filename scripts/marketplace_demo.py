"""Sprint 38 exit proof: supply and demand operate independently.

Runs against a live coordinator with a real worker:

    contributor publishes an asking price -> customer tops up + submits a
    prepaid job -> an overpriced ask is skipped by the scheduler -> the
    worker at/below the job price executes -> settlement pays the accepted
    ask and the network keeps the spread; the marketplace summary reports a
    two-sided, clearing market.

No real money moves (simulated provider only; docs/pricing.md). Exit code 0
only when every assertion holds.

    python scripts/marketplace_demo.py --coordinator-url http://127.0.0.1:8000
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
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

DOCUMENTED_STEPS = [
    "contributor publishes an asking price (worker --offer)",
    "customer tops up and submits a prepaid job at a frozen unit price",
    "scheduler skips asks above the job price",
    "a worker at/below the price executes; settlement pays the accepted ask",
    "marketplace summary reports supply, demand, and settlement",
]

HELLO_PRICE_CENTS = 5  # default rate card (docs/pricing.md)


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


def summarize(job: dict | None, billing: dict | None, earnings: dict | None,
              network: dict | None, summary: dict | None, *,
              topup_cents: int, units: int, ask_cents: int,
              skipped_overpriced: bool) -> dict:
    """Verdict for the exit condition from public API views."""
    charged = int((billing or {}).get("lifetime_charged_cents", 0))
    balance = int((billing or {}).get("balance_cents", 0))
    contributor = int((earnings or {}).get("balance_cents", 0))
    network_fee = int((network or {}).get("network_cents", 0))
    settlement = (summary or {}).get("settlement") or {}
    expected_charged = units * HELLO_PRICE_CENTS
    expected_contributor = units * ask_cents
    completed = bool(job) and job.get("status") == "completed"
    funded_ok = balance == topup_cents - charged == topup_cents - expected_charged
    settlement_ok = (
        int(settlement.get("charged_cents", -1)) == expected_charged
        and int(settlement.get("contributor_cents", -1)) == expected_contributor
        and int(settlement.get("network_cents", -1)) == expected_charged - expected_contributor
        and int(settlement.get("unallocated_cents", -1)) == 0
    )
    return {
        "job_completed": completed,
        "skipped_overpriced": skipped_overpriced,
        "two_sided": bool((summary or {}).get("two_sided")),
        "market_clears": bool((summary or {}).get("market_clears")),
        "charged_cents": charged,
        "contributor_cents": contributor,
        "network_cents": network_fee,
        "expected_contributor_cents": expected_contributor,
        "paid_at_ask": contributor == expected_contributor,
        "split_ok": contributor + network_fee == charged == expected_charged,
        "customer_balance_cents": balance,
        "funded_ok": funded_ok,
        "settlement_ok": settlement_ok,
        "ok": (
            completed and skipped_overpriced and funded_ok and settlement_ok
            and contributor + network_fee == charged
            and bool((summary or {}).get("two_sided"))
            and bool((summary or {}).get("market_clears"))
        ),
    }


def render(summary: dict, topup_cents: int) -> str:
    def mark(ok: bool) -> str:
        return "yes" if ok else "NO"

    return "\n".join([
        "marketplace proof (simulated money)",
        f"  overpriced ask skipped : {mark(summary['skipped_overpriced'])}",
        f"  job completed          : {mark(summary['job_completed'])}",
        f"  customer charged       : {summary['charged_cents']} cents (funded {topup_cents})",
        (
            f"  contributor paid at ask: {summary['contributor_cents']} cents "
            f"(expected {summary['expected_contributor_cents']}; {mark(summary['paid_at_ask'])})"
        ),
        f"  network spread         : {summary['network_cents']} cents",
        f"  split sums to charge   : {mark(summary['split_ok'])}",
        f"  settlement view matches: {mark(summary['settlement_ok'])}",
        (
            f"  customer balance       : {summary['customer_balance_cents']} cents "
            f"({mark(summary['funded_ok'])})"
        ),
        f"  two-sided / clears     : {mark(summary['two_sided'])} / {mark(summary['market_clears'])}",
        f"  exit condition met     : {mark(summary['ok'])}",
    ])


def _worker_cmd(worker_exe: str | None) -> list[str]:
    if worker_exe:
        return [worker_exe]
    return [sys.executable, str(REPO_ROOT / "apps" / "worker" / "worker" / "main.py")]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sprint 38 marketplace proof")
    parser.add_argument("--coordinator-url", default="http://127.0.0.1:8000")
    parser.add_argument("--customer-name", default="marketplace-demo")
    parser.add_argument("--topup-cents", type=int, default=100)
    parser.add_argument("--units", type=int, default=2)
    parser.add_argument("--ask-cents", type=int, default=3,
                        help="worker's published ask per unit (default list price is 5)")
    parser.add_argument("--high-ask-cents", type=int, default=100,
                        help="overpriced ask the scheduler must skip")
    parser.add_argument("--duration", type=float, default=60.0,
                        help="max seconds to observe completion")
    parser.add_argument("--worker-exe", default=None)
    parser.add_argument("--work-dir", default=None)
    args = parser.parse_args(argv)
    if args.units <= 0 or not (0 <= args.ask_cents <= HELLO_PRICE_CENTS):
        print("ERROR: --units must be positive and --ask-cents within 0..5",
              file=sys.stderr)
        return 2

    base = args.coordinator_url.rstrip("/")
    work_dir = Path(args.work_dir) if args.work_dir else Path(
        tempfile.mkdtemp(prefix="cc-market-")
    )
    work_dir.mkdir(parents=True, exist_ok=True)
    id_file = work_dir / ".worker_id"
    worker_log = work_dir / "worker.log"
    env = {**os.environ, "WORKER_ID_FILE": str(id_file)}

    print(f"coordinator: {base}")
    print(f"work dir   : {work_dir}")
    print(f"steps      : {' -> '.join(DOCUMENTED_STEPS)}")

    print("\n[1/6] operator mints a customer; customer tops up")
    customer = _request("POST", f"{base}/api/v1/customers",
                        {"name": args.customer_name})
    token = customer["api_key"]
    topup = _request("POST", f"{base}/api/v1/billing/topup",
                     {"amount_cents": args.topup_cents}, token=token)
    print(f"      balance {topup['balance_cents']} cents")

    print(f"[2/6] submit a {args.units}-unit prepaid job (5c/unit list price)")
    job = _request("POST", f"{base}/api/v1/jobs", {
        "workload_type": "hello_compute",
        "params": {"op": "sum"},
        "total_units": args.units,
        "chunk_size": 1,
    }, token=token)
    print(f"      job {job['id']} charged upfront")

    print(f"[3/6] overpriced contributor (ask {args.high_ask_cents}c) tries to claim")
    pricey_id = str(uuid.uuid4())
    _request("POST", f"{base}/workers/register",
             {"worker_id": pricey_id, "worker_version": "demo",
              "hostname": "overpriced"})
    _request("PUT", f"{base}/workers/{pricey_id}/offers",
             {"workload_type": "hello_compute",
              "min_price_cents": args.high_ask_cents})
    claim = _request("POST", f"{base}/work/{pricey_id}/claim", {})
    skipped = not claim
    print(f"      claim -> {claim or '(nothing: ask above price, skipped)'}")

    print(f"[4/6] real worker --loop --offer hello_compute={args.ask_cents}")
    with worker_log.open("w", encoding="utf-8") as log_fh:
        loop = subprocess.Popen(
            _worker_cmd(args.worker_exe) + [
                "--coordinator-url", base, "--loop", "--interval", "1",
                "--heartbeat-interval", "5", "--no-ws",
                "--worker-id-file", str(id_file),
                "--work-root", str(work_dir / "work"),
                "--offer", f"hello_compute={args.ask_cents}",
            ],
            env=env, stdout=log_fh, stderr=subprocess.STDOUT, text=True,
        )
        summary = summarize(None, None, None, None, None,
                            topup_cents=args.topup_cents, units=args.units,
                            ask_cents=args.ask_cents, skipped_overpriced=skipped)
        deadline = time.time() + args.duration
        try:
            while time.time() < deadline:
                state = _try_get(f"{base}/api/v1/jobs/{job['id']}", token=token)
                billing = _try_get(f"{base}/api/v1/billing", token=token)
                network = _try_get(f"{base}/billing/network")
                market = _try_get(f"{base}/marketplace/summary")
                worker_id = (
                    id_file.read_text(encoding="utf-8").strip()
                    if id_file.exists() else ""
                )
                earnings = (
                    _try_get(f"{base}/workers/{worker_id}/earnings")
                    if worker_id else None
                )
                summary = summarize(state, billing, earnings, network, market,
                                    topup_cents=args.topup_cents, units=args.units,
                                    ask_cents=args.ask_cents,
                                    skipped_overpriced=skipped)
                if summary["ok"]:
                    break
                time.sleep(1.0)
        finally:
            loop.terminate()
            try:
                loop.wait(timeout=10)
            except subprocess.TimeoutExpired:
                loop.kill()

    print("\n[5/6] verify settlement + market views")
    print(render(summary, args.topup_cents))
    if not summary["ok"]:
        print("\nworker log tail:")
        print(worker_log.read_text(encoding="utf-8", errors="replace")[-2000:])
        return 1
    print("\nmarketplace works: asks matched to prepaid demand, settled at the ask.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
