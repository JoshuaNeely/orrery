"""The FSW tick comes from the scenario's ``[simulation.dt] fsw``.

An explicit ``--control-period`` must match it exactly.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from bskforge.loader import load_scenario

from sim.forge_scenario import ForgeError, _resolve_control_period

SCENARIOS = Path(__file__).resolve().parents[1] / "sim" / "scenarios"
CHIEF = SCENARIOS / "chief.toml"
PAIR = SCENARIOS / "pair_ops.toml"


def test_shipped_scenarios_still_tick_at_one_second() -> None:
    """The chief and pair_ops scenarios resolve to a 1.0 s control period."""
    for path in (CHIEF, PAIR):
        assert _resolve_control_period(load_scenario(path), None, path) == 1.0


def test_matching_override_is_accepted() -> None:
    """An override equal to the TOML value is accepted."""
    assert _resolve_control_period(load_scenario(CHIEF), 1.0, CHIEF) == 1.0


def test_disagreeing_override_is_refused_naming_the_key() -> None:
    """A disagreeing override is refused with an error naming ``[simulation.dt]``."""
    with pytest.raises(ForgeError, match=r"\[simulation\.dt\]"):
        _resolve_control_period(load_scenario(CHIEF), 0.5, CHIEF)


def test_scenario_owns_the_number_it_declares(tmp_path: Path) -> None:
    """A scenario declaring fsw = 0.5 resolves to 0.5 s."""
    scratch = tmp_path / "chief_2hz.toml"
    scratch.write_text(CHIEF.read_text().replace("fsw = 1.0", "fsw = 0.5", 1))
    assert _resolve_control_period(load_scenario(scratch), None, scratch) == 0.5
