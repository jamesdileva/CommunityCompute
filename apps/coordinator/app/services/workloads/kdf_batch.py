"""KDF batch reference (coordinator side, Sprint 44): real-workload math.

`kdf_batch` is the first *real* (non-stub) workload: batches of scrypt
password-KDF derivations (stdlib hashlib — OpenSSL underneath), the same
primitive real credential stores run. Output bytes are deterministic, so
the coordinator re-derives every digest exactly and verifies results like
any other workload. The worker executor refuses to run it outside the
network-blocked sandbox (see worker.execution.kdf_batch).

Must stay identical to ``worker.execution.kdf_batch``.
"""

import hashlib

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
