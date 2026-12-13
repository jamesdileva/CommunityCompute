"""Sprint 40 W3 research harness: measured tightly-coupled feasibility.

Answers the roadmap's W3 questions with measurements, not opinions:

1. Can consumer Internet bandwidth support useful model parallelism?
2. Can compression reduce communication enough to matter?
3. Can locality-aware scheduling help?
4. Can nodes form high-bandwidth clusters?
5. Can nearby machines cooperate as micro-clusters?

Method (host-honest): this machine has no usable GPU runtime (torch is
CPU-only here), so the "centralized GPU" arm is modeled by dividing measured
CPU layer-compute by a stated GPU speedup G in {5, 10, 20} — a sensitivity
analysis, not a fabricated GPU measurement. Everything else is measured:
per-layer compute on this host, real loopback socket throughput, and real
quantization error on actual stub activations. WAN links are analytic
(bytes / bandwidth + RTT) anchored to that measured loopback ceiling.

Pipeline model (layer-split inference across P consumer nodes):
- throughput per sequence (steady state) = bottleneck stage cost
  = total_cpu / P + transfer(activation bytes, bw, rtt)
- single-sequence latency = total_cpu + (P - 1) * transfer
- centralized GPU time = total_cpu / G

Distributed throughput beats the GPU only when the transfer budget
(total/G - total/P) is positive, i.e. P > G before bandwidth even enters.

    python scripts/w3_benchmark.py              # prints a markdown report
    python scripts/w3_benchmark.py --output docs/research/w3-feasibility.md

numpy is used when available (host dev env); a pure-Python matmul fallback
keeps the script runnable anywhere. No repo runtime code is affected.
"""

from __future__ import annotations

import argparse
import math
import random
import socket
import struct
import sys
import threading
import time
from pathlib import Path

try:  # optional acceleration; the pure-Python path is the fallback
    import numpy as _np
except Exception:  # noqa: BLE001 - any import failure means fallback
    _np = None

LINKS = {  # name -> (bandwidth_mbps, rtt_ms)
    "lan-1g": (1000.0, 1.0),
    "wan-100": (100.0, 20.0),
    "wan-25": (25.0, 80.0),
}
MODES = ("fp32", "fp16", "int8")


# ---- stub model ---------------------------------------------------------------


def _matmul(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    if _np is not None:
        return (_np.asarray(a) @ _np.asarray(b)).tolist()
    rows, inner, cols = len(a), len(b), len(b[0])
    out = [[0.0] * cols for _ in range(rows)]
    for i in range(rows):
        for k in range(inner):
            aik = a[i][k]
            if aik == 0.0:
                continue
            for j in range(cols):
                out[i][j] += aik * b[k][j]
    return out


def _relu(a: list[list[float]]) -> list[list[float]]:
    return [[v if v > 0 else 0.0 for v in row] for row in a]


def stub_activations(seq: int, hidden: int, layers: int,
                     seed: int = 1) -> list[list[list[float]]]:
    """Per-layer activations of a deterministic MLP stack (2 matmuls/layer)."""
    rng = random.Random(seed)
    x = [[rng.uniform(-1.0, 1.0) for _ in range(hidden)] for _ in range(seq)]
    acts: list[list[list[float]]] = []
    for _ in range(layers):
        w1 = [[rng.uniform(-0.1, 0.1) for _ in range(hidden)]
              for _ in range(hidden)]
        w2 = [[rng.uniform(-0.1, 0.1) for _ in range(hidden)]
              for _ in range(hidden)]
        x = _matmul(_relu(_matmul(x, w1)), w2)
        acts.append(x)
    return acts


def measure_layer_compute(seq: int, hidden: int, layers: int,
                          repeats: int = 3) -> dict:
    """Best (min) wall time per layer over repeats, on this host."""
    best = math.inf
    for r in range(repeats):
        started = time.perf_counter()
        stub_activations(seq, hidden, layers, seed=1 + r)
        best = min(best, (time.perf_counter() - started) / layers)
    return {
        "backend": "numpy" if _np is not None else "pure-python",
        "seq": seq,
        "hidden": hidden,
        "layers": layers,
        "per_layer_s": best,
        "total_cpu_s": best * layers,
    }


# ---- compression --------------------------------------------------------------


def activation_bytes(elements: int, mode: str) -> int:
    if mode == "fp32":
        return elements * 4
    if mode == "fp16":
        return elements * 2
    if mode == "int8":
        return elements + 8  # one float scale (+ padding) per tensor
    raise ValueError(f"unknown mode {mode!r}")


def quantize_error(values: list[float], mode: str) -> dict:
    """Round-trip values through a mode; return wire bytes + error vs fp32."""
    flat = list(values)
    if mode == "fp32":
        restored = flat
    elif mode == "fp16":
        restored = [struct.unpack("<e", struct.pack("<e", v))[0] for v in flat]
    elif mode == "int8":
        peak = max((abs(v) for v in flat), default=0.0)
        if peak == 0.0:
            restored = flat
        else:
            scale = peak / 127.0
            restored = [
                max(-127, min(127, round(v / scale))) * scale for v in flat
            ]
    else:
        raise ValueError(f"unknown mode {mode!r}")
    if flat:
        rmse = math.sqrt(sum((a - b) ** 2 for a, b in zip(flat, restored)) / len(flat))
        peak = max(1e-12, max(abs(v) for v in flat))
        max_rel = max(abs(a - b) for a, b in zip(flat, restored)) / peak
    else:
        rmse = max_rel = 0.0
    return {
        "mode": mode,
        "bytes": activation_bytes(len(flat), mode),
        "rmse": rmse,
        "max_rel_err": max_rel,
    }


# ---- links --------------------------------------------------------------------


def transfer_time_s(nbytes: int, bw_mbps: float, rtt_ms: float) -> float:
    """Analytic hop time: serialization + one RTT (documented approximation)."""
    if bw_mbps <= 0:
        return math.inf
    return nbytes * 8.0 / (bw_mbps * 1_000_000.0) + rtt_ms / 1000.0


def measure_loopback_mbps(nbytes: int = 8_000_000) -> float:
    """Real socket throughput on 127.0.0.1 — the local ceiling anchor."""
    payload = bytes(range(256)) * (nbytes // 256 + 1)
    payload = payload[:nbytes]
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    received = []

    def sink() -> None:
        conn, _ = server.accept()
        total = 0
        while True:
            chunk = conn.recv(1 << 16)
            if not chunk:
                break
            total += len(chunk)
        received.append(total)
        conn.close()

    thread = threading.Thread(target=sink, daemon=True)
    thread.start()
    client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    client.connect(("127.0.0.1", port))
    started = time.perf_counter()
    client.sendall(payload)
    client.shutdown(socket.SHUT_WR)
    thread.join(timeout=30)
    elapsed = time.perf_counter() - started
    client.close()
    server.close()
    if elapsed <= 0 or not received:
        return 0.0
    return received[0] * 8.0 / elapsed / 1_000_000.0


# ---- crossover model ----------------------------------------------------------


def compare_row(*, hidden: int, nodes: int, gpu_speedup: float,
                bw_mbps: float, rtt_ms: float, mode: str, seq: int,
                layers: int, per_layer_s_ref: float, ref_hidden: int) -> dict:
    """One distributed-vs-GPU comparison point (see module docstring model)."""
    per_layer_s = per_layer_s_ref * (hidden / ref_hidden) ** 2
    total_cpu_s = per_layer_s * layers
    elements = seq * hidden
    nbytes = activation_bytes(elements, mode)
    transfer_s = transfer_time_s(nbytes, bw_mbps, rtt_ms)
    gpu_s = total_cpu_s / gpu_speedup
    dist_throughput_s = total_cpu_s / nodes + transfer_s
    dist_latency_s = total_cpu_s + max(0, nodes - 1) * transfer_s

    # Transfer budget per stage for throughput parity with the GPU.
    budget_s = gpu_s - total_cpu_s / nodes
    rtt_s = rtt_ms / 1000.0
    if budget_s <= 0 or budget_s <= rtt_s:
        required_mbps = None  # infeasible: node count and/or RTT alone lose
    else:
        required_mbps = nbytes * 8.0 / ((budget_s - rtt_s) * 1_000_000.0)
    return {
        "hidden": hidden,
        "nodes": nodes,
        "gpu_speedup": gpu_speedup,
        "bw_mbps": bw_mbps,
        "rtt_ms": rtt_ms,
        "mode": mode,
        "activation_bytes": nbytes,
        "total_cpu_s": total_cpu_s,
        "gpu_s": gpu_s,
        "dist_throughput_s": dist_throughput_s,
        "dist_latency_s": dist_latency_s,
        "transfer_s": transfer_s,
        "wins_throughput": dist_throughput_s < gpu_s,
        "required_mbps": required_mbps,
    }


def build_configs(per_layer_s_ref: float, *, ref_hidden: int, seq: int,
                  layers: int, hiddens: list[int], nodes: list[int],
                  gpu_speedups: list[float]) -> list[dict]:
    rows: list[dict] = []
    for hidden in hiddens:
        for node_count in nodes:
            for speedup in gpu_speedups:
                for link_name, (bw, rtt) in LINKS.items():
                    for mode in MODES:
                        row = compare_row(
                            hidden=hidden, nodes=node_count,
                            gpu_speedup=speedup, bw_mbps=bw, rtt_ms=rtt,
                            mode=mode, seq=seq, layers=layers,
                            per_layer_s_ref=per_layer_s_ref,
                            ref_hidden=ref_hidden)
                        row["link"] = link_name
                        rows.append(row)
    return rows


def summarize(rows: list[dict]) -> dict:
    """Roadmap-question verdicts computed from the measured/modelled rows."""
    wins = [r for r in rows if r["wins_throughput"]]
    feasible = [r for r in rows if r["required_mbps"] is not None]
    min_required = min((r["required_mbps"] for r in feasible), default=None)
    verdicts: list[str] = []
    win_combos = sorted({(r["nodes"], r["gpu_speedup"]) for r in wins})
    combos_text = ", ".join(f"{n} nodes vs {g:g}x GPU" for n, g in win_combos)
    rep = next(
        (r for r in rows if r["nodes"] == 8 and r["gpu_speedup"] == 5.0
         and r["hidden"] == 256 and r["mode"] == "fp32"
         and r["link"] == "lan-1g"),
        None,
    )
    rep_wan = next(
        (r for r in rows if r["nodes"] == 8 and r["gpu_speedup"] == 5.0
         and r["hidden"] == 256 and r["mode"] == "fp32"
         and r["link"] == "wan-25"),
        None,
    )
    if not wins:
        verdicts.append(
            "Bandwidth: no configuration in the grid reaches GPU parity at "
            "any bandwidth (node count and/or RTT alone lose)."
        )
    else:
        rep_text = (
            f" Representative case (hidden=256, fp32): LAN parity needs "
            f"{rep['required_mbps']:,.0f} Mbps"
            if rep and rep["required_mbps"] is not None else ""
        )
        rtt_text = (
            " The representative case is RTT-infeasible on the 25 Mbps/80 ms "
            "WAN link (the 80 ms RTT alone exceeds the transfer budget)."
            if rep_wan is not None and rep_wan["required_mbps"] is None else ""
        )
        verdicts.append(
            f"Bandwidth: wins exist only at ({combos_text})."
            f"{rep_text}.{rtt_text} Best-case required bandwidth over the "
            f"grid is {min_required:,.2f} Mbps (largest hidden size, int8) — "
            "arithmetic intensity, not link speed, is what makes that case "
            "cheap to transfer."
        )
    fp32_req = [r["required_mbps"] for r in feasible if r["mode"] == "fp32"]
    int8_req = [r["required_mbps"] for r in feasible if r["mode"] == "int8"]
    if fp32_req and int8_req:
        ratio = min(fp32_req) / max(min(int8_req), 1e-9)
        verdicts.append(
            f"Compression: int8 cuts required bandwidth ~{ratio:.1f}x vs fp32 "
            "on activation bytes, at the quantization error measured in the "
            "report (does not change the nodes-vs-GPU node-count gate)."
        )
    lan_wins = sum(1 for r in wins if r["link"] == "lan-1g")
    wan_wins = sum(1 for r in wins if r["link"] != "lan-1g")
    verdicts.append(
        f"Locality: of the modeled wins, {lan_wins} are on the 1 Gbps/1 ms LAN "
        f"link and {wan_wins} on WAN links; every win needs more nodes than "
        "the GPU speedup, so locality (micro-clusters) helps exactly when "
        "the node-count gate is already passed."
    )
    small = [r for r in rows if r["nodes"] <= r["gpu_speedup"]]
    if small and not any(r["wins_throughput"] for r in small):
        verdicts.append(
            "Node count: with nodes <= GPU speedup, distributed throughput "
            "never beats the centralized GPU at any bandwidth — consumer "
            "CPUs need more nodes than the GPU's compute advantage."
        )
    verdicts.append(
        f"Grid: {len(wins)}/{len(rows)} modeled configurations beat the "
        "centralized GPU on throughput."
    )
    return {
        "configs": len(rows),
        "wins": len(wins),
        "min_required_mbps": min_required,
        "verdicts": verdicts,
    }


# ---- report -------------------------------------------------------------------


def render_report(compute: dict, loopback_mbps: float,
                  compression: list[dict], rows: list[dict],
                  summary: dict, *, seq: int) -> str:
    lines = [
        "# W3 feasibility — measured comparison vs a centralized GPU (Sprint 40)",
        "",
        (
            "Generated by `scripts/w3_benchmark.py`. The centralized-GPU arm is "
            "modeled (measured CPU compute / stated GPU speedup); compute, "
            "loopback throughput, and quantization error are measured. See the "
            "script docstring for the model and its limits."
        ),
        "",
        "## Measured layer compute (this host)",
        "",
        (
            f"- backend: {compute['backend']}, seq={compute['seq']}, "
            f"hidden={compute['hidden']}, layers={compute['layers']}"
        ),
        f"- per-layer compute (best of repeats): {compute['per_layer_s'] * 1000:.2f} ms",
        f"- total CPU compute: {compute['total_cpu_s']:.3f} s",
        f"- loopback socket throughput (measured): {loopback_mbps:,.0f} Mbps",
        "",
        "## Activation compression (one boundary tensor, fp32 = reference)",
        "",
        "| mode | bytes | RMSE vs fp32 | max rel err |",
        "| --- | ---: | ---: | ---: |",
    ]
    for row in compression:
        lines.append(
            f"| {row['mode']} | {row['bytes']:,} | {row['rmse']:.6f} | "
            f"{row['max_rel_err']:.4f} |"
        )
    lines += [
        "",
        "## Crossover: required bandwidth for GPU parity (P=8 nodes, G=5x)",
        "",
        "| link | mode | hidden=128 | hidden=256 | hidden=512 | hidden=1024 |",
        "| --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for link in LINKS:
        for mode in ("fp32", "int8"):
            cells = []
            for hidden in (128, 256, 512, 1024):
                match = next(
                    (r for r in rows if r["link"] == link and r["mode"] == mode
                     and r["hidden"] == hidden and r["nodes"] == 8
                     and r["gpu_speedup"] == 5.0),
                    None,
                )
                if match is None or match["required_mbps"] is None:
                    cells.append("infeasible")
                else:
                    cells.append(f"{match['required_mbps']:,.0f}")
            lines.append(f"| {link} | {mode} | " + " | ".join(cells) + " |")
    lines += ["", "## Verdicts (one per roadmap question)", ""]
    for verdict in summary["verdicts"]:
        lines.append(f"- {verdict}")
    lines += [
        "",
        (
            f"Grid: {summary['wins']}/{summary['configs']} configurations beat the "
            "centralized GPU on throughput. Single-sequence latency never "
            "improves under layer-splitting (stages are sequential for one "
            "sequence); only pipelined throughput across sequences can win, and "
            "only past the node-count and bandwidth gates above."
        ),
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sprint 40 W3 feasibility benchmark")
    parser.add_argument("--seq", type=int, default=64)
    parser.add_argument("--hidden", type=int, default=256)
    parser.add_argument("--layers", type=int, default=12)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--output", default=None,
                        help="also write the markdown report to this path")
    args = parser.parse_args(argv)

    compute = measure_layer_compute(args.seq, args.hidden, args.layers,
                                    repeats=args.repeats)
    loopback = measure_loopback_mbps()
    final_activation = stub_activations(args.seq, args.hidden, 1)[0]
    flat = [v for row in final_activation for v in row]
    compression = [quantize_error(flat, mode) for mode in MODES]
    rows = build_configs(
        compute["per_layer_s"], ref_hidden=args.hidden, seq=args.seq,
        layers=args.layers, hiddens=[128, 256, 512, 1024],
        nodes=[2, 4, 8], gpu_speedups=[5.0, 10.0, 20.0])
    summary = summarize(rows)
    report = render_report(compute, loopback, compression, rows, summary,
                           seq=args.seq)
    print(report)
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(report, encoding="utf-8")
        print(f"wrote {args.output}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
