"""Sandbox network guard (Sprint 44): no sockets inside the child.

Installed by the sandbox runner *before* any workload code is imported.
It replaces socket construction/connection/DNS entry points with a
``PermissionError`` so network-isolated workloads provably cannot reach
the network from Python. Honest limits (see docs/real-workloads.md): this
is an in-process guard — cooperative against Python-level code and raised
before executor imports — not an OS boundary against native code that
bypasses the socket module. OS-level egress control (firewall rules,
AppContainer) remains a deployment step.
"""

from __future__ import annotations

import socket

BLOCKED_MESSAGE = "network access blocked by sandbox (Sprint 44)"


class _BlockedSocket(socket.socket):
    """A socket that refuses to exist."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        raise PermissionError(BLOCKED_MESSAGE)


def _blocked(*args: object, **kwargs: object) -> None:
    raise PermissionError(BLOCKED_MESSAGE)


def install_network_block() -> None:
    """Irreversibly (for this process) disable socket networking."""
    socket.socket = _BlockedSocket  # type: ignore[misc]
    socket.create_connection = _blocked  # type: ignore[assignment]
    socket.socketpair = _blocked  # type: ignore[assignment]
    socket.getaddrinfo = _blocked  # type: ignore[assignment]
    socket.gethostbyname = _blocked  # type: ignore[assignment]
    socket.gethostbyname_ex = _blocked  # type: ignore[assignment]
    socket.getnameinfo = _blocked  # type: ignore[assignment]
