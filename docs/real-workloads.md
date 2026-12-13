# Real workloads, network-isolated (Sprint 44 hardening)

Until Sprint 44 every workload was a deterministic stub (synthetic sums,
pseudo-embeddings, fabricated tiles). `kdf_batch` is the first **real**
workload: batches of scrypt key-derivations — the same memory-hard KDF
real credential stores run — computed with the standard library's
`hashlib.scrypt` (OpenSSL underneath). It is also the first workload that
**only executes inside the network-blocked sandbox**.

## The workload

For each index `i` in a unit's range, the worker derives
`scrypt(material="<seed>:<i>", salt="communitycompute-kdf-v1", N=2^cost,
r=8, p=1, dklen=32)` and returns the hex digests plus a checksum.
Verification is exact (the coordinator re-derives every digest), settlement
is the usual per-verified-original path at the 20c list price (default ask
16c), and duplicates/failures earn nothing — all inherited machinery.

Params: `seed` (default `"cc"`), `cost` (10–16, default 12 — CPU/memory
intensity knob; also the knob that makes the work "real"), and
`probe_network` (canary, below).

## Isolation: three layers, one honest limit

1. **Sandbox-only execution (fail-closed).** The executor refuses to run
   unless the sandbox child marker `CC_SANDBOXED=1` is present. A plain
   (non-`--sandbox`) worker fails the unit closed with a clear error —
   real work never executes unisolated by accident.
2. **Network guard.** The sandbox runner installs the guard
   (`worker/sandbox/guard.py`) before importing any workload code:
   socket construction, `create_connection`, `socketpair`, and DNS
   resolution all raise `PermissionError("network access blocked by
   sandbox …")`. Units that try to phone home fail as units; the worker
   loop and coordinator connection (in the parent process) are unaffected.
3. **Environment scrub.** The child receives an allowlist environment
   (`PATH`, system roots, `PYTHONPATH`, …) plus `CC_SANDBOXED=1`. Parent
   credentials, tokens, and proxy variables never enter a unit.

**Honest limit:** the guard is in-process. It is raised before workload
imports and stops Python-level networking cold (proven by the canary),
but arbitrary native code that bypasses the `socket` module is *not*
contained by it. OS-level egress control — Windows Firewall program rules
or an AppContainer token — remains a deployment step for hostile-code
workloads; the allowlisted, signature-verified workload catalog is the
other half of that posture today. This is the same honesty pattern as the
Sprint 22 sandbox (kernel Job Object + low-integrity where available).

## Canary probe

Submit `kdf_batch` with `"probe_network": true`: the executor attempts a
loopback TCP connect and must fail with the blocked error. The job goes
`failed`; under a broken guard it would either connect (isolation broken,
also failed — but with the "unexpectedly succeeded" error) or, worst case,
complete. The demo asserts the failed outcome live.

## Exit proof

```powershell
python scripts/kdf_isolation_demo.py
```

Throwaway coordinator + a real `worker --sandbox` on this host: a
`kdf_batch` job completes with exact digests, and the canary probe job
fails closed. Exit 0 only when both hold.

## Readiness

`/beta/readiness` derives `real_workloads` from the signed catalog
(`kdf_batch` present ⇒ met). The remaining catalog entries are still
deterministic stubs, and the public decision stays NO-GO until the other
blockers (auto-update, cross-network proof) close.
