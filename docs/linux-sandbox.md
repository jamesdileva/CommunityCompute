# Linux sandbox parity (Sprint 45 hardening)

`--sandbox` now isolates on Linux as well as Windows. The dev host for this
project is Windows, so the POSIX path is proven by **GitHub Actions**
(`.github/workflows/ci.yml`: pytest on `windows-latest` **and**
`ubuntu-latest`, plus the dashboard build) — watch the run on each push.

## Parity matrix

| Control | Windows (Sprint 22/44) | Linux/POSIX (Sprint 45) |
| --- | --- | --- |
| Execution boundary | Job Object (memory cap, process cap, kill-on-close) | subprocess runner + `RLIMIT_AS` memory + `RLIMIT_CPU` (applied in-child from scrubbed env) |
| Filesystem integrity | Low-integrity token + labeled work dir (when elevated) | Per-unit temp dir only — **no integrity labels** (documented gap) |
| Process-count cap | Job Object active-process limit | Not enforced (`RLIMIT_NPROC` is per-uid, unsuitable per-unit) |
| Network isolation | Sprint 44 socket guard (in-process) | `unshare --user --map-root-user --net` kernel netns when usable (true egress isolation incl. native code), else the same socket guard — loud fallback printed at spawn |
| Environment | Allowlist scrub + `CC_SANDBOXED=1` | identical |
| Timeout | Parent-enforced kill via job close | Parent `subprocess` timeout kill (+ `RLIMIT_CPU`) |
| `kdf_batch` sandbox-only marker | `CC_SANDBOXED=1` env marker | identical |

Availability is reported through one facade
(`worker.sandbox.sandbox.sandbox_available()`): Job Object on Windows,
resource-module + subprocess on POSIX. Capability discovery and
`worker --status`/`--diagnostics` use it, so the coordinator sees
`sandbox: true` on both platforms.

## Degradation is loud, never silent

* `unshare` missing/unusable → boundary log line says
  `posix: rlimits + network guard (unshare unavailable)`; the in-process
  socket guard still applies.
* Unprivileged user namespaces disabled by the host kernel → same fallback.
* Windows without elevation → Job-Object-only (pre-existing Sprint 22
  behaviour, unchanged).

## Tests

* `apps/worker/tests/test_sandbox_posix.py` — POSIX-only (skipped on
  Windows, proven on the ubuntu CI job): facade availability, hello
  roundtrip, real `kdf_batch` completion through the sandbox marker,
  canary probe blocked, memory rlimit killing a greedy child.
* `test_sandbox_execution.py` — shared roundtrip/parity tests now gate on
  the platform facade, so they run on both OSes in CI; Windows-only
  primitive tests are explicitly `skipif(os.name != "nt")`.

## CI

`.github/workflows/ci.yml` runs on every push/PR:

- **test** (windows-latest + ubuntu-latest, Python 3.12): coordinator +
  worker requirements, full pytest suite.
- **dashboard** (ubuntu-latest, Node 20): `npm ci` + build.

A red ubuntu job is a failed sprint gate, not a footnote: fix forward on
`main` until both matrices are green.
