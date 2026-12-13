"""Coordinator entrypoint (Sprint 1: config + SQLite + Worker table + logging + error envelope).

Run:
    python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --app-dir apps/coordinator
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.abuse import router as abuse_router
from app.api.api_auth import router as auth_router
from app.api.beta import router as beta_router
from app.api.billing import router as billing_router
from app.api.catalog import router as catalog_router
from app.api.customer_api import router as customer_api_router
from app.api.deps import CaptureBodyMiddleware, RateLimitMiddleware, require_operator
from app.api.economics import router as economics_router
from app.api.health import VERSION
from app.api.health import router as health_router
from app.api.heartbeats import router as heartbeats_router
from app.api.jobs import router as jobs_router
from app.api.marketplace import router as marketplace_router
from app.api.network import router as network_router
from app.api.resources import router as resources_router
from app.api.work import router as work_router
from app.api.workers import router as workers_router
from app.api.ws import router as ws_router
from app.config import get_settings, tls_configuration_error
from app.db import init_db
from packages.protocol.signing import DEV_SIGNING_KEY

settings = get_settings()
logging.basicConfig(
    level=settings.log_level.upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("coordinator")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    tls_error = tls_configuration_error(settings)
    if tls_error is not None:
        log.critical("refusing to start: %s", tls_error)
        raise RuntimeError(tls_error)
    init_db()
    log.info("coordinator up db=%s", settings.database_url)
    if not settings.operator_token:
        from app.config import is_loopback_host

        if not is_loopback_host(settings.coordinator_host):
            log.warning(
                "OPERATOR_TOKEN is unset: operator endpoints are "
                "UNAUTHENTICATED on a non-loopback bind (dev mode). Set "
                "OPERATOR_TOKEN before any non-trusted deployment."
            )
    if settings.workload_signing_key == DEV_SIGNING_KEY:
        log.warning(
            "WORKLOAD_SIGNING_KEY is the dev default: assignments are sealed "
            "but any holder of the default key can forge them. Set a real "
            "secret before any non-test use."
        )
    yield


app = FastAPI(title="CommunityCompute Coordinator", version=VERSION, lifespan=lifespan)
app.add_middleware(CaptureBodyMiddleware)  # Sprint 20: body worker_id for auth binding
app.add_middleware(RateLimitMiddleware)  # Sprint 42: token buckets + abuse blocks (outermost)
app.include_router(health_router)
app.include_router(workers_router)
app.include_router(heartbeats_router)
app.include_router(jobs_router, dependencies=[Depends(require_operator)])
app.include_router(work_router)
app.include_router(resources_router)
app.include_router(network_router, dependencies=[Depends(require_operator)])
app.include_router(economics_router, dependencies=[Depends(require_operator)])
app.include_router(beta_router)
app.include_router(catalog_router)
app.include_router(billing_router, dependencies=[Depends(require_operator)])
app.include_router(abuse_router, dependencies=[Depends(require_operator)])
app.include_router(marketplace_router)
app.include_router(ws_router)
app.include_router(auth_router)
app.include_router(customer_api_router)


def _envelope(code: int, message: object) -> dict:
    return {"error": {"code": code, "message": message}}


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content=_envelope(exc.status_code, exc.detail))


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    _request: Request, exc: RequestValidationError
) -> JSONResponse:
    # Sprint 21: exc.errors() can carry non-serializable context (e.g. the
    # ValueError from a field_validator) — default=str keeps the envelope
    # itself from crashing into a 500.
    import json as _json

    details = _json.loads(_json.dumps(exc.errors(), default=str))
    return JSONResponse(status_code=422, content=_envelope(422, details))


@app.exception_handler(Exception)
async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
    log.exception("unhandled error: %s", exc)
    return JSONResponse(status_code=500, content=_envelope(500, "internal server error"))
