"""Sprint 39: distributed_linreg worker executor (W2 coordinated reduction)."""

import json

import pytest
from worker.execution.distributed_linreg import (
    DistributedLinregExecutor,
    compute_range,
)
from worker.execution.registry import executor_for, supported_runtimes

from packages.protocol import PROTOCOL_VERSION


def _assignment(**overrides) -> dict:
    base = {
        "protocol_version": PROTOCOL_VERSION,
        "workload_type": "distributed_linreg",
        "range_start": 1,
        "range_end": 20,
        "params": {"seed": 5, "rounds": 2},
    }
    return {**base, **overrides}


def test_registered():
    assert isinstance(executor_for("distributed_linreg"), DistributedLinregExecutor)
    assert "distributed_linreg" in supported_runtimes()


def test_execute_returns_exact_partials():
    result = DistributedLinregExecutor().run(_assignment())
    assert result.status == "completed"
    assert result.value == compute_range(1, 20, {"seed": 5, "rounds": 2})
    assert result.value["n"] == 20
    assert result.output_hash
    wire = json.dumps(result.value, separators=(",", ":")).encode("utf-8")
    assert result.metrics["payload_bytes"] == len(wire) < 200
    assert result.metrics["points"] == 20


def test_deterministic_across_runs():
    ex = DistributedLinregExecutor()
    assert ex.run(_assignment()).value == ex.run(_assignment()).value


def test_verify_detects_tampered_partial():
    ex = DistributedLinregExecutor()
    result = ex.execute(_assignment())
    tampered = {**result.value, "sxy": result.value["sxy"] + 1}
    from worker.execution.executor import UnitResult

    bad = UnitResult(status="completed", value=tampered)
    ok, reason = ex.verify(bad, _assignment())
    assert not ok
    assert "mismatch" in reason


def test_run_fails_closed_on_bad_params():
    ex = DistributedLinregExecutor()
    for params in ({"seed": "nope"}, {"rounds": 0}, {"true_slope": True}):
        result = ex.run(_assignment(params=params))
        assert result.status == "failed"
        assert result.value is None


def test_can_execute_rejects_other_workloads():
    ex = DistributedLinregExecutor()
    ok, _ = ex.can_execute(_assignment(workload_type="hello_compute"))
    assert not ok


@pytest.mark.parametrize("params", [None, {}, {"seed": 0}, {"seed": -5}])
def test_param_edges(params):
    result = DistributedLinregExecutor().run(_assignment(params=params or {}))
    assert result.status == "completed"
