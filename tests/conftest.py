"""Shared fixtures: a short first-tick peer wait and free loopback link endpoints.

test_lockstep_fleet.py covers the wait's real behaviour with explicit timeouts.
"""

from __future__ import annotations

import socket
from collections.abc import Callable

import pytest


def free_tcp_ports(count: int) -> list[int]:
    """``count`` distinct loopback TCP ports that were free when this returned."""
    held = [socket.socket(socket.AF_INET, socket.SOCK_STREAM) for _ in range(count)]
    try:
        for sock in held:
            sock.bind(("127.0.0.1", 0))
        return [sock.getsockname()[1] for sock in held]
    finally:
        for sock in held:
            sock.close()


@pytest.fixture()
def free_ports() -> Callable[[int], list[int]]:
    """The free_tcp_ports helper, for tests that need bare port numbers."""
    return free_tcp_ports


@pytest.fixture()
def link_ports() -> dict[str, str]:
    """Free loopback endpoints for one lockstep link (sensor, cmd, truth, echo)."""
    names = ("sensor", "cmd", "truth", "echo")
    return {
        name: f"tcp://127.0.0.1:{port}"
        for name, port in zip(names, free_tcp_ports(len(names)), strict=True)
    }


@pytest.fixture(autouse=True)
def _short_first_tick_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set a short first-tick wait so harness peers that connect early do not stall."""
    monkeypatch.setenv("ORRERY_FIRST_TICK_WAIT_S", "0.3")
