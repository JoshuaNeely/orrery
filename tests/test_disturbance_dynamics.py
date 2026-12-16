"""``[[spacecraft.disturbances]]`` torques in the Basilisk dynamics.

``externalTorque`` is a constant torque giving linear rate drift of ``torque_B / I``;
``torquePulse`` alternates sign and leaves no net rate. Neither changes the gyro
report-minus-truth residual. The vehicle starts at rest with ``izz = 540``.
"""

from __future__ import annotations

from pathlib import Path

from bskforge import load_scenario

from sim import forge_scenario as fz

BURN_TOML = fz.DEFAULT_SCENARIO.parent / "burn.toml"

TORQUE = 1.0e-4
IZZ = 540.0
PULSE_AMPLITUDE = 2.0e-4

# The ``attitude`` check bound for the star tracker's declared sigma.
SENSOR_BOUND_RAD = 3.0**1.5 * 1.0e-4

STEPS = 1200
DT = 0.1

STEADY = f"""
[[spacecraft.disturbances]]
type = "externalTorque"
name = "push"
torque_B = [0.0, 0.0, {TORQUE}]
"""

# Peak torque twice the steady torque, so the drift comparison is not decided by size.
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
    """Fly burn.toml from rest with ``extra`` TOML appended.

    Returns per-step z-axis ``attitude`` (|MRP|), ``rate``, and ``residual`` (gyro minus truth).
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
    """Write a scenario variant and return its path."""
    path = tmp_path / f"burn_{label}.toml"
    path.write_text(text)
    return path


def _slope(samples: list[float]) -> float:
    """Average rate of change over the samples [per second]."""
    return (samples[-1] - samples[0]) / (len(samples) * DT)


def _detrended(samples: list[float]) -> float:
    """Largest departure from the average-slope line over the second half [same units]."""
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
    """A constant torque accelerates the rate by ``torque_B / I`` within 0.5%."""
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
    """A constant torque gives linear rate drift, checked at each quarter of the run."""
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
    """A torque pulse cycle leaves negligible net rate and pointing error."""
    quiet = _fly_held(tmp_path, "quiet")
    pulsed = _fly_held(tmp_path, "pulsed", PULSE)
    drift = abs(pulsed["rate"][-1] - quiet["rate"][-1])
    assert drift <= 1.0e-7, f"a pulse cycle leaves {drift:.3e} rad/s of net rate"
    pointing = abs(pulsed["attitude"][-1] - quiet["attitude"][-1])
    assert pointing <= 5.0e-5, f"the pulse leaves {pointing:.3e} rad of pointing error"


def test_a_steady_push_and_a_pulse_are_told_apart_by_shape_alone(
    tmp_path: Path,
) -> None:
    """Constant torque dominates net drift; the pulse dominates detrended oscillation."""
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


def test_no_instrument_on_the_spacecraft_notices_the_push(tmp_path: Path) -> None:
    """A disturbance moves the vehicle but leaves the gyro-minus-truth residual unchanged."""
    quiet = _fly_held(tmp_path, "quiet")
    pushed = _fly_held(tmp_path, "pushed", STEADY)
    gap = max(abs(pushed["residual"][i] - quiet["residual"][i]) for i in range(STEPS))
    moved = abs(pushed["rate"][-1] - quiet["rate"][-1])
    assert gap <= 1.0e-12, f"a constant torque leaked {gap:.3e} rad/s into the residual"
    assert moved >= 1.0e-5, f"the disturbance did not move the vehicle: {moved:.3e} rad/s"


def test_the_pointing_cost_of_a_push_rivals_the_sensors_own_bound(
    tmp_path: Path,
) -> None:
    """A 1e-4 N*m torque costs 0.5-0.9 of the star tracker's ``attitude`` bound over the run."""
    quiet = _fly_held(tmp_path, "quiet")
    pushed = _fly_held(tmp_path, "pushed", STEADY)
    spent = abs(pushed["attitude"][-1] - quiet["attitude"][-1])
    ratio = spent / SENSOR_BOUND_RAD
    assert 0.5 <= ratio <= 0.9, (
        f"a {TORQUE:.0e} N*m push spends {spent:.3e} rad, {ratio:.2f} of the "
        f"{SENSOR_BOUND_RAD:.3e} rad sensor bound: the seat needs re-reading"
    )
