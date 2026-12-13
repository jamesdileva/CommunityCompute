"""Sprint 38: marketplace — independent supply asks and prepaid demand.

Exit condition: *supply and demand operate independently* — contributors
publish asking prices, customers submit prepaid jobs, the scheduler only
matches workers whose ask fits the job price, and settlement pays the ask
while the network keeps the spread.
"""

import pytest
from fastapi.testclient import TestClient

WORKER_A = "aaaaaaaa-0000-0000-0000-000000000001"
WORKER_B = "bbbbbbbb-0000-0000-0000-000000000002"


def _auth(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


def _mint(client: TestClient, name: str = "Acme") -> dict:
    resp = client.post("/api/v1/customers", json={"name": name})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _funded(client: TestClient, name: str = "Acme", cents: int = 1000) -> dict:
    customer = _mint(client, name)
    resp = client.post("/api/v1/billing/topup", headers=_auth(customer["api_key"]),
                       json={"amount_cents": cents})
    assert resp.status_code == 201, resp.text
    return customer


def _register(client: TestClient, wid: str) -> None:
    assert client.post(
        "/workers/register",
        json={"worker_id": wid, "worker_version": "t", "hostname": "PC-A"},
    ).status_code == 200


def _offer(client: TestClient, wid: str, cents: int,
           workload: str = "hello_compute") -> dict:
    resp = client.put(f"/workers/{wid}/offers",
                      json={"workload_type": workload, "min_price_cents": cents})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _submit(client: TestClient, key: str, total: int = 1, chunk: int = 1,
            verify_sample: float = 0.0) -> dict:
    resp = client.post(
        "/api/v1/jobs", headers=_auth(key),
        json={"workload_type": "hello_compute", "params": {"op": "sum"},
              "total_units": total, "chunk_size": chunk,
              "verify_sample": verify_sample},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _claim(client: TestClient, wid: str) -> dict:
    return client.post(f"/work/{wid}/claim", json={}).json()


def _complete_claim(client: TestClient, wid: str, unit: dict) -> None:
    resp = client.post(
        f"/work/{unit['work_unit_id']}/result",
        json={"worker_id": wid, "status": "completed",
              "value": unit["range_end"], "metrics": {"execution_ms": 1.0}},
    )
    assert resp.status_code == 200, resp.text


def _earnings(client: TestClient, wid: str) -> dict:
    resp = client.get(f"/workers/{wid}/earnings")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _summary(client: TestClient) -> dict:
    resp = client.get("/marketplace/summary")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _network(client: TestClient) -> dict:
    return client.get("/billing/network").json()


def _supply(summary: dict, workload: str = "hello_compute") -> dict:
    return next(s for s in summary["supply"] if s["workload_type"] == workload)


# ---- supply: offers ----------------------------------------------------------


def test_offer_upsert_list_and_delete(client: TestClient):
    _register(client, WORKER_A)
    assert _offer(client, WORKER_A, 3)["min_price_cents"] == 3
    assert _offer(client, WORKER_A, 4)["min_price_cents"] == 4  # upsert, not duplicate

    offers = client.get(f"/workers/{WORKER_A}/offers").json()
    assert len(offers) == 1
    assert offers[0]["workload_type"] == "hello_compute"
    assert offers[0]["min_price_cents"] == 4

    removed = client.delete(f"/workers/{WORKER_A}/offers/hello_compute")
    assert removed.status_code == 200
    assert client.get(f"/workers/{WORKER_A}/offers").json() == []
    assert client.delete(f"/workers/{WORKER_A}/offers/hello_compute").status_code == 404


def test_offer_validation(client: TestClient):
    _register(client, WORKER_A)
    unknown = client.put(f"/workers/{WORKER_A}/offers",
                         json={"workload_type": "not_a_workload", "min_price_cents": 1})
    assert unknown.status_code == 422
    negative = client.put(f"/workers/{WORKER_A}/offers",
                          json={"workload_type": "hello_compute", "min_price_cents": -1})
    assert negative.status_code == 422
    too_high = client.put(f"/workers/{WORKER_A}/offers",
                          json={"workload_type": "hello_compute",
                                "min_price_cents": 100_001})
    assert too_high.status_code == 422
    missing = client.put(f"/workers/{WORKER_A}-nope/offers",
                         json={"workload_type": "hello_compute", "min_price_cents": 1})
    assert missing.status_code == 404


def test_inactive_offer_falls_back_to_default(client: TestClient):
    _register(client, WORKER_A)
    resp = client.put(f"/workers/{WORKER_A}/offers",
                      json={"workload_type": "hello_compute",
                            "min_price_cents": 100, "active": False})
    assert resp.status_code == 200
    summary = _summary(client)
    assert _supply(summary)["suppliers"] == 1  # default ask 4c, not the inactive 100c
    assert _supply(summary)["explicit_offers"] == 0


# ---- matching ----------------------------------------------------------------


def test_ask_above_price_blocks_claim_until_lowered(client: TestClient):
    customer = _funded(client)
    _submit(client, customer["api_key"])
    _register(client, WORKER_A)
    _offer(client, WORKER_A, 6)  # hello_compute list price is 5c

    assert _claim(client, WORKER_A) == {}  # no match, unit stays queued

    _offer(client, WORKER_A, 5)
    unit = _claim(client, WORKER_A)
    assert unit["work_unit_id"]


def test_default_ask_preserves_sprint37_split(client: TestClient):
    customer = _funded(client)
    _submit(client, customer["api_key"])
    _register(client, WORKER_A)  # no offer published
    unit = _claim(client, WORKER_A)
    _complete_claim(client, WORKER_A, unit)

    earnings = _earnings(client, WORKER_A)
    assert earnings["balance_cents"] == 4  # 5c - 20% network fee
    assert _network(client)["network_cents"] == 1


def test_settlement_pays_the_ask_and_network_keeps_spread(client: TestClient):
    customer = _funded(client)
    _submit(client, customer["api_key"])
    _register(client, WORKER_A)
    _offer(client, WORKER_A, 3)
    unit = _claim(client, WORKER_A)
    _complete_claim(client, WORKER_A, unit)

    assert _earnings(client, WORKER_A)["balance_cents"] == 3
    network = _network(client)
    assert network["charged_cents"] == 5
    assert network["contributor_cents"] == 3
    assert network["network_cents"] == 2
    assert network["unallocated_cents"] == 0


def test_accepted_ask_is_frozen_at_claim(client: TestClient):
    customer = _funded(client)
    _submit(client, customer["api_key"])
    _register(client, WORKER_A)
    _offer(client, WORKER_A, 2)
    unit = _claim(client, WORKER_A)

    _offer(client, WORKER_A, 5)  # edit after the lease started
    _complete_claim(client, WORKER_A, unit)

    assert _earnings(client, WORKER_A)["balance_cents"] == 2  # claim-time ask


def test_free_operator_pool_ignores_offers(client: TestClient):
    _register(client, WORKER_A)
    _offer(client, WORKER_A, 100)  # would be unaffordable for paid work
    resp = client.post("/jobs", json={"workload_type": "hello_compute",
                                      "total_units": 1, "chunk_size": 1})
    assert resp.status_code == 201, resp.text

    unit = _claim(client, WORKER_A)
    assert unit["work_unit_id"]
    _complete_claim(client, WORKER_A, unit)
    assert _earnings(client, WORKER_A)["balance_cents"] == 0  # free pool: unpaid


def test_duplicate_verification_not_gated_by_ask(client: TestClient):
    customer = _funded(client)
    _submit(client, customer["api_key"], verify_sample=1.0)
    _register(client, WORKER_A)
    _register(client, WORKER_B)
    _offer(client, WORKER_B, 100)  # far above the 5c price

    original = _claim(client, WORKER_A)
    _complete_claim(client, WORKER_A, original)  # spawns a duplicate check unit
    duplicate = _claim(client, WORKER_B)
    assert duplicate["work_unit_id"]
    _complete_claim(client, WORKER_B, duplicate)  # verification still possible


# ---- market views ------------------------------------------------------------


def test_summary_reports_two_sided_market_and_clearing(client: TestClient):
    empty = _summary(client)
    assert empty["two_sided"] is False
    assert empty["market_clears"] is False

    customer = _funded(client)
    _submit(client, customer["api_key"])
    _register(client, WORKER_A)
    _offer(client, WORKER_A, 100)

    summary = _summary(client)
    assert summary["two_sided"] is True
    assert summary["workers_online"] == 1
    assert _supply(summary)["suppliers"] == 0
    assert summary["market_clears"] is False
    assert summary["demand"]["jobs"] == 1
    assert summary["demand"]["paid_jobs"] == 1
    assert summary["demand"]["queued_paid_units"] == 1

    _offer(client, WORKER_A, 4)
    summary = _summary(client)
    assert _supply(summary)["suppliers"] == 1
    assert _supply(summary)["lowest_ask_cents"] == 4
    assert summary["market_clears"] is True


def test_customer_view_shows_prices_suppliers_and_own_balance(client: TestClient):
    alice = _funded(client, "Alice", 500)
    bob = _mint(client, "Bob")
    _register(client, WORKER_A)
    _offer(client, WORKER_A, 3)

    alice_view = client.get("/api/v1/marketplace", headers=_auth(alice["api_key"])).json()
    bob_view = client.get("/api/v1/marketplace", headers=_auth(bob["api_key"])).json()
    assert alice_view["balance_cents"] == 500
    assert bob_view["balance_cents"] == 0
    hello = next(w for w in alice_view["workloads"] if w["workload_type"] == "hello_compute")
    assert hello["price_cents_per_unit"] == 5
    assert hello["suppliers"] == 1
    assert hello["lowest_ask_cents"] == 3
    assert client.get("/api/v1/marketplace").status_code == 401


def test_marketplace_summary_reports_settlement(client: TestClient):
    customer = _funded(client)
    _submit(client, customer["api_key"])
    _register(client, WORKER_A)
    _offer(client, WORKER_A, 3)
    unit = _claim(client, WORKER_A)
    _complete_claim(client, WORKER_A, unit)

    settlement = _summary(client)["settlement"]
    assert settlement == {
        "charged_cents": 5,
        "contributor_cents": 3,
        "network_cents": 2,
        "unallocated_cents": 0,
    }


@pytest.mark.parametrize("ask,expected", [(0, 0), (4, 4), (5, 5)])
def test_ask_zero_and_full_price_are_valid(client: TestClient, ask, expected):
    customer = _funded(client)
    _submit(client, customer["api_key"])
    _register(client, WORKER_A)
    _offer(client, WORKER_A, ask)
    unit = _claim(client, WORKER_A)
    _complete_claim(client, WORKER_A, unit)
    assert _earnings(client, WORKER_A)["balance_cents"] == expected
