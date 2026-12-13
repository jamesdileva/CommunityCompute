"""KDF batch executor (Sprint 44): first real workload, sandbox-only.

Real scrypt derivations via stdlib hashlib (OpenSSL), exact bytes. The
executor **refuses to run outside the sandbox**: the sandbox child sets
``CC_SANDBOXED=1`` in its scrubbed environment and installs the network
guard before this code runs; an in-process (non-sandboxed) worker fails
the unit closed instead of executing real work unisolated.

Must stay identical to the coordinator reference in
``app.services.workloads.kdf_batch``.
"""

import hashlib
import os

from worker.execution.executor import ExecutorMetadata, UnitResult, WorkloadExecutor

_SALT = b"communitycompute-kdf-v1"
_DKLEN = 32


def normalize_params(params: dict | None = None) -> tuple[str, int, bool]:
    """(seed, cost, probe_network); ValueError on bad input."""
    p = params or {}
    seed = p.get("seed", "cc")
    if isinstance(seed, bool) or not isinstance(seed, (str, int)):
        raise ValueError("param seed must be a string or integer")  # noqa: TRY004
    cost = p.get("cost", 12)
    if isinstance(cost, bool) or not isinstance(cost, int):
        raise ValueError("param cost must be an integer")  # noqa: TRY004
    if not (10 <= cost <= 16):
        raise ValueError("param cost must be between 10 and 16")
    probe = p.get("probe_network", False)
    if not isinstance(probe, bool):
        raise ValueError("param probe_network must be a boolean")  # noqa: TRY004
    return str(seed), cost, probe


def compute_digest(index: int, seed: str, cost: int) -> str:
    material = f"{seed}:{index}".encode()
    derived = hashlib.scrypt(
        material, salt=_SALT, n=1 << cost, r=8, p=1, dklen=_DKLEN,
        maxmem=2**30,
    )
    return derived.hex()


def compute_range(range_start: int, range_end: int,
                  params: dict | None = None) -> dict:
    """One KDF derivation per index in the inclusive range."""
    seed, cost, _probe = normalize_params(params)
    digests = [compute_digest(i, seed, cost)
               for i in range(range_start, range_end + 1)]
    return {
        "count": len(digests),
        "cost": cost,
        "digests": digests,
        "checksum": hashlib.sha256("".join(digests).encode("utf-8")).hexdigest(),
    }


def output_hash(value: object) -> str:
    return hashlib.sha256(repr(value).encode()).hexdigest()


class KdfBatchExecutor(WorkloadExecutor):
    workload_type = "kdf_batch"

    @property
    def metadata(self) -> ExecutorMetadata:
        return ExecutorMetadata(
            workload_type=self.workload_type,
            version="1",
            description="real scrypt KDF derivations (sandbox-only, "
                        "network-blocked execution)",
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
        if os.environ.get("CC_SANDBOXED") != "1":
            return UnitResult(
                status="failed",
                error="kdf_batch requires sandbox isolation "
                      "(run the worker with --sandbox)",
            )
        params = assignment.get("params") or {}
        _seed, _cost, probe = normalize_params(params)
        if probe:
            # The canary connect itself lives in the sandbox runner
            # (platform code): workload modules must not import socket
            # (Sprint 21 static boundary). In-sandbox, the runner intercepts
            # probe units before the executor; reaching here means the
            # executor was invoked directly — fail closed either way.
            return UnitResult(
                status="failed",
                error="network probe is handled by the sandbox runner",
            )
        value = compute_range(assignment["range_start"],
                              assignment["range_end"], params)
        return UnitResult(
            status="completed", value=value,
            output_hash=output_hash(value),
            metrics={"digests": value["count"], "cost": value["cost"]},
        )

    def verify(self, result: UnitResult, assignment: dict) -> tuple[bool, str | None]:
        """Local re-computation of every digest before submission."""
        if result.status != "completed" or not isinstance(result.value, dict):
            return False, result.error or "expected dict KDF payload"
        expected = compute_range(assignment["range_start"],
                                 assignment["range_end"],
                                 assignment.get("params") or {})
        if result.value != expected:
            return False, f"kdf mismatch: expected {expected!r}, got {result.value!r}"
        return True, None
