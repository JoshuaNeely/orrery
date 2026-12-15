"""``thermal_probe``: the degrees the yard downlinks, earned by a real shadow.

``tests/test_thermal_exhibit.py`` grades a gauge against its node in a bench plant
built for the purpose. This file grades the scenario that ships: a craft whose
panel actually sets, and the frame that report rides.

Two claims, each with its own failure:

* the panel's fall is the shadow's doing, not a model that decays on its own. The
  seat is a control: the same orbit mirrored to the sun side, same radius and
  speed, which must climb and hold while the eclipse case falls;
* the wire carries the gauge's own number. A provider that reached past the
  instrument for the node's temperature would ship a truer-looking frame that says
  nothing about the vehicle, and nothing downlink-side could tell the two apart.

The horizon is 180 s of world, so a flight costs hundredths of a second in-process
and minutes live: the yard's cost is flying seconds plus container boot, and the
ceiling below is what keeps it that way for whoever adds hardware here next.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from bskforge import load_scenario

from sim import eds_link
from sim import forge_scenario as fz
from sim.parts import fit_bit

REPO = Path(__file__).resolve().parents[1]
SHIPPED = REPO / "sim" / "scenarios" / "thermal_probe.toml"
BURN = REPO / "sim" / "scenarios" / "burn.toml"

# The panel's fall, and what a sun-side control must not do at all.
MIN_FALL_C = 2.0
MAX_CONTROL_FALL_C = 0.05

# Generous against a measured 0.16 s per horizon: it refuses a scenario that stops
# being small, not a busy machine.
WALL_BUDGET_S = 30.0


def _fly(path: Path) -> tuple[Any, Any, list[float], list[float]]:
    """Fly one scenario from its own file, reading node and gauge every tick.

    Returns:
        ``(context, body, truth, reported)``: the build context, the yard's body
        for the first vehicle, and the node's temperature and the gauge's report
        in deg C, one sample per dynamics tick.
    """
    config = load_scenario(path)
    (sc_cfg,) = config.spacecraft
    steps = int(float(config.simulation.duration) / float(config.simulation.dt.dynamics))
    built = fz.ScenarioRunner(config).build()
    ctx = built.context
    node = ctx.modules_by_tag[f"{sc_cfg.name}_panel"]
    gauge = ctx.modules_by_tag[f"{sc_cfg.name}_panel_gauge"]
    body = fz.ForgeBody(ctx, sc_cfg, control_period_s=float(config.simulation.dt.fsw))
    ctx.sim.InitializeSimulation()
    truth: list[float] = []
    reported: list[float] = []
    for _ in range(steps):
        ctx.sim.TotalSim.SingleStepProcesses()
        truth.append(float(node.temperatureOutMsg.read().temperature))
        reported.append(float(gauge.tempOutMsg.read().temperature))
    return ctx, body, truth, reported


def _sun_side_control(tmp_path: Path) -> Path:
    """The shipped state mirrored across the y axis: same radius, same speed.

    The mirror keeps the orbit identical and moves the craft to the sun side for
    the whole horizon, so anything the eclipse case loses must be the shadow.
    """
    text = SHIPPED.read_text()
    mirrored = text.replace(
        "position = [2.5e6, -6.5379e6, 0.0]", "position = [-2.5e6, -6.5379e6, 0.0]"
    ).replace("velocity = [7047.9, 2693.9, 0.0]", "velocity = [7047.9, -2693.9, 0.0]")
    assert mirrored != text, "the shipped state must be the eclipse-side one"
    path = tmp_path / "thermal_probe_sun_side.toml"
    path.write_text(mirrored)
    return path


def test_the_panel_falls_once_the_craft_is_in_shadow() -> None:
    """Sunlit at first, then a fall the horizon does not reverse."""
    _ctx, _body, truth, _reported = _fly(SHIPPED)
    peak = max(truth)
    rise = truth.index(peak)
    fall = peak - truth[-1]
    assert rise < len(truth) / 3, "the panel never gets a sunlit stretch to lose"
    assert fall >= MIN_FALL_C, f"the panel fell only {fall:.2f} C: nothing shaded it"


def test_a_sun_side_control_keeps_the_warmth_the_eclipse_case_loses(
    tmp_path: Path,
) -> None:
    """Same orbit, mirrored to the sun side: it climbs and holds."""
    _ctx, _body, truth, _reported = _fly(_sun_side_control(tmp_path))
    fall = max(truth) - truth[-1]
    assert fall <= MAX_CONTROL_FALL_C, (
        f"a panel in full sun lost {fall:.2f} C: the eclipse case's fall is not shadow"
    )
    assert max(truth) > truth[0], "a sunlit panel should be warmer than its soak"


def test_the_flight_is_small_enough_to_stay_in_the_suite() -> None:
    """The horizon it claims, and the wall cost of flying it, both bounded."""
    duration = float(load_scenario(SHIPPED).simulation.duration)
    assert duration <= 240.0, f"the scenario flies {duration} s: it stopped being small"
    start = time.monotonic()
    _fly(SHIPPED)
    wall = time.monotonic() - start
    assert wall <= WALL_BUDGET_S, f"a {duration:.0f} s world cost {wall:.1f} s: it grew"


@pytest.mark.skipif(not eds_link.available(), reason="run edslink/build.sh")
def test_the_wire_carries_the_gauge_and_not_the_node() -> None:
    """THERMALSTATE rides, and its number is the instrument's, byte for byte."""
    ctx, body, truth, reported = _fly(SHIPPED)
    observers = fz.plant_observers(body, lambda: (ctx.sim.TotalSim.CurrentNanos * 1e-9, 0))
    assert "THERMALSTATE" in observers, "a declared thermometer ships no frame"
    frames = observers["THERMALSTATE"]()
    assert isinstance(frames, list) and len(frames) == 1, "one gauge packs one frame per tick"
    decoded = eds_link.decode_thermal_state(frames[0])
    assert decoded.gauge_id == 1, "gauges are counted from one"
    assert body.declared_fit() & fit_bit("thermal"), "a declared gauge is not in the mask"
    assert decoded.temp_c == pytest.approx(reported[-1], abs=0.0), (
        "the frame is not the gauge's own reading"
    )
    assert abs(decoded.temp_c - truth[-1]) > 1e-9, "the frame repeats the simulation's number"


@pytest.mark.skipif(not eds_link.available(), reason="run edslink/build.sh")
def test_a_craft_that_declares_no_degrees_ships_no_thermal_frame() -> None:
    """Absence law at the frame table: no section, no slot, no presence bit."""
    config = load_scenario(BURN)
    (sc_cfg,) = config.spacecraft
    built = fz.ScenarioRunner(config).build()
    ctx = built.context
    body = fz.ForgeBody(ctx, sc_cfg, control_period_s=float(config.simulation.dt.fsw))
    observers = fz.plant_observers(body, lambda: (0.0, 0))
    assert "THERMALSTATE" not in observers, "a silent craft published degrees"
    assert body.declared_fit() & fit_bit("thermal") == 0, "a silent craft claimed a gauge"
