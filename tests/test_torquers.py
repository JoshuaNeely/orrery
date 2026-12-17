"""Magnetorquers: the dipole frame, rod faults and clamp, TorquerState, and the FCS laws' inputs."""

from __future__ import annotations

import struct
import tomllib
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from codegen.emit_tables import mrp_to_dcm, vehicle_header
from sim import fault_protection as fp
from sim import forge_scenario as fz
from sim.eds_link import (
    DipoleCommand,
    _lib,
    available,
    decode_dipole_command,
    encode_dipole_command,
    entry,
)
from sim.faults import catalogue, check_fault
from sim.fsw_tables import MOMENTUM, scenario_defaults

SCENARIOS = Path(__file__).resolve().parents[1] / "sim" / "scenarios"
DETUMBLE = SCENARIOS / "lesson_detumble.toml"
UNLOAD = SCENARIOS / "momentum_unload.toml"
NEEDS_EDS = pytest.mark.skipif(not available(), reason="run edslink/build.sh to build the EDS DB")


def _state(payload: bytes) -> dict[str, Any]:
    obj = entry("BSK_LINK/TorquerState")(_lib().PackedObject(payload))
    return {
        "RodCount": obj["RodCount"](),
        "Owner": obj["Owner"](),
        "Applied": [obj["Applied"][i]() for i in range(6)],
        "SaturatedMask": obj["SaturatedMask"](),
        "FaultedMask": obj["FaultedMask"](),
    }


@pytest.fixture(scope="module")
def world() -> fz.ForgeScenario:
    """The detumble lesson's vehicle, stepped without flight software."""
    return fz.ForgeScenario(DETUMBLE, lockstep=False)


@NEEDS_EDS
def test_a_dipole_frame_round_trips_with_its_rod_count() -> None:
    """encode/decode keeps RodCount values and drops the unused slots."""
    body = bytes(encode_dipole_command(12.0, 12, [0.5, -0.25, 1.0]))
    assert len(body) == 72
    assert decode_dipole_command(body) == DipoleCommand(12.0, 12, (0.5, -0.25, 1.0))


@NEEDS_EDS
def test_a_ground_dipole_frame_applies_for_one_tick_clamped_to_the_rating(
    world: fz.ForgeScenario,
) -> None:
    """A 3 A m^2 request on a 1 A m^2 rod applies 1 and flags it; the next tick applies 0."""
    body = world.body
    assert body.has_torquers
    assert body.authority["torquers"] == "ground"
    body.apply_dipoles(DipoleCommand(world.sim_time_s, world.frame, (3.0, -0.5, 0.0)))
    world.run_to(world.sim_time_s + 1.0)
    assert body.torquer_dipoles == [1.0, -0.5, 0.0]
    assert body.fcs_torquing, "an applied fcs frame marks the tick as torquing"
    state = _state(body.torquer_state_bytes(world.sim_time_s, world.frame))
    assert state["Owner"] == 2 and state["RodCount"] == 3
    assert state["SaturatedMask"] == 0b001
    assert state["Applied"][:3] == [1.0, -0.5, 0.0]
    world.run_to(world.sim_time_s + 1.0)
    assert body.torquer_dipoles == [0.0, 0.0, 0.0], "a dipole frame must not latch"
    assert not body.fcs_torquing, "a tick without a frame is not torquing"


@NEEDS_EDS
def test_a_failed_rod_applies_nothing_and_a_stuck_rod_holds(world: fz.ForgeScenario) -> None:
    """A failed mtb_x applies 0; a stuck mtb_y holds the dipole it had when the fault started."""
    body = world.body
    body.apply_dipoles(DipoleCommand(world.sim_time_s, world.frame, (0.5, 0.75, 0.0)))
    world.run_to(world.sim_time_s + 1.0)
    body.inject_fault("mtb_x", "fail")
    body.inject_fault("mtb_y", "stuck")
    body.apply_dipoles(DipoleCommand(world.sim_time_s, world.frame, (0.5, -0.75, 0.25)))
    world.run_to(world.sim_time_s + 1.0)
    assert body.torquer_dipoles == [0.0, 0.75, 0.25]
    state = _state(body.torquer_state_bytes(world.sim_time_s, world.frame))
    assert state["FaultedMask"] == 0b011
    body.clear_fault("mtb_x")
    body.clear_fault("mtb_y")
    world.run_to(world.sim_time_s + 1.0)
    assert body.torquer_dipoles == [0.0, 0.0, 0.0]


def test_rods_are_faultable_components_by_name() -> None:
    """Named bars keep their names; the instructor check accepts fail and refuses bias."""
    doc = tomllib.loads(DETUMBLE.read_text())
    found = catalogue(doc["spacecraft"])
    rods = [c for c in found["chief"].values() if c.kind == "torquer"]
    assert [(c.name, c.index) for c in rods] == [("mtb_x", 0), ("mtb_y", 1), ("mtb_z", 2)]
    command = {"vehicle": "chief", "component": "mtb_z", "fault": "fail"}
    assert check_fault(command, found)["fault"] == "fail"
    with pytest.raises(ValueError, match="takes faults fail, stuck"):
        check_fault({**command, "fault": "bias", "value": 1.0}, found)


def test_the_momentum_table_defaults_follow_the_rods_and_wheels() -> None:
    """BdotGain saturates the 1 A m^2 rods at 30 uT x 1 deg/s; the stop band is 0.1 of Js*max."""
    lesson = scenario_defaults(DETUMBLE, "chief")[MOMENTUM.name]
    assert lesson["BdotGain"] == pytest.approx(1.9e6)
    assert lesson["UnloadStopNms"] == pytest.approx(0.1 * 2.0e-5 * 400.0)
    unload = scenario_defaults(UNLOAD, "chief")[MOMENTUM.name]
    assert unload["UnloadStopNms"] == pytest.approx(0.3)
    assert MOMENTUM.size == 64


def test_the_unload_rule_scales_with_the_wheel_capacity() -> None:
    """momentum_high fires at half of one wheel's Js * max_speed and starts RTS 6."""
    rules = fp.scenario_rules(UNLOAD, "chief")
    assert rules is not None
    rule = next(r for r in rules if r.name == "momentum_high")
    assert rule.enabled and rule.rts == 6
    assert rule.watches[0].value == pytest.approx(1.5)
    assert fp.unload_ap(rules) == rule.number
    assert rule.event_text == "momentum_high: UNLOAD"


def test_the_response_rts_send_detumble_and_unload_start() -> None:
    """RTS 5 holds FCS_CMD function code 5 and RTS 6 function code 6."""
    images = fp.rts_images()
    for number, fc in ((5, fp.FCS_DETUMBLE_FC), (6, fp.FCS_UNLOAD_START_FC)):
        mid, _seq, _length, code, _sum = struct.unpack_from(">HHHBB", images[number], 4)
        assert (mid, code) == (fp.FCS_CMD_MID, fc), number


def test_the_header_carries_the_rod_steering_and_the_magnetometer_frame() -> None:
    """Orthogonal rods steer with the identity; the magnetometer DCM is [BS] of its MRP."""
    text = vehicle_header(DETUMBLE, "chief")
    assert "#define ORRERY_FCS_TORQUER_COUNT 3u" in text
    assert (
        "#define ORRERY_FCS_TORQUER_STEERING {{1.0, 0.0, 0.0}, {0.0, 1.0, 0.0}, {0.0, 0.0, 1.0}}"
        in text
    )
    assert "#define ORRERY_FCS_HAS_MAGNETOMETER 1" in text
    assert "#define ORRERY_FCS_WHEELS_ONBOARD 1" in text
    assert "#define ORRERY_FCS_UNLOAD_AP 0xFFFFu" in text
    quarter = mrp_to_dcm([0.0, 0.0, np.tan(np.pi / 8)])
    assert quarter @ np.array([1.0, 0.0, 0.0]) == pytest.approx([0.0, -1.0, 0.0])
