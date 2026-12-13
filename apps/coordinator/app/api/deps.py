"""Bearer-token auth (Sprint 20).

    Authorization: Bearer <token>

`authenticate` verifies the bearer credential and returns the authenticated
worker id (or None when auth is disabled — the pre-Sprint-20 LAN dev flow).
Every worker-facing route applies it, including the WebSocket socket (same
rules: 401 on missing/invalid/revoked; a token valid but for a *different*
worker id never claims as someone else). Revocation is per-call: a revoked
token stops working on its next request.

Routes that name the worker in the *body* (`POST /workers/register`,
`POST /work/{id}/result`) can't be checked from `path_params` alone, so a tiny
middleware (`CaptureBodyMiddleware`) stashes the parsed JSON body on
`request.state.body` — the dependency then compares the bearer's worker
against either the path param or the body's `worker_id`.
"""

import hashlib
import hmac
import json
import math

from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import get_settings
from app.db import get_db
from app.services.auth import verify_credential
from app.services.rate_limit import limiter


class CaptureBodyMiddleware(BaseHTTPMiddleware):
    """Cache parsed JSON bodies so `authenticate` can read `worker_id`.

    Reading the body in a dependency would consume the stream for FastAPI's
    own Pydantic parsing; the middleware re-wraps receive so both see it.
    """

    async def dispatch(self, request: Request, call_next):
        if request.method in ("POST", "PUT", "PATCH"):
            try:
                body = await request.body()
                request.state.body = json.loads(body) if body else {}
                sent = {"done": False}

                async def receive():
                    if sent["done"]:
                        return {"type": "http.disconnect"}
                    sent["done"] = True
                    return {"type": "http.request", "body": body, "more_body": False}

                request._receive = receive
            except Exception:  # noqa: BLE001 - non-JSON bodies: FastAPI reports 422
                request.state.body = {}
        return await call_next(request)


def _identity_key(request: Request, source: str) -> str | None:
    """Rate-limit identity for a request (never a raw credential).

    Bearer tokens are hashed (first 16 hex chars of SHA-256); worker ids
    come from the path; everything else falls back to the source IP.
    Returns None for traffic that only gets the global bucket.
    """
    path = request.url.path
    token = extract_bearer(request)
    if token:
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
        kind = "customer" if path.startswith("/api/v1") else "worker"
        return f"{kind}:token:{digest}"
    parts = [p for p in path.split("/") if p]
    if path.startswith("/api/v1"):
        return f"customer:ip:{source}"
    if len(parts) >= 2 and parts[0] in ("workers", "work") \
            and parts[1] != "register":
        return f"worker:{parts[1]}"
    if parts and parts[0] in ("workers", "work"):
        return f"worker:ip:{source}"
    return None


def _too_many_requests(retry_after_s: float, message: str) -> JSONResponse:
    seconds = max(1, math.ceil(retry_after_s))
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={"error": {"code": 429, "message": message}},
        headers={"Retry-After": str(seconds)},
    )


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Token-bucket limiting + auth-failure blocks (Sprint 42).

    Order per request: temporary auth block -> global per-IP bucket ->
    per-identity bucket (worker/customer) -> downstream. 401/403 responses
    feed the abuse counter; successes clear it.
    """

    async def dispatch(self, request: Request, call_next):
        if request.scope.get("type") != "http":
            return await call_next(request)
        settings = get_settings()
        if not settings.rate_limit_enabled:
            return await call_next(request)
        source = request.client.host if request.client else "unknown"

        blocked_for = limiter.auth_retry_after(source)
        if blocked_for > 0:
            return _too_many_requests(
                blocked_for,
                "source temporarily blocked after repeated authentication "
                "failures",
            )
        allowed, retry = limiter.allow(
            f"global:{source}", settings.rate_limit_global_per_min)
        if not allowed:
            return _too_many_requests(retry, "rate limit exceeded (global)")
        identity = _identity_key(request, source)
        if identity is not None:
            per_min = (settings.rate_limit_customer_per_min
                       if identity.startswith("customer:")
                       else settings.rate_limit_worker_per_min)
            allowed, retry = limiter.allow(identity, per_min)
            if not allowed:
                return _too_many_requests(retry, "rate limit exceeded")

        response = await call_next(request)
        if response.status_code in (401, 403):
            limiter.record_auth_failure(
                source,
                settings.rate_limit_auth_max_failures,
                settings.rate_limit_auth_window_seconds,
                settings.rate_limit_auth_block_seconds,
            )
        elif response.status_code < 400:
            limiter.record_auth_success(source)
        return response


def _unauthorized(message: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={"error": "unauthorized", "message": message},
        headers={"WWW-Authenticate": "Bearer"},
    )


def extract_bearer(request: Request) -> str | None:
    """`Authorization: Bearer <token>` -> token or None."""
    header = request.headers.get("Authorization") or ""
    if not header.lower().startswith("bearer "):
        return None
    token = header[7:].strip()
    return token or None


def authenticate(request: Request, db: Session = Depends(get_db)) -> str | None:
    """Authenticated worker_id, or None when `AUTH_ENABLED=false`.

    Raises 401 for a missing/blank bearer, an unknown token, a revoked
    credential, or a token whose worker doesn't match the request's target
    worker (`worker_id` in the path params or JSON body).
    """
    if not get_settings().auth_enabled:
        return None
    token = extract_bearer(request)
    if not token:
        raise _unauthorized("missing bearer token")
    credential = verify_credential(db, token)
    if credential is None:
        raise _unauthorized("invalid or revoked token")
    target = request.path_params.get("worker_id")
    if not target:
        body = getattr(request.state, "body", None)
        if isinstance(body, dict):
            target = body.get("worker_id")
    if target and credential.worker_id != str(target):
        raise _unauthorized("token does not match this worker")
    return credential.worker_id


def require_operator(request: Request) -> str | None:
    """Operator-endpoint gate (Sprint 43).

    When OPERATOR_TOKEN is set, the request must carry it as a Bearer token
    (constant-time compare; 401 otherwise). When unset, returns None —
    the prototype dev mode (startup warns on non-loopback binds).
    """
    configured = get_settings().operator_token
    if not configured:
        return None
    presented = extract_bearer(request) or ""
    if not presented or not hmac.compare_digest(presented, configured):
        raise _unauthorized("operator authentication required")
    return "operator"
