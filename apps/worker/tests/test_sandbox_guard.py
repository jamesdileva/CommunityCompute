"""Sprint 44: sandbox network guard + child env scrub."""

import os
import socket

import pytest
from worker.sandbox import sandbox as sandbox_mod
from worker.sandbox.guard import BLOCKED_MESSAGE, install_network_block


def _restore(saved: dict) -> None:
    for name, original in saved.items():
        setattr(socket, name, original)


def test_guard_blocks_socket_and_dns():
    saved = {
        name: getattr(socket, name)
        for name in ("socket", "create_connection", "socketpair",
                     "getaddrinfo", "gethostbyname", "gethostbyname_ex",
                     "getnameinfo")
    }
    install_network_block()
    try:
        with pytest.raises(PermissionError, match="blocked by sandbox"):
            socket.socket()
        with pytest.raises(PermissionError, match="blocked by sandbox"):
            socket.create_connection(("127.0.0.1", 9), timeout=1)
        with pytest.raises(PermissionError, match="blocked by sandbox"):
            socket.getaddrinfo("example.com", 80)
        with pytest.raises(PermissionError, match="blocked by sandbox"):
            socket.gethostbyname("example.com")
    finally:
        _restore(saved)
    assert BLOCKED_MESSAGE in str(PermissionError(BLOCKED_MESSAGE))


def test_child_env_scrubs_secrets(monkeypatch):
    monkeypatch.setenv("OPERATOR_TOKEN", "super-secret")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy:8080")
    monkeypatch.setenv("SOME_API_KEY", "abc")
    monkeypatch.setenv("PATH", r"C:\Windows\System32")
    env = sandbox_mod._child_env()
    assert "OPERATOR_TOKEN" not in env
    assert "HTTP_PROXY" not in env
    assert "SOME_API_KEY" not in env
    assert env["PATH"] == r"C:\Windows\System32"
    assert env["CC_SANDBOXED"] == "1"
    assert "PYTHONPATH" in env
    assert os.pathsep.join([str(sandbox_mod._APPS_WORKER)]) in env["PYTHONPATH"]


def test_sandboxed_probe_unit_fails_closed():
    """End-to-end canary: a sealed kdf probe unit inside the sandbox must
    fail with the guard's blocked error (runner performs the connect)."""
    from worker.execution.registry import run_unit
    from worker.sandbox import native

    from packages.protocol.signing import DEV_SIGNING_KEY, sign_manifest
    from packages.protocol.workloads import attach_signed_definition

    if not native.available():
        pytest.skip("Job Object primitives unavailable on this platform")
    assignment = {
        "protocol_version": "0.1.0-sprint6",
        "work_unit_id": "u1",
        "job_id": "j1",
        "workload_type": "kdf_batch",
        "range_start": 1,
        "range_end": 1,
        "params": {"seed": "cc", "cost": 10, "probe_network": True},
    }
    assignment["manifest_signature"] = sign_manifest(
        assignment, DEV_SIGNING_KEY)
    assignment = attach_signed_definition(assignment, DEV_SIGNING_KEY)
    result = run_unit(assignment, sandboxed=True, time_limit=60.0)
    assert result.status == "failed"
    assert "blocked" in (result.error or "")
