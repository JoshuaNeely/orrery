"""Who commands an effector, and the command that moves it.

``twin_ops`` declares its laws, so its birds boot with the plant in charge of the
wheels and the nozzles; the ground's bus answers are refused (see
``test_station_keeping.py``). That is a build-time verdict, and a bench cannot
work a formation that way: the point of a stare-and-hold pair is to let the
ground take one effector, do something with it, and give it back.

A handover is one wire. An effector's command input has one publisher, so the
door re-points that input between the plant's law and the rig's message, having
first written a benign command on the one the effector is about to read. Every
verdict here is measured on the shipped fleet, and the fleet's copy drops the
display request for the reason ``test_station_keeping.py`` gives.

The measured shape of a switch: the nozzles hand over at 120 s and a 0.5 N burn
buys the formation back 1.51 m on 0.000527 kg; the pointing law, handed back at
150 s, re-acquires the sister to 0.0350 deg by 240 s on 0.39 rad/s of wheel; and a
grant the plant refuses writes nothing at all.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from pathlib import Path

import numpy as np
import pytest
from Basilisk.utilities import RigidBodyKinematics as rbk

from sim import forge_scenario as fz
from sim.eds_link import BurnCommand
from sim.lockstep import trajectory_sha256

REPO = Path(__file__).resolve().parents[1]
TWIN_OPS = REPO / "sim" / "scenarios" / "twin_ops.toml"
BURN = REPO / "sim" / "scenarios" / "burn.toml"

HOLD_H = np.array([0.0, 100.0, 0.0])  # [spacecraft.fsw.translation] hold_H, along-track
OUTER_BAND_M = 1.0  # ... and outer_m, above which a hold grant is refused
BORESIGHT = np.array([0.0, 0.0, -1.0])  # point_axis_B of both birds' gaze
HANDOVER_S = 120.0  # the instant these seats move authority


def _written(src: Path, tmp_path: Path, name: str, edits: Mapping[str, str] | None = None) -> Path:
    """A copy of a shipped fleet with named lines replaced, so a seat can start it.

    Only the display request is replaced by default: ``no_display = true`` makes
    ``InitializeSimulation`` wait for a Vizard handshake that never comes.
    """
    text = src.read_text().replace("no_display = true\n", "")
    for old, new in (edits or {}).items():
        assert old in text, f"{src.name} no longer contains {old!r}: re-derive the copy"
        text = text.replace(old, new)
    path = tmp_path / name
    path.write_text(text)
    return path


def _hold_error_m(station: fz.ForgeBody, other: fz.ForgeBody) -> float:
    """``other``'s distance from the hold point, in ``station``'s Hill frame."""
    truth = station.truth()
    radial = np.array(truth.r_bn_n, dtype=float)
    velocity = np.array(truth.v_bn_n, dtype=float)
    radial = radial / np.linalg.norm(radial)
    normal = np.cross(radial, velocity)
    normal = normal / np.linalg.norm(normal)
    along = np.cross(normal, radial)
    delta = np.array(other.truth().r_bn_n, dtype=float) - np.array(truth.r_bn_n, dtype=float)
    offset_H = np.array([delta @ radial, delta @ along, delta @ normal])
    return float(np.linalg.norm(offset_H - HOLD_H))


def _gaze_deg(body: fz.ForgeBody, sister: fz.ForgeBody) -> float:
    """Angle between the declared boresight and the sister, degrees."""
    sight = _sight_unit(body, sister)
    axis = rbk.MRP2C(np.array(body.truth().sigma_bn, dtype=float)) @ BORESIGHT
    return math.degrees(math.acos(max(-1.0, min(1.0, float(axis @ sight)))))


def _sight_unit(body: fz.ForgeBody, sister: fz.ForgeBody) -> np.ndarray:
    """Unit inertial direction from one bird to the other."""
    own = np.array(body.truth().r_bn_n, dtype=float)
    sight = np.array(sister.truth().r_bn_n, dtype=float) - own
    return sight / np.linalg.norm(sight)


def _burn(sim_time_s: float, burn_id: int) -> BurnCommand:
    """The one ground burn these seats send: 0.5 N along-track, one tick."""
    return BurnCommand(
        sim_time_s=sim_time_s, force_n=0.5, axis_b=(0.0, 1.0, 0.0), frame=1, burn_id=burn_id
    )


def test_a_declared_law_boots_in_charge_of_what_it_named(tmp_path: Path) -> None:
    """The plant's claim is a mode, and a mode starts where the TOML said.

    Both birds declare ``[spacecraft.fsw.control]`` and the deputy declares
    ``[spacecraft.fsw.translation]``, so the fleet boots with the plant holding
    both effectors it named. The chief mounts no nozzles at all and so says
    nothing about nozzles: the bench reads absence, never a mode for hardware
    that is not there.
    """
    world = fz.ForgeFleet(_written(TWIN_OPS, tmp_path, "boot.toml"), lockstep=False)
    try:
        chief, deputy = world.bodies
        assert chief.authority == {"wheels": fz.AUTHORITY_ONBOARD}, (
            f"the chief boots with {chief.authority}, not with the wheels it named"
        )
        assert deputy.authority == {
            "wheels": fz.AUTHORITY_ONBOARD,
            "nozzles": fz.AUTHORITY_ONBOARD,
        }, f"the deputy boots with {deputy.authority}"
        assert world.request_authority("chief", "nozzles", "onboard") == "no_hardware"
        assert chief.mode_stats["refused_no_hardware"] == 1
        assert chief.mode_stats["handovers"] == 0, "a refused grant moved authority"
    finally:
        world.close()


def test_a_mode_already_in_force_is_refused_as_no_work(tmp_path: Path) -> None:
    """A bench that re-asserts a mode reads a no-op, not a second handover.

    The door is edge-triggered: the sim holds the mode, so the value of asking
    twice is nothing, and the ledger must not read the second ask as another
    handover or its invariant - asks minus grants equal refusals - fails on a
    healthy fleet.
    """
    world = fz.ForgeFleet(_written(TWIN_OPS, tmp_path, "asserted.toml"), lockstep=False)
    try:
        deputy = world.bodies[1]
        for _ in range(3):
            assert world.request_authority("deputy", "nozzles", "onboard") == "same"
        assert deputy.mode_stats["refused_same"] == 3
        assert deputy.mode_stats["handovers"] == 0
    finally:
        world.close()


def test_a_group_the_vehicle_has_not_got_raises(tmp_path: Path) -> None:
    """A typo is a mistake, not a refusal: it names the group and raises."""
    world = fz.ForgeFleet(_written(TWIN_OPS, tmp_path, "typo.toml"), lockstep=False)
    try:
        with pytest.raises(fz.ForgeError, match="no effector group 'solar_sails'"):
            world.request_authority("deputy", "solar_sails", "ground")
    finally:
        world.close()


def test_the_ground_holds_the_nozzles_and_a_burn_moves_the_formation(
    tmp_path: Path,
) -> None:
    """Ground authority is not a flag: the bird actually flies the ground's ask.

    Measured on the shipped fleet. At 120 s the hold law has the pair 2.282 m off
    its point and the ground's every burn is refused. The grant lands, one 0.5 N
    along-track burn is honoured, and at 150 s the pair is 0.774 m off - the burn
    bought 1.508 m - on 0.000527 kg of a tank that had been moving under the law.
    """
    world = fz.ForgeFleet(_written(TWIN_OPS, tmp_path, "nozzles.toml"), lockstep=False)
    try:
        chief, deputy = world.bodies
        world.run_to(HANDOVER_S)
        born = _hold_error_m(chief, deputy)
        assert born > OUTER_BAND_M, f"nothing to buy back at {born:.3f} m"
        assert world.request_authority("deputy", "nozzles", fz.AUTHORITY_GROUND) == "granted"
        assert deputy.authority["nozzles"] == fz.AUTHORITY_GROUND
        tank = deputy._fuel_remaining()
        deputy.apply_burn(_burn(HANDOVER_S, burn_id=3))
        world.run_to(150.0)
        arrived = _hold_error_m(chief, deputy)
        stats = deputy.burn_stats
        assert stats["applied"] == 1, f"the ground's burn was not flown: {stats}"
        assert stats["refused_hold_law"] == 0, "the closed door stayed shut after the grant"
        assert arrived < born - 1.0, f"the burn moved the pair {born - arrived:.3f} m, not 1.5 m"
        assert tank - deputy._fuel_remaining() > 0.0, "a flown burn spent no propellant"
    finally:
        world.close()


def test_a_hold_grant_waits_for_the_laws_own_band(tmp_path: Path) -> None:
    """Handing the nozzles back is a promise the law cannot make from anywhere.

    ``outer_m`` is the plant's own re-arm edge: above it the hold fires at full
    authority and does not arrive, so a grant there would hand the effector to a
    law that is about to do something the bench did not ask for. Measured: refused
    at 2.282 m, granted once the ground's burn has brought the pair to 0.774 m,
    and the burn door closes behind the grant.
    """
    world = fz.ForgeFleet(_written(TWIN_OPS, tmp_path, "band.toml"), lockstep=False)
    try:
        chief, deputy = world.bodies
        world.run_to(HANDOVER_S)
        assert world.request_authority("deputy", "nozzles", fz.AUTHORITY_GROUND) == "granted"
        off = _hold_error_m(chief, deputy)
        assert world.request_authority("deputy", "nozzles", fz.AUTHORITY_ONBOARD) == "out_of_band"
        assert deputy.authority["nozzles"] == fz.AUTHORITY_GROUND, "a refused grant moved the wire"
        assert deputy.mode_stats["handovers"] == 1, "only the grant to the ground happened"

        deputy.apply_burn(_burn(HANDOVER_S, burn_id=3))
        world.run_to(150.0)
        off_after = _hold_error_m(chief, deputy)
        assert off_after < OUTER_BAND_M, f"the burn left the pair {off_after:.3f} m out"
        assert world.request_authority("deputy", "nozzles", fz.AUTHORITY_ONBOARD) == "granted"
        assert off > OUTER_BAND_M >= off_after, (
            f"refused at {off:.3f} m, granted at {off_after:.3f} m"
        )
        granted_at = deputy.mode_stats["offset_m_at_grant"]
        assert isinstance(granted_at, float) and granted_at == pytest.approx(off_after), (
            f"the grant remembered {granted_at!r}, not the {off_after:.3f} m it checked"
        )

        deputy.apply_burn(_burn(150.0, burn_id=4))
        assert deputy.burn_stats["refused_hold_law"] == 1, (
            "the ground still commands nozzles the plant took back"
        )
    finally:
        world.close()


def test_a_pointing_grant_drifts_the_sister_and_the_law_re_acquires_it(
    tmp_path: Path,
) -> None:
    """The stare is a wire too: give it to the ground and watch the pair come apart.

    With the wheels on ground authority the bus torque is zero, so the bird stops
    following a sightline the orbit keeps turning - 0.0322 deg at 120 s grown to
    0.0762 deg by 150 s. The grant back at 150 s re-acquires to 0.0350 deg by the
    declared 240 s horizon - near the 0.0310 deg an untouched bird reads, after a
    0.0954 deg overshoot of its own - with the wheels peaking at 0.39 rad/s. The
    hand-back is slow rather than violent, which is why a pointing grant carries no
    entry condition and a hold grant does.
    """
    world = fz.ForgeFleet(_written(TWIN_OPS, tmp_path, "pointing.toml"), lockstep=False)
    try:
        chief, deputy = world.bodies
        world.run_to(HANDOVER_S)
        held = _gaze_deg(deputy, chief)
        assert world.request_authority("deputy", "wheels", fz.AUTHORITY_GROUND) == "granted"
        world.run_to(150.0)
        drifted = _gaze_deg(deputy, chief)
        assert drifted > held + 0.02, (
            f"the sightline moved {held:.4f} to {drifted:.4f} deg with the law off the wheels"
        )
        assert world.request_authority("deputy", "wheels", fz.AUTHORITY_ONBOARD) == "granted"
        world.run_to(240.0)
        back = _gaze_deg(deputy, chief)
        assert back < 0.05, f"the law left the bird {back:.4f} deg off the sister after 90 s"
        assert back < 0.1, f"{back:.4f} deg is outside the camera's frame centre"
        wheels = deputy.wheel_speeds
        assert wheels is not None, "the deputy mounts no wheels to saturate"
        peak = float(np.max(np.abs(wheels)))
        assert peak < 1.0, f"the hand-back drove a wheel to {peak:.3f} rad/s"
    finally:
        world.close()


def test_the_bus_ledger_moves_when_authority_moves(tmp_path: Path) -> None:
    """One per tick, on the side that is in charge - and it switches with the wire.

    The pair's ledger is how a bench tells a law that holds from a command that
    never arrives: refused ticks are asks the plant kept, honoured ticks are asks
    it flew. Measured over 160 s with a grant at 120 s and one back at 150 s:
    120 refused and 0 honoured, then 0 refused and 30 honoured, then refused
    again, so the counts add up to the ticks either way.
    """
    world = fz.ForgeFleet(_written(TWIN_OPS, tmp_path, "ledger.toml"), lockstep=False)
    try:
        deputy = world.bodies[1]
        world.run_to(HANDOVER_S)
        assert (deputy.torque_stats["refused_plant_law"], deputy.torque_stats["honoured"]) == (
            120,
            0,
        ), f"the first 120 s read {deputy.torque_stats}"
        world.request_authority("deputy", "wheels", fz.AUTHORITY_GROUND)
        world.run_to(150.0)
        assert (deputy.torque_stats["refused_plant_law"], deputy.torque_stats["honoured"]) == (
            120,
            30,
        ), f"30 s of ground authority read {deputy.torque_stats}"
        world.request_authority("deputy", "wheels", fz.AUTHORITY_ONBOARD)
        world.run_to(160.0)
        assert (deputy.torque_stats["refused_plant_law"], deputy.torque_stats["honoured"]) == (
            130,
            30,
        ), f"the law took back the ticks and read {deputy.torque_stats}"
    finally:
        world.close()


def test_a_vehicle_with_no_law_boots_with_the_ground_in_charge(tmp_path: Path) -> None:
    """No declared law, no claim: the effector is the bench's from the first tick.

    ``burn.toml`` mounts wheels and nozzles and declares no FSW section, so both
    groups boot on ground authority and a grant to the plant is refused as
    ``no_law`` - the honest answer that there is nothing on board to hand over to.
    """
    world = fz.ForgeFleet(_written(BURN, tmp_path, "no_law.toml"), lockstep=False)
    try:
        body = world.bodies[0]
        assert body.plant_laws == {}, f"{body.name} declares {body.plant_laws}"
        assert set(body.authority) == {"wheels", "nozzles"}
        assert all(mode == fz.AUTHORITY_GROUND for mode in body.authority.values())
        assert world.request_authority(body.name, "wheels", fz.AUTHORITY_ONBOARD) == "no_law"
        assert world.request_authority(body.name, "wheels", fz.AUTHORITY_GROUND) == "same"
        assert body.mode_stats["handovers"] == 0
        assert body.mode_stats["refused_no_law"] == 1
    finally:
        world.close()


def test_a_law_that_commands_another_port_leaves_the_door_shut(tmp_path: Path) -> None:
    """Where a law writes is part of the plant: a door that cannot name it moves nothing.

    ``authority = "ideal"`` moves the hold law's output from the nozzles' command
    input to the vehicle's force port. There is then no wire to re-point and no way
    for a grant to stop the law pushing, so both asks are refused as
    ``unsupported`` - a distinct cause from ``no_law``, because the law is aboard
    and in charge - the nozzles' input is still not the rig's message, and the
    wheels, which do have a wire, hand over as usual.
    """
    edits = {'authority = "pulses"': 'authority = "ideal"'}
    world = fz.ForgeFleet(_written(TWIN_OPS, tmp_path, "ideal.toml", edits), lockstep=False)
    try:
        deputy = world.bodies[1]
        assert deputy.authority["nozzles"] == fz.AUTHORITY_ONBOARD, "an ideal law still holds"
        assert world.request_authority("deputy", "nozzles", fz.AUTHORITY_GROUND) == "unsupported"
        assert world.request_authority("deputy", "nozzles", fz.AUTHORITY_ONBOARD) == "same"
        assert not deputy.bundle.thruster.effector.cmdsInMsg.isSubscribedTo(deputy._burn_msg), (
            "a refused grant re-pointed the nozzles at the ground"
        )
        assert world.request_authority("deputy", "wheels", fz.AUTHORITY_GROUND) == "granted"
        assert deputy.mode_stats["refused_unsupported"] == 1
        assert deputy.mode_stats["handovers"] == 1
    finally:
        world.close()


def test_a_fleet_nobody_switches_flies_its_declared_formation(tmp_path: Path) -> None:
    """The door is inert until it is opened: an untouched flight hashes as before.

    The capability adds a message read at build time and a branch on every effector
    ask; neither may reach the dynamics. Refused asks on the way - the nozzles the
    chief has not got, a mode already in force - are the whole interaction, and the
    pair still hashes to the same two trajectories as the control flight: 180 s at
    the digest horizon, chief ``ad368fa8a1b9b7dd``, deputy ``57ec862bec6feef7``.
    """
    control = fz.ForgeFleet(_written(TWIN_OPS, tmp_path, "control.toml"), lockstep=False)
    try:
        control.run_to(180.0)
        whole = {name: control.rate_history(name) for name in ("chief", "deputy")}
    finally:
        control.close()

    world = fz.ForgeFleet(_written(TWIN_OPS, tmp_path, "formation.toml"), lockstep=False)
    try:
        world.request_authority("chief", "nozzles", fz.AUTHORITY_ONBOARD)
        world.request_authority("deputy", "wheels", fz.AUTHORITY_ONBOARD)
        world.run_to(180.0)
        for name in ("chief", "deputy"):
            assert trajectory_sha256(world.rate_history(name)) == trajectory_sha256(whole[name]), (
                f"{name}'s trajectory changed because the fleet grew an authority door"
            )
        for body in world.bodies:
            assert body.mode_stats["handovers"] == 0, f"{body.name} handed over unprompted"
    finally:
        world.close()
