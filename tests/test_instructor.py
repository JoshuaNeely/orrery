"""Instructor faults and the scenario ``[[events]]`` timeline: checks, logging and determinism."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from codegen.eds_sources import CFS
from sim import forge_scenario as fz
from sim.eds_link import available
from sim.faults import catalogue, check_command
from sim.instructor import Instructor
from sim.run_control import RunControl, send_command
from sim.scenario_events import Timeline, check, parse, split

CHIEF = fz.DEFAULT_SCENARIO.parent / "chief.toml"
LESSON = fz.DEFAULT_SCENARIO.parent / "lesson_wheel_failure.toml"

needs_world = pytest.mark.skipif(
    not CFS.is_dir() or not available(), reason="needs fetched cFS and the built EDS database"
)

_CHIEF_DOC: dict[str, Any] = {
    "spacecraft": [
        {
            "name": "chief",
            "effectors": [
                {"type": "reactionWheels", "wheels": [{}, {}, {}]},
                {"type": "thrusters", "thrusters": [{}, {}]},
            ],
            "sensors": [
                {"type": "imuSensor", "name": "imu"},
                {"type": "starTracker"},
                {"type": "coarseSunSensor", "name": "css1"},
            ],
            "power": {"battery": {}},
        }
    ]
}


def test_the_instructor_imports_first_in_a_fresh_interpreter() -> None:
    """A ground script can import sim.instructor before sim.forge_scenario."""
    done = subprocess.run(
        [sys.executable, "-c", "import sim.instructor"],
        capture_output=True,
        text=True,
        check=False,
        cwd=Path(__file__).resolve().parent.parent,
    )
    assert done.returncode == 0, f"importing sim.instructor failed: {done.stderr[-400:]}"


_RW_FAIL = {"kind": "fault", "vehicle": "chief", "component": "rw1", "fault": "fail"}


def test_components_take_scenario_names_and_bskforge_default_names() -> None:
    """Wheels and thrusters are numbered from 1; an unnamed sensor takes bskforge's name."""
    found = catalogue(_CHIEF_DOC["spacecraft"])
    assert list(found["chief"]) == [
        "rw1",
        "rw2",
        "rw3",
        "thr1",
        "thr2",
        "imu",
        "st",
        "css1",
        "battery",
        "fsw",
    ]


@pytest.mark.parametrize(
    ("command", "names"),
    [
        ({"kind": "fault", "vehicle": "deputy", "component": "rw1", "fault": "fail"}, "chief"),
        ({"kind": "fault", "vehicle": "chief", "component": "rw9", "fault": "fail"}, "rw1, rw2"),
        ({"kind": "fault", "vehicle": "chief", "component": "imu", "fault": "stuck"}, "bias"),
        ({"kind": "fault", "vehicle": "chief", "component": "imu", "fault": "bias"}, "rad/s"),
        ({"kind": "link", "vehicle": "chief", "mode": "open"}, "outage"),
        ({"kind": "warp"}, "fault"),
    ],
)
def test_an_unknown_target_is_refused_naming_the_valid_ones(
    command: dict[str, Any], names: str
) -> None:
    """Every refusal names what the run does have."""
    with pytest.raises(ValueError, match=names):
        check_command(command, catalogue(_CHIEF_DOC["spacecraft"]))


def test_a_fault_command_comes_back_in_canonical_form() -> None:
    """Values become floats; a three-axis bias keeps three; a clear without a fault clears all."""
    found = catalogue(_CHIEF_DOC["spacecraft"])
    bias = {"kind": "fault", "vehicle": "chief", "component": "imu", "fault": "bias"}
    assert check_command({**bias, "value": [1, 0, 0]}, found)["value"] == [1.0, 0.0, 0.0]
    clear = check_command({"kind": "clear", "vehicle": "chief", "component": "imu"}, found)
    assert "fault" not in clear


@pytest.mark.parametrize("fault", [None, "reset", "app_kill"])
def test_a_flight_software_clear_is_refused_naming_the_reset_command(fault: str | None) -> None:
    """Clearing an fsw fault is refused before the world, naming `inject <vehicle> fsw reset`."""
    command = {"kind": "clear", "vehicle": "chief", "component": "fsw"}
    if fault is not None:
        command["fault"] = fault
    with pytest.raises(ValueError, match=r"`inject chief fsw reset`") as refused:
        check_command(command, catalogue(_CHIEF_DOC["spacecraft"]))
    assert "ES START_APP" in str(refused.value)


def test_an_event_needs_exactly_one_trigger_and_a_known_action() -> None:
    """``at`` and ``when`` are exclusive; an unknown action kind is a schema error."""
    note = {"kind": "note", "text": "hi"}
    parse([{"at": 1.0, "action": note}])
    with pytest.raises(ValidationError):
        parse([{"action": note}])
    when = {"vehicle": "chief", "field": "rate_dps", "op": "<", "value": 1.0}
    with pytest.raises(ValidationError):
        parse([{"at": 1.0, "when": when, "action": note}])
    with pytest.raises(ValidationError):
        parse([{"at": 1.0, "action": {"kind": "warp"}}])


def test_events_are_split_from_the_scenario_and_checked_against_its_components() -> None:
    """Bskforge sees the document without ``events``; a misnamed target is reported by index."""
    doc = {**_CHIEF_DOC, "events": [{"at": 5.0, "action": {"kind": "note", "text": "x"}}]}
    rest, raw = split(doc)
    assert "events" not in rest and len(raw) == 1
    events = parse(
        [
            {
                "at": 1.0,
                "action": {
                    "kind": "fault",
                    "vehicle": "chief",
                    "component": "rw1",
                    "fault": "fail",
                },
            },
            {
                "at": 2.0,
                "action": {
                    "kind": "fault",
                    "vehicle": "chief",
                    "component": "rw7",
                    "fault": "fail",
                },
            },
        ]
    )
    problems = check(events, catalogue(_CHIEF_DOC["spacecraft"]))
    assert [i for i, _ in problems] == [1], problems


def test_the_timeline_fires_each_event_once_in_file_order() -> None:
    """Timed events fire at the first boundary at or past their time; conditions when they hold."""
    events = parse(
        [
            {"at": 10.0, "action": {"kind": "note", "text": "b"}},
            {"at": 5.0, "action": {"kind": "note", "text": "a"}},
            {
                "when": {"vehicle": "chief", "field": "rate_dps", "op": "<", "value": 1.0},
                "action": {"kind": "note", "text": "slow"},
            },
        ]
    )
    timeline = Timeline(events)
    rate = {"value": 3.0}

    def measure(vehicle: str, field: str) -> float:
        return rate["value"]

    assert timeline.due(4.0, measure) == []
    assert [i for i, _ in timeline.due(5.0, measure)] == [1]
    rate["value"] = 0.5
    assert [i for i, _ in timeline.due(12.0, measure)] == [0, 2]
    assert timeline.due(20.0, measure) == []
    assert timeline.pending() == []


def test_the_lesson_scenario_checks_clean() -> None:
    """The lesson's events name only what its spacecraft has, and bskforge accepts the rest."""
    from sim.scenario_events import load_config

    config, events = load_config(LESSON)
    wheels = [
        w for e in config.spacecraft[0].effectors if e.type == "reactionWheels" for w in e.wheels
    ]
    assert len(wheels) <= 3
    assert check(events, catalogue(list(config.spacecraft))) == []
    kinds = {e.action.kind for e in events}
    assert {"uplink", "fault", "clear", "link", "note"} <= kinds


def _scenario_with(tmp_path: Path, events: str) -> Path:
    path = tmp_path / "chief_events.toml"
    path.write_text(CHIEF.read_text(encoding="utf-8") + events, encoding="utf-8")
    return path


def _fly(path: Path, until: float, endpoint: str | None = None) -> tuple[str, Path, Any]:
    """Fly a standalone world with its timeline; return its digest, events file and world."""
    world = fz.ForgeScenario(path)
    events = path.parent / f"{path.stem}-{until}-{endpoint is not None}.jsonl"
    control = RunControl(endpoint, events)
    instructor = Instructor(world.track_bodies(), world.driver, world.events)
    world.driver.attach_control(control)
    instructor.attach(control)
    try:
        world.run_to(until)
    finally:
        control.close()
        instructor.close()
    return fz.trajectory_sha256(world.rate_history), events, world


_WHEEL_FAIL = """
[[events]]
at = 10.0
action = { kind = "fault", vehicle = "chief", component = "rw1", fault = "fail" }
"""


@needs_world
def test_a_scheduled_wheel_failure_is_logged_at_its_tick_and_the_wheel_spins_down(
    tmp_path: Path,
) -> None:
    """The fault applies at t=10 s, is logged as a scenario event, and the wheel spins down."""
    digest, events, world = _fly(_scenario_with(tmp_path, _WHEEL_FAIL), 30.0)
    record = json.loads(events.read_text().splitlines()[0])
    assert (record["kind"], record["source"], record["event"]) == ("fault", "scenario", 0)
    assert record["sim_time_s"] == pytest.approx(10.0), record
    at_fault = record["result"]["wheel_speed_rads"]
    speeds = world.wheel_speeds
    assert speeds is not None
    now = float(speeds[0])
    assert abs(now) < abs(at_fault), f"rw1 went from {at_fault} to {now} rad/s while failed"
    plain, _, _ = _fly(_scenario_with(tmp_path, ""), 30.0)
    assert digest != plain, "a failed wheel did not change the trajectory"


@needs_world
def test_an_instructor_fault_at_a_tick_equals_the_same_fault_scheduled_there(
    tmp_path: Path,
) -> None:
    """A fault sent while paused at t=10 s matches one scheduled there; reflights match too."""
    scheduled = _scenario_with(tmp_path, _WHEEL_FAIL)
    first, _, _ = _fly(scheduled, 30.0)
    second, _, _ = _fly(scheduled, 30.0)
    assert first == second, "the same scenario and events gave two digests"

    paused = tmp_path / "paused.toml"
    paused.write_text(
        CHIEF.read_text(encoding="utf-8")
        + '\n[[events]]\nat = 10.0\naction = { kind = "pause" }\n',
        encoding="utf-8",
    )
    endpoint = f"ipc://{tmp_path}/control.ipc"
    result: dict[str, Any] = {}
    flight = threading.Thread(
        target=lambda: result.update(
            zip(("digest", "events", "world"), _fly(paused, 30.0, endpoint), strict=True)
        ),
        daemon=True,
    )
    flight.start()
    log = tmp_path / f"{paused.stem}-30.0-True.jsonl"
    deadline = time.monotonic() + 120
    while not (log.is_file() and '"pause"' in log.read_text()):
        assert time.monotonic() < deadline, "the scheduled pause never applied"
        time.sleep(0.05)
    reply = send_command(endpoint, _RW_FAIL, 30.0)
    assert reply.get("ok"), reply
    assert reply["sim_time_s"] == pytest.approx(10.0), f"the fault applied at {reply}"
    send_command(endpoint, {"kind": "resume"}, 30.0)
    flight.join(120)
    assert result["digest"] == first, "an instructor fault and a scheduled one diverged"
    sources = [json.loads(line)["source"] for line in result["events"].read_text().splitlines()]
    assert sources == ["scenario", "instructor", "instructor"], sources
