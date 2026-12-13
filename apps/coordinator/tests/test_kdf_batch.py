"""Sprint 44: kdf_batch — first real workload, sandbox-only execution.

Pins the exact stdlib-scrypt contract (coordinator re-derives every digest),
param validation, HTTP completion + corruption rejection, paid settlement
at the 20c list price, and the derived readiness blocker.
"""

import hashlib

import pytest
from app.services.workloads import KNOWN_WORKLOAD_TYPES, expected, output_hash
from app.services.workloads.kdf_batch import (
    compute_range,
    normalize_params,
)
from fastapi.testclient import TestClient

WORKER_A = "aaaaaaaa-0000-0000-0000-000000000001"
PARAMS = {"seed": "cc", "cost": 10}


def _auth(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


def _register(client: TestClient, wid: str) -> None:
    assert client.post(
        "/workers/register",
        json={"worker_id": wid, "worker_version": "t", "hostname": "PC-A"},
    ).status_code == 200


# ---- reference math ----------------------------------------------------------


def test_digests_match_independent_scrypt():
    value = compute_range(1, 3, PARAMS)
    expected_digests = [
        hashlib.scrypt(f"cc:{i}".encode(), salt=b"communitycompute-kdf-v1",
                       n=1 << 10, r=8, p=1, dklen=32, maxmem=2**30).hex()
        for i in (1, 2, 3)
    ]
    assert value["digests"] == expected_digests
    assert value["count"] == 3
    assert value["cost"] == 10
    assert value["checksum"] == hashlib.sha256(
        "".join(expected_digests).encode()).hexdigest()


def test_params_validation():
    assert normalize_params(None) == ("cc", 12, False)
    assert normalize_params({"seed": 7, "cost": 14}) == ("7", 14, False)
    for bad in ({"cost": 9}, {"cost": 17}, {"cost": "x"}, {"cost": True},
                {"seed": 1.5}, {"probe_network": "yes"}):
        with pytest.raises(ValueError):
            normalize_params(bad)


def test_registry_dispatch():
    assert "kdf_batch" in KNOWN_WORKLOAD_TYPES
    value = expected("kdf_batch", "sum", 2, 4, PARAMS)
    assert value == compute_range(2, 4, PARAMS)
    assert len(output_hash("kdf_batch", "sum", value, PARAMS)) == 64


# ---- HTTP end-to-end -----------------------------------------------------------


def _submit_operator(client: TestClient, total: int = 6, chunk: int = 3) -> dict:
    resp = client.post("/jobs", json={
        "workload_type": "kdf_batch", "params": PARAMS,
        "total_units": total, "chunk_size": chunk,
    })
    assert resp.status_code == 201, resp.text
    return resp.json()


def _claim_and_complete(client: TestClient, wid: str, corrupt: bool = False) -> dict:
    unit = client.post(f"/work/{wid}/claim", json={}).json()
    assert unit, "expected queued work"
    value = expected("kdf_batch", "sum", unit["range_start"],
                     unit["range_end"], PARAMS)
    if corrupt:
        value = {**value, "digests": ["00" * 32] * len(value["digests"])}
    resp = client.post(f"/work/{unit['work_unit_id']}/result", json={
        "worker_id": wid, "status": "completed", "value": value,
        "metrics": {"execution_ms": 1.0},
    })
    return {**unit, "resp": resp}


def test_job_completes_with_exact_digests(client: TestClient):
    job = _submit_operator(client)
    _register(client, WORKER_A)
    for _ in range(2):
        done = _claim_and_complete(client, WORKER_A)
        assert done["resp"].status_code == 200, done["resp"].text
    detail = client.get(f"/jobs/{job['id']}").json()
    assert detail["status"] == "completed"


def test_corrupt_digest_rejected(client: TestClient):
    _submit_operator(client, total=3, chunk=3)
    _register(client, WORKER_A)
    done = _claim_and_complete(client, WORKER_A, corrupt=True)
    assert done["resp"].status_code == 422
    assert done["resp"].json()["error"]["message"]["failure_kind"] == "value_mismatch"


def test_paid_settlement_and_pricing(client: TestClient):
    customer = client.post("/api/v1/customers", json={"name": "Reg"}).json()
    key = customer["api_key"]
    topup = client.post("/api/v1/billing/topup", headers=_auth(key),
                        json={"amount_cents": 1000})
    assert topup.status_code == 201, topup.text
    job = client.post("/api/v1/jobs", headers=_auth(key), json={
        "workload_type": "kdf_batch", "params": PARAMS,
        "total_units": 6, "chunk_size": 3,
    })
    assert job.status_code == 201, job.text  # 2 units x 20c charged upfront

    _register(client, WORKER_A)
    for _ in range(2):
        _claim_and_complete(client, WORKER_A)

    earnings = client.get(f"/workers/{WORKER_A}/earnings").json()
    # Default ask for a 20c unit at 20% fee = 16c contributor / 4c network.
    assert earnings["balance_cents"] == 32
    network = client.get("/billing/network").json()
    assert network["charged_cents"] == 40
    assert network["contributor_cents"] == 32
    assert network["network_cents"] == 8
    catalog = {w["name"]: w for w in client.get("/workloads").json()}
    assert catalog["kdf_batch"]["price_cents_per_unit"] == 20


def test_readiness_real_workloads_met():
    from app.config import get_settings
    from app.services.readiness import build_readiness

    body = build_readiness(version="t", settings=get_settings(), route_paths=set())
    blocker = next(b for b in body["decision"]["public_blockers"]
                   if b["item"] == "real_workloads")
    assert blocker["met"] is True
    assert "kdf_batch" in blocker["detail"]


def test_kdf_demo_verdict():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[3] / "scripts" / "kdf_isolation_demo.py"
    spec = importlib.util.spec_from_file_location("kdf_isolation_demo", path)
    assert spec and spec.loader
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    good = demo.summarize(kdf_completed=True, probe_blocked=True)
    assert good["ok"] is True
    assert "exit condition met" in demo.render(good)
    assert demo.summarize(kdf_completed=False, probe_blocked=True)["ok"] is False
    assert demo.summarize(kdf_completed=True, probe_blocked=False)["ok"] is False
