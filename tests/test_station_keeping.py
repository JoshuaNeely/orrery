"""``pair_ops`` run in Basilisk: each declared control law keeps the effector it drives.

Covers mutual pointing that tracks the rotating line of sight and an along-track station-keeping
hold paid for in propellant. The test copy drops ``no_display = true``, which otherwise makes
``InitializeSimulation`` wait for a Vizard client; the renderer does not affect dynamics.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from Basilisk.utilities import RigidBodyKinematics as rbk

from sim import forge_scenario as fz
from sim.eds_link import BurnCommand
from sim.lockstep import trajectory_sha256

REPO = Path(__file__).resolve().parents[1]
PAIR_OPS = REPO / "sim" / "scenarios" / "pair_ops.toml"

HORIZON_S = 240.0  # the scenario's declared duration
DIGEST_HORIZON_S = 180.0  # horizon of the trajectory digests pinned in sim/fleet
HOLD_M = 100.0  # [spacecraft.fsw.translation] hold_H, along-track
INNER_BAND_M = 0.5  # inner_m: inside it the control law stops firing
POINTING_LIMIT_DEG = 0.1
BORESIGHT = np.array([0.0, 0.0, -1.0])  # point_axis_B of both vehicles


def _flown_text() -> str:
    """Return the scenario text without the display request."""
    text = PAIR_OPS.read_text().replace("no_display = true\n", "")
    assert "no_display" not in text, "the display request moved: the copy needs re-deriving"
    return text


def _flyable(tmp_path: Path) -> Path:
    """Write the runnable copy of the scenario and return its path."""
    path = tmp_path / "pair_ops_flown.toml"
    path.write_text(_flown_text())
    return path


def _digest_pair(tmp_path: Path, name: str, text: str) -> tuple[str, str]:
    """Run a copy to the digest horizon and hash both vehicles' rate histories."""
    path = tmp_path / name
    path.write_text(text)
    world = fz.ForgeFleet(path, lockstep=False)
    try:
        world.run_to(DIGEST_HORIZON_S)
        return (
            trajectory_sha256(world.rate_history("chief")),
            trajectory_sha256(world.rate_history("deputy")),
        )
    finally:
        world.close()


def _sight_unit(body: fz.ForgeBody, other: fz.ForgeBody) -> np.ndarray:
    """Return the unit inertial direction from one vehicle to the other."""
    own = np.array(body.truth().r_bn_n, dtype=float)
    sight = np.array(other.truth().r_bn_n, dtype=float) - own
    return sight / np.linalg.norm(sight)


def _hill_along_track_m(chief: fz.ForgeBody, other: fz.ForgeBody) -> float:
    """Return the other vehicle's along-track coordinate in chief's Hill frame [m]."""
    truth = chief.truth()
    radial_n = np.array(truth.r_bn_n, dtype=float)
    velocity_n = np.array(truth.v_bn_n, dtype=float)
    radial_n /= np.linalg.norm(radial_n)
    normal_n = np.cross(radial_n, velocity_n)
    normal_n /= np.linalg.norm(normal_n)
    along_n = np.cross(normal_n, radial_n)
    delta = np.array(other.truth().r_bn_n, dtype=float) - np.array(truth.r_bn_n, dtype=float)
    return float(delta @ along_n)


def _pointing_deg(body: fz.ForgeBody, other: fz.ForgeBody) -> float:
    """Return the angle between the declared boresight and the line to the other vehicle [deg]."""
    axis = rbk.MRP2C(np.array(body.truth().sigma_bn, dtype=float)) @ BORESIGHT
    cos = float(axis @ _sight_unit(body, other))
    return math.degrees(math.acos(max(-1.0, min(1.0, cos))))


def test_the_hold_buys_back_the_offset_it_was_born_with(tmp_path: Path) -> None:
    """Deputy starts 10 m past its hold point and ends inside ``inner_m`` on about 0.064 kg."""
    world = fz.ForgeFleet(_flyable(tmp_path), lockstep=False)
    try:
        chief, deputy = world.bodies
        born = _hill_along_track_m(chief, deputy) - HOLD_M
        assert 9.0 < born < 11.0, f"the pair was born {born:+.3f} m off the hold point"
        tank = deputy._fuel_remaining()
        world.run_to(HORIZON_S)
        off = _hill_along_track_m(chief, deputy) - HOLD_M
        assert abs(off) < INNER_BAND_M, f"{HORIZON_S:.0f} s of hold left {off:+.3f} m off the point"
        spent = tank - deputy._fuel_remaining()
        assert 0.02 < spent < 0.10, f"the hold spent {spent:.6f} kg, not the metered 0.064"
    finally:
        world.close()


def test_the_stare_holds_while_the_sightline_turns(tmp_path: Path) -> None:
    """Both vehicles keep the other within 0.1 deg while the line of sight turns about 1 deg."""
    world = fz.ForgeFleet(_flyable(tmp_path), lockstep=False)
    try:
        chief, deputy = world.bodies
        born_sight = _sight_unit(chief, deputy)
        world.run_to(HORIZON_S)
        turned = math.degrees(
            math.acos(max(-1.0, min(1.0, float(born_sight @ _sight_unit(chief, deputy)))))
        )
        assert turned > 0.5, f"the sightline turned only {turned:.4f} deg: nothing to track"
        for vehicle, other, named in ((chief, deputy, "chief"), (deputy, chief, "deputy")):
            error = _pointing_deg(vehicle, other)
            assert error < POINTING_LIMIT_DEG, (
                f"{named} reads {error:.4f} deg off the other vehicle after "
                f"{HORIZON_S:.0f} s while the line turned {turned:.4f} deg"
            )
    finally:
        world.close()


def test_a_named_controller_holds_its_effector_and_counts_the_bus(tmp_path: Path) -> None:
    """Declared control laws own the wheels and nozzles; ground bus torque is refused every step."""
    world = fz.ForgeFleet(_flyable(tmp_path), lockstep=False)
    try:
        chief, deputy = world.bodies
        assert chief.sim_controllers == {"wheels": "mrpFeedback"}
        assert deputy.sim_controllers == {"wheels": "mrpFeedback", "nozzles": "hillFrameRelative"}
        world.run_to(HORIZON_S)
        for vehicle, named in ((chief, "chief"), (deputy, "deputy")):
            refused = vehicle.torque_stats["refused_sim_controller"]
            assert refused == int(world.sim_time_s), (
                f"{named} refused the bus torque {refused} times in "
                f"{world.sim_time_s:.0f} s of flight, not once per tick"
            )
    finally:
        world.close()


def test_a_burn_the_ground_sends_is_refused_and_the_tank_untouched(tmp_path: Path) -> None:
    """A ground burn on a vehicle with a hold control law is refused and spends no fuel."""
    world = fz.ForgeFleet(_flyable(tmp_path), lockstep=False)
    try:
        _, deputy = world.bodies
        tank = deputy._fuel_remaining()
        deputy.apply_burn(
            BurnCommand(
                sim_time_s=0.0,
                force_n=0.5,
                axis_b=(0.0, 1.0, 0.0),
                frame=1,
                burn_id=7,
            )
        )
        stats = deputy.burn_stats
        assert stats["refused_hold_controller"] == 1, (
            f"the hold controller refused {stats} as no authority"
        )
        assert stats["applied"] == 0, (
            "a ground burn flew over a simulation that declared a hold controller"
        )
        assert deputy._fuel_remaining() == tank, "a refused burn still spent the tank"
    finally:
        world.close()


def test_a_flight_sliced_in_two_is_the_same_flight(tmp_path: Path) -> None:
    """Running to 180 s in one call or two produces identical rate histories."""
    path = _flyable(tmp_path)
    one = fz.ForgeFleet(path, lockstep=False)
    try:
        one.run_to(DIGEST_HORIZON_S)
        whole = {name: one.rate_history(name) for name in ("chief", "deputy")}
    finally:
        one.close()

    sliced = fz.ForgeFleet(path, lockstep=False)
    try:
        sliced.run_to(60.0)
        sliced.run_to(DIGEST_HORIZON_S)
        halves = {name: sliced.rate_history(name) for name in ("chief", "deputy")}
    finally:
        sliced.close()

    for name in ("chief", "deputy"):
        assert len(halves[name]) == len(whole[name]) == 180, (
            f"{name} ticked {len(halves[name])} times sliced against {len(whole[name])} whole"
        )
        assert trajectory_sha256(halves[name]) == trajectory_sha256(whole[name]), (
            f"{name}'s trajectory changed because the flight was sliced: a handover "
            "measured this way measures the harness"
        )


def test_each_vehicle_feels_the_others_inertia(tmp_path: Path) -> None:
    """Changing deputy's inertia changes both vehicles' digests, so the loop is coupled.

    Deputy's body-fixed nozzles move it, and chief points at where deputy is.
    """
    text = _flown_text()
    assert text.count("izz = 540.0") == 2, "the two inertia blocks are no longer alike"
    head, _, tail = text.partition('name = "deputy"')
    perturbed = head + 'name = "deputy"' + tail.replace("izz = 540.0", "izz = 567.0")
    born = _digest_pair(tmp_path, "pair_nominal.toml", text)
    moved = _digest_pair(tmp_path, "pair_izz.toml", perturbed)
    assert born[0] != born[1], "both vehicles hash alike: the station-keeping vehicle is not moving"
    assert moved[1] != born[1], "a 5% inertia change left the deputy's own rate history alone"
    assert moved[0] != born[0], (
        "the chief heard nothing of the other vehicle: the pointing is not closed"
    )
