"""``twin_ops`` flown: a plant that names a law keeps the effector it named it on.

The rung is the closed loop the paper's pair needs - a mutual stare that holds as the
orbit turns it, and a station-keeping hold paid for in propellant - measured on the
shipped plant instead of on a hand-built one.

One edit makes the flight possible: the shipped file asks the display server to serve
a Vizard client (``no_display = true``), and ``InitializeSimulation`` then waits for
that handshake, so with the key present the world never starts. The copy these seats
fly drops that line and nothing else. The renderer feeds the cameras, not the
dynamics, so every number below is the plant's own.

At the declared 240 s horizon: the hold law buys back its 10 m of along-track error
to -0.027 m on 0.064 kg, both birds keep the sightline inside 0.034 deg while that
line turns 0.989 deg, and the ground finds the wheels and the nozzles spoken for.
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
TWIN_OPS = REPO / "sim" / "scenarios" / "twin_ops.toml"

HORIZON_S = 240.0  # the plant's declared duration
DIGEST_HORIZON_S = 180.0  # the horizon sim/fleet's trajectory pins were flown on
HOLD_M = 100.0  # [spacecraft.fsw.translation] hold_H, along-track
INNER_BAND_M = 0.5  # ... and inner_m: inside it the law stops firing
GAZE_LIMIT_DEG = 0.1  # the camera's frame centre, generously
BORESIGHT = np.array([0.0, 0.0, -1.0])  # point_axis_B of both birds' gaze


def _flown_text() -> str:
    """The shipped fleet without the display request, so a seat can start it."""
    text = TWIN_OPS.read_text().replace("no_display = true\n", "")
    assert "no_display" not in text, "the display request moved: the copy needs re-deriving"
    return text


def _flyable(tmp_path: Path) -> Path:
    """That text on disk, under a name that says why it differs from the shipped file."""
    path = tmp_path / "twin_ops_flown.toml"
    path.write_text(_flown_text())
    return path


def _digest_pair(tmp_path: Path, name: str, text: str) -> tuple[str, str]:
    """Fly a copy to the digest horizon and hash both birds' rate histories."""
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


def _sight_unit(body: fz.ForgeBody, sister: fz.ForgeBody) -> np.ndarray:
    """Unit inertial direction from one bird to the other."""
    own = np.array(body.truth().r_bn_n, dtype=float)
    sight = np.array(sister.truth().r_bn_n, dtype=float) - own
    return sight / np.linalg.norm(sight)


def _hill_along_track_m(chief: fz.ForgeBody, other: fz.ForgeBody) -> float:
    """Other vehicle's along-track coordinate in the chief's Hill frame, metres."""
    truth = chief.truth()
    radial_n = np.array(truth.r_bn_n, dtype=float)
    velocity_n = np.array(truth.v_bn_n, dtype=float)
    radial_n /= np.linalg.norm(radial_n)
    normal_n = np.cross(radial_n, velocity_n)
    normal_n /= np.linalg.norm(normal_n)
    along_n = np.cross(normal_n, radial_n)
    delta = np.array(other.truth().r_bn_n, dtype=float) - np.array(truth.r_bn_n, dtype=float)
    return float(delta @ along_n)


def _gaze_deg(body: fz.ForgeBody, sister: fz.ForgeBody) -> float:
    """Angle between the declared boresight and the line to the sister, degrees."""
    axis = rbk.MRP2C(np.array(body.truth().sigma_bn, dtype=float)) @ BORESIGHT
    cos = float(axis @ _sight_unit(body, sister))
    return math.degrees(math.acos(max(-1.0, min(1.0, cos))))


def test_the_hold_buys_back_the_offset_it_was_born_with(tmp_path: Path) -> None:
    """The deputy starts 10 m past its hold point and the law flies it inside the band.

    Measured on the shipped plant: +10.000 m at t=0, +2.282 m at 120 s, -0.027 m at
    240 s, on 0.064004 kg. The band is the plant's own ``inner_m``, and the seat
    demands arrival rather than approach: the same cluster with the textbook
    ``k = 1.0e-4`` is still 3.019 m out when the flight ends.
    """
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
    """Both birds keep the sister at frame centre as Kepler rotates the line between them.

    The sightline turns 0.9886 deg over the horizon - the GEO rate times 240 s - and
    a bird that held a direction instead of tracking one would read that whole angle
    as error. Measured at 240 s: 0.0331 deg (chief), 0.0310 deg (deputy), each born
    within 0.0006 deg of the point.
    """
    world = fz.ForgeFleet(_flyable(tmp_path), lockstep=False)
    try:
        chief, deputy = world.bodies
        born_sight = _sight_unit(chief, deputy)
        world.run_to(HORIZON_S)
        turned = math.degrees(
            math.acos(max(-1.0, min(1.0, float(born_sight @ _sight_unit(chief, deputy)))))
        )
        assert turned > 0.5, f"the sightline turned only {turned:.4f} deg: nothing to track"
        for bird, other, named in ((chief, deputy, "chief"), (deputy, chief, "deputy")):
            error = _gaze_deg(bird, other)
            assert error < GAZE_LIMIT_DEG, (
                f"{named} reads {error:.4f} deg off the sister after "
                f"{HORIZON_S:.0f} s while the line turned {turned:.4f} deg"
            )
    finally:
        world.close()


def test_a_named_law_holds_its_effector_and_counts_the_bus(tmp_path: Path) -> None:
    """The wheels answer the plant's ``mrpFeedback`` and the nozzles its hold law.

    Both birds declare ``[spacecraft.fsw.control]``, so the ground's bus torque is
    refused every barrier tick - 240 refusals at 1 Hz for 240 s - and only the
    deputy, which mounts thrusters and declares ``[spacecraft.fsw.translation]``,
    claims the nozzles.
    """
    world = fz.ForgeFleet(_flyable(tmp_path), lockstep=False)
    try:
        chief, deputy = world.bodies
        assert chief.plant_laws == {"wheels": "mrpFeedback"}
        assert deputy.plant_laws == {"wheels": "mrpFeedback", "nozzles": "hillFrameRelative"}
        world.run_to(HORIZON_S)
        for bird, named in ((chief, "chief"), (deputy, "deputy")):
            refused = bird.torque_stats["refused_plant_law"]
            assert refused == int(world.sim_time_s), (
                f"{named} refused the bus torque {refused} times in "
                f"{world.sim_time_s:.0f} s of flight, not once per tick"
            )
    finally:
        world.close()


def test_a_burn_the_ground_sends_is_refused_and_the_tank_untouched(tmp_path: Path) -> None:
    """The nozzles exist and the door is closed: a ground burn is counted, never flown.

    The refusal is the plant's standing claim on the effector, so it is already in
    force before the first tick moves anything - measured as one refused tick and a
    tank that still reads its declared 2.000000 kg.
    """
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
        assert stats["refused_hold_law"] == 1, f"the hold law refused {stats} as no authority"
        assert stats["applied"] == 0, "a ground burn flew over a plant that declared a hold law"
        assert deputy._fuel_remaining() == tank, "a refused burn still spent the tank"
    finally:
        world.close()


def test_a_flight_sliced_in_two_is_the_same_flight(tmp_path: Path) -> None:
    """``run_to`` resumes at the clock it stands on, so a flight can be sliced.

    The boundary bookkeeping used to start from t=0 on every call: a resumed
    world read its own clock as a skipped boundary, and the silencer for that -
    seeding from the clock - drops the tick the world resumed on. Both matter
    here because a handover is measured by slicing a flight at the moment the
    authority changes. Measured over 180 s: chief and deputy hash
    ad368fa8a1b9b7dd and 57ec862bec6feef7 flown in one call or in two, 180 ticks
    either way, first tick at t=0.
    """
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


def test_a_sister_feels_the_others_inertia(tmp_path: Path) -> None:
    """The loop is closed, so the pair shares physics and not merely an environment.

    Over 180 s of the seeded rig the birds hash differently from each other -
    ad368fa8a1b9b7dd against 57ec862bec6feef7 - because one of them burns and the
    other only points. Give the deputy 5% more ``izz`` and both digests move:
    d9a190f0f5f2d78c and ea533bd6ac9c33c1. The wire is the plant's own: the nozzles
    are body-fixed, so the inertia steers the pulses, the pulses move the bird, and
    the chief is pointing at where the bird is.
    """
    text = _flown_text()
    assert text.count("izz = 540.0") == 2, "the two inertia blocks are no longer alike"
    head, _, tail = text.partition('name = "deputy"')
    perturbed = head + 'name = "deputy"' + tail.replace("izz = 540.0", "izz = 567.0")
    born = _digest_pair(tmp_path, "twin_nominal.toml", text)
    moved = _digest_pair(tmp_path, "twin_izz.toml", perturbed)
    assert born[0] != born[1], "both birds hash alike: the station-keeping bird is not moving"
    assert moved[1] != born[1], "a 5% inertia change left the deputy's own rate history alone"
    assert moved[0] != born[0], "the chief heard nothing of its sister: the gaze is not closed"
