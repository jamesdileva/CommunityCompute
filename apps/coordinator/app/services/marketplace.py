"""Marketplace service (Sprint 38).

The two sides are independent:

- **Supply**: registered workers, optionally publishing an asking price per
  verified unit (`WorkerOffer`). No offer = accept the default contributor
  share, so existing workers keep working unchanged.
- **Demand**: prepaid customer jobs whose unit price is frozen at submit
  (`JobCharge.unit_price_cents`).

Matching is price-aware only at the claim gate: a paid original unit is leased
to a worker only when the worker's ask is at or below the job's unit price.
The accepted ask is stored on the work unit, and settlement pays that ask with
the remainder (plus the network fee) retained by the network.

Free/operator-pool work has no charge and is never gated by offers.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.job import Job
from app.models.marketplace import WorkerOffer
from app.models.work_unit import WorkUnit
from app.models.worker import Worker
from app.services import billing
from app.services.availability import effective_status
from app.services.workloads import KNOWN_WORKLOAD_TYPES

MAX_ASK_CENTS = 100_000


class UnknownWorker(KeyError):
    """Offer target is not a registered worker."""


class InvalidOffer(ValueError):
    """Offer is malformed, unpriced, or out of bounds."""


# ---- effective prices --------------------------------------------------------


def default_ask_cents(price_cents: int) -> int:
    """Contributor share a worker accepts when it publishes no offer."""
    if price_cents <= 0:
        return 0
    contributor, _network = billing.split_unit_price(
        price_cents, billing.network_fee_percent()
    )
    return contributor


def effective_ask_cents(workload_type: str, price_cents: int,
                        offers: dict[str, int] | None = None) -> int:
    """Explicit active offer if present, else the default contributor share."""
    if offers and workload_type in offers:
        return offers[workload_type]
    return default_ask_cents(price_cents)


def offers_for_worker(db: Session, worker_id: str) -> dict[str, int]:
    """Active asks for one worker: ``{workload_type: cents}``."""
    rows = (
        db.query(WorkerOffer)
        .filter_by(worker_id=worker_id, active=True)
        .all()
    )
    return {r.workload_type: r.min_price_cents for r in rows}


def offer_is_affordable(ask_cents: int, price_cents: int) -> bool:
    """A worker may claim paid work only when its ask fits the job price."""
    return 0 <= ask_cents <= price_cents


# ---- supply management -------------------------------------------------------


def set_offer(db: Session, worker_id: str, workload_type: str,
              min_price_cents: int, active: bool = True) -> WorkerOffer:
    """Publish or update a contributor ask (idempotent upsert)."""
    if db.get(Worker, worker_id) is None:
        raise UnknownWorker(worker_id)
    if workload_type not in KNOWN_WORKLOAD_TYPES:
        raise InvalidOffer(f"unknown workload {workload_type!r}")
    if not (0 <= min_price_cents <= MAX_ASK_CENTS):
        raise InvalidOffer(f"ask must be between 0 and {MAX_ASK_CENTS} cents")

    row = (
        db.query(WorkerOffer)
        .filter_by(worker_id=worker_id, workload_type=workload_type)
        .first()
    )
    if row is None:
        row = WorkerOffer(
            id=str(uuid.uuid4()),
            worker_id=worker_id,
            workload_type=workload_type,
            min_price_cents=min_price_cents,
            active=active,
        )
        db.add(row)
    else:
        row.min_price_cents = min_price_cents
        row.active = active
    db.commit()
    db.refresh(row)
    return row


def remove_offer(db: Session, worker_id: str, workload_type: str) -> bool:
    """Delete an explicit ask (the worker reverts to the default share)."""
    row = (
        db.query(WorkerOffer)
        .filter_by(worker_id=worker_id, workload_type=workload_type)
        .first()
    )
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True


def list_offers(db: Session, worker_id: str) -> list[dict]:
    """Explicit asks only (effective/default asks live in the summary)."""
    rows = (
        db.query(WorkerOffer)
        .filter_by(worker_id=worker_id)
        .order_by(WorkerOffer.workload_type)
        .all()
    )
    return [
        {
            "worker_id": r.worker_id,
            "workload_type": r.workload_type,
            "min_price_cents": r.min_price_cents,
            "active": bool(r.active),
            "updated_at": r.updated_at.isoformat() if r.updated_at else None,
        }
        for r in rows
    ]


# ---- market views ------------------------------------------------------------


def _online_workers(db: Session) -> list[Worker]:
    timeout = get_settings().heartbeat_timeout_seconds
    return [
        w for w in db.query(Worker).all()
        if effective_status(w, timeout) == "online"
    ]


def _offer_map(db: Session) -> dict[str, dict[str, int]]:
    """Active offers for every worker, keyed by worker id."""
    out: dict[str, dict[str, int]] = {}
    for row in db.query(WorkerOffer).filter_by(active=True).all():
        out.setdefault(row.worker_id, {})[row.workload_type] = row.min_price_cents
    return out


def summary(db: Session) -> dict:
    """Operator view: supply asks, demand, settlement, and whether the market clears."""
    online = _online_workers(db)
    offers = _offer_map(db)
    card = billing.rate_card()
    workloads = sorted(set(KNOWN_WORKLOAD_TYPES) | set(card))

    supply: list[dict] = []
    for workload_type in workloads:
        price = billing.unit_price(workload_type)
        asks = [
            effective_ask_cents(workload_type, price, offers.get(w.id, {}))
            for w in online
        ]
        supply.append({
            "workload_type": workload_type,
            "demand_price_cents": price,
            "default_ask_cents": default_ask_cents(price),
            "suppliers": sum(1 for ask in asks if offer_is_affordable(ask, price)),
            "explicit_offers": sum(
                1 for w in online
                if workload_type in offers.get(w.id, {})
            ),
            "lowest_ask_cents": min(asks) if asks else None,
            "highest_ask_cents": max(asks) if asks else None,
        })

    queued_by_workload = {
        workload_type: count
        for workload_type, count in (
            db.query(Job.workload_type, func.count(WorkUnit.id))
            .join(WorkUnit, WorkUnit.job_id == Job.id)
            .filter(WorkUnit.status == "queued", Job.customer_id.isnot(None))
            .group_by(Job.workload_type)
            .all()
        )
    }
    jobs_by_status = {
        status: count
        for status, count in db.query(Job.status, func.count(Job.id)).group_by(Job.status).all()
    }
    jobs_total = sum(jobs_by_status.values())
    paid_jobs = db.query(func.count(billing.JobCharge.id)).scalar() or 0
    settlement = billing.network_summary(db)

    return {
        "two_sided": bool(online) and jobs_total > 0,
        "market_clears": bool(online) and all(
            s["suppliers"] > 0
            for s in supply
            if s["demand_price_cents"] > 0 or queued_by_workload.get(s["workload_type"], 0) > 0
        ),
        "currency": billing.currency(),
        "network_fee_percent": billing.network_fee_percent(),
        "workers_online": len(online),
        "workers_total": db.query(func.count(Worker.id)).scalar() or 0,
        "supply": supply,
        "demand": {
            "jobs": jobs_total,
            "by_status": jobs_by_status,
            "paid_jobs": int(paid_jobs),
            "queued_paid_units": sum(queued_by_workload.values()),
            "queued_by_workload": queued_by_workload,
        },
        "settlement": {
            "charged_cents": settlement["charged_cents"],
            "contributor_cents": settlement["contributor_cents"],
            "network_cents": settlement["network_cents"],
            "unallocated_cents": settlement["unallocated_cents"],
        },
    }


def customer_view(db: Session, customer_id: str) -> dict:
    """Demand-side view: purchasable workloads, price, and available suppliers."""
    online = _online_workers(db)
    offers = _offer_map(db)
    workloads: list[dict] = []
    for workload_type in sorted(KNOWN_WORKLOAD_TYPES):
        price = billing.unit_price(workload_type)
        if price <= 0:
            continue
        asks = [
            effective_ask_cents(workload_type, price, offers.get(w.id, {}))
            for w in online
        ]
        affordable = [ask for ask in asks if offer_is_affordable(ask, price)]
        workloads.append({
            "workload_type": workload_type,
            "price_cents_per_unit": price,
            "suppliers": len(affordable),
            "lowest_ask_cents": min(affordable) if affordable else None,
        })
    open_jobs = (
        db.query(func.count(Job.id))
        .filter(Job.customer_id == customer_id,
                Job.status.in_(("queued", "running")))
        .scalar()
        or 0
    )
    return {
        "currency": billing.currency(),
        "network_fee_percent": billing.network_fee_percent(),
        "balance_cents": billing.balance_cents(db, customer_id),
        "open_jobs": int(open_jobs),
        "workloads": workloads,
    }
