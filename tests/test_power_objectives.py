"""Power and thermal objectives: brownouts, load sheds, switch duty and zone temperature."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from sim.grading import grade_flight
from sim.objectives import parse


def _record(
    tmp_path: Path,
    objective: dict[str, Any],
    pdus: Sequence[dict[str, Any] | None],
    zones: list[float] | None = None,
    onboard: list[str] | None = None,
) -> Path:
    """Write a flight record with one sample per second and one objective."""
    out = tmp_path / "flight"
    out.mkdir()
    body = "\n".join(f"{k} = {json.dumps(v)}" for k, v in objective.items())
    scenario = f'[[spacecraft]]\nname = "chief"\n\n[[objectives]]\n{body}\n'
    (out / "drill.toml").write_text(scenario, encoding="utf-8")
    header = {"format": "orrery-samples", "version": 1, "time_origin_s": 0.0}
    lines = [json.dumps({**header, "spacecraft": ["chief"]})]
    for i, pdu in enumerate(pdus):
        sample = {"pdu": pdu, "zones_c": {} if zones is None else {"bat_zone": zones[i]}}
        lines.append(json.dumps({"t": float(i), "chief": sample}))
    (out / "samples.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if onboard is not None:
        (out / "onboard").mkdir()
        (out / "onboard" / "chief.log").write_text("\n".join(onboard) + "\n", encoding="utf-8")
    return out


def _only(flight: Path) -> dict[str, Any]:
    grade = grade_flight(flight)
    assert grade.get("error") is None, grade
    return grade["objectives"][0]


def _pdu(uv: bool = False, on: tuple[str, ...] = ("obc", "payload")) -> dict[str, Any]:
    return {"undervoltage": uv, "trips": int(uv), "on": list(on)}


BROWNOUT = {"id": "b", "description": "d", "kind": "brownout", "at_most": 0}


def test_a_cutoff_in_the_samples_misses_a_no_brownout_objective(tmp_path: Path) -> None:
    """One undervoltage stretch counts once and fails at_most = 0 at the time it started."""
    pdus = [_pdu(), _pdu(), _pdu(uv=True), _pdu(uv=True), _pdu()]
    result = _only(_record(tmp_path, BROWNOUT, pdus))
    assert (result["status"], result["measured"], result["decided_s"]) == ("missed", 1.0, 2.0)


def test_a_vehicle_without_a_pdu_has_no_brownout_data(tmp_path: Path) -> None:
    """Samples without a PDU grade as no data, not as a pass."""
    result = _only(_record(tmp_path, BROWNOUT, [None, None]))
    assert result["status"] == "no data"


def test_load_sheds_are_counted_from_the_eps_events(tmp_path: Path) -> None:
    """Each EPS LOAD SHED event counts; other EPS events do not."""
    onboard = [
        "EVS Port1 1980-001-00:10:00.0 66/1/EPS 11: LOAD SHED: payload off at 29.9% charge",
        "EVS Port1 1980-001-00:40:00.0 66/1/EPS 12: load restored: payload on at 60.1% charge",
    ]
    objective = {"id": "s", "description": "d", "kind": "load_shed", "at_least": 1}
    result = _only(_record(tmp_path, objective, [_pdu()], onboard=onboard))
    assert (result["status"], result["measured"], result["decided_s"]) == ("met", 1.0, 600.0)


def test_a_load_shed_objective_names_one_bound() -> None:
    """Both bounds, or neither, is refused."""
    base = {"id": "s", "description": "d", "kind": "load_shed"}
    with pytest.raises(ValidationError):
        parse([base])
    with pytest.raises(ValidationError):
        parse([{**base, "at_least": 1, "at_most": 2}])


def test_duty_is_the_share_of_samples_with_the_switch_on(tmp_path: Path) -> None:
    """Payload on for 3 of 4 samples is 75 %, enough for at_least_percent = 70."""
    pdus = [_pdu(), _pdu(on=("obc",)), _pdu(), _pdu()]
    objective = {
        "id": "u",
        "description": "d",
        "kind": "duty",
        "switch": "payload",
        "at_least_percent": 70.0,
    }
    result = _only(_record(tmp_path, objective, pdus))
    assert (result["status"], result["measured"]) == ("met", 75.0)


def test_a_zone_temperature_limit_reads_the_named_zone(tmp_path: Path) -> None:
    """The lowest zone temperature decides an at_least limit."""
    objective = {
        "id": "z",
        "description": "d",
        "kind": "limit",
        "quantity": "zone_temp_c",
        "zone": "bat_zone",
        "at_least": -2.0,
    }
    result = _only(_record(tmp_path, objective, [_pdu()] * 3, zones=[5.0, -3.5, 1.0]))
    assert (result["status"], result["measured"], result["decided_s"]) == ("missed", -3.5, 1.0)


def test_a_zone_goes_with_a_zone_temperature_only() -> None:
    """zone_temp_c needs a zone, and no other quantity takes one."""
    base = {"id": "z", "description": "d", "kind": "limit", "at_least": 0.0}
    with pytest.raises(ValidationError):
        parse([{**base, "quantity": "zone_temp_c"}])
    with pytest.raises(ValidationError):
        parse([{**base, "quantity": "battery_percent", "zone": "bat_zone"}])
