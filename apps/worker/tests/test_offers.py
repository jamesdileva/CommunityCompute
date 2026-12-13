"""Sprint 38: worker marketplace offers — parse, publish, fail-soft wiring."""

import threading

import httpx
import pytest
import worker.main as main_mod
from worker.credentials import Credential
from worker.main import parse_args, run_worker
from worker.offers import parse_offer, publish_offers

WORKER_ID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"


def test_parse_offer_ok():
    assert parse_offer("hello_compute=4") == ("hello_compute", 4)
    assert parse_offer(" image_generate = 25 ") == ("image_generate", 25)
    assert parse_offer("stats_range=0") == ("stats_range", 0)


@pytest.mark.parametrize("bad", ["hello_compute", "=4", "hello_compute=", 
                                   "hello_compute=abc", "hello_compute=-1",
                                   "hello_compute=100001", ""])
def test_parse_offer_rejects(bad):
    with pytest.raises(ValueError):
        parse_offer(bad)


def test_publish_offers_puts_each_ask(monkeypatch):
    calls = []

    def fake_put(url, json=None, timeout=None, verify=True, headers=None):
        calls.append((url, json, headers))
        request = httpx.Request("PUT", url)
        return httpx.Response(200, json={"worker_id": WORKER_ID, **json,
                                         "active": True, "updated_at": None},
                              request=request)

    monkeypatch.setattr(httpx, "put", fake_put)
    cred = Credential(worker_id=WORKER_ID, token="tok")
    results = publish_offers("http://coord", WORKER_ID,
                             [("hello_compute", 4), ("stats_range", 2)],
                             credential=cred)
    assert [r["min_price_cents"] for r in results] == [4, 2]
    assert calls[0][0] == f"http://coord/workers/{WORKER_ID}/offers"
    assert calls[0][1] == {"workload_type": "hello_compute", "min_price_cents": 4}
    assert calls[0][2] == {"Authorization": "Bearer tok"}


def test_attempt_publish_offers_never_fatal(monkeypatch):
    def boom(*a, **k):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(main_mod, "publish_offers", boom)
    # HTTP failure and malformed specs are warnings only.
    main_mod._attempt_publish_offers("http://coord", WORKER_ID,
                                     ["hello_compute=4"], 1.0)
    main_mod._attempt_publish_offers("http://coord", WORKER_ID, ["nonsense"], 1.0)
    main_mod._attempt_publish_offers("http://coord", WORKER_ID, None, 1.0)


def test_run_once_publishes_offers_after_registration(monkeypatch, tmp_path):
    published = []
    monkeypatch.setattr(main_mod, "register_worker",
                        lambda *a, **k: {"id": "ok", "status": "online"})
    monkeypatch.setattr(main_mod, "_attempt_report_capabilities", lambda *a, **k: None)
    monkeypatch.setattr(main_mod, "publish_offers",
                        lambda url, wid, offers, **k: published.append(offers) or
                        [{"workload_type": offers[0][0],
                          "min_price_cents": offers[0][1]}])
    args = parse_args(["--once", "--worker-id-file", str(tmp_path / "wid"),
                       "--offer", "hello_compute=3", "--offer", "bogus"])
    assert run_worker(args, threading.Event()) == 0
    assert published == [[("hello_compute", 3)]]  # bad spec skipped, good one sent


def test_offer_flag_defaults_empty():
    assert parse_args(["--once"]).offer == []
    assert parse_args(["--offer", "a=1", "--offer", "b=2"]).offer == ["a=1", "b=2"]
