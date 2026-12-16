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

The seats below the rig door fly the same switch through the airgap: a `LAW` frame
(32 B) arrives between ticks and moves one wire, and the plant answers on its own
`AUTHORITYSTATE` frame (88 B) - who commands each effector and, per effector, asks
minus honoured equals refused.
"""

from __future__ import annotations

import math
import time
from collections.abc import Mapping
from pathlib import Path

import numpy as np
import pytest
import zmq
from Basilisk.utilities import RigidBodyKinematics as rbk

from sim import forge_scenario as fz
from sim.eds_link import (
    BurnCommand,
    _lib,
    available,
    decode_law_command,
    encode_law_command,
    encode_step_ack,
    entry,
)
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


# ---- the wire: the frame a container sends, and the wire it moves --------------

NEEDS_EDS = pytest.mark.skipif(not available(), reason="run edslink/build.sh to build the EDS DB")


def _ipc(tmp_path: Path, index: int) -> dict[str, str]:
    """One vehicle's bind_link kwargs: per-vehicle ipc paths, so no port is chased."""
    return {
        "sensor_endpoint": f"ipc://{tmp_path}/sensor{index}",
        "cmd_endpoint": f"ipc://{tmp_path}/cmd{index}",
        "truth_endpoint": f"ipc://{tmp_path}/truth{index}",
        "echo_endpoint": f"ipc://{tmp_path}/echo{index}",
    }


@NEEDS_EDS
def test_the_handover_frame_round_trips_at_its_pinned_length() -> None:
    """32 B, the length ``orrery_bus_msg.h`` asserts on the far side of the airgap."""
    payload = bytes(encode_law_command(12.5, 41, 2, 1))
    assert len(payload) == 32, "the handover frame changed size without either side noticing"
    cmd = decode_law_command(payload)
    assert cmd.sim_time_s == pytest.approx(12.5)
    assert cmd.frame == 41
    assert cmd.law == 2, "law 2 is the station-keeping hold"
    assert cmd.owner == 1, "owner 1 is the law"


@NEEDS_EDS
def test_a_handover_frame_moves_the_wire_and_never_gates_the_tick(tmp_path: Path) -> None:
    """One LAW frame, two acking containers: the effector moves and the barrier cares not.

    Fire-and-forget like the burn frame - the tick completes on its acks, not on the
    handover - and the plant answers on the frame it arrived on. Measured over two
    ticks: the deputy's pointing law leaves the wheels, the bus torque that used to
    be refused every tick is now honoured, and the frame tally and the plant's
    ledger agree at one frame, one handover, no refusal.
    """
    context = zmq.Context.instance()
    world = fz.ForgeFleet(
        _written(TWIN_OPS, tmp_path, "link.toml"), lockstep=True, ack_timeout_s=5.0
    )
    world.attach_links([fz.bind_link(**_ipc(tmp_path, i)) for i in range(2)])
    world.flush_link()
    pushes = []
    try:
        for index in range(2):
            push = context.socket(zmq.PUSH)
            push.connect(_ipc(tmp_path, index)["cmd_endpoint"])
            pushes.append(push)
        time.sleep(0.5)  # settle the PUSH handshake

        pushes[1].send_multipart([b"LAW", bytes(encode_law_command(1.0, 1, 1, 2))])
        for index in range(2):
            pushes[index].send_multipart([b"ACK", bytes(encode_step_ack(1.0, 1, 0, 1))])
        world.rig.control_tick()

        deputy = world.bodies[1]
        assert deputy.authority["wheels"] == fz.AUTHORITY_GROUND, (
            "the frame arrived and the law stayed"
        )
        assert deputy.mode_stats["handovers"] == 1
        assert world.rig.law_frames == 1, "the frame was not seen on the cmd channel"
        assert (world.stale_torques, world.foreign_frames, world.bad_frames) == (0, 0, 0)

        for index in range(2):
            pushes[index].send_multipart([b"ACK", bytes(encode_step_ack(2.0, 2, 0, 1))])
        world.rig.control_tick()
        stats = deputy.torque_stats
        assert stats["refused_plant_law"] == 0, (
            f"the plant kept refusing a bus it no longer holds: {stats}"
        )
        assert stats["honoured"] == 2, f"two ticks of ground authority read {stats}"
    finally:
        for push in pushes:
            push.close(linger=0)
        world.close()


@NEEDS_EDS
def test_a_handover_with_nothing_to_hand_over_is_counted_and_dropped(tmp_path: Path) -> None:
    """burn.toml declares no law: the order arrives, is tallied, and moves nothing.

    The vehicle's wheels answer the bus from the first tick, so there is no law to
    enable - and a frame for it must show up as a received count with an unchanged
    mode, the same way a burn for a vehicle with no nozzles shows up as a refusal
    rather than a silently absorbed impulse.
    """
    context = zmq.Context.instance()
    scenario = fz.ForgeScenario(
        _written(BURN, tmp_path, "no_law_link.toml"), lockstep=True, ack_timeout_s=2.0
    )
    scenario.attach_link(fz.bind_link(**_ipc(tmp_path, 0)))
    scenario.flush_link()
    push = context.socket(zmq.PUSH)
    push.connect(_ipc(tmp_path, 0)["cmd_endpoint"])
    time.sleep(0.5)  # settle the PUSH handshake
    try:
        assert not scenario.body.has_commandable_law, (
            "this plant grew a law; the seat needs a bare one"
        )
        push.send_multipart([b"LAW", bytes(encode_law_command(1.0, 1, 1, 1))])
        push.send_multipart([b"ACK", bytes(encode_step_ack(1.0, 1, 0, 1))])
        scenario.control_tick()
        assert scenario.rig.law_frames == 1, "the frame was swallowed before the tally"
        assert scenario.body.mode_stats["handovers"] == 0
        assert scenario.body.authority["wheels"] == fz.AUTHORITY_GROUND
        assert scenario.bad_frames == 0, (
            "a handover for a lawless plant is a refusal, not a bad frame"
        )
    finally:
        push.close(linger=0)
        scenario.close()


# ---- the ledger frame: the door's books, on the downlink ---------------------

AUTHORITY_FIELDS = (
    "SimTimeS",
    "Frame",
    "WheelsOwner",
    "NozzlesOwner",
    "WheelsAsks",
    "WheelsHonoured",
    "WheelsRefused",
    "NozzlesAsks",
    "NozzlesHonoured",
    "NozzlesRefused",
    "RefusedNoEffector",
)


def _read_ledger_frame(payload: bytes) -> dict[str, int | float]:
    """Decode one ``BSK_LINK/AuthorityState`` body into a plain dict."""
    obj = entry("BSK_LINK/AuthorityState")(_lib().PackedObject(payload))
    return {name: obj[name]() for name in AUTHORITY_FIELDS}


def _subscribe(context: zmq.Context, tmp_path: Path, index: int) -> zmq.Socket:
    """A subscriber on one vehicle's sensor feed, empty of everything older."""
    sub = context.socket(zmq.SUB)
    sub.connect(_ipc(tmp_path, index)["sensor_endpoint"])
    sub.setsockopt(zmq.SUBSCRIBE, b"")
    return sub


def _await_ledger_frame(
    sub: zmq.Socket, want_frame: int, tries: int = 400
) -> dict[str, int | float]:
    """The plant's ledger frame for ``want_frame`` (or the next one it publishes).

    The world publishes a frame per tick and ZeroMQ delivers them later, so an
    empty poll here means "not yet" rather than "gone": the read keeps waiting
    for the tick it asked for, which is the only way to read a state the plant
    changed mid-flight.
    """
    for _ in range(tries):
        if sub.poll(50, zmq.POLLIN) != zmq.POLLIN:
            continue
        parts = sub.recv_multipart()
        if parts[0] != b"AUTHORITYSTATE":
            continue
        frame = _read_ledger_frame(parts[1])
        if frame["Frame"] >= want_frame:
            return frame
    raise AssertionError(f"no ledger frame at or after frame {want_frame} reached the wire")


@NEEDS_EDS
def test_the_ledger_frame_ships_the_door_books(tmp_path: Path) -> None:
    """The ground reads who commands each effector - and whether its order moved one.

    Measured on ``twin_ops`` with its sensor feed tapped: before anyone asks, the
    books are zero and the owners are the declared laws; after one handover per
    effector, the frame names the new owner and its counts moved by exactly the
    verdicts. ``chief`` mounts no nozzles, so its frame reports that effector as
    UNMOUNTED (0) with empty books and files the order naming it once for the
    vehicle - absence, never a mode an absent effector is in.
    """
    context = zmq.Context.instance()
    assert len(bytes(entry("BSK_LINK/AuthorityState")())) == 88, "the ledger frame resized"
    world = fz.ForgeFleet(_written(TWIN_OPS, tmp_path, "ledger.toml"), lockstep=False)
    world.attach_links([fz.bind_link(**_ipc(tmp_path, i)) for i in range(2)])
    subs = [_subscribe(context, tmp_path, i) for i in range(2)]
    try:
        world.run_to(12.0)
        at_frame = world.rig.frame
        before = [_await_ledger_frame(sub, at_frame) for sub in subs]
        for name, frame in zip(("chief", "deputy"), before, strict=True):
            assert frame["WheelsOwner"] == 1, (
                f"{name}: the declared pointing law boots off the wheels"
            )
            assert frame["WheelsAsks"] == 0, f"{name}: books were open before anyone asked"
            assert frame["RefusedNoEffector"] == 0

        verdicts = [
            world.request_authority("chief", "wheels", fz.AUTHORITY_GROUND),
            world.request_authority("deputy", "wheels", fz.AUTHORITY_GROUND),
            world.request_authority("deputy", "nozzles", fz.AUTHORITY_GROUND),
            world.request_authority("deputy", "wheels", fz.AUTHORITY_GROUND),  # a re-assert
            world.request_authority("chief", "nozzles", fz.AUTHORITY_ONBOARD),  # no such hardware
        ]
        assert verdicts == ["granted", "granted", "granted", "same", "no_hardware"], verdicts
        world.run_to(24.0)

        after = [_await_ledger_frame(sub, world.rig.frame) for sub in subs]
        chief, deputy = after
        assert chief["WheelsOwner"] == 2, "the frame still names the law that no longer commands"
        assert (chief["WheelsAsks"], chief["WheelsHonoured"], chief["WheelsRefused"]) == (1, 1, 0)
        assert chief["NozzlesOwner"] == 0, (
            "chief has no nozzles: the frame must not call that a mode"
        )
        assert (chief["NozzlesAsks"], chief["NozzlesHonoured"], chief["NozzlesRefused"]) == (
            0,
            0,
            0,
        )
        assert chief["RefusedNoEffector"] == 1, (
            "the order naming absent hardware vanished from the wire"
        )

        assert deputy["WheelsOwner"] == 2 and deputy["NozzlesOwner"] == 2
        # the re-assert is an ask the plant refused: nothing moved twice
        assert (deputy["WheelsAsks"], deputy["WheelsHonoured"], deputy["WheelsRefused"]) == (
            2,
            1,
            1,
        )
        assert (deputy["NozzlesAsks"], deputy["NozzlesHonoured"], deputy["NozzlesRefused"]) == (
            1,
            1,
            0,
        )
        for frame in after:
            for owner in ("Wheels", "Nozzles"):
                asked, honoured, refused = (
                    frame[f"{owner}{n}"] for n in ("Asks", "Honoured", "Refused")
                )
                assert asked - honoured == refused, f"books do not close: {frame}"
        for body, frame in zip(world.bodies, after, strict=True):
            for group, books in body.authority_ledger.items():
                assert (
                    frame[f"{group.capitalize()}Asks"],
                    frame[f"{group.capitalize()}Honoured"],
                    frame[f"{group.capitalize()}Refused"],
                ) == (books["asks"], books["honoured"], books["refused"]), (
                    f"{body.name}: {group} books differ"
                )
    finally:
        for sub in subs:
            sub.close(linger=0)
        world.close()


@NEEDS_EDS
def test_an_order_naming_no_law_is_refused_on_the_wire(tmp_path: Path) -> None:
    """Law 9 does not exist: the frame arrives, is counted, and no effector moves.

    The plant cannot answer such an order with a handover, and it must not answer
    one with silence either - the vehicle's own ledger frame carries the count, so
    the bench sees a refused order on the downlink rather than inferring it from a
    formation that stayed where it was.
    """
    context = zmq.Context.instance()
    world = fz.ForgeFleet(
        _written(TWIN_OPS, tmp_path, "bad_law.toml"), lockstep=True, ack_timeout_s=5.0
    )
    world.attach_links([fz.bind_link(**_ipc(tmp_path, i)) for i in range(2)])
    world.flush_link()
    sub = _subscribe(context, tmp_path, 0)
    pushes = []
    try:
        for index in range(2):
            push = context.socket(zmq.PUSH)
            push.connect(_ipc(tmp_path, index)["cmd_endpoint"])
            pushes.append(push)
        time.sleep(0.5)  # settle the PUSH handshake

        pushes[0].send_multipart([b"LAW", bytes(encode_law_command(1.0, 1, 9, 1))])
        for index in range(2):
            pushes[index].send_multipart([b"ACK", bytes(encode_step_ack(1.0, 1, 0, 1))])
        world.rig.control_tick()

        chief = world.bodies[0]
        assert world.rig.law_frames == 1, "the frame was not seen on the cmd channel"
        assert chief.mode_stats["refused_unknown_law"] == 1
        assert chief.authority == {"wheels": fz.AUTHORITY_ONBOARD}, (
            "a law the plant does not know moved an effector"
        )
        assert chief.authority_ledger["wheels"] == {"asks": 0, "honoured": 0, "refused": 0}, (
            "an unread order booked an ask"
        )

        # The order lands after the tick that carried it - the sample, the publish
        # and then the command channel - so the frame that reports the refusal is
        # the next tick's.
        for index in range(2):
            pushes[index].send_multipart([b"ACK", bytes(encode_step_ack(2.0, 2, 0, 1))])
        world.rig.control_tick()

        frame = _await_ledger_frame(sub, world.rig.frame)
        assert frame["Frame"] == 2, f"the ledger frame is not the tick after the order: {frame}"
        assert frame["WheelsOwner"] == 1, "the frame names a handover that never happened"
        assert frame["WheelsAsks"] == 0
        assert frame["RefusedNoEffector"] == 1, (
            f"the refusal is missing from the ledger frame: {frame}"
        )
        assert (world.stale_torques, world.foreign_frames, world.bad_frames) == (0, 0, 0)
    finally:
        sub.close(linger=0)
        for push in pushes:
            push.close(linger=0)
        world.close()
