"""``[spacecraft.thermal]``: a gauge is a measurement of its node, or it is nothing.

The pair a thermal registry row would put on the wire is a node's temperature
(truth, declared by the simulation) and a thermometer's report of it (flight
data). Both live in the plant, so the pair is graded here, in-process, before any
packet carries it: a bound chosen after the wire exists is a bound chosen to pass.

Two failures a thermal exhibit can have, and each has its own seat:

* the gauge copies its node, so the pair agrees perfectly and proves nothing -
  ``tempMeasurement`` with no declared error model is a wire for the truth value;
* the gauge's error is not the error its datasheet number says, so every bound
  derived from that number grades a fiction.

A bound of nothing is refused rather than reported: the same rule the registry
applies to a missing sigma on any other part.
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from bskforge import load_scenario

from sim import forge_scenario as fz

BURN_TOML = fz.DEFAULT_SCENARIO.parent / "burn.toml"

# The gauge's declared datasheet number, and the horizon the pair is graded over.
SIGMA_C = 1.5
STEPS = 6000
SEED = 7

# The yard's norm bound is 1.01 * 3*sqrt(3) * sigma for a three-component vector.
# One component drops the sqrt(3); the floor is the same fraction the other
# exhibits use, and it is what catches a gauge that merely copies its node.
CEILING = 1.01 * 3.0 * SIGMA_C
FLOOR = 0.2 * SIGMA_C

# A panel normal is a design choice with a consequence: this one runs the node
# from +20 C down through +6 C inside the horizon, so the truth is a moving
# number and agreement cannot be the accident of a cold-soaked constant.
NORMAL_B = [0.0, 0.0, 1.0]


def _gauge_name(index: int) -> str:
    """The first gauge keeps the plain name the other seats read by tag."""
    return "panel_gauge" if index == 1 else f"panel_gauge_{index}"


def _thermal_scenario(tmp_path: Path, *, sigma: float | None, gauges: int = 1) -> Path:
    """The bench plant with one panel and thermometers bolted to it.

    Args:
        tmp_path: Directory to write the variant scenario into.
        sigma: The gauge's noise, or ``None`` for a gauge with no error model.
        gauges: How many thermometers to declare, all reading the same node.

    Returns:
        The variant scenario's path.
    """
    error = f"noise_sigma_C = {sigma}" if sigma is not None else "# no error model declared"
    declared = "".join(
        "[[spacecraft.thermal.gauges]]\n"
        + f'name = "{_gauge_name(index)}"\n'
        + 'reads = "panel"\n'
        + f"{error}\n"
        + f"rng_seed = {SEED}\n\n"
        for index in range(1, gauges + 1)
    )
    block = (
        "[spacecraft.thermal]\n\n"
        "[[spacecraft.thermal.sensors]]\n"
        'name = "panel"\n'
        "initial_temperature_C = 20.0\n"
        "mass_kg = 0.5\n"
        "specific_heat = 900.0\n"
        "area_m2 = 0.04\n"
        "emissivity = 0.90\n"
        "absorptivity = 0.40\n"
        f"normal_B = {NORMAL_B}\n\n" + declared
    )
    text = BURN_TOML.read_text()
    anchor = "[[spacecraft.effectors]]"
    assert anchor in text, "the bench plant must carry its effectors section"
    path = tmp_path / "burn_thermal.toml"
    path.write_text(text.replace(anchor, block + anchor, 1))
    return path


def _fly_thermal(
    tmp_path: Path, *, sigma: float | None, steps: int = STEPS
) -> tuple[list[float], list[float]]:
    """Fly the bench plant and read the node and its gauge at every dynamics tick.

    Returns:
        ``(truth, reported)`` in deg C, one sample per tick.
    """
    config = load_scenario(_thermal_scenario(tmp_path, sigma=sigma))
    (sc_cfg,) = config.spacecraft
    built = fz.ScenarioRunner(config).build()
    ctx = built.context
    node = ctx.modules_by_tag[f"{sc_cfg.name}_panel"]
    gauge = ctx.modules_by_tag[f"{sc_cfg.name}_panel_gauge"]
    ctx.sim.InitializeSimulation()
    truth: list[float] = []
    reported: list[float] = []
    for _ in range(steps):
        ctx.sim.TotalSim.SingleStepProcesses()
        truth.append(float(node.temperatureOutMsg.read().temperature))
        reported.append(float(gauge.tempOutMsg.read().temperature))
    return truth, reported


def _rms(values: list[float]) -> float:
    """Root mean square, the scalar stand-in for a vector norm."""
    return math.sqrt(sum(v * v for v in values) / len(values))


def _settled(samples: list[float]) -> list[float]:
    """Drop the first half.

    The gauge's walk starts at zero, so a young error is smaller than its
    datasheet by construction.
    """
    return samples[len(samples) // 2 :]


def test_a_declared_gauge_disagrees_with_its_node_at_device_scale(tmp_path: Path) -> None:
    """The report is not the reading: no sample equals its node, by enough."""
    truth, reported = _fly_thermal(tmp_path, sigma=SIGMA_C)
    error = [reported[i] - truth[i] for i in range(len(truth))]
    assert all(e != 0.0 for e in error), "a gauge that equals its node is not measuring"
    assert _rms(_settled(error)) >= FLOOR


def test_the_error_is_the_declared_sigma_and_not_a_fiction_of_it(tmp_path: Path) -> None:
    """The datasheet number is the error's actual scale, to within a few percent."""
    truth, reported = _fly_thermal(tmp_path, sigma=SIGMA_C)
    error = _settled([reported[i] - truth[i] for i in range(len(truth))])
    rms = _rms(error)
    mean = sum(error) / len(error)
    assert rms <= CEILING, "the gauge drifts further than its own datasheet allows"
    assert 0.5 * SIGMA_C <= rms <= 1.5 * SIGMA_C
    assert abs(mean) <= FLOOR, "an offset this large is a bias, not noise"


def test_a_gauge_with_no_error_model_is_a_copy_of_the_truth(tmp_path: Path) -> None:
    """No declared sigma, no measurement: every sample equals its node exactly.

    This is the seat for refusing a truth pair whose part names no sigma. The
    agreement there is perfect and worthless, and a bound computed from a missing
    number would grade that as success.
    """
    truth, reported = _fly_thermal(tmp_path, sigma=None)
    assert reported == pytest.approx(truth, abs=0.0), "a silent gauge must not stir"


def test_the_node_is_a_moving_state_and_not_a_cold_soaked_constant(tmp_path: Path) -> None:
    """Truth changes over the horizon, so agreement is earned, not guaranteed."""
    truth, _reported = _fly_thermal(tmp_path, sigma=SIGMA_C)
    span = max(truth) - min(truth)
    assert span >= CEILING, f"the panel moved {span:.2f} C: the pair grades a constant"


def test_a_craft_that_says_nothing_about_degrees_builds_no_thermal(tmp_path: Path) -> None:
    """Absence law: no ``[spacecraft.thermal]``, no module, nothing displaced.

    A craft that does declare a panel also gains the world's shadow provider: a
    ``sensorThermal`` subscribes to ``sunEclipseInMsg``, so declaring degrees buys
    the eclipse model with them.
    """
    config = load_scenario(BURN_TOML)
    plain = set(fz.ScenarioRunner(config).build().context.modules_by_tag)
    config = load_scenario(_thermal_scenario(tmp_path, sigma=SIGMA_C))
    (sc_cfg,) = config.spacecraft
    fitted = set(fz.ScenarioRunner(config).build().context.modules_by_tag)
    assert fitted - plain == {
        f"{sc_cfg.name}_panel",
        f"{sc_cfg.name}_panel_gauge",
        "eclipse",
    }, f"thermal joined the plant as {sorted(fitted - plain)}"
    assert not plain - fitted, "adding degrees must not displace a module that was there"


def test_the_registry_cap_on_thermometers_is_the_one_that_refuses(
    tmp_path: Path,
) -> None:
    """Four gauges fly, five do not: the law the registry states is the law built.

    A cap that refused everything would pass a test that only counts the refusal,
    so the allowed count is built here too.
    """
    for count, refuses in ((4, False), (5, True)):
        config = load_scenario(_thermal_scenario(tmp_path, sigma=SIGMA_C, gauges=count))
        (sc_cfg,) = config.spacecraft
        built = fz.ScenarioRunner(config).build()
        if refuses:
            with pytest.raises(fz.ForgeError, match=f"{count} thermal mounts"):
                fz.ForgeBody(built.context, sc_cfg, control_period_s=1.0)
        else:
            body = fz.ForgeBody(built.context, sc_cfg, control_period_s=1.0)
            assert body.has_plant_thermal, "four gauges are hardware the bus must see"
