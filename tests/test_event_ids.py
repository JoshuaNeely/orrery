"""Every flight app's event IDs are unique within the app and follow the _EID naming."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

APPS = Path(__file__).resolve().parent.parent / "cfs_mission" / "mission" / "apps"
EVENT_HEADERS = sorted(p for p in APPS.glob("*/fsw/src/*_events.h") if p.parts[-4] != "sc")


def _event_defines(header: Path) -> list[tuple[str, int]]:
    """The (name, value) of each numeric define in an events header."""
    return [
        (name, int(value))
        for name, value in re.findall(r"^#define\s+(\w+)\s+(\d+)\b", header.read_text(), re.M)
    ]


def test_every_app_has_an_events_header() -> None:
    """The glob finds the events header of each non-upstream app."""
    assert {p.parts[-4] for p in EVENT_HEADERS} == {
        "bsk_link",
        "cam",
        "cf_tcp",
        "eps",
        "fcs",
        "gs_tcp",
        "obc_hk",
        "payload",
        "thermal",
        "tick_sch",
    }


@pytest.mark.parametrize("header", EVENT_HEADERS, ids=lambda p: p.parts[-4])
def test_event_ids_are_unique(header: Path) -> None:
    """No two events in one app share an ID."""
    seen: dict[int, str] = {}
    for name, value in _event_defines(header):
        assert value not in seen, f"{name} and {seen[value]} both use event ID {value}"
        seen[value] = name


@pytest.mark.parametrize("header", EVENT_HEADERS, ids=lambda p: p.parts[-4])
def test_event_ids_end_in_eid(header: Path) -> None:
    """Every event ID define ends in _EID."""
    bad = [name for name, _ in _event_defines(header) if not name.endswith("_EID")]
    assert bad == [], f"{header.name}: event IDs without the _EID suffix: {bad}"
