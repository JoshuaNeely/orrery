"""Pointing modes: the mode catalogue, the SET_POINTING payload, and the world applying requests.

The catalogue numbers a vehicle's ``[[spacecraft.fsw.modes]]`` 1..N and lays their runtime
parameters into six ``Params`` slots; fcs checks commands against the same catalogue in
``orrery_tables.h``. The world applies a ``POINT`` frame at a tick boundary and reports the
tracking error in the 88 B ``GUIDANCESTATE`` row.
"""

from __future__ import annotations

import math
import re
import struct
from pathlib import Path

import pytest

from codegen import emit_tables
from sim import forge_scenario as fz
from sim.eds_link import PointingCommand, _lib, available, entry
from sim.ground_commands import packets as command_packets
from sim.ground_commands import payload_bytes
from sim.pointing_modes import (
    SET_POINTING_LAYOUT,
    PointingError,
    by_id,
    by_name,
    catalogue,
    default_mode_id,
    set_pointing_payload,
)
from sim.scenario_events import load_config

REPO = Path(__file__).resolve().parents[1]
LESSON = REPO / "sim" / "scenarios" / "lesson_wheel_failure.toml"
PAIR_OPS = REPO / "sim" / "scenarios" / "pair_ops.toml"
HOLD = [0.1, -0.05, 0.2]


def _modes(path: Path, vehicle: str):  # noqa: ANN202 - list of PointingMode
    config, _ = load_config(path)
    return catalogue(config, vehicle)


def test_mode_ids_follow_scenario_order_and_agree_across_lesson_and_pair_ops() -> None:
    """Both chiefs number sun_safe, inertial_hold and nadir 1, 2, 3: one procedure serves both."""
    lesson = [(m.id, m.name) for m in _modes(LESSON, "chief")]
    pair = [(m.id, m.name) for m in _modes(PAIR_OPS, "chief")]
    assert lesson == [(1, "sun_safe"), (2, "inertial_hold"), (3, "nadir")]
    assert pair[:3] == lesson and pair[3] == (4, "track_deputy")
    assert _modes(PAIR_OPS, "deputy") == []
    config, _ = load_config(PAIR_OPS)
    assert default_mode_id(config, "chief") == 4
    assert default_mode_id(config, "deputy") == 0


def test_parameters_fill_slots_in_order_and_vehicles_travel_as_numbers() -> None:
    """A 3-vector takes three slots and a vehicle its 1-based scenario position."""
    modes = _modes(PAIR_OPS, "chief")
    hold = by_name(modes, "inertial_hold")
    assert hold.pack({"sigma_R0N": HOLD}, ["chief", "deputy"]) == HOLD
    assert hold.unpack(HOLD, 3, ["chief", "deputy"]) == {"sigma_R0N": HOLD}
    track = by_name(modes, "track_deputy")
    assert track.pack({"target": "deputy"}, ["chief", "deputy"]) == [2.0]
    assert track.unpack([2.0], 1, ["chief", "deputy"]) == {"target": "deputy"}
    assert hold.pack({}, ["chief", "deputy"]) == []
    assert hold.unpack([], 0, ["chief", "deputy"]) == {}


@pytest.mark.parametrize(
    ("mode", "values", "message"),
    [
        ("inertial_hold", {"sigma_R0N": [1.5, 0.0, 0.0]}, r"sigma_R0N: 1.5 outside \[-1, 1\]"),
        ("inertial_hold", {"sigma": [0.0, 0.0, 0.0]}, "has no parameter 'sigma'"),
        ("inertial_hold", {"sigma_R0N": [0.0, 0.0]}, "needs 3 numbers"),
        ("track_deputy", {"target": "moon"}, "not a spacecraft of this scenario"),
        ("nadir", {"target": "deputy"}, "has no parameter 'target'"),
    ],
)
def test_a_bad_parameter_is_refused_naming_it(mode: str, values: dict, message: str) -> None:
    """Range, name, shape and vehicle errors each say which parameter is wrong."""
    with pytest.raises(PointingError, match=message):
        by_name(_modes(PAIR_OPS, "chief"), mode).pack(values, ["chief", "deputy"])


def test_unknown_modes_and_counts_are_refused() -> None:
    """A mode id or name outside the catalogue, or a partial parameter set, is an error."""
    modes = _modes(LESSON, "chief")
    with pytest.raises(PointingError, match=r"no mode id 9; ids are 1\.\.3"):
        by_id(modes, 9)
    with pytest.raises(PointingError, match="no mode 'nadr'"):
        by_name(modes, "nadr")
    with pytest.raises(PointingError, match="takes 3 parameter values, got 2"):
        by_name(modes, "inertial_hold").unpack([0.0, 0.0], 2, ["chief"])


def test_the_set_pointing_payload_matches_the_cosmos_layout() -> None:
    """The packer, the generic uplink packer and the EDS packet agree byte for byte."""
    packet = command_packets()["FCS_SET_POINTING"]
    payload = set_pointing_payload(2, HOLD)
    assert len(payload) == SET_POINTING_LAYOUT.size == packet.total_bytes() - 8 == 56
    assert payload == struct.pack("<BB6x6d", 2, 3, *HOLD, 0.0, 0.0, 0.0)
    generic = payload_bytes(packet, {"ModeId": 2, "ParamCount": 3, "Params": HOLD})
    assert generic == payload


def test_the_generic_uplink_packer_takes_state_names_and_refuses_unknown_fields() -> None:
    """``args`` fields are EDS names; enumerated fields take their state names."""
    packet = command_packets()["FCS_SET_CONTROL_MODE"]
    assert payload_bytes(packet, {"ControlMode": "POINTING", "Mode": "DISABLE"}) == struct.pack(
        "<BB6xQ", 1, 2, 0
    )
    with pytest.raises(ValueError, match="no payload field 'Owner'"):
        payload_bytes(packet, {"Owner": 1})
    with pytest.raises(ValueError, match="Mode has no state 'GROUND'"):
        payload_bytes(packet, {"Mode": "GROUND"})


def test_the_firmware_catalogue_holds_every_mode_and_its_bounds() -> None:
    """orrery_tables.h names each mode with its slot count, ranges and whole-number flags."""
    header = emit_tables.vehicle_header(PAIR_OPS, "chief")
    assert "#define ORRERY_FCS_POINTING_MODE_COUNT 4u" in header
    rows = re.findall(r'\{"(\w+)", (\d)u, \{([^}]*)\}, \{([^}]*)\}, \{([^}]*)\}\}', header)
    assert [(name, int(count)) for name, count, *_ in rows] == [
        ("sun_safe", 0),
        ("inertial_hold", 3),
        ("nadir", 0),
        ("track_deputy", 1),
    ]
    _, _, low, high, whole = rows[3]
    assert low.split(", ")[0] == "1.0" and high.split(", ")[0] == "2.0"
    assert whole.split(", ")[0] == "1u"
    deputy = emit_tables.vehicle_header(PAIR_OPS, "deputy")
    assert "#define ORRERY_FCS_POINTING_MODE_COUNT 0u" in deputy
    assert "SLEW_DONE_DEG 0.5" in deputy


@pytest.mark.skipif(not available(), reason="edslink/build.sh has not built the EDS database")
def test_the_world_applies_a_request_and_reports_the_tracking_error() -> None:
    """A POINT frame switches the reference; GUIDANCESTATE shows it applied and converging."""
    world = fz.ForgeScenario(LESSON, lockstep=False)
    body = world.body
    try:
        assert body.has_sim_guidance and body.pointing_mode == "sun_safe"
        assert body.apply_pointing(PointingCommand(10.0, 10, 1, 2, tuple(HOLD))) == "applied"
        world.run_to(400.0)
        state = _guidance(body.guidance_state_bytes(400.0, 400))
        assert state["ActiveMode"] == 2 and state["LastSeq"] == 1 and state["LastResult"] == 1
        assert state["Engaged"] == 1 and state["ReferenceValid"] == 1
        assert state["AttErrorDeg"] < 1.0, f"error {state['AttErrorDeg']:.2f} deg after 400 s"
        assert state["TimeInModeS"] == 400.0, "the request applied before the first tick"

        assert body.apply_pointing(PointingCommand(400.0, 400, 2, 9, ())) == "refused"
        assert body.apply_pointing(PointingCommand(400.0, 400, 3, 2, (0.0, 0.0))) == "refused"
        state = _guidance(body.guidance_state_bytes(400.0, 400))
        assert state["ActiveMode"] == 2 and state["LastSeq"] == 3 and state["LastResult"] == 2
        assert body.pointing_stats == {"applied": 1, "refused": 2}

        assert body.apply_pointing(PointingCommand(400.0, 400, 4, 3, ())) == "applied"
        world.run_to(401.0)
        error_deg, _rate, valid = body.tracking_error()
        assert valid and error_deg > 5.0, f"nadir should start off the reference, got {error_deg}"
    finally:
        world.close()


def _guidance(payload: bytes) -> dict[str, float]:
    obj = entry("BSK_LINK/GuidanceState")(_lib().PackedObject(payload))
    names = (
        "ActiveMode",
        "TimeInModeS",
        "AttErrorDeg",
        "RateErrorDps",
        "ReferenceValid",
        "Saturated",
        "Engaged",
        "LastSeq",
        "LastResult",
    )
    out = {name: obj[name]() for name in names}
    assert all(math.isfinite(float(v)) for v in out.values())
    return out


@pytest.mark.parametrize("path", sorted((REPO / "sim" / "scenarios").glob("*.toml")), ids=str)
def test_every_scenario_loads_in_plain_bskforge(path: Path) -> None:
    """A scenario with [[events]] or [[objectives]] declares them in external_sections."""
    from bskforge import load_scenario

    load_scenario(path)


def test_scenario_actions_check_pointing_and_uplink_arguments() -> None:
    """``pointing`` needs a mode name; ``uplink`` args are numbers, state names or number lists."""
    from sim.faults import check_command

    found = {"chief": {}}
    point = {"kind": "pointing", "vehicle": "chief", "mode": "inertial_hold"}
    assert check_command({**point, "params": {"sigma_R0N": HOLD}}, found)["params"] == {
        "sigma_R0N": HOLD
    }
    with pytest.raises(ValueError, match="mode name"):
        check_command({**point, "mode": "Inertial Hold"}, found)
    uplink = {"kind": "uplink", "vehicle": "chief", "packet": "FCS_SET_CONTROL_MODE"}
    args = {"ControlMode": "POINTING", "Mode": 2}
    assert check_command({**uplink, "args": args}, found)["args"] == args
    assert "args" not in check_command(uplink, found)
    with pytest.raises(ValueError, match="needs a number, a state name or numbers"):
        check_command({**uplink, "args": {"Mode": [True]}}, found)


@pytest.mark.skipif(not available(), reason="edslink/build.sh has not built the EDS database")
def test_the_error_is_invalid_until_the_new_mode_has_run() -> None:
    """At the boundary that applies a switch, the old mode's error is not reported as new."""
    world = fz.ForgeScenario(LESSON, lockstep=False)
    body = world.body
    try:
        world.run_to(5.0)
        assert body.tracking_error()[2]
        body.apply_pointing(PointingCommand(5.0, 5, 1, 3, ()))
        assert body.tracking_error() == (0.0, 0.0, False)
        assert _guidance(body.guidance_state_bytes(5.0, 5))["ReferenceValid"] == 0
        world.run_to(7.0)
        assert body.tracking_error()[2]
    finally:
        world.close()
