"""The live smoke flight's scenario text and its checks of a finished run."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from control.smoke import FLIGHTS, problems, with_enable
from sim.scenario_events import load_config

REPO = Path(__file__).resolve().parents[1]
CHIEF = REPO / "sim" / "scenarios" / "chief.toml"


def test_chief_flies_with_a_scheduled_fcs_enable(tmp_path: Path) -> None:
    """The smoke copy of chief loads, and its one event uplinks FCS ENABLE to chief."""
    path = tmp_path / "chief_smoke.toml"
    path.write_text(with_enable(CHIEF.read_text("utf-8"), "chief"), encoding="utf-8")
    _config, events = load_config(path)
    assert len(events) == 1, events
    action = events[0].action.model_dump()
    assert (events[0].at, action["kind"], action["packet"], action["fc"]) == (
        2.0,
        "uplink",
        "FCS_CMD",
        1,
    ), action


def test_a_scenario_with_its_own_sections_is_refused() -> None:
    """Text that already declares external sections is not rewritten."""
    with pytest.raises(ValueError, match="external_sections"):
        with_enable('external_sections = ["events"]\n', "chief")


def _record(status: str = "succeeded", run_status: str = "ok") -> dict[str, Any]:
    return {"status": status, "flight": {"run_status": run_status}, "flight_dir": "x"}


def _timeline(vehicles: list[str], matched: list[str], passed: bool | None) -> dict[str, Any]:
    entries = [
        {"category": "equipment", "vehicle": v, "title": "EQUIPMENT MATCHED: declared=1"}
        for v in matched
    ]
    return {"vehicles": vehicles, "entries": entries, "grade": {"passed": passed}}


def test_a_clean_flight_shows_no_problems() -> None:
    """Run status ok, every spacecraft matched and a passing grade read as clean."""
    lesson = next(f for f in FLIGHTS if f.graded)
    assert problems(lesson, _record(), _timeline(["chief"], ["chief"], True)) == []


def test_each_missing_proof_is_named() -> None:
    """A failed run, an unmatched spacecraft and a failed grade each give one problem."""
    lesson = next(f for f in FLIGHTS if f.graded)
    found = problems(
        lesson,
        _record("failed", "failed"),
        _timeline(["chief", "deputy"], ["chief"], False),
    )
    assert len(found) == 4, found
    assert any(p.startswith("deputy: no EQUIPMENT MATCHED") for p in found), found
