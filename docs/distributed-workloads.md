# Distributed workloads (Sprint 39, W2)

Sprint 39 explores **W2 — distributed/coordinated workloads** (architecture
§4): work that is parallel across workers but needs a *limited
synchronization* point before the result exists. W3 (tightly-coupled model
parallelism / distributed training) remains a research non-goal.

## `distributed_linreg` — coordinated reduction

The first W2 workload is a one-step **distributed linear regression** over a
deterministic synthetic dataset — the sufficient-statistics primitive behind
federated averaging / a distributed Newton fine-tuning step:

```text
dataset points (x_i, y_i)     generated deterministically from the index
        |
        +-- shard 1 --> worker partials {n, sx, sy, sxx, sxy, syy}
        +-- shard 2 --> worker partials {n, sx, sy, sxx, sxy, syy}
        +-- shard 3 --> worker partials {n, sx, sy, sxx, sxy, syy}
                              |
                    coordinator barrier-reduce (exact integer sums)
                              |
                    solve normal equations -> {slope, intercept, sse, r2}
```

Properties that make it W2 rather than W1:

* **Barrier.** The final coefficients exist only once *every* shard partial
  is verified — the aggregate appears exactly at the all-completed barrier
  (`aggregate_job` coordination block) and not before.
* **O(1) synchronization payload.** Each worker returns six integers
  (~100 bytes on the wire) no matter how large its shard is; raw data never
  leaves the worker. Coordination cost is therefore independent of dataset
  size — the property that makes the pattern useful.
* **Limited synchronization.** Exactly one barrier per job: no worker talks
  to another worker, and no iterative all-reduce is needed for this
  one-step primitive.

Exactness is preserved end to end: partials are integers, the coordinator
re-derives each expected partial and rejects mismatches
(`failure_kind=value_mismatch`), and the reduction solves with exact
rational arithmetic (`fractions.Fraction`) before rounding the final
coefficients for display. Sharding is provably neutral — sufficient
statistics are additive, so N shards reduce to the identical result as one
unit (pinned by tests).

Params (signed definition v1): `seed` (default 1), `true_slope` (3),
`true_intercept` (7), `rounds` (hash-mixing rounds per point, default 1;
also a crude compute-intensity knob). Price: **15c/unit** in the default
rate card — a unit is one shard's partials, paid like any other verified
original (default ask 12c, network 3c at the 20% fee).

## Measured overhead (exit proof)

`scripts/coordinated_reduction_demo.py` runs the same 360,000-point dataset
twice against a live coordinator — once as a single unit on one worker,
once as 3 shard units on 3 worker processes — and asserts identical
coefficients, speedup ≥ 1.25×, and coordination overhead ≤ 60% of the
distributed wall time, where

```text
overhead = wall_distributed − wall_baseline / shards
```

Measured on the prototype host (Ryzen 5 5500, 6c/12t; all processes on one
machine; best-of-2 walls per phase):

| Run | Baseline (1 worker) | Distributed (3 workers) | Speedup | Overhead |
| --- | ------------------: | ----------------------: | ------: | -------: |
| 1   |            9.462 s  |                6.800 s  |  1.39×  |   53.6%  |
| 2   |            9.188 s  |                7.216 s  |  1.27×  |   57.6%  |

Both runs: slope 3.0000361848, intercept 7.0068406902 (true 3 / 7), exact
match between arms. Exit 0 both times.

Honest caveats:

* Single-shot walls vary on a shared desktop host (one un-averaged sample
  measured 0.91× during development); the demo therefore uses best-of-2.
* The measured overhead includes the coordinator's exact-verification
  recompute of every shard — serial CPU work of the same order as the total
  worker compute, paid in *both* arms. On a LAN deployment the workers'
  compute still parallelizes across machines while verification remains
  coordinator-side; the O(1) partial payload is what keeps the *network*
  coordination cost negligible as shards grow.
* Workers running as processes on one host contend for the same cores the
  coordinator verifies on; a multi-machine fleet would show a cleaner
  compute speedup. No such claim is made from this data.

## What did not change

* No protocol/message changes: `distributed_linreg` rides the existing
  claim/result/aggregate path, leases, retries, duplicate verification,
  quotas, and Sprint 37/38 settlement.
* No W3 work: no model parallelism, no gradient all-reduce loops, no
  worker-to-worker communication.

## Exit proof

```text
python scripts/coordinated_reduction_demo.py --coordinator-url http://127.0.0.1:8000
```

Operator (free-pool) jobs are used so the proof is not bounded by the
prototype per-customer unit quotas; the paid path for this workload is
covered by `apps/coordinator/tests/test_distributed_linreg.py`.
