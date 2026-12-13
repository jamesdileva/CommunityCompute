"""Sprint 41: TLS hardening — coordinator fail-closed guard + readiness.

Exit condition: the "No TLS" public-enrollment blocker is closed for the
serving path — non-loopback binds refuse plaintext HTTP at startup, TLS
config is derived into readiness instead of hardcoded, and the worker
refuses plaintext to non-loopback coordinators (worker tests separate).
"""

import importlib.util
from pathlib import Path

from app.config import get_settings, tls_configuration_error, tls_configured
from app.services.readiness import build_readiness
from settings_override import override_settings

REPO_ROOT = Path(__file__).resolve().parents[3]


def _certs(tmp_path: Path) -> dict:
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    cert.write_text("cert", encoding="utf-8")
    key.write_text("key", encoding="utf-8")
    return {
        "COORDINATOR_SSL_CERTFILE": str(cert),
        "COORDINATOR_SSL_KEYFILE": str(key),
    }


def test_loopback_http_allowed():
    with override_settings(COORDINATOR_HOST="127.0.0.1"):
        assert tls_configuration_error(get_settings()) is None
    with override_settings(COORDINATOR_HOST="localhost"):
        assert tls_configuration_error(get_settings()) is None


def test_nonloopback_requires_tls():
    with override_settings(COORDINATOR_HOST="0.0.0.0"):
        error = tls_configuration_error(get_settings())
        assert error and "refusing to serve plain HTTP" in error
    with override_settings(COORDINATOR_HOST="192.168.1.10"):
        assert tls_configuration_error(get_settings()) is not None


def test_allow_insecure_override_is_explicit():
    with override_settings(COORDINATOR_HOST="0.0.0.0",
                           ALLOW_INSECURE_HTTP="true"):
        assert tls_configuration_error(get_settings()) is None


def test_cert_key_must_be_paired_and_exist(tmp_path):
    with override_settings(COORDINATOR_HOST="0.0.0.0",
                           COORDINATOR_SSL_CERTFILE=str(tmp_path / "c.pem")):
        error = tls_configuration_error(get_settings())
        assert error and "set together" in error
    with override_settings(
            COORDINATOR_HOST="0.0.0.0",
            COORDINATOR_SSL_CERTFILE=str(tmp_path / "missing.pem"),
            COORDINATOR_SSL_KEYFILE=str(tmp_path / "missing.key")):
        error = tls_configuration_error(get_settings())
        assert error and "not found" in error
    with override_settings(COORDINATOR_HOST="0.0.0.0", **_certs(tmp_path)):
        settings = get_settings()
        assert tls_configuration_error(settings) is None
        assert tls_configured(settings) is True


def _tls_blocker() -> dict:
    body = build_readiness(version="t", settings=get_settings(), route_paths=set())
    return next(b for b in body["decision"]["public_blockers"]
                if b["item"] == "tls_enforced")


def test_readiness_tls_blocker_derived(tmp_path):
    with override_settings(COORDINATOR_HOST="127.0.0.1"):
        blocker = _tls_blocker()
        assert blocker["met"] is False
        assert "plain HTTP" in blocker["detail"]
    with override_settings(COORDINATOR_HOST="0.0.0.0", **_certs(tmp_path)):
        blocker = _tls_blocker()
        assert blocker["met"] is True
        assert "serve_coordinator" in blocker["detail"]


def _load_serve():
    spec = importlib.util.spec_from_file_location(
        "serve_coordinator", REPO_ROOT / "scripts" / "serve_coordinator.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_serve_launcher_ssl_kwargs_and_guard(tmp_path):
    serve = _load_serve()
    with override_settings(COORDINATOR_HOST="127.0.0.1"):
        assert serve.ssl_kwargs(get_settings()) == {}
    with override_settings(COORDINATOR_HOST="0.0.0.0", **_certs(tmp_path)):
        settings = get_settings()
        kwargs = serve.ssl_kwargs(settings)
        assert kwargs["ssl_certfile"].endswith("cert.pem")
        assert kwargs["ssl_keyfile"].endswith("key.pem")
        assert serve.guard_error(settings) is None
    with override_settings(COORDINATOR_HOST="0.0.0.0"):
        assert serve.guard_error(get_settings()) is not None


def _load_tls_demo():
    spec = importlib.util.spec_from_file_location(
        "tls_demo", REPO_ROOT / "scripts" / "tls_demo.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_tls_demo_verdict():
    demo = _load_tls_demo()
    good = demo.summarize(https_ok=True, worker_ok=True,
                          plaintext_failed=True, refusal_ok=True)
    assert good["ok"] is True
    assert "exit condition met" in demo.render(good)
    for kwargs in (
        {"https_ok": False, "worker_ok": True, "plaintext_failed": True, "refusal_ok": True},
        {"https_ok": True, "worker_ok": False, "plaintext_failed": True, "refusal_ok": True},
        {"https_ok": True, "worker_ok": True, "plaintext_failed": False, "refusal_ok": True},
        {"https_ok": True, "worker_ok": True, "plaintext_failed": True, "refusal_ok": False},
    ):
        assert demo.summarize(**kwargs)["ok"] is False
