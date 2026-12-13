"""Marketplace API schemas (Sprint 38)."""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.services.marketplace import MAX_ASK_CENTS


class OfferRequest(BaseModel):
    workload_type: str = Field(min_length=1, max_length=64)
    min_price_cents: int = Field(ge=0, le=MAX_ASK_CENTS)
    active: bool = True


class OfferOut(BaseModel):
    worker_id: str
    workload_type: str
    min_price_cents: int
    active: bool
    updated_at: str | None = None


class SupplyEntry(BaseModel):
    workload_type: str
    demand_price_cents: int
    default_ask_cents: int
    suppliers: int
    explicit_offers: int
    lowest_ask_cents: int | None = None
    highest_ask_cents: int | None = None


class DemandOut(BaseModel):
    jobs: int
    by_status: dict[str, int]
    paid_jobs: int
    queued_paid_units: int
    queued_by_workload: dict[str, int]


class SettlementOut(BaseModel):
    charged_cents: int
    contributor_cents: int
    network_cents: int
    unallocated_cents: int


class MarketplaceSummary(BaseModel):
    two_sided: bool
    market_clears: bool
    currency: str
    network_fee_percent: int
    workers_online: int
    workers_total: int
    supply: list[SupplyEntry]
    demand: DemandOut
    settlement: SettlementOut


class CustomerWorkload(BaseModel):
    workload_type: str
    price_cents_per_unit: int
    suppliers: int
    lowest_ask_cents: int | None = None


class CustomerMarketplace(BaseModel):
    currency: str
    network_fee_percent: int
    balance_cents: int
    open_jobs: int
    workloads: list[CustomerWorkload]
