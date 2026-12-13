# Rate limiting + abuse detection (Sprint 42 hardening)

The coordinator enforces **token-bucket rate limits** in-process (no new
dependencies) and escalates repeated authentication failures into a
temporary source block. This closes the `rate_limiting` public-enrollment
blocker in `/beta/readiness` (now derived from config, like TLS).

## Buckets

| Bucket | Key | Default | Covers |
| --- | --- | ---: | --- |
| Global | source IP | 6000/min | every HTTP route |
| Worker | worker id (path) or bearer-token hash | 600/min | register/heartbeat/claim/result/resources/offers |
| Customer | bearer-token hash or source IP | 600/min | all `/api/v1/*` |

Refill is continuous (capacity = per-minute limit, refilled evenly), so
limits are sustained rates with a one-minute burst allowance. Identity
never stores raw credentials: bearer tokens are keyed by the first 16 hex
chars of their SHA-256, and `/abuse/summary` exposes counts only.

Excess requests get the standard error envelope with HTTP 429:

```json
{"error": {"code": 429, "message": "rate limit exceeded"}}
```

plus a `Retry-After` header (seconds until one token refills, or until an
auth block expires). WebSocket traffic is not HTTP-bucketed (the socket is
already token-authenticated and long-lived).

## Abuse detection (auth-failure escalation)

401/403 responses are counted per source IP in a sliding window
(default: 20 failures / 5 min). At the threshold the source is blocked for
15 minutes — every subsequent HTTP request from it (including `/health`)
returns 429 until expiry. A successful (<400) response clears the failure
window. This catches credential-stuffing and token-probing loops without
any manual intervention.

## Configuration

```text
RATE_LIMIT_ENABLED=true
RATE_LIMIT_GLOBAL_PER_MIN=6000
RATE_LIMIT_WORKER_PER_MIN=600
RATE_LIMIT_CUSTOMER_PER_MIN=600
RATE_LIMIT_AUTH_MAX_FAILURES=20
RATE_LIMIT_AUTH_WINDOW_SECONDS=300
RATE_LIMIT_AUTH_BLOCK_SECONDS=900
```

`0` disables an individual bucket; `RATE_LIMIT_ENABLED=false` disables the
middleware entirely (dev/tests). Complementary Sprint 30 customer quotas
(units/job, in-flight caps) are unchanged — quotas shape legitimate load,
these buckets stop abuse.

## Operator view

`GET /abuse/summary` (unauthenticated in the prototype, like other operator
views): enabled flag, configured limits, and snapshot counters
(`tracked_buckets`, `blocked_sources`, `auth_failure_sources`). No raw IPs
or tokens are ever included.

## Limits of the mechanism (honest scope)

* **Single process.** Buckets live in the coordinator process memory. That
  matches the prototype's single-coordinator/SQLite deployment; a
  multi-process deployment would need a shared store (noted, not built).
* **IP-based source identity** behind NAT/proxies aggregates clients;
  per-worker/customer identity buckets still separate authenticated abuse.
* Operator-endpoint authentication is the **next** hardening item; this
  sprint does not change which routes require auth.

## Exit proof

```powershell
python scripts/rate_limit_demo.py
```

Launches throwaway coordinators with tight limits: claim spam past the
worker bucket returns 429 + `Retry-After`, and repeated bad-auth claims
escalate to a block that also refuses `/health`. Exit 0 only when both
behaviours hold.
