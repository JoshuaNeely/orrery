"""Every checked-in scenario loads, and importing the truth checks reads no scenario."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from sim.scenario_events import load_config

REPO = Path(__file__).resolve().parent.parent
SCENARIOS = sorted((REPO / "sim" / "scenarios").glob("*.toml"))


def test_every_checked_in_scenario_loads_with_its_vehicles() -> None:
    """Each scenario under sim/scenarios validates, ``[[events]]`` included, with a spacecraft."""
    assert SCENARIOS, "no scenario files found - this test would pass vacuously"
    for path in SCENARIOS:
        assert load_config(path)[0].spacecraft, f"{path.name} loads with no vehicles"


def test_truth_checks_imports_without_reading_the_scenario(tmp_path: Path) -> None:
    """Importing sim.truth_checks reads no scenario, so a missing one fails only when used."""
    missing = tmp_path / "absent.toml"
    done = subprocess.run(
        [sys.executable, "-c", "import sim.truth_checks"],
        env={**os.environ, "ORRERY_SCENARIO": str(missing)},
        capture_output=True,
        text=True,
        check=False,
        cwd=REPO,
    )
    assert done.returncode == 0, f"import read {missing}: {done.stderr[-400:]}"


def test_modules_named_by_class_fly_in_a_world(tmp_path: Path) -> None:
    """A world module and a spacecraft module read chief's state while the world runs."""
    import numpy as np

    import sim.forge_scenario as fz

    nav = "Basilisk.simulation.simpleNav.SimpleNav"
    scenario = tmp_path / "chief_modules.toml"
    scenario.write_text(
        (REPO / "sim" / "scenarios" / "chief.toml").read_text(encoding="utf-8")
        + f"""
[[spacecraft.modules]]
module = "{nav}"
name = "onboard"
inputs = {{ scStateInMsg = "chief.scStateOutMsg" }}

[[modules]]
module = "{nav}"
name = "observer"
inputs = {{ scStateInMsg = "chief.scStateOutMsg" }}
""",
        encoding="utf-8",
    )
    world = fz.ForgeScenario(scenario)
    world.run_to(2.0)
    truth = np.asarray(world.body.state()[0])
    tags = world.ctx.modules_by_tag
    world.close()
    for tag in ("observer", "chief_onboard"):
        seen = np.asarray(tags[tag].transOutMsg.read().r_BN_N)
        assert np.allclose(seen, truth, atol=1e-6), f"{tag} saw {seen}, truth {truth}"
