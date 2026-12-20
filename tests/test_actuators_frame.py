"""An ACTUATORS frame drives each wheel, thruster and rod directly, and refuses what it cannot.

Builds Basilisk vehicles without flight software or the lockstep loop.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from bskforge import load_scenario

from codegen.eds_sources import CFS
from sim import forge_scenario as fz
from sim.contract import Actuators
from sim.eds_link import BurnCommand, available
from sim.thruster_alloc import allocate_on_times

pytestmark = [
    pytest.mark.skipif(not CFS.is_dir(), reason="cFS is not fetched: run scripts/fetch_cfs.sh"),
    pytest.mark.skipif(not available(), reason="run edslink/build.sh to build the EDS database"),
]

SCENARIOS = fz.DEFAULT_SCENARIO.parent
BURN_TOML = SCENARIOS / "burn.toml"
RODS_TOML = SCENARIOS / "momentum_unload.toml"


def _body(path: Path) -> tuple[fz.ForgeBody, Any]:
    """Build and initialize one vehicle; return its body and simulation."""
    config = load_scenario(path)
    (sc_cfg,) = config.spacecraft
    built = fz.ScenarioRunner(config).build()
    body = fz.ForgeBody(built.context, sc_cfg, control_period_s=float(config.simulation.dt.fsw))
    built.context.sim.InitializeSimulation()
    return body, built.context.sim


def _advance(sim: Any, to_s: float) -> None:  # noqa: ANN401 - Basilisk SimBaseClass
    from Basilisk.utilities import macros

    horizon = macros.sec2nano(to_s)
    while sim.TotalSim.CurrentNanos < horizon:
        sim.TotalSim.SingleStepProcesses()


def test_wheel_torques_go_to_the_motors_for_one_tick_only() -> None:
    """The next tick's motors carry the frame's torques; the tick after takes the body torque."""
    body, _ = _body(BURN_TOML)
    wheels = (0.01, -0.02, 0.005)
    body.apply_actuators(Actuators(0.0, 1, wheels, None, None))
    body.write_torque(np.zeros(3))
    motors = list(body._motor_msg.read().motorTorque)[:3]
    assert motors == pytest.approx(wheels), f"the motors carry {motors}, the frame said {wheels}"
    body.write_torque(np.zeros(3))
    motors = list(body._motor_msg.read().motorTorque)[:3]
    assert motors == pytest.approx([0.0, 0.0, 0.0]), f"a wheel frame outlived its tick: {motors}"


def test_a_wheel_frame_of_the_wrong_length_is_refused_and_counted() -> None:
    """Two torques for three wheels command nothing."""
    body, _ = _body(BURN_TOML)
    body.apply_actuators(Actuators(0.0, 1, (0.01, 0.01), None, None))
    body.write_torque(np.array([0.0, 0.0, 0.0]))
    assert body.actuator_stats["refused_wheels"] == 1, body.actuator_stats
    assert list(body._motor_msg.read().motorTorque)[:3] == pytest.approx([0.0, 0.0, 0.0])


def test_wheels_an_onboard_algorithm_flies_refuse_the_frame() -> None:
    """Authority stays with the declared Basilisk controller."""
    body, _ = _body(RODS_TOML)
    before = body.torque_stats["refused_sim_controller"]
    body.apply_actuators(Actuators(0.0, 1, (0.01, 0.0, 0.0), None, None))
    assert body.torque_stats["refused_sim_controller"] == before + 1


def test_thruster_on_times_deliver_the_impulse_a_burn_of_the_same_force_does(
    tmp_path: Path,
) -> None:
    """On-times allocated for 3 N along +Y apply 3 N s a tick, as the burn path does."""
    body, sim = _body(BURN_TOML)
    assert body._thruster_dirs is not None and body._thruster_umax is not None
    allocation = allocate_on_times(
        body._thruster_dirs, body._thruster_umax, np.array([0.0, 3.0, 0.0]), 1.0
    )
    for tick in range(5):
        body.apply_actuators(
            Actuators(float(tick), tick + 1, None, tuple(allocation.on_times_s.tolist()), None)
        )
        _advance(sim, tick + 1.0)
    fired = body.truth()
    assert fired.burn_ticks_applied == 5.0
    assert fired.burn_impulse_applied_ns == pytest.approx(15.0, rel=1e-9)

    twin, twin_sim = _body(BURN_TOML)
    for tick in range(5):
        twin.apply_burn(BurnCommand(float(tick), 3.0, (0.0, 1.0, 0.0), tick + 1, 1))
        _advance(twin_sim, tick + 1.0)
    burned = twin.truth()
    assert np.asarray(fired.v_bn_n) == pytest.approx(np.asarray(burned.v_bn_n), abs=1e-9), (
        "on-times and the burn of the same force left different velocities"
    )


def test_on_times_past_the_tick_are_clipped_and_wrong_counts_refused() -> None:
    """A 5 s on-time in a 1 s tick fires for 1 s; one value for many thrusters fires nothing."""
    body, _ = _body(BURN_TOML)
    assert body._thruster_umax is not None
    count = len(body._thruster_umax)
    long = (5.0,) + (0.0,) * (count - 1)
    body.apply_actuators(Actuators(0.0, 1, None, long, None))
    assert body.truth().burn_impulse_applied_ns == pytest.approx(
        float(body._thruster_umax[0]), rel=1e-9
    )
    body.apply_actuators(Actuators(0.0, 2, None, (0.5,), None))
    assert body.actuator_stats["refused_thrusters"] == 1, body.actuator_stats


def test_rod_dipoles_reach_the_rods_and_are_clamped() -> None:
    """Each rod takes its dipole for the coming tick, within its limit."""
    body, _ = _body(RODS_TOML)
    limit = float(body._rod_max[0])
    body.apply_actuators(Actuators(0.0, 1, None, None, (0.5 * limit, -2.0 * limit, 0.0)))
    body.write_torque(np.zeros(3))
    assert list(body._rod_applied) == pytest.approx([0.5 * limit, -float(body._rod_max[1]), 0.0])
    body.apply_actuators(Actuators(0.0, 2, None, None, (1.0,)))
    assert body.actuator_stats["refused_rods"] == 1, body.actuator_stats
