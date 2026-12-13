"""Sprint 39: distributed_linreg — the first W2 coordinated workload.

Exit condition: *at least one W2 workload demonstrates useful distributed
execution without unacceptable coordination overhead.* These tests pin the
exact-verification contract (partials re-derived coordinator-side), the
barrier reduction (aggregate only when every shard is complete), paid
settlement at the default share, and the O(1)-payload property. Timing /
overhead is measured live by scripts/coordinated_reduction_demo.py.
"""

import pytest
from app.services.workloads import KNOWN_WORKLOAD_TYPES, expected, output_hash
from app.services.workloads.distributed_linreg import (
    compute_range,
    normalize_params,
    partial_bytes,
    point,
    reduce_partials,
)
from fastapi.testclient import TestClient

WORKER_A = "aaaaaaaa-0000-0000-0000-000000000001"
PARAMS = {"seed": 5, "rounds": 2}


def _auth(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


def _register(client: TestClient, wid: str) -> None:
    assert client.post(
        "/workers/register",
        json={"worker_id": wid, "worker_version": "t", "hostname": "PC-A"},
    ).status_code == 200


# ---- reference math ----------------------------------------------------------


def test_partials_match_pointwise_sums():
    partial = compute_range(1, 10, PARAMS)
    manual = {"n": 0, "sx": 0, "sy": 0, "sxx": 0, "sxy": 0, "syy": 0}
    for i in range(1, 11):
        x, y = point(i, 5, 3, 7, 2)
        manual["n"] += 1
        manual["sx"] += x
        manual["sy"] += y
        manual["sxx"] += x * x
        manual["sxy"] += x * y
        manual["syy"] += y * y
    assert partial == manual
    # Data-generating line is y = 3x + 7 + noise in [-10, 10].
    assert abs(partial["sy"] - (3 * partial["sx"] + 7 * partial["n"])) <= 10 * partial["n"]


def test_params_validation_and_defaults():
    assert normalize_params(None) == (1, 3, 7, 1)
    assert normalize_params({"seed": 9, "true_slope": -2}) == (9, -2, 7, 1)
    for bad in ({"seed": "x"}, {"rounds": 0}, {"rounds": 65},
                {"true_slope": True}, {"true_intercept": 1.5}):
        with pytest.raises(ValueError):
            normalize_params(bad)


def test_seed_changes_the_dataset():
    assert compute_range(1, 50, {"seed": 1}) != compute_range(1, 50, {"seed": 2})


def test_partial_payload_is_constant_size():
    small = partial_bytes(compute_range(1, 10))
    large = partial_bytes(compute_range(1, 100_000))
    assert small < 200
    assert large < 300  # O(1): digits grow slowly, payload never holds the shard


def test_reduce_recovers_known_line_exactly():
    # Points (0,7),(1,10),(2,13),(3,16): perfect y = 3x + 7, split in two.
    def stats(pts):
        return {
            "n": len(pts),
            "sx": sum(x for x, _ in pts),
            "sy": sum(y for _, y in pts),
            "sxx": sum(x * x for x, _ in pts),
            "sxy": sum(x * y for x, y in pts),
            "syy": sum(y * y for _, y in pts),
        }

    final = reduce_partials([stats([(0, 7), (1, 10)]), stats([(2, 13), (3, 16)])])
    assert final["n"] == 4
    assert final["slope"] == 3.0
    assert final["intercept"] == 7.0
    assert final["sse"] == 0.0
    assert final["r2"] == 1.0


def test_reduce_of_shards_matches_whole_dataset():
    whole = reduce_partials([compute_range(1, 300, PARAMS)])
    sharded = reduce_partials(
        [compute_range(1, 100, PARAMS), compute_range(101, 200, PARAMS),
         compute_range(201, 300, PARAMS)]
    )
    # Sufficient statistics are additive: sharding changes nothing.
    assert sharded == whole
    assert abs(whole["slope"] - 3.0) < 0.1
    assert abs(whole["intercept"] - 7.0) < 2.0
    assert 0.99 < whole["r2"] <= 1.0


def test_registry_dispatch():
    assert "distributed_linreg" in KNOWN_WORKLOAD_TYPES
    value = expected("distributed_linreg", "sum", 1, 10, PARAMS)
    assert value == compute_range(1, 10, PARAMS)
    assert len(output_hash("distributed_linreg", "sum", value, PARAMS)) == 64


# ---- end-to-end over HTTP ----------------------------------------------------


def _submit_operator(client: TestClient, total: int = 30, chunk: int = 10) -> dict:
    resp = client.post("/jobs", json={
        "workload_type": "distributed_linreg", "params": PARAMS,
        "total_units": total, "chunk_size": chunk,
    })
    assert resp.status_code == 201, resp.text
    return resp.json()


def _claim_and_complete(client: TestClient, wid: str, corrupt: bool = False) -> dict:
    unit = client.post(f"/work/{wid}/claim", json={}).json()
    assert unit, "expected queued work"
    value = expected("distributed_linreg", "sum",
                     unit["range_start"], unit["range_end"], PARAMS)
    if corrupt:
        value = {**value, "sx": value["sx"] + 1}
    resp = client.post(f"/work/{unit['work_unit_id']}/result", json={
        "worker_id": wid, "status": "completed", "value": value,
        "metrics": {"execution_ms": 1.0},
    })
    return {**unit, "resp": resp}


def test_job_reduces_shards_to_coefficients(client: TestClient):
    job = _submit_operator(client)
    _register(client, WORKER_A)
    for _ in range(3):
        done = _claim_and_complete(client, WORKER_A)
        assert done["resp"].status_code == 200, done["resp"].text

    detail = client.get(f"/jobs/{job['id']}").json()
    assert detail["status"] == "completed"
    final = detail["aggregate"]["final"]
    assert final["n"] == 30
    assert abs(final["slope"] - 3.0) < 0.2
    assert abs(final["intercept"] - 7.0) < 3.0
    coordination = detail["aggregate"]["coordination"]
    assert coordination["units"] == 3
    assert coordination["avg_partial_bytes"] < 200


def test_no_final_before_barrier_completes(client: TestClient):
    job = _submit_operator(client)
    _register(client, WORKER_A)
    _claim_and_complete(client, WORKER_A)  # 1 of 3 shards done
    detail = client.get(f"/jobs/{job['id']}").json()
    assert detail["status"] == "running"
    assert "final" not in detail["aggregate"]


def test_corrupt_partial_is_rejected_exactly(client: TestClient):
    _submit_operator(client, total=10, chunk=10)
    _register(client, WORKER_A)
    done = _claim_and_complete(client, WORKER_A, corrupt=True)
    assert done["resp"].status_code == 422
    assert done["resp"].json()["error"]["message"]["failure_kind"] == "value_mismatch"


def test_paid_settlement_at_default_share(client: TestClient):
    customer = client.post("/api/v1/customers", json={"name": "Reg"}).json()
    key = customer["api_key"]
    topup = client.post("/api/v1/billing/topup", headers=_auth(key),
                        json={"amount_cents": 1000})
    assert topup.status_code == 201, topup.text
    job = client.post("/api/v1/jobs", headers=_auth(key), json={
        "workload_type": "distributed_linreg", "params": PARAMS,
        "total_units": 20, "chunk_size": 10,
    })
    assert job.status_code == 201, job.text  # 2 units x 15c = 30c charged upfront

    _register(client, WORKER_A)
    for _ in range(2):
        _claim_and_complete(client, WORKER_A)

    earnings = client.get(f"/workers/{WORKER_A}/earnings").json()
    # Default ask for a 15c unit at 20% fee = 12c contributor / 3c network.
    assert earnings["balance_cents"] == 24
    network = client.get("/billing/network").json()
    assert network["charged_cents"] == 30
    assert network["contributor_cents"] == 24
    assert network["network_cents"] == 6
    detail = client.get(f"/jobs/{job.json()['id']}").json()
    assert detail["aggregate"]["final"]["n"] == 20


def test_catalog_and_pricing_include_linreg(client: TestClient):
    catalog = {w["name"]: w for w in client.get("/workloads").json()}
    assert catalog["distributed_linreg"]["price_cents_per_unit"] == 15
    pricing = client.get("/billing/pricing").json()
    assert pricing["rate_card"]["distributed_linreg"] == 15


# ---- exit-proof verdict logic ---------------------------------------------------


def _load_demo():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[3] / "scripts" / "coordinated_reduction_demo.py"
    spec = importlib.util.spec_from_file_location("coordinated_reduction_demo", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _done_job(slope=3.0, intercept=7.0, n=300):
    return {"status": "completed",
            "aggregate": {"final": {"slope": slope, "intercept": intercept, "n": n}}}


def test_demo_verdict_accepts_fast_matching_runs():
    demo = _load_demo()
    verdict = demo.summarize(_done_job(), _done_job(), baseline_s=6.0,
                             dist_s=2.5, shards=3)
    assert verdict["same_result"] is True
    assert verdict["speedup"] == 2.4
    assert verdict["overhead_pct"] == 20.0  # 2.5 - 6/3 = 0.5s of 2.5s
    assert verdict["ok"] is True
    assert "exit condition met" in demo.render(verdict, 3, 300)


@pytest.mark.parametrize("base,dist,base_s,dist_s", [
    (_done_job(), _done_job(slope=2.0), 6.0, 2.0),       # divergent result
    (_done_job(), _done_job(), 6.0, 5.5),                # too slow: speedup < 1.25
    (_done_job(), _done_job(), 3.0, 2.9),                # overhead dominates
    (None, _done_job(), 6.0, 2.0),                       # baseline never finished
    (_done_job(), {"status": "running"}, 6.0, 2.0),      # barrier never lifted
])
def test_demo_verdict_rejects_bad_runs(base, dist, base_s, dist_s):
    demo = _load_demo()
    verdict = demo.summarize(base, dist, baseline_s=base_s, dist_s=dist_s, shards=3)
    assert verdict["ok"] is False
