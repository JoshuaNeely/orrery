"""ForgeScenario (bskforge-built) produces the same trajectory digest as the hand-written scenario.

Effector order relies on ``restore_effector_order``. An onboard controller in TOML owns
its effector; unrecognized ``[spacecraft.fsw.*]`` sections are refused.
"""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import zmq
from bskforge import load_scenario

from codegen.eds_sources import CFS
from sim import detumble_scenario as dz
from sim import forge_scenario as fz
from sim.eds_link import available, decode_onboard_state, encode_step_ack, encode_torque_command
from sim.forge_scenario.world import _reject_fsw

pytestmark = [
    pytest.mark.skipif(not CFS.is_dir(), reason="cFS is not fetched: run scripts/fetch_cfs.sh"),
    pytest.mark.skipif(not available(), reason="run edslink/build.sh to build the EDS database"),
]

ORRERY_TOML = fz.DEFAULT_SCENARIO.parent / "chief.toml"


_MINIMAL_TOML = """\
[simulation]
duration = 10.0
[simulation.dt]
dynamics = 1.0
fsw = 1.0
[world]
central_body = "earth"
epoch = "2026-03-20 12:00:00.0 TDB"
[world.spice]
enabled = true
[[world.gravities]]
name = "earth"
central = true
[[world.gravities]]
name = "sun"
[[spacecraft]]
name = "sc1"
"""


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "scenario.toml"
    path.write_text(body, encoding="utf-8")
    return path


def test_forge_sim_matches_handwritten_sim_bit_for_bit() -> None:
    """ForgeScenario and DetumbleScenario give the same rate-history digest.

    bskforge adds point-mass gravity, which does not affect the hashed attitude rates.
    """
    forge = fz.ForgeScenario()
    forge.run_to(60.0)
    forge_digest = fz.trajectory_sha256(forge.rate_history)
    forge_ratio = forge.rate_norm() / np.linalg.norm(dz.INITIAL_RATE_RADS)

    hand = dz.DetumbleScenario(control_period_s=1.0)
    hand.run_to(60.0)
    hand_digest = dz.trajectory_sha256(hand.rate_history)

    assert forge_ratio < dz.CONVERGENCE_RATIO, f"forge sim only fell to {forge_ratio:.3%}"
    assert forge_digest == hand_digest, (
        f"build paths disagree: forge {forge_digest[:16]}... != "
        f"hand-written {hand_digest[:16]}... (effector order? integration? seed?)"
    )


def test_forge_sim_is_deterministic_across_runs() -> None:
    """Two runs of the same scenario give the same digest."""
    first = fz.ForgeScenario()
    first.run_to(30.0)
    second = fz.ForgeScenario()
    second.run_to(30.0)
    assert fz.trajectory_sha256(first.rate_history) == fz.trajectory_sha256(second.rate_history)


def test_effector_runs_before_the_spacecraft_after_the_build_fix() -> None:
    """``restore_effector_order`` puts extFT ahead of the spacecraft in the dynamics task."""
    scenario = fz.ForgeScenario()
    (task,) = [t for t in scenario.sim.TaskList if t.Name == fz.DYNAMICS_TASK]
    tags = [model.ModelPtr.ModelTag for model in task.TaskData.TaskModels]
    ft = f"{scenario.name}_extFT"
    assert tags.count(ft) == 1, f"expected one {ft} registration: {tags}"
    assert tags.index(ft) < tags.index(scenario.name), (
        f"spacecraft integrates before the torque port updates: {tags}"
    )


def test_bskforge_fsw_stack_is_rejected(tmp_path: Path) -> None:
    """An empty ``[spacecraft.fsw]`` section is refused."""
    path = _write(tmp_path, _MINIMAL_TOML + "[spacecraft.fsw]\n")
    with pytest.raises(fz.ForgeError, match="control law lives"):
        fz.ForgeScenario(path)


def test_thruster_momentum_dumping_is_refused_by_name(tmp_path: Path) -> None:
    """Momentum management on the thrusters is refused: fcs burns own the nozzles."""
    fsw = SimpleNamespace(
        model_fields_set={"control", "momentum_management"},
        momentum_management=SimpleNamespace(type="thrMomentumDumping"),
    )
    with pytest.raises(fz.ForgeError, match=r"thrMomentumDumping"):
        _reject_fsw(SimpleNamespace(name="sc1", fsw=fsw), tmp_path / "scenario.toml")


_SIM_CONTROLLER_TOML = (
    _MINIMAL_TOML
    + """
[spacecraft.hub]
mass = 300.0
[spacecraft.hub.inertia]
ixx = 750.0
iyy = 620.0
izz = 540.0

[spacecraft.orbit]
type = "rv"

[spacecraft.orbit.rv]
position = [7000000.0, 0.0, 0.0]
velocity = [0.0, 7546.0, 0.0]

[spacecraft.attitude.initial]
sigma_BN = [0.2, 0.0, 0.0]

[[spacecraft.effectors]]
type = "reactionWheels"
inertia = 0.05

[[spacecraft.effectors.wheels]]
direction_B = [1, 0, 0]

[[spacecraft.effectors.wheels]]
direction_B = [0, 1, 0]

[[spacecraft.effectors.wheels]]
direction_B = [0, 0, 1]

[spacecraft.fsw.guidance]
type = "inertial3D"

[spacecraft.fsw.control]
type = "mrpFeedback"

[spacecraft.fsw.allocation]
type = "rwMotorTorque"
"""
)


def test_a_declared_controller_owns_the_wheels(tmp_path: Path) -> None:
    """A declared onboard controller owns the wheels; bus torques are counted and refused.

    The vehicle turning toward its reference shows the onboard controller is flying it.
    """
    scenario = fz.ForgeScenario(_write(tmp_path, _SIM_CONTROLLER_TOML))
    assert scenario.body.sim_controllers == {"wheels": "mrpFeedback"}
    scenario.run_to(60.0)
    assert scenario.body.torque_stats["refused_sim_controller"] == 60
    sigma = np.asarray(scenario.body.bundle.sc.scStateOutMsg.read().sigma_BN, dtype=float)
    assert float(np.linalg.norm(sigma)) < 0.9 * 0.2, (
        "the declared controller did not turn the vehicle"
    )


def test_bskforge_fsw_estimator_is_allowed(tmp_path: Path) -> None:
    """A ``[spacecraft.fsw.estimator]`` section is allowed and scheduled."""
    path = _write(tmp_path, _MINIMAL_TOML + '[spacecraft.fsw.estimator]\ntype = "simpleNav"\n')
    scenario = fz.ForgeScenario(path)
    tags = [
        model.ModelPtr.ModelTag
        for task in scenario.sim.TaskList
        for model in task.TaskData.TaskModels
    ]
    assert "sc1_nav" in tags, "the declared estimator was built but never scheduled"


def test_multi_vehicle_scenario_is_rejected(tmp_path: Path) -> None:
    """ForgeScenario refuses a scenario with more than one spacecraft."""
    path = _write(tmp_path, _MINIMAL_TOML + '[[spacecraft]]\nname = "sc2"\n')
    with pytest.raises(fz.ForgeError, match="exactly one spacecraft"):
        fz.ForgeScenario(path)


def test_fake_fsw_closes_the_barrier_on_the_forge_sim(link_ports: dict[str, str]) -> None:
    """The lockstep barrier on ForgeScenario applies torque N on frame N and zero on ack alone."""
    context = zmq.Context.instance()
    scenario = fz.ForgeScenario(lockstep=True, ack_timeout_s=2.0)
    scenario.attach_link(
        fz.bind_link(
            link_ports["sensor"], link_ports["cmd"], link_ports["truth"], link_ports["echo"]
        )
    )
    push = context.socket(zmq.PUSH)
    push.connect(link_ports["cmd"])
    time.sleep(0.5)  # settle the PUSH handshake

    scenario.flush_link()
    torque_1 = (-0.25, 0.5, -0.75)
    push.send_multipart([b"CMD", bytes(encode_torque_command(1.0, torque_1, 1))])
    push.send_multipart([b"ACK", bytes(encode_step_ack(1.0, 1, 1, 1))])
    push.send_multipart([b"ACK", bytes(encode_step_ack(2.0, 2, 0, 1))])  # disabled: no torque

    applied = [scenario.control_tick() for _ in range(2)]
    assert np.allclose(applied[0], torque_1, atol=0.0), "torque{N} must be applied on frame N"
    assert np.allclose(applied[1], 0.0), "a disabled loop applies bit-exact zero, frame-matched"
    assert (scenario.stale_torques, scenario.foreign_frames, scenario.bad_frames) == (0, 0, 0)
    assert scenario.frame == 2

    push.close(linger=0)
    scenario.close()


def test_cli_reports_convergence(capsys: pytest.CaptureFixture[str]) -> None:
    """The CLI prints DETUMBLE OK and the trajectory digest."""
    assert fz.main(["--duration", "30", "--control-period", "1.0", "--quiet"]) == 0
    out = capsys.readouterr().out
    assert "DETUMBLE OK" in out
    assert "trajectory sha256" in out


# ---- chief.toml: wheels and sensor suite --------------------------------------


def test_wheeled_sim_detumbles_through_the_wheels() -> None:
    """chief.toml detumbles through its reaction wheels and stays deterministic with IMU noise."""
    first = fz.ForgeScenario(ORRERY_TOML)
    start = first.rate_norm()
    first.run_to(120.0)
    ratio = first.rate_norm() / start
    speeds = first.wheel_speeds

    assert ratio < dz.CONVERGENCE_RATIO, f"wheeled detumble only fell to {ratio:.3%}"
    assert speeds is not None and speeds.shape == (3,), "one speed per installed wheel"
    assert np.all(np.abs(speeds) > 10.0), f"wheels barely moved: {speeds}"
    momentum = first.body.wheel_momentum_b()
    assert momentum is not None and np.allclose(momentum, 0.2 * speeds), (
        f"three orthogonal 0.2 kg m^2 wheels carry Js * speed each: {momentum} vs {speeds}"
    )

    second = fz.ForgeScenario(ORRERY_TOML)
    second.run_to(120.0)
    assert fz.trajectory_sha256(first.rate_history) == fz.trajectory_sha256(second.rate_history), (
        "the simulation IMU made the trajectory non-reproducible (seed? scan order?)"
    )


def test_wheel_effector_runs_before_the_spacecraft() -> None:
    """The wheel effector is registered once, ahead of the spacecraft."""
    scenario = fz.ForgeScenario(ORRERY_TOML)
    (task,) = [t for t in scenario.sim.TaskList if t.Name == fz.DYNAMICS_TASK]
    tags = [model.ModelPtr.ModelTag for model in task.TaskData.TaskModels]
    rw = f"{scenario.name}_rwEff"
    assert tags.count(rw) == 1, f"expected one {rw} registration: {tags}"
    assert tags.index(rw) < tags.index(scenario.name), (
        f"spacecraft integrates before the wheel array updates: {tags}"
    )


def test_sim_imu_is_the_rate_knowledge_when_installed() -> None:
    """With an IMU in the TOML, the gyro reading is the Basilisk IMU output (truth plus bias)."""
    config = load_scenario(ORRERY_TOML)
    imu = next(s for s in config.spacecraft[0].sensors if s.type == "imuSensor")
    assert np.allclose(imu.gyro_bias, dz.GYRO_BIAS_RADS), "TOML bias drifted from the constant"

    scenario = fz.ForgeScenario(ORRERY_TOML)
    scenario.run_to(0.5)  # before the first control tick
    measured_minus_truth = scenario.gyro() - np.asarray(scenario.truth().omega_bn_b, dtype=float)
    np.testing.assert_allclose(measured_minus_truth, dz.GYRO_BIAS_RADS, atol=1e-6)


def test_operations_sim_sees_the_sun_from_boot() -> None:
    """At boot, css1 sees the +X inertial sun and the star tracker and magnetometer report data."""
    scenario = fz.ForgeScenario(ORRERY_TOML)
    scenario.run_to(1.0)
    state = decode_onboard_state(scenario._onboard_state_bytes())
    assert state.css_cos[0] > 0.1, f"css1 blind at boot: {state.css_cos}"  # the +X sensor
    assert abs(state.st_quat_bn[0]) > 0.5, "ST quaternion must be unit-ish, not a zero message"
    assert max(abs(v) for v in state.mag_b) > 1e-7, "magnetometer must feel the dipole"


# --- sensor count limits -------------------------------------------------------


def _mount(kind: str, name: str) -> str:
    """Return one valid sensor block of the given type."""
    if kind == "starTracker":
        return (
            f'[[spacecraft.sensors]]\ntype = "starTracker"\nname = "{name}"\n'
            "sigma_SB = [0.0, 0.0, 0.0]\nwhite_noise = 1.0e-4\n"
        )
    if kind == "magnetometer":
        return (
            f'[[spacecraft.sensors]]\ntype = "magnetometer"\nname = "{name}"\n'
            "noise_sigma = 1.0e-8\n"
        )
    return (
        f'[[spacecraft.sensors]]\ntype = "coarseSunSensor"\nname = "{name}"\n'
        "boresight_B = [1.0, 0.0, 0.0]\nfov_deg = 60.0\nnoise_sigma = 0.005\n"
    )


def test_a_second_star_tracker_is_refused_not_ignored(tmp_path: Path) -> None:
    """A second star tracker is refused."""
    path = _write(
        tmp_path, _MINIMAL_TOML + _mount("starTracker", "st1") + _mount("starTracker", "st2")
    )
    with pytest.raises(fz.ForgeError, match="2 starTracker mounts; the registry rule is 1"):
        fz.ForgeScenario(path)


def test_a_second_magnetometer_is_refused_not_ignored(tmp_path: Path) -> None:
    """A second magnetometer is refused."""
    toml = _MINIMAL_TOML.replace(
        "[[spacecraft]]",
        '[environment.magnetic_field]\ntype = "centered_dipole"\n\n[[spacecraft]]',
    )
    path = _write(tmp_path, toml + _mount("magnetometer", "mag1") + _mount("magnetometer", "mag2"))
    with pytest.raises(fz.ForgeError, match="2 magnetometer mounts"):
        fz.ForgeScenario(path)


def test_the_fifth_sun_sensor_meets_the_rule_the_row_fixes(tmp_path: Path) -> None:
    """A fifth coarse sun sensor is refused by the registry limit of 4."""
    path = _write(
        tmp_path, _MINIMAL_TOML + "".join(_mount("coarseSunSensor", f"css{n}") for n in range(1, 6))
    )
    with pytest.raises(fz.ForgeError, match="5 coarseSunSensor mounts; the registry rule is 4"):
        fz.ForgeScenario(path)
