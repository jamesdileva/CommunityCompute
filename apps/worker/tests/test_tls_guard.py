"""Sprint 41: worker TLS guard — plaintext HTTP refused off-loopback."""

import threading

import worker.main as main_mod
from worker.config import is_loopback_host, plaintext_http_refused
from worker.main import parse_args, run_worker


def test_loopback_hosts():
    for host in ("127.0.0.1", "127.0.0.2", "localhost", "::1"):
        assert is_loopback_host(host) is True
    for host in ("192.168.1.10", "10.0.0.5", "coord.example.com", "", None):
        assert is_loopback_host(host) is False


def test_plaintext_refusal_matrix():
    assert plaintext_http_refused("http://127.0.0.1:8000") is False
    assert plaintext_http_refused("http://192.168.1.10:8000") is True
    assert plaintext_http_refused("https://192.168.1.10:8443") is False
    assert plaintext_http_refused("http://192.168.1.10:8000",
                                  insecure=True) is False


def _stub_register(monkeypatch):
    calls: list = []
    monkeypatch.setattr(main_mod, "register_worker",
                        lambda *a, **k: calls.append(1) or {"id": "ok"})
    monkeypatch.setattr(main_mod, "_attempt_report_capabilities",
                        lambda *a, **k: None)
    return calls


def test_run_once_refuses_lan_plaintext(monkeypatch, tmp_path):
    calls = _stub_register(monkeypatch)
    args = parse_args(["--once", "--coordinator-url", "http://192.168.1.50:8000",
                       "--worker-id-file", str(tmp_path / "wid")])
    assert run_worker(args, threading.Event()) == 2
    assert calls == []  # never even attempted registration


def test_run_once_allows_lan_plaintext_with_insecure(monkeypatch, tmp_path):
    calls = _stub_register(monkeypatch)
    args = parse_args(["--once", "--coordinator-url", "http://192.168.1.50:8000",
                       "--insecure", "--worker-id-file", str(tmp_path / "wid")])
    assert run_worker(args, threading.Event()) == 0
    assert calls == [1]


def test_run_once_allows_https(monkeypatch, tmp_path):
    calls = _stub_register(monkeypatch)
    args = parse_args(["--once", "--coordinator-url",
                       "https://coord.example.com:8443",
                       "--worker-id-file", str(tmp_path / "wid")])
    assert run_worker(args, threading.Event()) == 0
    assert calls == [1]
