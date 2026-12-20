"""Wheels driven through bskforge's voltage stage take the cFS motor torques at its input."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from sim import forge_scenario as fz

REPO = Path(__file__).resolve().parents[1]
BURN = REPO / "sim" / "scenarios" / "burn.toml"
PAIR_OPS = REPO / "sim" / "scenarios" / "pair_ops.toml"
WHEELS = 'type = "reactionWheels"\ninertia = 0.2\n'


def _voltage(src: Path, tmp_path: Path, drive: str) -> Path:
    """Copy a scenario with ``drive`` as every wheel set's ``[spacecraft.effectors.voltage]``."""
    text = src.read_text().replace("no_display = true\n", "")
    assert WHEELS in text, f"{src.name} declares no {WHEELS!r}"
    text = text.replace(WHEELS, f"{WHEELS}\n[spacecraft.effectors.voltage]\n{drive}\n")
    path = tmp_path / src.name
    path.write_text(text)
    return path


def _speeds(scenario: Path, until_s: float) -> np.ndarray:
    """Wheel speeds of the first vehicle after a free run to ``until_s``."""
    world = fz.ForgeFleet(scenario, lockstep=False)
    try:
        world.run_to(until_s)
        speeds = world.bodies[0].wheel_speeds
        assert speeds is not None, f"{scenario.name} mounts no wheels"
        return np.asarray(speeds, dtype=float)
    finally:
        world.close()


def test_ground_torques_reach_the_wheels_through_the_motors(tmp_path: Path) -> None:
    """Motors of zero gain leave the wheels to body coupling; unit gain lets the commands spin them.

    With no motor torque a wheel's speed moves only with the body's angular acceleration.
    """
    held = _speeds(_voltage(BURN, tmp_path, "max_v = 10.0\nscale_factors = [0.0, 0.0, 0.0]"), 10.0)
    assert np.max(np.abs(held)) < 0.01, f"zero-gain motors let the wheels reach {held} rad/s"
    driven = _speeds(_voltage(BURN, tmp_path, "max_v = 10.0"), 10.0)
    assert np.max(np.abs(driven)) > 1.0, f"unit-gain motors left the wheels at {driven} rad/s"


def test_wheel_authority_moves_between_the_controller_and_the_ground(tmp_path: Path) -> None:
    """A handover re-points the voltage stage's input both ways."""
    world = fz.ForgeFleet(_voltage(PAIR_OPS, tmp_path, "max_v = 10.0"), lockstep=False)
    try:
        world.run_to(5.0)
        assert world.request_authority("deputy", "wheels", fz.AUTHORITY_GROUND) == "granted"
        world.run_to(10.0)
        assert world.request_authority("deputy", "wheels", fz.AUTHORITY_ONBOARD) == "granted"
        world.run_to(15.0)
    finally:
        world.close()
