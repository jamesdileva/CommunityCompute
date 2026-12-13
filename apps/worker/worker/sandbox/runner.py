"""Sandboxed unit runner (Sprint 22): child-process entry point.

Protocol: one JSON assignment on stdin (a single line), one JSON result on
stdout (a single line). Process exit code is 0 on a `completed` result and
1 otherwise, so the parent can treat a crash as a failed unit.

The child runs `run_unit` — the same executor registry the worker loop
uses — but inside the sandboxed process with an injected `work_dir`.
"""

from __future__ import annotations

import json
import os
import socket
import sys


def _apply_posix_limits() -> None:
    """Sprint 45: apply rlimits from the scrubbed env (POSIX only).

    The parent passes CC_SANDBOX_MEMORY_BYTES / CC_SANDBOX_CPU_SECONDS;
    values that cannot be applied (hard limits already lower, invalid)
    are ignored — the parent timeout still bounds wall time.
    """
    if os.name != "posix":
        return
    try:
        import resource
    except ImportError:
        return
    for var, limit in (("CC_SANDBOX_MEMORY_BYTES", resource.RLIMIT_AS),
                       ("CC_SANDBOX_CPU_SECONDS", resource.RLIMIT_CPU)):
        try:
            value = int(os.environ.get(var, "") or 0)
        except ValueError:
            continue
        if value > 0:
            try:
                resource.setrlimit(limit, (value, value))
            except (ValueError, OSError):
                pass


def main() -> int:
    line = sys.stdin.readline()
    if not line.strip():
        print(json.dumps({"status": "failed", "error": "empty assignment"}))
        return 1
    try:
        assignment = json.loads(line)
    except json.JSONDecodeError as exc:
        print(json.dumps({"status": "failed", "error": f"bad assignment json: {exc}"}))
        return 1

    work_dir = assignment.get("work_dir")
    if not work_dir:
        print(json.dumps({"status": "failed", "error": "assignment missing work_dir"}))
        return 1

    _apply_posix_limits()

    # Sprint 44: block all networking before any workload code is imported.
    from worker.sandbox.guard import install_network_block

    install_network_block()

    # Canary (Sprint 44): probe units must fail closed. The connect attempt
    # lives here in platform code — workload modules may not import socket
    # (Sprint 21 static boundary). Under the guard this raises immediately.
    if (assignment.get("params") or {}).get("probe_network") is True:
        try:
            sock = socket.create_connection(("127.0.0.1", 9), timeout=2)
        except Exception as exc:  # noqa: BLE001 - the block is the point
            print(json.dumps({"status": "failed",
                              "error": f"network probe blocked: {exc}"}))
            return 1
        sock.close()
        print(json.dumps({"status": "failed",
                          "error": "network probe unexpectedly succeeded "
                                   "(isolation broken)"}))
        return 1

    from worker.execution.registry import run_unit

    sleep_seconds = assignment.get("sleep_seconds")
    if sleep_seconds:
        # Deliberate test hook: time-box proof (never set by real payloads).
        import time as _time

        _time.sleep(float(sleep_seconds))
    alloc_mb = assignment.get("alloc_mb")
    if alloc_mb:
        # Deliberate test hook: memory-cap proof. Allocates AND touches the
        # pages (untouched virtual memory is never committed, so touching is
        # what actually trips the job's memory cap).
        chunk = bytearray(1024 * 1024)
        pages = []
        for _ in range(int(alloc_mb)):
            pages.append(bytearray(chunk))
            pages[-1][::4096] = b"\x01" * (len(pages[-1]) // 4096)
        _HOLD.append(pages)
    result = run_unit(assignment, work_root=None)
    payload = {
        "status": result.status,
        "value": result.value,
        "output_hash": result.output_hash,
        "error": result.error,
        "execution_ms": result.execution_ms,
        "metrics": result.metrics,
    }
    print(json.dumps(_jsonable(payload)))
    return 0 if result.status == "completed" else 1


def _jsonable(value: object) -> object:
    """Best-effort JSON scrub for exotic values (never raises)."""
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return json.loads(json.dumps(value, default=str))


# Holds greedy allocations alive for the memory-cap proof (test hook only).
_HOLD: list = []


if __name__ == "__main__":
    sys.exit(main())
