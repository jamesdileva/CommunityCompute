"""Marketplace supply model (Sprint 38).

A contributor's *offer* is their asking price per verified unit for one
workload. Offers are optional: a worker with no offer accepts the default
contributor share (the Sprint 37 split), so the marketplace is backward
compatible with every existing worker.

Demand is already represented by prepaid jobs (`JobCharge.unit_price_cents`).
The scheduler only leases a paid original unit to a worker whose asking price
is at or below that job's frozen unit price; the accepted ask is stored on the
work unit at claim time so later offer edits cannot re-price in-flight work.
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class WorkerOffer(Base):
    __tablename__ = "worker_offers"
    __table_args__ = (UniqueConstraint("worker_id", "workload_type", name="uq_offer_worker_workload"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    worker_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("workers.id", ondelete="CASCADE"), index=True
    )
    workload_type: Mapped[str] = mapped_column(String(64), index=True)
    min_price_cents: Mapped[int] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
