"""The FSW tick comes from the scenario's ``[simulation.dt] fsw``.

An explicit ``--control-period`` must match it exactly.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sim.fleet_policy import load_fleet
from sim.forge_scenario import ForgeError, _resolve_control_period

SCENARIOS = Path(__file__).resolve().parents[1] / "sim" / "scenarios"
CHIEF = SCENARIOS / "chief.toml"
TWIN = SCENARIOS / "twin_ops.toml"


def test_shipped_scenarios_still_tick_at_one_second() -> None:
    """The chief and twin_ops scenarios resolve to a 1.0 s control period."""
    for path in (CHIEF, TWIN):
        assert _resolve_control_period(load_fleet(path), None, path) == 1.0


def test_matching_override_is_accepted() -> None:
    """An override equal to the TOML value is accepted."""
    assert _resolve_control_period(load_fleet(CHIEF), 1.0, CHIEF) == 1.0


def test_disagreeing_override_is_refused_naming_the_key() -> None:
    """A disagreeing override is refused with an error naming ``[simulation.dt]``."""
    with pytest.raises(ForgeError, match=r"\[simulation\.dt\]"):
        _resolve_control_period(load_fleet(CHIEF), 0.5, CHIEF)


def test_scenario_owns_the_number_it_declares(tmp_path: Path) -> None:
    """A scenario declaring fsw = 0.5 resolves to 0.5 s."""
    scratch = tmp_path / "chief_2hz.toml"
    scratch.write_text(CHIEF.read_text().replace("fsw = 1.0", "fsw = 0.5", 1))
    assert _resolve_control_period(load_fleet(scratch), None, scratch) == 0.5
