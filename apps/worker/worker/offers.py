"""Contributor marketplace offers (Sprint 38).

The worker publishes its asking price per verified unit to the coordinator's
`PUT /workers/{id}/offers` endpoint. Publishing is best-effort: an offer
failure must never stop the worker from earning under the default split.

CLI form (repeatable): ``--offer hello_compute=4``.
"""

from __future__ import annotations

import httpx

from worker.credentials import Credential, auth_headers

MAX_ASK_CENTS = 100_000


def parse_offer(value: str) -> tuple[str, int]:
    """Parse ``workload=cents`` into ``(workload_type, min_price_cents)``."""
    if "=" not in value:
        raise ValueError(f"offer must be workload=cents, got {value!r}")
    workload, raw = value.split("=", 1)
    workload = workload.strip()
    if not workload:
        raise ValueError(f"offer is missing a workload name: {value!r}")
    try:
        cents = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"offer price must be an integer: {value!r}") from exc
    if not (0 <= cents <= MAX_ASK_CENTS):
        raise ValueError(f"offer price must be between 0 and {MAX_ASK_CENTS} cents")
    return workload, cents


def publish_offers(
    coordinator_url: str, worker_id: str, offers: list[tuple[str, int]],
    timeout: float = 5.0, verify: bool | str = True,
    credential: Credential | None = None,
) -> list[dict]:
    """Publish each ask; raises on the first HTTP failure."""
    results: list[dict] = []
    base = coordinator_url.rstrip("/")
    for workload_type, cents in offers:
        resp = httpx.put(
            f"{base}/workers/{worker_id}/offers",
            json={"workload_type": workload_type, "min_price_cents": cents},
            timeout=timeout,
            verify=verify,
            headers=auth_headers(credential),
        )
        resp.raise_for_status()
        results.append(resp.json())
    return results
