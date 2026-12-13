"""Operator abuse counters (Sprint 42).

Unauthenticated in the prototype, matching the other operator views.
Exposes aggregate counts only — never raw IPs, tokens, or bucket keys.
"""

from fastapi import APIRouter

from app.config import get_settings
from app.services.rate_limit import limiter

router = APIRouter(tags=["abuse"])


@router.get("/abuse/summary")
def abuse_summary() -> dict:
    """Active limits plus tracked/blocked source counters (counts only)."""
    settings = get_settings()
    return {
        "enabled": settings.rate_limit_enabled,
        "limits": {
            "global_per_min": settings.rate_limit_global_per_min,
            "worker_per_min": settings.rate_limit_worker_per_min,
            "customer_per_min": settings.rate_limit_customer_per_min,
            "auth_max_failures": settings.rate_limit_auth_max_failures,
            "auth_window_seconds": settings.rate_limit_auth_window_seconds,
            "auth_block_seconds": settings.rate_limit_auth_block_seconds,
        },
        **limiter.snapshot(),
    }
