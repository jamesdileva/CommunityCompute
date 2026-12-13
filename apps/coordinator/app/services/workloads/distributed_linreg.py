"""Distributed linear-regression reference (coordinator side, Sprint 39).

The first W2 (coordinated) workload: each work unit covers a shard of a
deterministic synthetic dataset and returns *sufficient statistics*
``{n, sx, sy, sxx, sxy, syy}`` — exact integers. The coordinator re-derives
the expected partials exactly (verification), then barrier-reduces the
partials and solves the normal equations. This is the one-step
federated/distributed fine-tuning primitive: workers never share raw data,
and the per-unit payload is O(1) no matter how large the shard.

Must stay identical to ``worker.execution.distributed_linreg`` (same pattern
as stats_range): the math here is the contract both sides execute against.
"""

import hashlib
import json
from fractions import Fraction

_MASK64 = (1 << 64) - 1
_KEYS = ("n", "sx", "sy", "sxx", "sxy", "syy")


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


def partial_bytes(partial: dict) -> int:
    """Wire size of one partial — O(1) regardless of shard size."""
    return len(json.dumps(partial, separators=(",", ":")).encode("utf-8"))


def reduce_partials(partials: list[dict]) -> dict:
    """Barrier-reduce sufficient statistics and solve the normal equations.

    Uses exact rational arithmetic (Fraction) so the reduced coefficients are
    a deterministic function of the partials on any platform.
    """
    totals = {k: 0 for k in _KEYS}
    for partial in partials:
        for key in _KEYS:
            totals[key] += int(partial.get(key, 0))
    n = totals["n"]
    sx, sy = totals["sx"], totals["sy"]
    sxx, sxy, syy = totals["sxx"], totals["sxy"], totals["syy"]
    if n == 0:
        slope = intercept = Fraction(0)
        sse = Fraction(0)
        r2 = Fraction(0)
    else:
        denom = n * sxx - sx * sx
        slope = Fraction(n * sxy - sx * sy, denom) if denom else Fraction(0)
        intercept = (Fraction(sy) - slope * sx) / n
        sse = (Fraction(syy)
               - 2 * slope * sxy
               - 2 * intercept * sy
               + slope * slope * sxx
               + 2 * slope * intercept * sx
               + intercept * intercept * n)
        syy_centered = Fraction(syy) - Fraction(sy * sy, n)
        r2 = (1 - sse / syy_centered) if syy_centered > 0 else Fraction(0)
    return {
        "n": n,
        "slope": round(float(slope), 10),
        "intercept": round(float(intercept), 10),
        "sse": round(float(sse), 6),
        "r2": round(float(r2), 10),
        "stats": totals,
    }
