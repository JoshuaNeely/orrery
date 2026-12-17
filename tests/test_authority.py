"""Effector authority handover between onboard controllers and the ground.

A handover re-subscribes an effector's command input between the onboard controller's
output and the lockstep driver's message. The link tests send the 32 B `MODE` frame and
read the 88 B `AUTHORITYSTATE` frame, where asks minus honoured equals refused.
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
    decode_mode_command,
    encode_mode_command,
    encode_step_ack,
    entry,
)
from sim.lockstep import trajectory_sha256

REPO = Path(__file__).resolve().parents[1]
PAIR_OPS = REPO / "sim" / "scenarios" / "pair_ops.toml"
BURN = REPO / "sim" / "scenarios" / "burn.toml"

HOLD_H = np.array([0.0, 100.0, 0.0])  # [spacecraft.fsw.translation] hold_H, along-track
OUTER_BAND_M = 1.0  # ... and outer_m, above which a hold grant is refused
BORESIGHT = np.array([0.0, 0.0, -1.0])  # point_axis_B of both spacecraft
HANDOVER_S = 120.0  # sim time at which these tests move authority


def _written(src: Path, tmp_path: Path, name: str, edits: Mapping[str, str] | None = None) -> Path:
    """Copy a scenario with ``edits`` applied and ``no_display = true`` removed.

    ``no_display = true`` makes ``InitializeSimulation`` wait for a Vizard handshake.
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


def _pointing_deg(body: fz.ForgeBody, other: fz.ForgeBody) -> float:
    """Angle between the declared boresight and the other spacecraft, degrees."""
    sight = _sight_unit(body, other)
    axis = rbk.MRP2C(np.array(body.truth().sigma_bn, dtype=float)) @ BORESIGHT
    return math.degrees(math.acos(max(-1.0, min(1.0, float(axis @ sight)))))


def _sight_unit(body: fz.ForgeBody, other: fz.ForgeBody) -> np.ndarray:
    """Unit inertial direction from one spacecraft to the other."""
    own = np.array(body.truth().r_bn_n, dtype=float)
    sight = np.array(other.truth().r_bn_n, dtype=float) - own
    return sight / np.linalg.norm(sight)


def _burn(sim_time_s: float, burn_id: int) -> BurnCommand:
    """A 0.5 N along-track ground burn lasting one tick."""
    return BurnCommand(
        sim_time_s=sim_time_s, force_n=0.5, axis_b=(0.0, 1.0, 0.0), frame=1, burn_id=burn_id
    )


def test_a_declared_controller_boots_in_charge_of_what_it_named(tmp_path: Path) -> None:
    """Declared onboard controllers boot owning their effectors; absent hardware has no mode."""
    world = fz.ForgeFleet(_written(PAIR_OPS, tmp_path, "boot.toml"), lockstep=False)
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
        refusals = sum(v or 0 for k, v in chief.mode_stats.items() if k.startswith("refused_"))
        assert refusals == 1, f"one refusal counted under several causes: {chief.mode_stats}"
        assert chief.mode_stats["handovers"] == 0, "a refused grant moved authority"
    finally:
        world.close()


def test_a_mode_already_in_force_is_refused_as_no_work(tmp_path: Path) -> None:
    """Re-requesting the current mode is refused as `same`, not counted as a handover."""
    world = fz.ForgeFleet(_written(PAIR_OPS, tmp_path, "asserted.toml"), lockstep=False)
    try:
        deputy = world.bodies[1]
        for _ in range(3):
            assert world.request_authority("deputy", "nozzles", "onboard") == "same"
        assert deputy.mode_stats["refused_same"] == 3
        assert deputy.mode_stats["handovers"] == 0
    finally:
        world.close()


def test_a_group_the_vehicle_has_not_got_raises(tmp_path: Path) -> None:
    """An unknown effector group raises and names the group."""
    world = fz.ForgeFleet(_written(PAIR_OPS, tmp_path, "typo.toml"), lockstep=False)
    try:
        with pytest.raises(fz.ForgeError, match="no effector group 'solar_sails'"):
            world.request_authority("deputy", "solar_sails", "ground")
    finally:
        world.close()


def test_the_ground_holds_the_nozzles_and_a_burn_moves_the_formation(
    tmp_path: Path,
) -> None:
    """With ground nozzle authority, a ground burn is flown and closes the hold error."""
    world = fz.ForgeFleet(_written(PAIR_OPS, tmp_path, "nozzles.toml"), lockstep=False)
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
        assert stats["refused_hold_controller"] == 0, "the refusal held after the grant"
        assert arrived < born - 1.0, f"the burn moved the pair {born - arrived:.3f} m, not 1.5 m"
        assert tank - deputy._fuel_remaining() > 0.0, "a flown burn spent no propellant"
    finally:
        world.close()


def test_a_hold_grant_waits_for_the_controllers_own_band(tmp_path: Path) -> None:
    """Returning nozzles onboard is refused outside ``outer_m`` and granted inside it.

    After the grant, ground burns are refused again.
    """
    world = fz.ForgeFleet(_written(PAIR_OPS, tmp_path, "band.toml"), lockstep=False)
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
        assert deputy.burn_stats["refused_hold_controller"] == 1, (
            "the ground still commands nozzles the simulation took back"
        )
    finally:
        world.close()


def test_a_pointing_grant_drifts_off_the_other_vehicle_and_the_controller_reacquires_it(
    tmp_path: Path,
) -> None:
    """Ground wheel authority lets pointing drift; returning it re-acquires the target gently."""
    world = fz.ForgeFleet(_written(PAIR_OPS, tmp_path, "pointing.toml"), lockstep=False)
    try:
        chief, deputy = world.bodies
        world.run_to(HANDOVER_S)
        held = _pointing_deg(deputy, chief)
        assert world.request_authority("deputy", "wheels", fz.AUTHORITY_GROUND) == "granted"
        world.run_to(150.0)
        drifted = _pointing_deg(deputy, chief)
        assert drifted > held + 0.02, (
            f"the sightline moved {held:.4f} to {drifted:.4f} deg with the mode off the wheels"
        )
        assert world.request_authority("deputy", "wheels", fz.AUTHORITY_ONBOARD) == "granted"
        world.run_to(240.0)
        back = _pointing_deg(deputy, chief)
        assert back < 0.05, (
            f"the mode left the vehicle {back:.4f} deg off the other vehicle after 90 s"
        )
        assert back < 0.1, f"{back:.4f} deg is outside the camera's frame centre"
        wheels = deputy.wheel_speeds
        assert wheels is not None, "the deputy mounts no wheels to saturate"
        peak = float(np.max(np.abs(wheels)))
        assert peak < 1.0, f"the hand-back drove a wheel to {peak:.3f} rad/s"
    finally:
        world.close()


def test_the_bus_log_moves_when_authority_moves(tmp_path: Path) -> None:
    """Bus torque is counted once per tick as refused or honoured, following the current owner."""
    world = fz.ForgeFleet(_written(PAIR_OPS, tmp_path, "log.toml"), lockstep=False)
    try:
        deputy = world.bodies[1]
        world.run_to(HANDOVER_S)
        assert (deputy.torque_stats["refused_sim_controller"], deputy.torque_stats["honoured"]) == (
            120,
            0,
        ), f"the first 120 s read {deputy.torque_stats}"
        world.request_authority("deputy", "wheels", fz.AUTHORITY_GROUND)
        world.run_to(150.0)
        assert (deputy.torque_stats["refused_sim_controller"], deputy.torque_stats["honoured"]) == (
            120,
            30,
        ), f"30 s of ground authority read {deputy.torque_stats}"
        world.request_authority("deputy", "wheels", fz.AUTHORITY_ONBOARD)
        world.run_to(160.0)
        assert (deputy.torque_stats["refused_sim_controller"], deputy.torque_stats["honoured"]) == (
            130,
            30,
        ), f"the mode took back the ticks and read {deputy.torque_stats}"
    finally:
        world.close()


def test_a_vehicle_with_no_controller_boots_with_the_ground_in_charge(tmp_path: Path) -> None:
    """Without an onboard controller, effectors boot on ground authority; onboard grants refuse."""
    world = fz.ForgeFleet(_written(BURN, tmp_path, "no_controller.toml"), lockstep=False)
    try:
        body = world.bodies[0]
        assert body.sim_controllers == {}, f"{body.name} declares {body.sim_controllers}"
        assert set(body.authority) == {"wheels", "nozzles"}
        assert all(mode == fz.AUTHORITY_GROUND for mode in body.authority.values())
        assert world.request_authority(body.name, "wheels", fz.AUTHORITY_ONBOARD) == "no_controller"
        assert world.request_authority(body.name, "wheels", fz.AUTHORITY_GROUND) == "same"
        assert body.mode_stats["handovers"] == 0
        assert body.mode_stats["refused_no_controller"] == 1
    finally:
        world.close()


def test_a_rule_that_commands_another_port_leaves_the_check_shut(tmp_path: Path) -> None:
    """An ``ideal`` hold controller writes the force port, so nozzle grants are `unsupported`.

    The wheels hand over normally.
    """
    edits = {'authority = "pulses"': 'authority = "ideal"'}
    world = fz.ForgeFleet(_written(PAIR_OPS, tmp_path, "ideal.toml", edits), lockstep=False)
    try:
        deputy = world.bodies[1]
        assert deputy.authority["nozzles"] == fz.AUTHORITY_ONBOARD, "an ideal mode still holds"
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
    """Refused authority requests leave both trajectories bit-identical to an untouched run."""
    control = fz.ForgeFleet(_written(PAIR_OPS, tmp_path, "control.toml"), lockstep=False)
    try:
        control.run_to(180.0)
        whole = {name: control.rate_history(name) for name in ("chief", "deputy")}
    finally:
        control.close()

    world = fz.ForgeFleet(_written(PAIR_OPS, tmp_path, "formation.toml"), lockstep=False)
    try:
        world.request_authority("chief", "nozzles", fz.AUTHORITY_ONBOARD)
        world.request_authority("deputy", "wheels", fz.AUTHORITY_ONBOARD)
        world.run_to(180.0)
        for name in ("chief", "deputy"):
            assert trajectory_sha256(world.rate_history(name)) == trajectory_sha256(whole[name]), (
                f"{name}'s trajectory changed because the fleet grew an authority check"
            )
        for body in world.bodies:
            assert body.mode_stats["handovers"] == 0, f"{body.name} handed over unprompted"
    finally:
        world.close()


# ---- MODE frame over the link --------------------------------------------------

NEEDS_EDS = pytest.mark.skipif(not available(), reason="run edslink/build.sh to build the EDS DB")


def _ipc(tmp_path: Path, index: int) -> dict[str, str]:
    """bind_link kwargs with per-vehicle ipc endpoints."""
    return {
        "sensor_endpoint": f"ipc://{tmp_path}/sensor{index}",
        "cmd_endpoint": f"ipc://{tmp_path}/cmd{index}",
        "truth_endpoint": f"ipc://{tmp_path}/truth{index}",
        "echo_endpoint": f"ipc://{tmp_path}/echo{index}",
    }


@NEEDS_EDS
def test_the_handover_frame_round_trips_at_its_pinned_length() -> None:
    """The MODE frame round-trips at 32 B, the size ``orrery_bus_msg.h`` asserts."""
    payload = bytes(encode_mode_command(12.5, 41, 2, 1))
    assert len(payload) == 32, "the handover frame changed size without either side noticing"
    cmd = decode_mode_command(payload)
    assert cmd.sim_time_s == pytest.approx(12.5)
    assert cmd.frame == 41
    assert cmd.mode == 2, "mode 2 is the station-keeping hold"
    assert cmd.owner == 1, "owner 1 is the mode"


@NEEDS_EDS
def test_a_handover_frame_moves_the_wire_and_never_blocks_the_tick(tmp_path: Path) -> None:
    """A MODE frame moves wheel authority without blocking the tick barrier."""
    context = zmq.Context.instance()
    world = fz.ForgeFleet(
        _written(PAIR_OPS, tmp_path, "link.toml"), lockstep=True, ack_timeout_s=5.0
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

        pushes[1].send_multipart([b"MODE", bytes(encode_mode_command(1.0, 1, 1, 2))])
        for index in range(2):
            pushes[index].send_multipart([b"ACK", bytes(encode_step_ack(1.0, 1, 0, 1))])
        world.driver.control_tick()

        deputy = world.bodies[1]
        assert deputy.authority["wheels"] == fz.AUTHORITY_GROUND, (
            "the frame arrived and the mode stayed"
        )
        assert deputy.mode_stats["handovers"] == 1
        assert world.driver.mode_frames == 1, "the frame was not seen on the cmd channel"
        assert (world.stale_torques, world.foreign_frames, world.bad_frames) == (0, 0, 0)

        for index in range(2):
            pushes[index].send_multipart([b"ACK", bytes(encode_step_ack(2.0, 2, 0, 1))])
        world.driver.control_tick()
        stats = deputy.torque_stats
        assert stats["refused_sim_controller"] == 0, (
            f"the simulation kept refusing a bus it no longer holds: {stats}"
        )
        assert stats["honoured"] == 2, f"two ticks of ground authority read {stats}"
    finally:
        for push in pushes:
            push.close(linger=0)
        world.close()


@NEEDS_EDS
def test_a_handover_with_nothing_to_hand_over_is_counted_and_dropped(tmp_path: Path) -> None:
    """A MODE frame for a vehicle with no onboard controller is counted and changes nothing."""
    context = zmq.Context.instance()
    scenario = fz.ForgeScenario(
        _written(BURN, tmp_path, "no_mode_link.toml"), lockstep=True, ack_timeout_s=2.0
    )
    scenario.attach_link(fz.bind_link(**_ipc(tmp_path, 0)))
    scenario.flush_link()
    push = context.socket(zmq.PUSH)
    push.connect(_ipc(tmp_path, 0)["cmd_endpoint"])
    time.sleep(0.5)  # settle the PUSH handshake
    try:
        assert not scenario.body.has_control_modes, (
            "this sim grew a mode; the seat needs a bare one"
        )
        push.send_multipart([b"MODE", bytes(encode_mode_command(1.0, 1, 1, 1))])
        push.send_multipart([b"ACK", bytes(encode_step_ack(1.0, 1, 0, 1))])
        scenario.control_tick()
        assert scenario.driver.mode_frames == 1, "the frame was swallowed before the tally"
        assert scenario.body.mode_stats["handovers"] == 0
        assert scenario.body.authority["wheels"] == fz.AUTHORITY_GROUND
        assert scenario.bad_frames == 0, (
            "a handover for a controller-less sim is a refusal, not a bad frame"
        )
    finally:
        push.close(linger=0)
        scenario.close()


# ---- AUTHORITYSTATE frame on the downlink ------------------------------------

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


def _read_index_frame(payload: bytes) -> dict[str, int | float]:
    """Decode one ``BSK_LINK/AuthorityState`` body into a plain dict."""
    obj = entry("BSK_LINK/AuthorityState")(_lib().PackedObject(payload))
    return {name: obj[name]() for name in AUTHORITY_FIELDS}


def _subscribe(context: zmq.Context, tmp_path: Path, index: int) -> zmq.Socket:
    """Subscribe to one vehicle's sensor feed."""
    sub = context.socket(zmq.SUB)
    sub.connect(_ipc(tmp_path, index)["sensor_endpoint"])
    sub.setsockopt(zmq.SUBSCRIBE, b"")
    return sub


def _await_index_frame(
    sub: zmq.Socket, want_frame: int, tries: int = 400
) -> dict[str, int | float]:
    """Return the first AUTHORITYSTATE frame at or after ``want_frame``."""
    for _ in range(tries):
        if sub.poll(50, zmq.POLLIN) != zmq.POLLIN:
            continue
        parts = sub.recv_multipart()
        if parts[0] != b"AUTHORITYSTATE":
            continue
        frame = _read_index_frame(parts[1])
        if frame["Frame"] >= want_frame:
            return frame
    raise AssertionError(f"no log frame at or after frame {want_frame} reached the wire")


@NEEDS_EDS
def test_the_log_frame_ships_the_check_books(tmp_path: Path) -> None:
    """AUTHORITYSTATE reports each effector's owner and request counts.

    An absent effector reports owner 0 and its requests count under RefusedNoEffector.
    """
    context = zmq.Context.instance()
    assert len(bytes(entry("BSK_LINK/AuthorityState")())) == 120, "the log frame resized"
    world = fz.ForgeFleet(_written(PAIR_OPS, tmp_path, "log.toml"), lockstep=False)
    world.attach_links([fz.bind_link(**_ipc(tmp_path, i)) for i in range(2)])
    subs = [_subscribe(context, tmp_path, i) for i in range(2)]
    try:
        world.run_to(12.0)
        at_frame = world.driver.frame
        before = [_await_index_frame(sub, at_frame) for sub in subs]
        for name, frame in zip(("chief", "deputy"), before, strict=True):
            assert frame["WheelsOwner"] == 1, (
                f"{name}: the declared pointing controller boots off the wheels"
            )
            assert frame["WheelsAsks"] == 0, f"{name}: books were open before anyone asked"
            assert frame["RefusedNoEffector"] == 0

        results = [
            world.request_authority("chief", "wheels", fz.AUTHORITY_GROUND),
            world.request_authority("deputy", "wheels", fz.AUTHORITY_GROUND),
            world.request_authority("deputy", "nozzles", fz.AUTHORITY_GROUND),
            world.request_authority("deputy", "wheels", fz.AUTHORITY_GROUND),  # a re-assert
            world.request_authority("chief", "nozzles", fz.AUTHORITY_ONBOARD),  # no such hardware
        ]
        assert results == ["granted", "granted", "granted", "same", "no_hardware"], results
        world.run_to(24.0)

        after = [_await_index_frame(sub, world.driver.frame) for sub in subs]
        chief, deputy = after
        assert chief["WheelsOwner"] == 2, "the frame still names the mode that no longer commands"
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
        # The re-request is refused, so nothing moves twice.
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
            for group, books in body.authority_table.items():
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
def test_an_order_naming_no_mode_is_refused_on_the_wire(tmp_path: Path) -> None:
    """An unknown control mode in a MODE frame is refused and reported in AUTHORITYSTATE."""
    context = zmq.Context.instance()
    world = fz.ForgeFleet(
        _written(PAIR_OPS, tmp_path, "bad_mode.toml"), lockstep=True, ack_timeout_s=5.0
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

        pushes[0].send_multipart([b"MODE", bytes(encode_mode_command(1.0, 1, 9, 1))])
        for index in range(2):
            pushes[index].send_multipart([b"ACK", bytes(encode_step_ack(1.0, 1, 0, 1))])
        world.driver.control_tick()

        chief = world.bodies[0]
        assert world.driver.mode_frames == 1, "the frame was not seen on the cmd channel"
        assert chief.mode_stats["refused_unknown_mode"] == 1
        assert chief.authority == {"wheels": fz.AUTHORITY_ONBOARD}, (
            "a mode the simulation does not know moved an effector"
        )
        assert chief.authority_table["wheels"] == {"asks": 0, "honoured": 0, "refused": 0}, (
            "an unread order booked an ask"
        )

        # The command is applied after its tick publishes, so the next tick reports it.
        for index in range(2):
            pushes[index].send_multipart([b"ACK", bytes(encode_step_ack(2.0, 2, 0, 1))])
        world.driver.control_tick()

        frame = _await_index_frame(sub, world.driver.frame)
        assert frame["Frame"] == 2, f"the log frame is not the tick after the order: {frame}"
        assert frame["WheelsOwner"] == 1, "the frame names a handover that never happened"
        assert frame["WheelsAsks"] == 0
        assert frame["RefusedNoEffector"] == 1, (
            f"the refusal is missing from the log frame: {frame}"
        )
        assert (world.stale_torques, world.foreign_frames, world.bad_frames) == (0, 0, 0)
    finally:
        sub.close(linger=0)
        for push in pushes:
            push.close(linger=0)
        world.close()
