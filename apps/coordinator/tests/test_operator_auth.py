"""Sprint 43: operator-endpoint authentication (OPERATOR_TOKEN bearer).

Pins: unset = prototype dev mode (open, as before); set = operator routes
401 without/with-wrong token and 200 with it, across routers; public and
worker/customer surfaces unaffected; readiness derives the check.
"""

import importlib.util
from pathlib import Path

from app.config import get_settings
from app.services.readiness import build_readiness
from fastapi.testclient import TestClient
from settings_override import override_settings

REPO_ROOT = Path(__file__).resolve().parents[3]
TOKEN = "test-operator-secret"
WORKER_A = "aaaaaaaa-0000-0000-0000-000000000001"


def _op(token: str = TOKEN) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _customer_key() -> dict:
    return {"Authorization": "Bearer customer-key"}


def test_unset_token_keeps_prototype_open(client: TestClient):
    assert client.get("/network/summary").status_code == 200
    assert client.get("/billing/accounts").status_code == 200
    assert client.post("/beta/prune").status_code == 200


def test_operator_routes_require_token(client: TestClient):
    with override_settings(OPERATOR_TOKEN=TOKEN):
        assert client.get("/network/summary").status_code == 401
        assert client.get("/network/summary", headers=_op("wrong")).status_code == 401
        assert client.get("/network/summary", headers=_op()).status_code == 200
        body = client.get("/network/summary").json()
        assert body["error"]["code"] == 401


def test_enrollment_mint_and_customer_mint_gated(client: TestClient):
    with override_settings(OPERATOR_TOKEN=TOKEN):
        assert client.post("/auth/enrollment-tokens",
                           json={}).status_code == 401
        minted = client.post("/auth/enrollment-tokens", json={}, headers=_op())
        assert minted.status_code == 201
        assert minted.json()["token"]

        assert client.post("/api/v1/customers",
                           json={"name": "Acme"}).status_code == 401
        created = client.post("/api/v1/customers", json={"name": "Acme"},
                              headers=_op())
        assert created.status_code == 201
        assert created.json()["api_key"]


def test_pause_and_prune_gated(client: TestClient):
    with override_settings(OPERATOR_TOKEN=TOKEN):
        assert client.post("/workers/register", json={
            "worker_id": WORKER_A, "worker_version": "t",
            "hostname": "PC-A"}).status_code == 200  # worker surface open
        assert client.post(f"/workers/{WORKER_A}/pause").status_code == 401
        assert client.post(f"/workers/{WORKER_A}/pause",
                           headers=_op()).status_code == 200
        assert client.post("/beta/prune").status_code == 401
        assert client.post("/beta/prune", headers=_op()).status_code == 200


def test_public_surfaces_stay_open(client: TestClient):
    with override_settings(OPERATOR_TOKEN=TOKEN):
        assert client.get("/health").status_code == 200
        assert client.get("/workloads").status_code == 200
        assert client.get("/beta/readiness").status_code == 200


def test_customer_surface_uses_own_key_not_operator(client: TestClient):
    with override_settings(OPERATOR_TOKEN=TOKEN):
        created = client.post("/api/v1/customers", json={"name": "Acme"},
                              headers=_op())
        key = created.json()["api_key"]
        topup = client.post("/api/v1/billing/topup",
                            headers={"Authorization": f"Bearer {key}"},
                            json={"amount_cents": 500})
        assert topup.status_code == 201
        billing = client.get("/api/v1/billing",
                             headers={"Authorization": f"Bearer {key}"})
        assert billing.status_code == 200
        assert billing.json()["balance_cents"] == 500


def test_readiness_operator_auth_derived():
    with override_settings(OPERATOR_TOKEN=TOKEN):
        body = build_readiness(version="t", settings=get_settings(),
                               route_paths=set())
    item = next(c for c in body["checklist"] if c["item"] == "operator_auth")
    assert item["status"] == "present"
    with override_settings(OPERATOR_TOKEN=""):
        body = build_readiness(version="t", settings=get_settings(),
                               route_paths=set())
    item = next(c for c in body["checklist"] if c["item"] == "operator_auth")
    assert item["status"] == "partial"


def test_operator_auth_demo_verdict():
    spec = importlib.util.spec_from_file_location(
        "operator_auth_demo", REPO_ROOT / "scripts" / "operator_auth_demo.py")
    assert spec and spec.loader
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    good = demo.summarize(no_token_401=True, wrong_token_401=True,
                          correct_token_200=True, public_open=True)
    assert good["ok"] is True
    assert "exit condition met" in demo.render(good)
    assert demo.summarize(no_token_401=False, wrong_token_401=True,
                          correct_token_200=True, public_open=True)["ok"] is False
