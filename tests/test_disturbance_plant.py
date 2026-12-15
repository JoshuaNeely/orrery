"""Uncommanded torques: what the plant does with them, and why no instrument can see one.

``[[spacecraft.disturbances]]`` is the one v0.13 capability that adds force with no
actuator behind it and no message coming out. The two kinds the schema offers behave in
opposite ways, and the difference is shape:

- ``type = "externalTorque"`` is a constant push. It accelerates the vehicle by exactly
  the declared ``torque_B / I``, and keeps doing it: rate drift is linear in time and
  the pointing error grows with it.
- ``type = "torquePulse"`` holds an amplitude, reverses it, then rests. Its net impulse
  is zero, so the vehicle ends where it started, but while it runs the rate shakes.

Neither is visible to the yard's acceptance law. A disturbance enters the *dynamics*,
not a sensor, so the report-minus-truth residual every truth row compares is unchanged
to numerical noise: the truth and the instrument move together. A row for a disturbance
would have to compare truth against a prediction of ``torque / I``, which is a different
target than the one the ground keeps today. So these seats live in the plant, against
the field's own definition, and they are the reason the row is not an obvious addition.

The vehicle is held - pointed at its reference and not turning - so the disturbance is
the only thing moving it. The bench's z-axis inertia is ``izz = 540``; a push about z
therefore promises ``1.0e-4 / 540`` rad/s^2.
"""

from __future__ import annotations

from pathlib import Path

from bskforge import load_scenario

from sim import forge_scenario as fz

BURN_TOML = fz.DEFAULT_SCENARIO.parent / "burn.toml"

# The push, the pulse, and the bench's inertia about z: everything below is arithmetic
# on these three declarations.
TORQUE = 1.0e-4
IZZ = 540.0
PULSE_AMPLITUDE = 2.0e-4

# The bench tracker's declared sigma, and the ``attitude`` row's bound built from it.
# A disturbance is not a sensor error, and the ratio below is what that costs.
SENSOR_BOUND_RAD = 3.0**1.5 * 1.0e-4

STEPS = 1200
DT = 0.1

STEADY = f"""
[[spacecraft.disturbances]]
type = "externalTorque"
name = "push"
torque_B = [0.0, 0.0, {TORQUE}]
"""

# Peak torque twice the steady push, so the pulse loses the drift comparison fair and
# square: it has the harder hit and still leaves the vehicle where it started.
PULSE = f"""
[[spacecraft.disturbances]]
type = "torquePulse"
name = "slap"
amplitude_B = [0.0, 0.0, {PULSE_AMPLITUDE}]
interval_s = 1.0
on_ticks = 5
off_ticks = 5
"""


def _fly_held(tmp_path: Path, label: str, extra: str = "") -> dict[str, list[float]]:
    """Fly the bench held, with an optional declared disturbance.

    Args:
        tmp_path: Directory to write the variant scenario into.
        label: Name for the variant file.
        extra: TOML to append, declaring a disturbance; empty for the control.

    Returns:
        Per-step records: ``attitude`` (|MRP| about the pushed axis), ``rate`` (body
        rate about z), and ``residual`` (gyro report minus true rate, z).
    """
    text = BURN_TOML.read_text()
    for declared, quiet in (
        ("sigma_BN = [0.05, -0.08, 0.11]", "sigma_BN = [0.0, 0.0, 0.0]"),
        ("omega_BN_B = [0.05, -0.04, 0.03]", "omega_BN_B = [0.0, 0.0, 0.0]"),
    ):
        assert declared in text, f"the bench must declare {declared.split()[0]}"
        text = text.replace(declared, quiet, 1)
    config = load_scenario(_write(tmp_path, label, text + extra))
    (sc_cfg,) = config.spacecraft
    built = fz.ScenarioRunner(config).build()
    ctx = built.context
    state = ctx.bundles[sc_cfg.name].sc.scStateOutMsg.addSubscriber()
    report = ctx.modules_by_tag[f"{sc_cfg.name}_imu"].sensorOutMsg.addSubscriber()
    ctx.sim.InitializeSimulation()
    rows = {"attitude": [], "rate": [], "residual": []}
    for _ in range(STEPS):
        ctx.sim.TotalSim.SingleStepProcesses()
        seen = state()
        rate = float(seen.omega_BN_B[2])
        rows["attitude"].append(abs(float(seen.sigma_BN[2])))
        rows["rate"].append(rate)
        rows["residual"].append(float(report().AngVelPlatform[2]) - rate)
    return rows


def _write(tmp_path: Path, label: str, text: str) -> Path:
    """Write a variant and hand back its path."""
    path = tmp_path / f"burn_{label}.toml"
    path.write_text(text)
    return path


def _slope(samples: list[float]) -> float:
    """End-minus-start over the elapsed time: the average rate of change [per second]."""
    return (samples[-1] - samples[0]) / (len(samples) * DT)


def _detrended(samples: list[float]) -> float:
    """Largest departure from a straight line over the settled half [same units]."""
    half = len(samples) // 2
    line = _slope(samples)
    start = samples[0]
    return max(
        abs(samples[half + i] - (start + line * (half + i) * DT))
        for i in range(len(samples) - half)
    )


def test_a_declared_torque_accelerates_the_vehicle_by_its_declared_tau_over_i(
    tmp_path: Path,
) -> None:
    """``torque_B`` over the declared inertia, to three digits: the field is the physics."""
    quiet = _fly_held(tmp_path, "quiet")
    pushed = _fly_held(tmp_path, "pushed", STEADY)
    measured = _slope(pushed["rate"]) - _slope(quiet["rate"])
    promised = TORQUE / IZZ
    assert abs(measured - promised) <= 0.005 * promised, (
        f"a declared {TORQUE:.0e} N*m on a {IZZ} kg*m^2 axis accelerates at "
        f"{measured:.6e} rad/s^2, not {promised:.6e}"
    )


def test_a_steady_push_drifts_the_vehicle_linearly_for_the_whole_horizon(
    tmp_path: Path,
) -> None:
    """Nothing saturates, damps it out, or reaches equilibrium: the drift is a ramp.

    Checked at quarter horizons as well as the end, because the claim that the pointing
    cost grows without limit is only arithmetic if the growth is straight.
    """
    quiet = _fly_held(tmp_path, "quiet")
    pushed = _fly_held(tmp_path, "pushed", STEADY)
    drift = [pushed["rate"][i] - quiet["rate"][i] for i in range(STEPS)]
    for minutes in (0.25, 0.5, 0.75, 1.0):
        step = int(minutes * STEPS) - 1
        expected = TORQUE / IZZ * (step * DT)
        assert abs(drift[step] - expected) <= 0.02 * expected, (
            f"after {minutes * 120:.0f} s the rate has moved {drift[step]:.3e} rad/s, "
            f"not the {expected:.3e} a constant torque promises"
        )


def test_a_pulse_cycle_hands_back_every_momentum_it_took(tmp_path: Path) -> None:
    """The reversed amplitude is not decoration: the vehicle ends at rest.

    The residual drift is four orders under what a torque of the same amplitude class
    accumulates, and the pointing cost is a hundredth of the steady push's. What the
    pulse does leave is in the next seat.
    """
    quiet = _fly_held(tmp_path, "quiet")
    pulsed = _fly_held(tmp_path, "pulsed", PULSE)
    drift = abs(pulsed["rate"][-1] - quiet["rate"][-1])
    assert drift <= 1.0e-7, f"a pulse cycle leaves {drift:.3e} rad/s of net rate"
    pointing = abs(pulsed["attitude"][-1] - quiet["attitude"][-1])
    assert pointing <= 5.0e-5, f"the pulse leaves {pointing:.3e} rad of pointing error"


def test_a_steady_push_and_a_pulse_are_told_apart_by_shape_alone(
    tmp_path: Path,
) -> None:
    """Drift: the push wins by three orders. Shake: the pulse wins by two.

    The pulse's peak torque is twice the push's, so neither comparison is decided by
    size. This is the only distinction the yard can make between the two types - the
    magnitudes alone would put them in the same decade, and a row that reported a
    single number would merge them.
    """
    quiet = _fly_held(tmp_path, "quiet")
    pushed = _fly_held(tmp_path, "pushed", STEADY)
    pulsed = _fly_held(tmp_path, "pulsed", PULSE)

    def drift_of(record: dict[str, list[float]]) -> float:
        return abs(record["rate"][-1] - quiet["rate"][-1])

    steady_drift, pulse_drift = drift_of(pushed), drift_of(pulsed)
    assert steady_drift >= 1.0e3 * pulse_drift, (
        f"drift does not separate them: push {steady_drift:.3e}, pulse {pulse_drift:.3e}"
    )

    steady_shake = _detrended(pushed["rate"])
    pulse_shake = _detrended(pulsed["rate"])
    assert pulse_shake >= 10.0 * steady_shake, (
        f"shake does not separate them: pulse {pulse_shake:.3e}, push {steady_shake:.3e}"
    )


def test_no_instrument_on_the_craft_notices_the_push(tmp_path: Path) -> None:
    """The report-minus-truth residual moves by nothing while the vehicle moves by 2e-5.

    A gyro is not told about a torque: the truth it is compared against has already
    absorbed it, so the residual is the same number with the push on or off. This is
    the seat that says a disturbance row cannot be a truth row of the kind the yard
    ships - the yard's rows read the gap between flight and truth, and here that gap
    is exactly zero.
    """
    quiet = _fly_held(tmp_path, "quiet")
    pushed = _fly_held(tmp_path, "pushed", STEADY)
    gap = max(abs(pushed["residual"][i] - quiet["residual"][i]) for i in range(STEPS))
    moved = abs(pushed["rate"][-1] - quiet["rate"][-1])
    assert gap <= 1.0e-12, f"a constant torque leaked {gap:.3e} rad/s into the residual"
    assert moved >= 1.0e-5, f"the disturbance did not move the vehicle: {moved:.3e} rad/s"


def test_the_pointing_cost_of_a_push_rivals_the_sensors_own_bound(
    tmp_path: Path,
) -> None:
    """Two thirds of the ``attitude`` bound, from a tenth of a milli-newton.

    The bound is ``3*sqrt(3) x white_noise``: a statement about how well the tracker
    sees, not about how well the vehicle holds. A declared disturbance eats the same
    budget from the other side, and the growth is linear (seated above), so a longer
    horizon or a larger torque spends it outright. The consequence is that a
    disturbance cannot be graded by a bound the registry derives from a sensor sigma:
    its bound is ``torque x horizon^2 / 2I``, which needs the maneuver, not the
    datasheet.
    """
    quiet = _fly_held(tmp_path, "quiet")
    pushed = _fly_held(tmp_path, "pushed", STEADY)
    spent = abs(pushed["attitude"][-1] - quiet["attitude"][-1])
    ratio = spent / SENSOR_BOUND_RAD
    assert 0.5 <= ratio <= 0.9, (
        f"a {TORQUE:.0e} N*m push spends {spent:.3e} rad, {ratio:.2f} of the "
        f"{SENSOR_BOUND_RAD:.3e} rad sensor bound: the seat needs re-reading"
    )
