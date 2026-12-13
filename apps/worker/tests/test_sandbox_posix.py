"""Sprint 45: POSIX sandbox parity (Linux) — runs on GitHub Actions ubuntu.

Skipped wholesale on Windows (this dev host); the Linux CI job is the proof.
Covers: facade availability, hello roundtrip, real kdf workload through the
sandbox marker, canary probe blocked by the network guard/netns, and the
memory rlimit killing a greedy child.
"""

import os

import pytest

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="POSIX sandbox path only (Linux CI)")

from worker.execution.registry import run_unit
from worker.sandbox import sandbox

from packages.protocol.signing import DEV_SIGNING_KEY, sign_manifest
from packages.protocol.workloads import attach_signed_definition

BASE = {
    "protocol_version": "0.1.0-sprint6",
    "work_unit_id": "u1",
    "job_id": "j1",
    "workload_type": "hello_compute",
    "range_start": 1,
    "range_end": 10,
    "params": {"op": "sum"},
}


def sealed(assignment: dict | None = None) -> dict:
    base = dict(BASE if assignment is None else assignment)
    base["manifest_signature"] = sign_manifest(base, DEV_SIGNING_KEY)
    return attach_signed_definition(base, DEV_SIGNING_KEY)


def test_posix_facade_available():
    assert sandbox.sandbox_available() is True
    assert sandbox._posix_available() is True
    assert isinstance(sandbox._unshare_available(), bool)
    prefix = sandbox._posix_prefix()
    assert isinstance(prefix, list)
    if prefix:
        assert prefix[0] == "unshare" and "--net" in prefix


def test_posix_roundtrip_completes():
    result = run_unit(sealed(), sandboxed=True, time_limit=60.0)
    assert result.status == "completed"
    assert result.value == 55  # sum 1..10


def test_posix_kdf_completes_in_sandbox():
    assignment = sealed({**BASE, "workload_type": "kdf_batch",
                         "range_start": 1, "range_end": 3,
                         "params": {"seed": "cc", "cost": 10}})
    result = run_unit(assignment, sandboxed=True, time_limit=60.0)
    assert result.status == "completed"
    assert result.value["count"] == 3
    assert len(result.value["digests"]) == 3


def test_posix_probe_blocked():
    assignment = sealed({**BASE, "workload_type": "kdf_batch",
                         "range_start": 1, "range_end": 1,
                         "params": {"seed": "cc", "cost": 10,
                                    "probe_network": True}})
    result = run_unit(assignment, sandboxed=True, time_limit=60.0)
    assert result.status == "failed"
    assert "blocked" in (result.error or "")


def test_posix_memory_cap_kills_greedy_child():
    greedy = sealed()
    greedy["alloc_mb"] = 200
    result = sandbox.run_in_sandbox(greedy,
                                     memory_bytes=48 * 1024 * 1024,
                                     time_limit=30.0)
    assert result["status"] == "failed"
