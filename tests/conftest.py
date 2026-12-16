"""Shared fixtures: shorten the world's first-tick peer wait for offline tests.

test_lockstep_fleet.py covers the wait's real behaviour with explicit timeouts.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _short_first_tick_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set a short first-tick wait so harness peers that connect early do not stall."""
    monkeypatch.setenv("ORRERY_FIRST_TICK_WAIT_S", "0.3")
