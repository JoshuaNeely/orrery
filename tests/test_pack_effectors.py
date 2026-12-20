"""A pack's declared effector module is attached to its spacecraft's hub, and only then acts."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from bskforge import load_scenario

from sim import forge_scenario as fz
from sim.pack_effectors import ENV, PackEffectorError, attach, declared

SCENARIOS = fz.DEFAULT_SCENARIO.parent
TORQUE = "Basilisk.simulation.extForceTorque.ExtForceTorque"
MODULE = f"""
[[spacecraft.modules]]
module = "{TORQUE}"
name = "push"
settings = {{ extTorquePntB_B = [0.0, 0.0, 0.5] }}
"""


def _rate_after(
    path: Path, wanted: dict[str, dict[str, str]], seconds: float
) -> tuple[float, list[str]]:
    """Build the scenario, attach ``wanted``, fly ``seconds`` and return the body z rate."""
    from Basilisk.utilities import macros

    config = load_scenario(path)
    built = fz.ScenarioRunner(config).build()
    lines = attach(built.context, config, wanted)
    sim = built.context.sim
    sim.InitializeSimulation()
    sim.ConfigureStopTime(macros.sec2nano(seconds))
    sim.ExecuteSimulation()
    state = built.context.bundles["chief"].sc.scStateOutMsg.read()
    return float(np.asarray(state.omega_BN_B)[2]), lines


def _scenario(tmp_path: Path) -> Path:
    """chief.toml with the torque module placed on chief."""
    text = (SCENARIOS / "chief.toml").read_text(encoding="utf-8")
    head, sep, tail = text.partition("[[spacecraft.effectors]]")
    path = tmp_path / "pushed.toml"
    path.write_text(head + MODULE.lstrip() + "\n" + sep + tail, encoding="utf-8")
    return path


def test_a_declared_effector_acts_on_the_hub_and_an_undeclared_one_does_not(
    tmp_path: Path,
) -> None:
    """The same module changes the rate only once the pack declares it."""
    path = _scenario(tmp_path)
    loose, _ = _rate_after(path, {}, 2.0)
    pushed, lines = _rate_after(path, {"chief": {TORQUE: "dynamic"}}, 2.0)
    assert lines == [f"chief: push ({TORQUE}) attached as a dynamic effector"]
    assert pushed - loose > 1e-4, f"the attached torque moved z by {pushed - loose:.2e} rad/s"


def test_a_declaration_no_module_places_is_reported(tmp_path: Path) -> None:
    """A declared class the scenario never places is named, not silently ignored."""
    config = load_scenario(SCENARIOS / "chief.toml")
    built = fz.ScenarioRunner(config).build()
    lines = attach(built.context, config, {"chief": {TORQUE: "dynamic"}})
    assert lines == [f"chief: its pack declares {TORQUE}, which no module places"]


def test_declarations_come_from_the_environment() -> None:
    """Control's JSON maps spacecraft to [kind, class] pairs; other kinds are refused."""
    env = {ENV: json.dumps({"chief": [["dynamic", TORQUE]]})}
    assert declared(env) == {"chief": {TORQUE: "dynamic"}}
    assert declared({}) == {}
    with pytest.raises(PackEffectorError, match="not dynamic or state"):
        declared({ENV: json.dumps({"chief": [["kinetic", TORQUE]]})})
