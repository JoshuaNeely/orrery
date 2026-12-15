"""``sim/scenarios/hinge_probe.toml``: an array that beats, and the bus that feels it.

The scenario exists so the hinge row has a world to be landed by - the yard's rule that a
row is not shipped until something flies it. What it flies is the narrowest case that
still makes a claim: one craft, held, no actuators, one joint released 8 deg off its root
in a world the kernels place. Nothing moves the vehicle except its own structure and the
pull of the Earth, Moon and Sun, so every degree of hinge angle and every radian per
second of bus wobble is attributable to the declaration in the file.

The numbers below are measured on the shipped file, not chosen in advance: five beats
inside the horizon at the period the array's inertia plus its offset mass sets, an
amplitude the horizon does not spend, and a bus that shakes on the hinge axis only. The
frame the wire carries is compared with the module's own state on every tick, so a
landing that lost or re-ordered frames cannot pass by being right on average.
"""

from __future__ import annotations

import math
import time
from pathlib import Path

import pytest
from bskforge import load_scenario

from sim import eds_link
from sim import forge_scenario as fz

SHIPPED = fz.DEFAULT_SCENARIO.parent / "hinge_probe.toml"

# The declaration, restated only as arithmetic: the beat is set by the array's own
# inertia plus the parallel-axis term of the mass standing d out from the root.
INERTIA_KG_M2 = 1.4
MASS_KG = 3.0
COM_DISTANCE_M = 1.15
STIFFNESS_NM_PER_RAD = 0.21
ANGLE_DEG = 8.0
PROMISED_PERIOD_S = (
    2.0 * math.pi * math.sqrt((INERTIA_KG_M2 + MASS_KG * COM_DISTANCE_M**2) / STIFFNESS_NM_PER_RAD)
)

# The horizon must catch several beats and still find the array moving.
MIN_BEATS = 4
MIN_LATE_AMPLITUDE = 0.9

# A swing of this size shakes the bus by 1e-4 rad/s; the axes the joint cannot reach stay
# two orders below the smallest number the yard argues about.
MIN_WOBBLE_RADS = 1.0e-5
MAX_OTHER_AXIS_RADS = 1.0e-12

# The yard's speed rule for a scenario: flying it is a fraction of a second of wall.
WALL_BUDGET_S = 60.0
MAX_DURATION_S = 240.0


def _fly(path: Path = SHIPPED) -> tuple[list[float], list[list[float]], list[bytes]]:
    """Fly the shipped world, keeping the joint, the bus rate and every hinge frame.

    Returns:
        ``(theta_deg, hub_rate, frames)``: the module's hinge angle per step, the bus's
        body-frame rate per step, and the ``HINGESTATE`` frame published on each step.
    """
    config = load_scenario(path)
    (sc_cfg,) = config.spacecraft
    built = fz.ScenarioRunner(config).build()
    ctx = built.context
    body = fz.ForgeBody(ctx, sc_cfg, control_period_s=float(config.simulation.dt.fsw))
    joint = ctx.modules_by_tag[f"{sc_cfg.name}_array"].hingedRigidBodyOutMsg
    state = ctx.bundles[sc_cfg.name].sc.scStateOutMsg.addSubscriber()
    ctx.sim.InitializeSimulation()
    observers = fz.plant_observers(body, lambda: (ctx.sim.TotalSim.CurrentNanos * 1e-9, 0))
    provider = observers["HINGESTATE"]
    steps = int(float(config.simulation.duration) / float(config.simulation.dt.dynamics))
    theta: list[float] = []
    hub: list[list[float]] = []
    frames: list[bytes] = []
    for _ in range(steps):
        ctx.sim.TotalSim.SingleStepProcesses()
        theta.append(math.degrees(float(joint.read().theta)))
        hub.append([float(value) for value in state().omega_BN_B])
        packed = provider()
        assert isinstance(packed, list) and len(packed) == 1, (
            "one declared joint must pack one frame per tick"
        )
        frames.append(packed[0])
    return theta, hub, frames


def _period(samples: list[float]) -> tuple[float, int]:
    """Spacing between upward zero crossings [s], and how many crossings were seen."""
    beats = [i * 0.1 for i in range(1, len(samples)) if samples[i - 1] < 0.0 <= samples[i]]
    assert len(beats) >= 3, f"the array crossed zero {len(beats)} times: nothing to time"
    return (beats[-1] - beats[0]) / (len(beats) - 1), len(beats)


def test_the_array_beats_at_the_period_its_mass_and_stiffness_promise() -> None:
    """Five beats in three minutes, and the beat is the parallel-axis one."""
    theta, _hub, _frames = _fly()
    measured, beats = _period(theta)
    assert beats >= MIN_BEATS, f"the array beat only {beats} times: the horizon wastes the joint"
    assert abs(measured - PROMISED_PERIOD_S) <= 0.03 * PROMISED_PERIOD_S, (
        f"the shipped joint beats every {measured:.3f} s against the "
        f"{PROMISED_PERIOD_S:.3f} s its inertia, offset mass and stiffness say"
    )


def test_the_undamped_swing_is_still_running_at_the_end_of_the_horizon() -> None:
    """A declared damping of zero is not a story the horizon quietly finishes."""
    theta, _hub, _frames = _fly()
    third = len(theta) // 3
    early = max(abs(value) for value in theta[:third])
    late = max(abs(value) for value in theta[2 * third :])
    assert abs(theta[0]) == pytest.approx(ANGLE_DEG, abs=1.0e-9), "the file's start angle moved"
    assert late >= MIN_LATE_AMPLITUDE * early, (
        f"the swing fell from {early:.3f} deg to {late:.3f} deg with no damping declared"
    )


def test_the_shake_lands_on_the_hinge_axis_and_on_no_other() -> None:
    """The structure shakes the bus about y, and the world does not touch x or z.

    This is the scenario's reason to be a kernels world rather than a bench: the pull of
    three real bodies is present the whole time, and the bus's motion is still
    attributable to the joint to twelve decimal places on the axes the joint cannot reach.
    """
    _theta, hub, _frames = _fly()
    wobble = max(abs(row[1]) for row in hub)
    assert wobble >= MIN_WOBBLE_RADS, (
        f"the array's swing moved the bus by only {wobble:.3e} rad/s: nothing to see"
    )
    for axis in (0, 2):
        other = max(abs(row[axis]) for row in hub)
        assert other <= MAX_OTHER_AXIS_RADS, (
            f"axis {axis} moves by {other:.3e} rad/s while the joint owns axis 1: the "
            "world is disturbing this flight, not only the structure"
        )


@pytest.mark.skipif(not eds_link.available(), reason="run edslink/build.sh")
def test_the_wire_carries_the_joint_on_every_tick_of_the_flight() -> None:
    """Frame for frame, the wire's angle is the module's, and its clock only moves forward."""
    theta, _hub, frames = _fly()
    decoded = [eds_link.decode_hinge_state(frame) for frame in frames]
    assert len(decoded) == len(theta)
    assert all(item.hinge_id == 1 for item in decoded), "a frame names a joint nobody declared"
    times = [item.sim_time_s for item in decoded]
    assert all(times[i] < times[i + 1] for i in range(len(times) - 1)), (
        "the frame clock stalled or went backwards"
    )
    worst = max(abs(item.angle_deg - seen) for item, seen in zip(decoded, theta, strict=True))
    assert worst <= 1.0e-9, (
        f"the wire and the module differ by {worst:.3e} deg at their worst sample"
    )
    rate_peak = max(abs(item.angle_rate_dps) for item in decoded)
    assert 1.0 <= rate_peak <= 2.0, (
        f"the flight's fastest reported rate is {rate_peak:.3f} deg/s, where the shipped "
        "joint reaches 1.6 deg/s: either the unit or the joint is wrong"
    )


def test_the_flight_is_small_enough_to_stay_in_the_suite() -> None:
    """The horizon it claims, and the wall cost of flying it, both bounded."""
    duration = float(load_scenario(SHIPPED).simulation.duration)
    assert duration <= MAX_DURATION_S, f"the scenario flies {duration} s: it stopped being small"
    start = time.monotonic()
    _fly()
    wall = time.monotonic() - start
    assert wall <= WALL_BUDGET_S, f"a {duration:.0f} s world cost {wall:.1f} s: it grew"
