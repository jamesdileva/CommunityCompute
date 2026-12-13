# Marketplace (Sprint 38)

This document describes the **two-sided marketplace**: contributors publish
asking prices for their capacity, customers submit prepaid jobs, and the
scheduler matches the two sides. It completes the Sprint 37 paid-compute
loop (`docs/pricing.md`) — Sprint 37 set the list prices and the default
split; Sprint 38 lets each contributor set their own ask.

> **No real money moves.** Settlement uses the same simulated provider and
> append-only ledgers as Sprint 37. The ask changes *who gets how much of an
> already-charged unit price*; it never changes what the customer paid.
> Public self-serve signup and real-money payouts remain non-goals.

## The two sides

```text
Supply (contributors)                Demand (customers)
---------------------                --------------------
worker registers                     customer tops up prepaid balance
worker --offer hello_compute=3       customer submits job (unit price frozen)
        |                                     |
        +----------> PUT /workers/{id}/offers |
                   POST /api/v1/jobs <--------+
                                |
              scheduler leases a paid unit only when ask <= job price
                                |
              worker completes a verified original
                                |
              contributor += ask   network += price - ask
```

* **Supply is independent.** Workers may publish no offer at all: they then
  accept the *default ask* — the Sprint 37 contributor share — so every
  existing worker keeps earning exactly as before.
* **Demand is independent.** Job prices come from the rate card and are
  frozen on `JobCharge` at submit time. There is no per-customer bidding in
  the prototype; the job's frozen unit price is the customer's maximum.

## Matching and settlement

1. At claim time, for each paid **original** unit, the scheduler computes the
   worker's effective ask: the explicit active offer for that workload, else
   the default contributor share.
2. If `ask > job price`, the unit is skipped for that worker (it stays
   queued for someone else). Free/operator-pool jobs have no charge and are
   never gated; duplicate *verification* units are also ungated so results
   can always be checked.
3. The accepted ask is **frozen on the work unit** at claim time. Editing an
   offer afterwards does not re-price work already in flight.
4. On a verified original, settlement pays the contributor the accepted ask
   (clamped to the job price) and the network keeps the remainder
   (`price - ask`): the network fee plus any spread below the list price.
   With no explicit offer this is exactly the Sprint 37 split.
5. Failed/rejected units earn nothing. If a duplicate overturns an original,
   the contributor's share is voided and the network keeps its share (the
   amount then shows as settlement `unallocated_cents`).

## Publishing an ask

Worker (repeatable flag, published after registration; best-effort — a
publishing failure only logs a warning and the worker continues at the
default share):

```text
worker --loop --offer hello_compute=3 --offer image_generate=20
```

Or directly:

```text
PUT    /workers/{worker_id}/offers                 {"workload_type": "hello_compute", "min_price_cents": 3}
DELETE /workers/{worker_id}/offers/{workload_type}
GET    /workers/{worker_id}/offers
```

Asks are integer cents per verified unit, `0..100000`, for a known workload.
Publishing is bearer-bound when worker auth is enabled.

## API

### Operator (unauthenticated in the prototype)

| Method | Path                  | Purpose                                            |
| ------ | --------------------- | -------------------------------------------------- |
| `GET`  | `/marketplace/summary` | Supply asks, demand, settlement, clearing flags  |
| `GET`  | `/workers/{id}/offers` | A worker's explicit asks                          |
| `PUT`  | `/workers/{id}/offers` | Publish/update an ask                             |
| `DELETE` | `/workers/{id}/offers/{workload}` | Remove an ask (revert to default) |

`GET /marketplace/summary` reports `two_sided` (online supply *and* jobs
exist) and `market_clears` (every priced workload has at least one online
supplier whose ask fits the list price), per-workload supply (demand price,
default ask, affordable suppliers, explicit offers, lowest/highest ask),
demand (jobs by status, paid jobs, queued paid units), and settlement totals
from the Sprint 37 ledgers.

### Customer (bearer key)

| Method | Path                  | Purpose                                          |
| ------ | --------------------- | ------------------------------------------------ |
| `GET`  | `/api/v1/marketplace` | Purchasable workloads, prices, supplier counts, own balance/open jobs |

The dashboard **Marketplace** tab shows the operator summary.

## Exit proof

`scripts/marketplace_demo.py` drives the whole loop against a live
coordinator: mint + top up a customer → submit a prepaid job → an
overpriced ask (100c) is skipped → a real worker `--offer hello_compute=3`
executes → assert the contributor is paid exactly the ask, the network keeps
the spread, settlement sums to the charge, and the summary is two-sided and
clearing. Exit code 0 is the proof.

## Explicit non-goals (prototype)

* Auctions, dynamic pricing, or per-customer negotiated rates.
* Real payments, refunds, or contributor payouts (see `docs/pricing.md`).
* Public self-serve signup (enrollment stays operator-controlled).
* Asks affecting free/operator-pool scheduling or verification duplicates.
