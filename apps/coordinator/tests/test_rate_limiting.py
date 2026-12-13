"""Sprint 42: rate limiting + abuse detection.

Pins the token buckets (unit level, injected clock), the HTTP 429 contract
(global/worker/customer buckets, Retry-After, error envelope), auth-failure
escalation to a temporary block, the disabled switch, the operator summary
(counts only), and the derived readiness blocker.
"""

from pathlib import Path

from app.config import get_settings
from app.services.rate_limit import RateLimiter, limiter
from app.services.readiness import build_readiness
from fastapi.testclient import TestClient
from settings_override import override_settings

REPO_ROOT = Path(__file__).resolve().parents[3]

WORKER_A = "aaaaaaaa-0000-0000-0000-000000000001"


def _auth(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


# ---- unit: buckets + escalation -------------------------------------------------


def test_token_bucket_drains_and_refills():
    bucket = RateLimiter()
    for _ in range(3):
        assert bucket.allow("k", 3, now=100.0)[0] is True
    allowed, retry = bucket.allow("k", 3, now=100.0)
    assert allowed is False
    assert 0 < retry <= 20.0  # one token per 20 s at 3/min
    assert bucket.allow("k", 3, now=115.0)[0] is False  # only 0.75 refilled
    assert bucket.allow("k", 3, now=121.0)[0] is True   # >= 1 token again


def test_zero_bucket_means_unlimited():
    bucket = RateLimiter()
    for _ in range(50):
        assert bucket.allow("k", 0, now=0.0)[0] is True


def test_auth_failure_escalation_and_expiry():
    bucket = RateLimiter()
    assert bucket.record_auth_failure("1.2.3.4", 3, 60, 120, now=0.0) is False
    assert bucket.record_auth_failure("1.2.3.4", 3, 60, 120, now=1.0) is False
    assert bucket.record_auth_failure("1.2.3.4", 3, 60, 120, now=2.0) is True
    assert bucket.auth_retry_after("1.2.3.4", now=3.0) == 119.0
    assert bucket.auth_retry_after("1.2.3.4", now=200.0) == 0.0  # expired


def test_auth_success_clears_failures_and_window_prunes():
    bucket = RateLimiter()
    bucket.record_auth_failure("1.2.3.4", 3, 60, 120, now=0.0)
    bucket.record_auth_success("1.2.3.4")
    assert bucket.record_auth_failure("1.2.3.4", 3, 60, 120, now=1.0) is False
    # Old failures outside the window don't count toward escalation.
    assert bucket.record_auth_failure("1.2.3.4", 3, 60, 120, now=1000.0) is False


def test_snapshot_exposes_counts_only():
    bucket = RateLimiter()
    bucket.allow("global:203.0.113.9", 5, now=0.0)
    bucket.record_auth_failure("203.0.113.9", 1, 60, 120, now=0.0)
    snap = bucket.snapshot(now=1.0)
    assert snap["tracked_buckets"] == 1
    assert snap["blocked_sources"] == 1
    assert "203.0.113" not in str(snap)


# ---- HTTP: buckets ---------------------------------------------------------------


def test_global_bucket_returns_429_with_retry_after(client: TestClient):
    with override_settings(RATE_LIMIT_GLOBAL_PER_MIN="5"):
        statuses = [client.get("/health").status_code for _ in range(7)]
        assert statuses[:5] == [200] * 5
        assert statuses[5] == 429
        last = client.get("/health")
        assert last.status_code == 429
        assert int(last.headers["Retry-After"]) >= 1
        assert last.json()["error"]["code"] == 429


def test_worker_bucket_limits_claims(client: TestClient):
    with override_settings(RATE_LIMIT_WORKER_PER_MIN="3",
                           RATE_LIMIT_GLOBAL_PER_MIN="100000"):
        assert client.post("/workers/register", json={
            "worker_id": WORKER_A, "worker_version": "t",
            "hostname": "PC-A"}).status_code == 200
        for _ in range(3):
            assert client.post(f"/work/{WORKER_A}/claim",
                                 json={}).status_code == 200
        assert client.post(f"/work/{WORKER_A}/claim",
                           json={}).status_code == 429


def test_customer_bucket_limits_api_calls(client: TestClient):
    with override_settings(RATE_LIMIT_CUSTOMER_PER_MIN="2",
                           RATE_LIMIT_GLOBAL_PER_MIN="100000"):
        minted = client.post("/api/v1/customers", json={"name": "Acme"})
        assert minted.status_code == 201
        key = minted.json()["api_key"]
        assert client.get("/api/v1/billing", headers=_auth(key)).status_code == 200
        assert client.get("/api/v1/billing", headers=_auth(key)).status_code == 200
        assert client.get("/api/v1/billing",
                          headers=_auth(key)).status_code == 429


def test_disabled_limiter_never_blocks(client: TestClient):
    with override_settings(RATE_LIMIT_ENABLED="false",
                           RATE_LIMIT_GLOBAL_PER_MIN="1"):
        for _ in range(10):
            assert client.get("/health").status_code == 200


# ---- HTTP: abuse escalation -------------------------------------------------------


def test_repeated_auth_failures_block_source(client: TestClient):
    with override_settings(AUTH_ENABLED="true",
                           RATE_LIMIT_AUTH_MAX_FAILURES="3",
                           RATE_LIMIT_AUTH_WINDOW_SECONDS="60",
                           RATE_LIMIT_AUTH_BLOCK_SECONDS="60",
                           RATE_LIMIT_GLOBAL_PER_MIN="100000",
                           RATE_LIMIT_WORKER_PER_MIN="100000"):
        bad = {"Authorization": "Bearer not-a-real-token"}
        for _ in range(3):
            resp = client.post(f"/work/{WORKER_A}/claim", json={}, headers=bad)
            assert resp.status_code == 401
        # Blocked now: even an unrelated healthy-origin route is refused.
        blocked = client.get("/health")
        assert blocked.status_code == 429
        assert int(blocked.headers["Retry-After"]) >= 1
        summary = limiter.snapshot()
        assert summary["blocked_sources"] == 1


def test_abuse_summary_endpoint_counts_only(client: TestClient):
    with override_settings(RATE_LIMIT_GLOBAL_PER_MIN="12345"):
        resp = client.get("/abuse/summary")
        assert resp.status_code == 200
        body = resp.json()
        assert body["enabled"] is True
        assert body["limits"]["global_per_min"] == 12345
        assert body["tracked_buckets"] >= 1
        assert "testclient" not in resp.text


def test_readiness_rate_limiting_derived():
    with override_settings(RATE_LIMIT_ENABLED="true"):
        body = build_readiness(version="t", settings=get_settings(),
                               route_paths=set())
        blocker = next(b for b in body["decision"]["public_blockers"]
                       if b["item"] == "rate_limiting")
        assert blocker["met"] is True
    with override_settings(RATE_LIMIT_ENABLED="false"):
        body = build_readiness(version="t", settings=get_settings(),
                               route_paths=set())
        blocker = next(b for b in body["decision"]["public_blockers"]
                       if b["item"] == "rate_limiting")
        assert blocker["met"] is False


def test_rate_limit_demo_verdict():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "rate_limit_demo", REPO_ROOT / "scripts" / "rate_limit_demo.py")
    assert spec and spec.loader
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    good = demo.summarize(worker_limited=True, auth_blocked=True)
    assert good["ok"] is True
    assert "exit condition met" in demo.render(good)
    assert demo.summarize(worker_limited=False, auth_blocked=True)["ok"] is False
    assert demo.summarize(worker_limited=True, auth_blocked=False)["ok"] is False
