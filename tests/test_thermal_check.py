"""``[spacecraft.thermal]``: a thermometer measures its node with the declared noise.

Checked in-process before any telemetry carries it. A gauge with no error model copies the node
exactly, so a truth-vs-flight check on it would pass trivially; such a pair must declare a sigma.
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from bskforge import load_scenario

from sim import forge_scenario as fz

BURN_TOML = fz.DEFAULT_SCENARIO.parent / "burn.toml"

# Declared gauge noise and run length.
SIGMA_C = 1.5
STEPS = 6000
SEED = 7

# Scalar form of the 1.01 * 3*sqrt(3) * sigma vector bound; the floor catches a copied node.
CEILING = 1.01 * 3.0 * SIGMA_C
FLOOR = 0.2 * SIGMA_C

# This normal cools the node from +20 C through +6 C during the run.
NORMAL_B = [0.0, 0.0, 1.0]


def _gauge_name(index: int) -> str:
    """Return the gauge name; the first keeps the plain name other tests read by tag."""
    return "panel_gauge" if index == 1 else f"panel_gauge_{index}"


def _thermal_scenario(tmp_path: Path, *, sigma: float | None, gauges: int = 1) -> Path:
    """Write the bench scenario with one panel and thermometers on it.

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
    assert anchor in text, "the bench sim must carry its effectors section"
    path = tmp_path / "burn_thermal.toml"
    path.write_text(text.replace(anchor, block + anchor, 1))
    return path


def _fly_thermal(
    tmp_path: Path, *, sigma: float | None, steps: int = STEPS
) -> tuple[list[float], list[float]]:
    """Run the bench scenario and read the node and gauge every dynamics step.

    Returns:
        ``(truth, reported)`` in deg C, one sample per step.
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
    """Return the root mean square of the values."""
    return math.sqrt(sum(v * v for v in values) / len(values))


def _settled(samples: list[float]) -> list[float]:
    """Drop the first half, where the gauge's random walk is still small."""
    return samples[len(samples) // 2 :]


def test_a_declared_gauge_disagrees_with_its_node_at_device_scale(tmp_path: Path) -> None:
    """A gauge with declared noise never equals its node and its error is at device scale."""
    truth, reported = _fly_thermal(tmp_path, sigma=SIGMA_C)
    error = [reported[i] - truth[i] for i in range(len(truth))]
    assert all(e != 0.0 for e in error), "a gauge that equals its node is not measuring"
    assert _rms(_settled(error)) >= FLOOR


def test_the_error_is_the_declared_sigma_and_not_a_fiction_of_it(tmp_path: Path) -> None:
    """The gauge error RMS is within 50% of the declared sigma with negligible bias."""
    truth, reported = _fly_thermal(tmp_path, sigma=SIGMA_C)
    error = _settled([reported[i] - truth[i] for i in range(len(truth))])
    rms = _rms(error)
    mean = sum(error) / len(error)
    assert rms <= CEILING, "the gauge drifts further than its own datasheet allows"
    assert 0.5 * SIGMA_C <= rms <= 1.5 * SIGMA_C
    assert abs(mean) <= FLOOR, "an offset this large is a bias, not noise"


def test_a_gauge_with_no_error_model_is_a_copy_of_the_truth(tmp_path: Path) -> None:
    """A gauge with no error model reports its node exactly."""
    truth, reported = _fly_thermal(tmp_path, sigma=None)
    assert reported == pytest.approx(truth, abs=0.0), "a silent gauge must not stir"


def test_the_node_is_a_moving_state_and_not_a_cold_soaked_constant(tmp_path: Path) -> None:
    """The node temperature changes over the run by more than the error ceiling."""
    truth, _reported = _fly_thermal(tmp_path, sigma=SIGMA_C)
    span = max(truth) - min(truth)
    assert span >= CEILING, f"the panel moved {span:.2f} C: the pair grades a constant"


def test_a_spacecraft_that_says_nothing_about_degrees_builds_no_thermal(tmp_path: Path) -> None:
    """Without ``[spacecraft.thermal]`` no thermal module is built.

    Declaring a panel adds the node, the gauge and the eclipse module that ``sensorThermal`` needs.
    """
    config = load_scenario(BURN_TOML)
    plain = set(fz.ScenarioRunner(config).build().context.modules_by_tag)
    config = load_scenario(_thermal_scenario(tmp_path, sigma=SIGMA_C))
    (sc_cfg,) = config.spacecraft
    installed = set(fz.ScenarioRunner(config).build().context.modules_by_tag)
    assert installed - plain == {
        f"{sc_cfg.name}_panel",
        f"{sc_cfg.name}_panel_gauge",
        "eclipse",
    }, f"thermal joined the simulation as {sorted(installed - plain)}"
    assert not plain - installed, "adding degrees must not displace a module that was there"


def test_the_registry_cap_on_thermometers_is_the_one_that_refuses(
    tmp_path: Path,
) -> None:
    """Four gauges build and five are rejected, matching the registry limit."""
    for count, refuses in ((4, False), (5, True)):
        config = load_scenario(_thermal_scenario(tmp_path, sigma=SIGMA_C, gauges=count))
        (sc_cfg,) = config.spacecraft
        built = fz.ScenarioRunner(config).build()
        if refuses:
            with pytest.raises(fz.ForgeError, match=f"{count} thermal mounts"):
                fz.ForgeBody(built.context, sc_cfg, control_period_s=1.0)
        else:
            body = fz.ForgeBody(built.context, sc_cfg, control_period_s=1.0)
            assert body.has_sim_thermal, "four gauges are hardware the bus must see"
