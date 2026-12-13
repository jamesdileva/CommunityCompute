"""Marketplace endpoints (Sprint 38).

Operator views are unauthenticated in the prototype (matching billing), while
offer publishing is worker-facing and therefore bearer-bound when auth is on.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import authenticate, require_operator
from app.db import get_db
from app.schemas.marketplace import MarketplaceSummary, OfferOut, OfferRequest
from app.services import marketplace
from app.services.marketplace import InvalidOffer, UnknownWorker

router = APIRouter(tags=["marketplace"])


def _offer_dict(row) -> dict:
    return {
        "worker_id": row.worker_id,
        "workload_type": row.workload_type,
        "min_price_cents": row.min_price_cents,
        "active": bool(row.active),
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@router.get("/marketplace/summary", response_model=MarketplaceSummary, dependencies=[Depends(require_operator)])
def get_summary(db: Session = Depends(get_db)) -> dict:
    """Supply asks, demand, settlement, and whether the two sides clear."""
    return marketplace.summary(db)


@router.get("/workers/{worker_id}/offers", response_model=list[OfferOut])
def get_offers(worker_id: str, db: Session = Depends(get_db)) -> list[dict]:
    """A worker's explicit asks (empty list = default-share contributor)."""
    return marketplace.list_offers(db, worker_id)


@router.put("/workers/{worker_id}/offers", response_model=OfferOut)
def put_offer(
    worker_id: str,
    payload: OfferRequest,
    db: Session = Depends(get_db),
    _authed: str | None = Depends(authenticate),
) -> dict:
    """Publish or update an asking price for one workload."""
    try:
        row = marketplace.set_offer(
            db, worker_id, payload.workload_type,
            payload.min_price_cents, active=payload.active,
        )
    except UnknownWorker:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "unknown_worker", "message": "worker is not registered"},
        )
    except InvalidOffer as exc:
        raise HTTPException(
            status_code=422,
            detail={"error": "invalid_offer", "message": str(exc)},
        )
    return _offer_dict(row)


@router.delete("/workers/{worker_id}/offers/{workload_type}")
def delete_offer(
    worker_id: str,
    workload_type: str,
    db: Session = Depends(get_db),
    _authed: str | None = Depends(authenticate),
) -> dict:
    """Remove an ask; the worker reverts to the default contributor share."""
    removed = marketplace.remove_offer(db, worker_id, workload_type)
    if not removed:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "offer_not_found", "message": "no such offer"},
        )
    return {"removed": True, "worker_id": worker_id, "workload_type": workload_type}
