# Operator authentication (Sprint 43 hardening)

Operator endpoints — the ones that mint credentials, list ledgers, pause
workers, prune data, or read network-wide accounting — require a shared
bearer secret when one is configured:

```text
OPERATOR_TOKEN=<long random secret>   # env or .env, never committed
Authorization: Bearer <OPERATOR_TOKEN>
```

## Behaviour

| `OPERATOR_TOKEN` | Operator endpoints | Startup |
| --- | --- | --- |
| set | 401 without/with-wrong token; 200 with it (constant-time compare) | normal |
| unset | open (prototype dev mode, as before) | loud warning on non-loopback binds |

Wrong-token attempts are ordinary 401s, so the Sprint 42 abuse counter
counts them toward source blocks like any other auth failure.

## Covered surfaces

Enrollment-token mint/list; worker credential list/rotate/revoke; customer
mint + key list/rotate/revoke; operator job submit/list/detail/compatibility;
worker list/detail/pause/resume/reputation/accounting/credits/earnings;
heartbeat and resource-sample reads; network summary/capacity, accounting
entries, credits ledger; billing pricing/network/accounts; marketplace and
abuse summaries; economics report; retention prune (`POST /beta/prune`).

## Public by design (unchanged)

`GET /health`, the public `GET /workloads` catalog, `GET /beta/readiness`,
worker enrollment exchange (`POST /auth/enroll`, bearer is the enrollment
token itself), all worker routes (own bearer credentials when
`AUTH_ENABLED=true`), and all customer `/api/v1/*` routes (own API keys).

## Dashboard

The dashboard header has an **operator token** field (password input,
stored in `localStorage` under `cc_operator_token` on that browser only).
When a token is stored it is sent as `Authorization: Bearer …` on every
dashboard API call; clear the field to remove it. Without a token the
dashboard works exactly as before against a dev-mode coordinator.

## Readiness

`/beta/readiness` carries a derived `operator_auth` checklist item:
`present` when `OPERATOR_TOKEN` is set, `partial` in dev mode. It is a
checklist item, not a public blocker — the invited-beta decision is
unchanged, and public enrollment remains NO-GO until the remaining
blockers (real workloads, auto-update, cross-network proof) close.

## Exit proof

```powershell
python scripts/operator_auth_demo.py
```

Launches a throwaway coordinator with `OPERATOR_TOKEN` set and asserts:
no token → 401, wrong token → 401, correct token → 200 on an operator
route, and `/health` open without any token. Exit 0 only when all hold.
