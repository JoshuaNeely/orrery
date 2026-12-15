"""A gyro wrong by a *factor*: the error a scenario can declare and no sigma describes.

``type = "imuSensor"`` accepts ``gyro_scale``, a per-axis multiplier on the output
(``1.0`` is nominal). Basilisk applies it to everything the instrument produces —
rate **and** bias — so the report is ``scale ⊙ (rate + bias + walk)``. The factor
therefore never vanishes: a vehicle that is not turning still reads its bias times
the factor. What changes with the maneuver is its size, by orders of magnitude,
and that is the property no stationary sigma can carry.

Nothing in ``registry/parts.toml`` names a bound for a factor. The ``attitude``
row's only declared term is the star tracker's ``white_noise``, and a bound built
from it is the same size whether the craft holds or slews. So the factor is graded
here, in the plant, against the field's own definition, and the seats below say what
a bound would have to know to cover it: the declaration, the rate, the horizon, and
the bias the factor rides on.

The report is read in the platform frame, which is the body frame for these
variants: ``sigma_PB`` is left at its zero default, so a comparison against
``omega_BN_B`` is frame-for-frame and no rotation hides in the difference.
"""

from __future__ import annotations

import statistics
from pathlib import Path

from bskforge import load_scenario

from sim import forge_scenario as fz

BURN_TOML = fz.DEFAULT_SCENARIO.parent / "burn.toml"

# The bench IMU's declared bias, and the walk that stays under every tolerance here.
BIAS = [2.0e-5, -1.5e-5, 1.0e-5]

# A datasheet-realistic factor: one part in a thousand on one axis.
FACTOR = 1.0e-3

# The mean report error settles on the declared error to this tolerance: the walk is
# 1e-8 and 1200 samples of it cannot reach past it.
MEAN_TOL = 1.0e-7

# The registry's attitude bound, built from a stationary sigma: 3*sqrt(3) *
# white_noise, at the bench tracker's white_noise = 1e-4 rad.
REGISTRY_ANGLE_BOUND_RAD = 3.0**1.5 * 1.0e-4


def _variant(
    tmp_path: Path,
    *,
    scale: list[float] | None = None,
    still: bool = False,
) -> Path:
    """The bench plant with the gyro's factor declared, and optionally at rest.

    Args:
        tmp_path: Directory to write the variant scenario into.
        scale: ``gyro_scale`` to declare, or ``None`` to leave the field out.
        still: Point the craft at its reference and stop it, so the rate is zero
            by construction rather than by luck.

    Returns:
        The variant scenario's path.
    """
    text = BURN_TOML.read_text()
    anchor = "gyro_walk = [1.0e-8, 1.0e-8, 1.0e-8]"
    assert anchor in text, "the bench IMU must declare its walk"
    if scale is not None:
        text = text.replace(anchor, f"{anchor}\ngyro_scale = {scale}", 1)
    if still:
        for declared in ("sigma_BN = [0.05, -0.08, 0.11]", "omega_BN_B = [0.05, -0.04, 0.03]"):
            assert declared in text, f"the bench must declare {declared.split()[0]}"
        text = text.replace("sigma_BN = [0.05, -0.08, 0.11]", "sigma_BN = [0.0, 0.0, 0.0]", 1)
        text = text.replace("omega_BN_B = [0.05, -0.04, 0.03]", "omega_BN_B = [0.0, 0.0, 0.0]", 1)
    path = tmp_path / "burn_gyro_scale.toml"
    path.write_text(text)
    return path


def _fly_imu(
    tmp_path: Path,
    *,
    scale: list[float] | None = None,
    still: bool = False,
    steps: int = 1200,
) -> tuple[list[float], list[float], list[list[float]], float]:
    """Fly a variant and record the gyro's report against the vehicle's rate.

    Returns:
        ``(mean_error, mean_rate, errors, peak_rate)``: per-axis means of
        (report - truth) and of the true rate over the settled half, every
        per-sample error vector, and the largest |rate| any axis reached.
    """
    config = load_scenario(_variant(tmp_path, scale=scale, still=still))
    (sc_cfg,) = config.spacecraft
    built = fz.ScenarioRunner(config).build()
    ctx = built.context
    gyro = ctx.modules_by_tag[f"{sc_cfg.name}_imu"]
    report = gyro.sensorOutMsg.addSubscriber()
    ctx.sim.InitializeSimulation()
    errors: list[list[float]] = []
    rates: list[list[float]] = []
    for _ in range(steps):
        ctx.sim.TotalSim.SingleStepProcesses()
        truth = ctx.bundles[sc_cfg.name].sc.scStateOutMsg.read().omega_BN_B
        seen = report().AngVelPlatform
        errors.append([float(seen[i]) - float(truth[i]) for i in range(3)])
        rates.append([float(truth[i]) for i in range(3)])
    half = len(errors) // 2
    mean_error = [statistics.fmean(row[i] for row in errors[half:]) for i in range(3)]
    mean_rate = [statistics.fmean(row[i] for row in rates[half:]) for i in range(3)]
    peak_rate = max(abs(row[i]) for row in rates for i in range(3))
    return mean_error, mean_rate, errors, peak_rate


def test_a_gyro_without_a_declared_factor_reports_at_its_bias(tmp_path: Path) -> None:
    """No ``gyro_scale``, no factor: each axis sits on its declared bias."""
    mean_error, _rate, _errors, _peak = _fly_imu(tmp_path)
    for axis in range(3):
        assert abs(mean_error[axis] - BIAS[axis]) <= MEAN_TOL, (
            f"axis {axis} reports {mean_error[axis]:+.3e}, declared bias {BIAS[axis]:+.3e}"
        )


def test_a_stopped_vehicle_still_reports_the_factor_times_its_bias(tmp_path: Path) -> None:
    """The factor is on the output, so it rides the bias: nothing cancels at rest.

    Measured at ``scale = 1.02`` with the vehicle pointed at its reference and not
    turning: each axis reads 1.02 times its declared bias, exactly. A scenario that
    "does not rotate, so a factor cannot matter" is wrong: the factor is smaller
    there, not absent.
    """
    mean_error, _rate, _errors, peak = _fly_imu(tmp_path, scale=[1.02, 1.02, 1.02], still=True)
    assert peak == 0.0, "the stopped variant must not turn at all"
    for axis in range(3):
        expected = 1.02 * BIAS[axis]
        assert abs(mean_error[axis] - expected) <= 1.0e-12, (
            f"axis {axis} reads {mean_error[axis]:+.8e} at rest, not 1.02 x bias "
            f"({expected:+.8e}): the factor does not multiply what the instrument makes"
        )


def test_the_factor_adds_its_fraction_of_the_rate_and_of_the_bias(tmp_path: Path) -> None:
    """Turning, the added error is the factor times (rate + bias) on the named axis."""
    plain, rate, _errors, _peak = _fly_imu(tmp_path)
    scaled, _rate_s, _errors_s, _peak_s = _fly_imu(tmp_path, scale=[1.0 + FACTOR, 1.0, 1.0])
    added = scaled[0] - plain[0]
    expected = FACTOR * (rate[0] + BIAS[0])
    assert abs(added - expected) <= 0.02 * abs(expected), (
        f"a factor of {FACTOR} at {rate[0]:.4f} rad/s added {added:.3e}, not {expected:.3e}"
    )
    for axis in (1, 2):
        assert abs(scaled[axis] - plain[axis]) <= MEAN_TOL, (
            f"axis {axis} moved with a factor declared only on axis 0"
        )


def test_the_error_doubles_when_the_declared_factor_doubles(tmp_path: Path) -> None:
    """The field is not a threshold that trips: the plant scales with it."""
    plain, _rate, _errors, _peak = _fly_imu(tmp_path)
    once, _r1, _e1, _p1 = _fly_imu(tmp_path, scale=[1.0 + FACTOR, 1.0, 1.0])
    twice, _r2, _e2, _p2 = _fly_imu(tmp_path, scale=[1.0 + 2 * FACTOR, 1.0, 1.0])
    first, second = once[0] - plain[0], twice[0] - plain[0]
    assert abs(second - 2 * first) <= 0.02 * abs(first), (
        f"doubling the factor moved the error from {first:.3e} to {second:.3e}"
    )


def test_one_declaration_means_two_different_errors_on_two_maneuvers(tmp_path: Path) -> None:
    """Bias and factor are not two additive errors: the factor rides the bias.

    The same ``gyro_scale`` adds (factor x bias) on a held vehicle and
    (factor x (rate + bias)) on a turning one - here three orders of magnitude
    apart. A bound that treats a factor and a bias as two sigmas to be added
    states a worst case that is neither of these, and a bound calibrated on a
    holding craft under-bounds a slewing one by that ratio.
    """
    held, _r0, _e0, _p0 = _fly_imu(tmp_path, scale=[1.02, 1.02, 1.02], still=True)
    plain, _r1, _e1, _p1 = _fly_imu(tmp_path)
    turned, rate, _e2, _p2 = _fly_imu(tmp_path, scale=[1.02, 1.02, 1.02])
    at_rest = abs(held[0] - BIAS[0])
    while_turning = abs(turned[0] - plain[0])
    assert at_rest > 0.0, "no factor error at rest: the field is not on the output"
    assert while_turning >= 1000.0 * at_rest, (
        f"the same factor added {while_turning:.3e} while turning and {at_rest:.3e} at "
        f"rest (rate {rate[0]:.4f} rad/s): the two are not one magnitude"
    )


def test_integrating_the_report_navigates_far_outside_the_declared_bound(
    tmp_path: Path,
) -> None:
    """A part in a thousand over the bench horizon is eleven times the sigma bound.

    What the flight software reports is the star tracker's business; what is seated
    here is narrower and harsher. The comparison is per sample, so the bias that
    rides every sample of both flights cancels and only the factor's own accumulation
    is left: an error that grows with time x rate is not contained by a stationary
    sigma, and ``attitude`` declares no other term.
    """
    _m0, _r0, plain, _p0 = _fly_imu(tmp_path)
    _m1, _r1, scaled, _p1 = _fly_imu(tmp_path, scale=[1.0 + FACTOR, 1.0, 1.0])
    dt = 0.1
    accumulates = abs(sum(scaled[i][0] - plain[i][0] for i in range(len(plain))) * dt)
    assert accumulates >= 5.0 * REGISTRY_ANGLE_BOUND_RAD, (
        f"the factor accumulates {accumulates:.2e} rad of attitude over the horizon "
        f"against the {REGISTRY_ANGLE_BOUND_RAD:.2e} rad the row's sigma bound allows"
    )
