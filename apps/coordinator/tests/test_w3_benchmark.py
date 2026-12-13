"""Sprint 40: W3 benchmark math — transfer, compression, crossover, verdicts.

Pins the analytical model in scripts/w3_benchmark.py: serialization+RTT
transfer times, activation byte counts, quantization error ordering, the
nodes-vs-GPU feasibility gate, and the computed (not hardcoded) verdicts.
Live measured numbers live in docs/research/w3-feasibility.md.
"""

import importlib.util
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location(
    "w3_benchmark", _REPO / "scripts" / "w3_benchmark.py")
assert _spec and _spec.loader
w3 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(w3)


# ---- transfer + bytes ---------------------------------------------------------


def test_transfer_time_formula():
    # 1 MB at 100 Mbps = 80 ms serialization; + 20 ms RTT = 0.100 s.
    assert w3.transfer_time_s(1_000_000, 100.0, 20.0) == pytest.approx(0.100)
    assert w3.transfer_time_s(1_000_000, 0.0, 20.0) == float("inf")


def test_transfer_monotonic_in_bytes_and_rtt():
    t = w3.transfer_time_s(10_000, 100.0, 10.0)
    assert w3.transfer_time_s(100_000, 100.0, 10.0) > t
    assert w3.transfer_time_s(10_000, 100.0, 90.0) > t
    assert w3.transfer_time_s(10_000, 1000.0, 10.0) < t


def test_activation_bytes_by_mode():
    n = 16_384
    assert w3.activation_bytes(n, "fp32") == 4 * n
    assert w3.activation_bytes(n, "fp16") == 2 * n
    assert w3.activation_bytes(n, "int8") == n + 8
    with pytest.raises(ValueError):
        w3.activation_bytes(n, "fp64")


def test_quantization_error_ordering():
    values = [i / 10.0 - 5.0 for i in range(101)]
    fp32 = w3.quantize_error(values, "fp32")
    fp16 = w3.quantize_error(values, "fp16")
    int8 = w3.quantize_error(values, "int8")
    assert fp32["rmse"] == 0.0 and fp32["bytes"] == 4 * len(values)
    assert fp16["bytes"] == 2 * len(values)
    assert int8["bytes"] == len(values) + 8
    assert 0.0 < fp16["rmse"] < int8["rmse"]
    assert fp16["max_rel_err"] < 0.01
    assert int8["max_rel_err"] < 0.1


def test_loopback_measurement_is_sane():
    mbps = w3.measure_loopback_mbps(262_144)
    assert 10.0 < mbps < 100_000.0  # loopback is far above any WAN link


# ---- crossover model ----------------------------------------------------------


def _row(**overrides):
    base = {"hidden": 256, "nodes": 4, "gpu_speedup": 10.0, "bw_mbps": 1000.0,
            "rtt_ms": 1.0, "mode": "fp32", "seq": 64, "layers": 12,
            "per_layer_s_ref": 0.01, "ref_hidden": 256}
    return w3.compare_row(**{**base, **overrides})


def test_node_count_gate():
    # nodes <= G: transfer budget is non-positive -> infeasible at any bw.
    for nodes, speedup in [(2, 5.0), (4, 10.0), (8, 20.0)]:
        row = _row(nodes=nodes, gpu_speedup=speedup)
        assert row["required_mbps"] is None
        assert row["wins_throughput"] is False
    # nodes > G: finite requirement, and a fast enough link wins.
    row = _row(nodes=8, gpu_speedup=5.0)
    assert row["required_mbps"] is not None and row["required_mbps"] > 0
    assert row["wins_throughput"] is True


def test_rtt_alone_can_make_it_infeasible():
    # Tiny compute budget vs 80 ms RTT: budget < RTT -> infeasible.
    row = _row(nodes=8, gpu_speedup=5.0, rtt_ms=80.0, per_layer_s_ref=0.001)
    assert row["required_mbps"] is None


def test_required_bandwidth_scales_with_activation_size():
    # Compute grows as H^2 while activation bytes grow as H, so larger
    # hidden sizes have higher arithmetic intensity and need LESS bandwidth
    # for GPU parity (the transfer budget grows faster than the payload).
    small = _row(hidden=128, nodes=8, gpu_speedup=5.0)
    large = _row(hidden=1024, nodes=8, gpu_speedup=5.0)
    assert large["required_mbps"] < small["required_mbps"]
    # int8 quarters the payload vs fp32 at the same compute budget.
    fp32 = _row(nodes=8, gpu_speedup=5.0, mode="fp32")
    int8 = _row(nodes=8, gpu_speedup=5.0, mode="int8")
    assert fp32["required_mbps"] / int8["required_mbps"] == pytest.approx(4.0, rel=0.05)


def test_latency_never_beats_gpu_under_splitting():
    row = _row(nodes=8, gpu_speedup=5.0)
    assert row["dist_latency_s"] > row["gpu_s"]  # sequential stages, same CPUs
    assert row["dist_throughput_s"] < row["dist_latency_s"]


def test_compute_measurement_small_dims():
    measured = w3.measure_layer_compute(seq=8, hidden=16, layers=2, repeats=1)
    assert measured["per_layer_s"] > 0
    assert measured["total_cpu_s"] == measured["per_layer_s"] * 2


def test_stub_activations_shapes_and_determinism():
    a = w3.stub_activations(seq=4, hidden=8, layers=3, seed=7)
    b = w3.stub_activations(seq=4, hidden=8, layers=3, seed=7)
    assert a == b
    assert len(a) == 3
    assert all(len(row) == 4 and len(row[0]) == 8 for row in a)


# ---- verdicts -----------------------------------------------------------------


def _grid() -> list[dict]:
    return w3.build_configs(
        0.01, ref_hidden=256, seq=64, layers=12,
        hiddens=[128, 256, 512, 1024], nodes=[2, 4, 8],
        gpu_speedups=[5.0, 10.0, 20.0])


def test_summarize_verdicts_are_computed():
    summary = w3.summarize(_grid())
    assert summary["configs"] == 4 * 3 * 3 * 3 * 3
    assert 0 <= summary["wins"] <= summary["configs"]
    verdicts = " ".join(summary["verdicts"])
    assert "Compression:" in verdicts
    assert "Node count:" in verdicts  # nodes<=G gate present in this grid
    assert "Locality:" in verdicts


def test_render_report_mentions_measurements():
    compute = w3.measure_layer_compute(seq=8, hidden=16, layers=2, repeats=1)
    rows = _grid()
    report = w3.render_report(
        compute, 5000.0, [w3.quantize_error([0.5, -1.5], m) for m in w3.MODES],
        rows, w3.summarize(rows), seq=64)
    assert "Measured layer compute" in report
    assert "infeasible" in report  # P=4 vs G=10 gate shows in the table
    assert "Verdicts (one per roadmap question)" in report
