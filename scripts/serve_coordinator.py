"""Serve the coordinator with the configured TLS posture (Sprint 41).

Reads COORDINATOR_HOST / COORDINATOR_PORT / COORDINATOR_SSL_CERTFILE /
COORDINATOR_SSL_KEYFILE / ALLOW_INSECURE_HTTP from the environment (or .env)
and runs uvicorn accordingly. The fail-closed guard is checked first: a
non-loopback bind without TLS exits 2 instead of serving plaintext.

    python scripts/serve_coordinator.py                # env-driven
    python scripts/serve_coordinator.py --host 0.0.0.0 --port 8443
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "apps" / "coordinator"))

import uvicorn
from app.config import get_settings, tls_configuration_error
from app.main import app


def ssl_kwargs(settings) -> dict:
    """uvicorn SSL kwargs for the configured cert/key (empty when plain HTTP)."""
    if settings.coordinator_ssl_certfile and settings.coordinator_ssl_keyfile:
        return {
            "ssl_certfile": settings.coordinator_ssl_certfile,
            "ssl_keyfile": settings.coordinator_ssl_keyfile,
        }
    return {}


def guard_error(settings) -> str | None:
    """Startup refusal reason, or None when the configuration may serve."""
    return tls_configuration_error(settings)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Serve the CommunityCompute coordinator (TLS fail-closed)")
    parser.add_argument("--host", default=None,
                        help="bind host override (default: COORDINATOR_HOST)")
    parser.add_argument("--port", type=int, default=None,
                        help="bind port override (default: COORDINATOR_PORT)")
    args = parser.parse_args(argv)

    settings = get_settings()
    host = args.host or settings.coordinator_host
    port = args.port or settings.coordinator_port
    # Re-check the guard against the effective bind host, not just env config.
    effective = settings.model_copy(update={
        "coordinator_host": host, "coordinator_port": port,
    })
    error = guard_error(effective)
    if error is not None:
        print(f"[serve] refusing to start: {error}", file=sys.stderr)
        return 2
    scheme = "https" if ssl_kwargs(settings) else "http"
    print(f"[serve] coordinator on {scheme}://{host}:{port}")
    uvicorn.run(app, host=host, port=port, **ssl_kwargs(settings))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
