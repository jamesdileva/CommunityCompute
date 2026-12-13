"""Distributed linear-regression executor (Sprint 39, first W2 workload).

Each unit covers a shard of a deterministic synthetic dataset and returns
exact integer sufficient statistics ``{n, sx, sy, sxx, sxy, syy}``. The
coordinator re-derives the same partials to verify, then barrier-reduces
them across units and solves the normal equations — the one-step
federated/distributed fine-tuning primitive. Per-unit payload is O(1)
regardless of shard size; raw shard data never leaves the worker (here it
is regenerated deterministically from the index instead of stored).

Must stay identical to the coordinator reference in
``app.services.workloads.distributed_linreg``.
"""

import hashlib
import json

from worker.execution.executor import ExecutorMetadata, UnitResult, WorkloadExecutor

_MASK64 = (1 << 64) - 1


def normalize_params(params: dict | None = None) -> tuple[int, int, int, int]:
    """(seed, true_slope, true_intercept, rounds); ValueError on bad input."""
    p = params or {}
    seed = p.get("seed", 1)
    slope = p.get("true_slope", 3)
    intercept = p.get("true_intercept", 7)
    rounds = p.get("rounds", 1)
    for name, value in (("seed", seed), ("true_slope", slope),
                        ("true_intercept", intercept), ("rounds", rounds)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"param {name} must be an integer")  # noqa: TRY004
    if not (1 <= rounds <= 64):
        raise ValueError("param rounds must be between 1 and 64")
    return seed, slope, intercept, rounds


def point(index: int, seed: int, slope: int, intercept: int,
          rounds: int) -> tuple[int, int]:
    """Deterministic synthetic (x, y) for a global dataset index."""
    z = (index * 6364136223846793005
         + seed * 1442695040888963407
         + 0x9E3779B97F4A7C15) & _MASK64
    for _ in range(rounds):
        z ^= z >> 33
        z = (z * 0xFF51AFD599ED1DD4) & _MASK64
        z ^= z >> 33
        z = (z * 0xC4CEB9FE1A85EC53) & _MASK64
        z ^= z >> 33
    x = z % 200 - 100
    noise = (z >> 8) % 21 - 10
    return x, slope * x + intercept + noise


def compute_range(range_start: int, range_end: int,
                  params: dict | None = None) -> dict:
    """Exact sufficient statistics for one shard (inclusive range)."""
    seed, slope, intercept, rounds = normalize_params(params)
    n = sx = sy = sxx = sxy = syy = 0
    for i in range(range_start, range_end + 1):
        x, y = point(i, seed, slope, intercept, rounds)
        n += 1
        sx += x
        sy += y
        sxx += x * x
        sxy += x * y
        syy += y * y
    return {"n": n, "sx": sx, "sy": sy, "sxx": sxx, "sxy": sxy, "syy": syy}


def output_hash(value: object) -> str:
    return hashlib.sha256(repr(value).encode()).hexdigest()


class DistributedLinregExecutor(WorkloadExecutor):
    workload_type = "distributed_linreg"

    @property
    def metadata(self) -> ExecutorMetadata:
        return ExecutorMetadata(
            workload_type=self.workload_type,
            version="1",
            description="per-shard sufficient statistics for distributed "
                        "linear regression (coordinated reduction)",
            requirements={"cpu_cores": 1},
            deterministic=True,
        )

    def valid_params(self, params: dict) -> bool:
        try:
            normalize_params(params)
        except ValueError:
            return False
        return True

    def execute(self, assignment: dict) -> UnitResult:
        params = assignment.get("params") or {}
        value = compute_range(assignment["range_start"],
                              assignment["range_end"], params)
        metrics = {
            "points": value["n"],
            "payload_bytes": len(
                json.dumps(value, separators=(",", ":")).encode("utf-8")),
        }
        return UnitResult(status="completed", value=value,
                          output_hash=output_hash(value), metrics=metrics)

    def verify(self, result: UnitResult, assignment: dict) -> tuple[bool, str | None]:
        """Local re-computation of the partials before submission."""
        if result.status != "completed" or not isinstance(result.value, dict):
            return False, result.error or "expected dict partials payload"
        expected = compute_range(assignment["range_start"],
                                 assignment["range_end"],
                                 assignment.get("params") or {})
        if result.value != expected:
            return False, f"partials mismatch: expected {expected!r}, got {result.value!r}"
        return True, None
