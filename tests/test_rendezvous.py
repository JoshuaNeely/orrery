"""Rendezvous scenario, offline: ground plan arithmetic, pointing control and `--pointing`.

The scenario TOML must match the two-body transfer plan. Pointing control is integrated in numpy
from 90 deg off and must hold a line of sight rotating at orbital rate; this also anchors the
``q_BN`` convention. A built fleet with ``--pointing`` turns toward the target without a renderer.
"""

from __future__ import annotations

import math
import tomllib
from pathlib import Path

import numpy as np
import pytest

from sim.forge_scenario import _parse_pointing
from sim.pointing import (
    TORQUE_MAX,
    bmat_mrp,
    boresight_in_n,
    desired_q,
    matrix_to_q,
    mrp_to_q,
    pointing_angle_rad,
    pointing_torque,
    q_to_matrix,
)
from sim.rendezvous_ats import (
    MU,
    R_HIGH,
    R_LOW,
    STANDOFF_M,
    V_CHASER0,
    arrival_arc_m,
    plan,
    pointing_engage_s,
    target_birth,
)

REPO = Path(__file__).resolve().parents[1]
SCENARIO = REPO / "sim" / "scenarios" / "rendezvous.toml"


def _mrp_shadow(sigma: np.ndarray) -> np.ndarray:
    """Switch an integrated MRP to its shadow set when |sigma| > 1."""
    s2 = float(sigma @ sigma)
    return -sigma / s2 if s2 > 1.0 else sigma


# ------------------------------------------------------------ quaternion convention


def test_quaternion_round_trip_and_identity_map() -> None:
    """Quaternions round-trip through matrices and identity points -Z_B at inertial -Z."""
    assert np.allclose(q_to_matrix([0.0, 0.0, 0.0, 1.0]), np.eye(3))
    assert np.allclose(boresight_in_n([0.0, 0.0, 0.0, 1.0]), [0.0, 0.0, -1.0])
    q = [0.0, 0.0, math.sin(math.pi / 8), math.cos(math.pi / 8)]  # 45 deg about Z
    r = q_to_matrix(q)
    assert np.allclose(np.linalg.det(r), 1.0)
    back = matrix_to_q(r)
    assert np.allclose(np.abs(np.dot(back, q)), 1.0)


def test_q_maps_inertial_into_body() -> None:
    """``R(q_BN)`` maps inertial components into the body frame: ``v_B = R(q_BN) v_N``."""
    a = math.pi / 2
    q = [0.0, -math.sin(a / 2), 0.0, math.cos(a / 2)]  # -90 about +Y, q_BN
    assert np.allclose(boresight_in_n(q), [1.0, 0.0, 0.0], atol=1e-12)
    v_n = np.array([1.0, 0.0, 0.0])
    assert np.allclose(q_to_matrix(q) @ v_n, [0.0, 0.0, -1.0])


def test_mrp_and_quaternion_describe_the_same_attitude() -> None:
    """`mrp_to_q` matches Basilisk's MRP2EP reordered to scalar-last."""
    from Basilisk.utilities import RigidBodyKinematics as rbk

    sigma = np.array([0.08936925152772848, -0.10359505095011458, 0.13468499624535185])
    q = mrp_to_q(sigma)
    assert abs(float(np.linalg.norm(q)) - 1.0) < 1e-12
    # MRP2EP returns scalar-first [eta, e1, e2, e3].
    b = np.asarray(rbk.MRP2EP(sigma.tolist()), dtype=float)
    q_ref = np.array([b[1], b[2], b[3], b[0]])  # scalar-last
    assert np.allclose(q_ref, q, atol=1e-12)
    assert np.allclose(boresight_in_n(sigma), boresight_in_n(q), atol=1e-12)


def test_desired_q_points_the_boresight_at_the_target() -> None:
    """``desired_q`` aligns -Z_B with the line of sight."""
    rng = np.random.default_rng(20261202)
    for _ in range(20):
        r = rng.normal(size=3) * 7e6
        v = np.cross(rng.normal(size=3), r)
        los = rng.normal(size=3)
        los /= np.linalg.norm(los)
        q = desired_q(r, v, los)
        axis = boresight_in_n(q)
        assert np.dot(axis, los) > 1.0 - 1e-12


def test_pointing_control_converges_and_holds_a_rotating_line_of_sight() -> None:
    """Pointing control converges from 90 deg off and holds a rotating line of sight to 0.020 rad.

    The target leads by 10 km along-track on the same circular orbit. The MRP is integrated
    with ``sdot = 1/4 B(sigma) omega``, the kinematics Basilisk uses.
    """
    n = math.sqrt(MU / R_HIGH**3)
    dt, t_settle = 0.25, 400.0
    r = np.array([R_HIGH, 0.0, 0.0])
    v = np.array([0.0, n * R_HIGH, 0.0])
    sigma = np.zeros(3)  # -Z_B starts nadir while the line of sight is ahead
    omega = np.zeros(3)
    i_body = np.diag([375.0, 310.0, 270.0])
    worst_after_settle = 0.0
    t = 0.0
    while t < t_settle:
        t += dt
        ahead = n * t + STANDOFF_M / R_HIGH
        r_dep = R_HIGH * np.array([math.cos(ahead), math.sin(ahead), 0.0])
        v_dep = np.array([-n * R_HIGH * math.sin(ahead), n * R_HIGH * math.cos(ahead), 0.0])
        u = pointing_torque(sigma, omega, r, v, r_dep, v_dep)
        assert np.linalg.norm(u) <= TORQUE_MAX + 1e-9
        sigma = sigma + 0.25 * bmat_mrp(sigma) @ omega * dt
        sigma = _mrp_shadow(sigma)
        omega = omega + np.linalg.solve(i_body, u - np.cross(omega, i_body @ omega)) * dt
        # The chaser coasts on its circular orbit.
        r = r + v * dt
        v = v - (MU / np.linalg.norm(r) ** 3) * r * dt
        ang = pointing_angle_rad(sigma, r, r_dep)
        if t >= 250.0:
            worst_after_settle = max(worst_after_settle, ang)
    assert worst_after_settle < 0.020, (
        f"the stare drifted to {worst_after_settle:.4f} rad - the controller does not hold "
        "a LOS rotating at orbital rate"
    )


def test_pointing_angle_reads_the_wrong_way_up() -> None:
    """The pointing angle is 0 when aimed at the target and pi when aimed away."""
    r_a, r_b = [R_LOW, 0.0, 0.0], [R_HIGH, 0.0, 0.0]
    q_toward = desired_q(r_a, [0.0, 7500.0, 0.0], np.array(r_b) - np.array(r_a))
    assert pointing_angle_rad(q_toward, r_a, r_b) < 1e-9
    q_away = desired_q(r_b, [0.0, 7500.0, 0.0], np.array(r_a) - np.array(r_b))
    assert pointing_angle_rad(q_away, r_a, r_b) > math.pi - 1e-6


# ------------------------------------------------------------------ ground plan


def test_plan_prices_the_mission_and_phases_the_arrival() -> None:
    """The plan's burns match their delta-v, fit the tank and arrive near 10 km standoff."""
    pl = plan()
    assert abs(pl.dv1_bought - pl.dv1) < 0.5  # whole-second burns
    assert abs(pl.dv2_bought - pl.dv2) < 0.5
    assert pl.kg < 8.0, "the plan must fit the declared tank with margin"
    assert 5.0e3 < arrival_arc_m(pl) < 13.0e3  # whole-second burns shift the 10 km arrival
    assert pl.t_pointing > pl.t2 + pl.dt2  # pointing starts after the last burn
    assert pointing_engage_s() == float(pl.t_pointing)


def test_plan_axes_are_the_exact_prograde_directions() -> None:
    """Burn axis 1 is the velocity direction 60 s into the circular starting orbit."""
    pl = plan()
    n_low = math.sqrt(MU / R_LOW**3)
    pos = np.array([R_LOW * math.cos(n_low * 60.0), R_LOW * math.sin(n_low * 60.0), 0.0])
    vel = np.array([-math.sin(n_low * 60.0), math.cos(n_low * 60.0), 0.0])
    axis = np.array(pl.axis1)
    assert axis @ vel > 1.0 - 1e-12
    assert abs(np.linalg.norm(axis) - 1.0) < 1e-12
    assert pos[0] > 0.0 and axis[0] < 0.0


def test_scenario_toml_carries_the_plans_digits() -> None:
    """The scenario's initial states match the plan to the metre and the tank has 10% margin."""
    data = tomllib.loads(SCENARIO.read_text())
    chaser, target = data["spacecraft"]
    assert (chaser["name"], target["name"]) == ("chief", "deputy")
    assert list(chaser["orbit"]["rv"]["position"]) == [6.92e6, 0.0, 0.0]
    assert np.allclose(chaser["orbit"]["rv"]["velocity"], V_CHASER0, atol=0.05)
    r_dep, v_dep = target_birth()
    assert np.allclose(target["orbit"]["rv"]["position"], r_dep, atol=1.0)
    assert np.allclose(target["orbit"]["rv"]["velocity"], v_dep, atol=0.05)
    tanks = [e["fuel_tank"] for e in chaser["effectors"] if "fuel_tank" in e]
    assert len(tanks) == 1
    assert tanks[0]["fuel_mass"] >= plan().kg * 1.1


# ------------------------------------------------------------------- --pointing option


def test_pointing_flag_parses_and_refuses_nonsense() -> None:
    """``--pointing`` accepts only CHASER:TARGET[:ENGAGE_S]."""
    assert _parse_pointing("chief:deputy:3035") == ("chief", "deputy", 3035.0)
    assert _parse_pointing("chief:deputy") == ("chief", "deputy", 0.0)
    for bad in ("chief", "chief:dep:late", "", "a:b:c:d"):
        with pytest.raises(ValueError):
            _parse_pointing(bad)


def test_fleet_world_with_pointing_engaged_actually_turns_toward_the_station() -> None:
    """A Basilisk fleet with pointing engaged at t=0 turns the chaser onto the line of sight.

    Runs standalone without flight software or a renderer.
    """
    from sim.forge_scenario import ForgeFleet

    world = ForgeFleet(SCENARIO, pointing=("chief", "deputy", 0.0), lockstep=False)
    try:
        chaser, station = world.bodies
        start = pointing_angle_rad(
            chaser.truth().sigma_bn, chaser.truth().r_bn_n, station.truth().r_bn_n
        )
        assert 1.0 < start < 2.5  # starts ~90 deg off the line of sight
        world.run_to(300.0)
        end = pointing_angle_rad(
            chaser.truth().sigma_bn, chaser.truth().r_bn_n, station.truth().r_bn_n
        )
        assert end < start - 0.5, f"the stare moved {start:.2f} -> {end:.2f} rad: not toward it"
        assert end < 0.15, f"300 s of authority left {end:.3f} rad of aim error"
    finally:
        world.close()


# ---------------------------------------------------------------- command sequence


def test_the_sequence_loads_the_file_this_client_uploaded() -> None:
    """The rendezvous command sequence loads ``sc_ats_rendz.tbl`` and validates only its own counts.

    VerifyATS counts each command with its 8-byte ATS entry header.
    """
    from types import SimpleNamespace
    from typing import cast

    import sim.hohmann_ats as hohmann
    from codegen.eds2cosmos import build_eds
    from sim.ats_compose import ATS_HDR_BYTES, AtsSequence
    from sim.burn_probe import BurnLog, burn_packet
    from sim.ground_probe import CFS, MISSION_DEFS, GroundClient
    from sim.hohmann_ats import said
    from sim.rendezvous_ats import ATS_FILE, build_sequence

    assert ATS_FILE != hohmann.ATS_FILE

    pkts = {p.name: p for p in build_eds(CFS, MISSION_DEFS).packets()}

    # VerifyATS counts each command with its 8-byte ATS entry header.
    seq = AtsSequence()
    seq.add(60, burn_packet(pkts, 50.0, 68.0, (0.0, 1.0, 0.0)))
    seq.add(2949, burn_packet(pkts, 50.0, 66.0, (0.0, -1.0, 0.0)))
    assert sum(ATS_HDR_BYTES + len(packet) for _, packet in seq.entries) == 112
    sent: list[bytes] = []
    fake_client = cast(GroundClient, SimpleNamespace(send_packet=sent.append))
    steps, sequence_next = build_sequence(2, 112)

    steps["load"].command(pkts, fake_client)
    assert b"sc_ats_rendz" in sent[-1], "the load packet does not name this client's file"
    assert b"hohmann" not in sent[-1], "the load packet reaches for another mission's table"

    (word,) = steps["validate"].words
    assert word == "Verify ATS Table: command count = 2, byte count = 112"

    def log_saying(text: str) -> BurnLog:
        log = BurnLog(pkts)
        log.events.append(("TBL", 33))
        log.texts[("TBL", 33)] = text
        return log

    wrong = said(log_saying("Verify ATS Table: command count = 3, byte count = 168"), word, 0)
    assert wrong is None
    right = said(log_saying("Verify ATS Table: command count = 2, byte count = 112"), word, 0)
    assert right
    assert sequence_next["validate"] == "activate"


# ------------------------------------------------------------------------ fuel


def test_the_plan_prices_fuel_per_nozzle_not_per_newton() -> None:
    """The plan prices fuel per nozzle: a burn along a unit axis costs ``|ax|+|ay|+|az|``.

    ``sim.thruster_alloc`` fires each force component on its own thruster group.
    """
    from sim.rendezvous_ats import FORCE_N, G0, ISP_S, plan

    pl = plan()
    straight = FORCE_N * (pl.dt1 + pl.dt2) / (ISP_S * G0)
    l1 = abs(pl.axis1[0]) + abs(pl.axis1[1]) + abs(pl.axis1[2])

    assert l1 > 1.0
    assert pl.kg > straight
    assert abs(pl.kg - straight * l1) < 0.02  # whole-second rounding
    assert abs(7.379 - pl.kg) < 0.2  # measured consumption on the bench


# ---------------------------------------------------------------- pointing record


def test_the_stare_monitor_scores_same_second_pairs_or_says_nothing() -> None:
    """`stare_sample` scores only same-second chief/deputy pairs and returns None otherwise.

    The deputy moves ~7.5 km/s, so a stale sample swings the line of sight by tens of degrees.
    """
    from sim.pointing import _dcm_to_mrp, desired_q, pointing_angle_rad, q_to_matrix
    from sim.rendezvous_ats import SAME_SECOND_S, stare_sample

    r, v = 6_998_500.0, 7546.0  # m, m/s: the chaser's circular orbit after transfer
    along = np.array([r, 4600.0, 0.0])
    sigma = _dcm_to_mrp(  # aims -Z_B at the same-second deputy
        q_to_matrix(desired_q([r, 0.0, 0.0], [0.0, v, 0.0], along - np.array([r, 0.0, 0.0])))
    )
    chief = [3215.0, r, 0.0, 0.0, 0.0, v, 0.0, *sigma.tolist(), *([0.0] * 12)]

    def deputy(t: float, along_m: float) -> list[float]:
        return [t, r, along_m, 0.0, 0.0, v, 0.0, 0.0, 0.0, 0.0, *([0.0] * 12)]

    paired = stare_sample(chief, deputy(3215.0, 4600.0))
    assert paired is not None
    assert paired < 0.01

    assert stare_sample(chief, deputy(3215.0 - SAME_SECOND_S, 4600.0)) is None
    assert stare_sample(chief, deputy(3215.0 - 2.0, 4600.0 - 2.0 * v)) is None
    assert stare_sample(chief, None) is None

    # Unpaired samples give a wrong angle: the late deputy sits behind the paired one.
    lying = pointing_angle_rad(sigma.tolist(), chief[1:4], deputy(3213.0, 4600.0 - 2.0 * v)[1:4])
    assert math.degrees(lying) > 90.0


# ------------------------------------------------------ hardware: camera, nozzles


def test_the_declared_camera_is_the_checked_camera() -> None:
    """The chief's declared camera sets the pointing band and is mounted on the pointed axis.

    The band is 80% of the half field of view, the mount puts the view axis on -Z_B, the record
    mode is snap, and visualization is enabled without streaming or saving.
    """
    from sim.rendezvous_ats import POINTING_MAX_RAD

    cfg = tomllib.loads(SCENARIO.read_text())
    cams = [c for c in cfg["camera"] if c["parent"] == "chief"]
    assert len(cams) == 1, "the chief carries exactly one camera"
    cam = cams[0]

    assert math.isclose(POINTING_MAX_RAD, 0.8 * float(cam["field_of_view"]) / 2.0)
    # 180 deg about body +X puts the camera view axis on -Z_B.
    assert tuple(float(v) for v in cam["sigma_CB"]) == (1.0, 0.0, 0.0)
    assert tuple(float(v) for v in cam["camera_pos_B"]) == (0.0, 0.0, 0.0)
    assert cam["record_mode"] == "snap"
    # Visualization without live_stream or save_file opens no socket.
    assert cfg["visualization"]["enabled"] is True
    assert cfg["visualization"].get("live_stream", False) is False


def test_the_recorder_learns_the_nozzles() -> None:
    """`register_plumes` adds one thruster state per nozzle and writes forces once per step.

    vizInterface deduplicates messages by timestamp, so each step writes the achieved force exactly
    once under a fresh stamp; an order not renewed reads zero on the next step.
    """
    from types import SimpleNamespace

    viz_iface = pytest.importorskip("Basilisk.simulation.vizInterface")

    from sim.viz_instruments import register_plumes

    viz = viz_iface.VizInterface()
    viz.settings = viz_iface.VizSettings()  # normally set by enableUnityVisualization
    sc_data = viz_iface.VizSpacecraftData()
    sc_data.spacecraftName = "chief"
    sc_data.parentSpacecraftName = "earth"
    viz.scData.push_back(sc_data)

    eff = SimpleNamespace(ModelTag="chief_thrEff", r_PcP_P=[0.0, 0.0, 0.0])
    dirs = [[1.0, 0.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 1.0, 0.0]]
    led = register_plumes(SimpleNamespace(viz=viz), "chief", eff, dirs, [30.0] * 4)
    assert led is not None
    got = viz.scData[0]
    assert got.thrInMsgs.size() == 4
    assert got.thrInfo.size() == 4
    assert got.thrInfo[0].thrTag == "chief_thrEff"

    # Zero before the first order.
    led.pump(60.9)
    assert led.read_forces() == [0.0] * 4

    # The next pump writes the achieved duty as force once.
    led.order([0.1, 0.05, 0.0, 0.2], 0.1)  # 30 N nozzle: 1.0, 0.5, 0, clipped 1
    led.pump(61.0)
    assert led.read_forces() == [30.0, 15.0, 0.0, 30.0]
    assert led.read_factors() == [1.0, 0.5, 0.0, 1.0]
    # An order is consumed by one pump.
    led.pump(61.1)
    assert led.read_forces() == [0.0, 0.0, 0.0, 0.0]

    # No viz, no thruster effector, or unknown spacecraft: nothing registered.
    assert register_plumes(SimpleNamespace(viz=None), "chief", eff, dirs, [30.0] * 4) is None
    assert register_plumes(SimpleNamespace(viz=viz), "chief", None, dirs, [30.0] * 4) is None
    assert register_plumes(SimpleNamespace(viz=viz), "nobody", eff, dirs, [30.0] * 4) is None


def test_the_grader_reads_both_recordings_framings(tmp_path: Path) -> None:
    """`read_frames` and `grade_recording` read both varint-framed and envelope-led recordings."""
    import struct

    from sim.viz_record import grade_recording, read_frames

    def varint(n: int) -> bytes:
        out = b""
        while True:
            b = n & 0x7F
            n >>= 7
            out += bytes([b | (0x80 if n else 0x00)])
            if not n:
                return out

    def envelope(seq: int, t_s: float) -> bytes:
        return b"\x0a\x0b\x08" + bytes([seq]) + b"\x11" + struct.pack("<d", t_s * 1e9)

    def state(name: str, x_m: float) -> bytes:
        nb = name.encode()
        body = b"\x0a" + bytes([len(nb)]) + nb + b"\x12\x18" + struct.pack("<3d", x_m, 0.0, 0.0)
        return b"\x1a" + varint(len(body)) + body

    # classic framing: varint length + envelope-led body
    f1 = envelope(1, 0.0) + state("chief", 0.0)
    f2 = envelope(2, 60.0) + state("chief", 5_000.0)
    classic = varint(len(f1)) + f1 + varint(len(f2)) + f2
    old = tmp_path / "old.bin"
    old.write_bytes(classic)
    frames = read_frames(old)
    assert [f.seq for f in frames] == [1, 2]
    assert "moved" in grade_recording(old, duration_s=61.0)

    # Instrumented framing: envelope-led blocks with settings fields and a preamble
    # the varint walk cannot parse.
    blocks = b"\xed\x0b\x00\x00"
    for seq, x in ((1, 0.0), (2, 5_000.0)):
        block = envelope(seq, 60.0 * (seq - 1)) + state("chief", x) + b"\x52\x05black\x52\x00"
        blocks += b"\xf2\x0a" + block
    new = tmp_path / "new.bin"
    new.write_bytes(blocks)
    frames = read_frames(new)
    assert len(frames) == 2, "the anchored reading must find both state frames"
    assert frames[1].states.get("chief") == (5_000.0, 0.0, 0.0)
    assert "moved" in grade_recording(new, duration_s=61.0)
