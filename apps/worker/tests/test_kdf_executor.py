"""Sprint 44: kdf_batch worker executor — sandbox-only, exact digests."""

import pytest
from worker.execution.kdf_batch import KdfBatchExecutor, compute_range
from worker.execution.registry import executor_for, supported_runtimes

from packages.protocol import PROTOCOL_VERSION


def _assignment(**overrides) -> dict:
    base = {
        "protocol_version": PROTOCOL_VERSION,
        "workload_type": "kdf_batch",
        "range_start": 1,
        "range_end": 3,
        "params": {"seed": "cc", "cost": 10},
    }
    return {**base, **overrides}


def test_registered():
    assert isinstance(executor_for("kdf_batch"), KdfBatchExecutor)
    assert "kdf_batch" in supported_runtimes()


def test_refuses_outside_sandbox(monkeypatch):
    monkeypatch.delenv("CC_SANDBOXED", raising=False)
    result = KdfBatchExecutor().run(_assignment())
    assert result.status == "failed"
    assert result.value is None
    assert "sandbox" in (result.error or "")


def test_executes_inside_sandbox(monkeypatch):
    monkeypatch.setenv("CC_SANDBOXED", "1")
    result = KdfBatchExecutor().run(_assignment())
    assert result.status == "completed"
    assert result.value == compute_range(1, 3, {"seed": "cc", "cost": 10})
    assert result.value["count"] == 3
    assert result.output_hash
    assert result.metrics["digests"] == 3


def test_probe_delegates_to_sandbox_runner(monkeypatch):
    """Workload code must not import socket (Sprint 21 boundary): the executor
    refuses probe units; the runner (platform code) performs the canary."""
    monkeypatch.setenv("CC_SANDBOXED", "1")
    result = KdfBatchExecutor().execute(
        _assignment(params={"seed": "cc", "cost": 10, "probe_network": True}))
    assert result.status == "failed"
    assert "sandbox runner" in (result.error or "")


def test_probe_refused_without_sandbox_marker(monkeypatch):
    monkeypatch.delenv("CC_SANDBOXED", raising=False)
    result = KdfBatchExecutor().run(
        _assignment(params={"probe_network": True, "cost": 10}))
    assert result.status == "failed"
    assert "sandbox" in (result.error or "")


@pytest.mark.parametrize("params", [{"cost": 3}, {"cost": "x"}, {"seed": 1.5}])
def test_invalid_params_fail_closed(monkeypatch, params):
    monkeypatch.setenv("CC_SANDBOXED", "1")
    result = KdfBatchExecutor().run(_assignment(params=params))
    assert result.status == "failed"
    assert result.value is None
