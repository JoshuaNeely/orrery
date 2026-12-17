"""COSMOS limits come from registry/limits.toml and the scenario, and name real telemetry."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from codegen import emit_limits
from codegen.emit_limits import LimitsError, load_registry, render_scenario, resolve
from codegen.emit_screens import read_tlm_packets
from sim.fsw_tables import WHEEL_LIMIT_FRACTION, scenario_defaults

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "cosmos_plugin"
SCENARIOS = REPO / "sim" / "scenarios"
TARGETS = ("SAT_CHIEF", "SAT_DEPUTY")
STATE = re.compile(r'^\s+STATE "([^"]+)" \S+(?: (GREEN|YELLOW|RED))?$')


def _states(target: str, packet: str, item: str) -> dict[str, str | None]:
    """Return {state: colour} of one item in a target's committed tlm defs."""
    defs = PLUGIN / "targets" / target / "cmd_tlm" / f"{target.lower()}_tlm_def.txt"
    found: dict[str, str | None] = {}
    current, inside = None, False
    for line in defs.read_text(encoding="utf-8").splitlines():
        if line.startswith("TELEMETRY "):
            current, inside = line.split()[2], False
        elif line.strip().startswith("APPEND_"):
            inside = current == packet and line.split()[1] == item
        elif inside and (m := STATE.match(line)):
            found[m.group(1)] = m.group(2)
    return found


def _scenario(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "limits_probe.toml"
    path.write_text(f'[[spacecraft]]\nname = "chief"\n{body}', encoding="utf-8")
    return path


def test_every_state_row_colours_every_state_of_a_real_item() -> None:
    """Each [[state]] row names a real enumerated item and colours all of its states in the defs."""
    colors, _rules = load_registry()
    assert colors, "the registry colours no state"
    for target in TARGETS:
        for (packet, item), table in colors.items():
            states = _states(target, packet, item)
            assert states, f"{target} {packet} {item}: no such enumerated item"
            assert set(states) == set(table), f"{packet} {item}: states {sorted(states)}"
            assert states == table, f"{target} {packet} {item}: defs carry {states}"


def test_fcs_safe_is_red_and_enabled_green() -> None:
    """FCS SAFE is a red state and ENABLED a green one in both places the mode is reported."""
    for packet, item in (("FCS_HK_TLM", "MODE"), ("OBC_HK_TLM", "FCS_MODE")):
        states = _states("SAT_CHIEF", packet, item)
        assert states["SAFE"] == "RED" and states["ENABLED"] == "GREEN", states


def test_every_limit_names_an_item_of_the_shipped_defs() -> None:
    """Every [[limit]] item exists in the generated tlm defs of each target it names."""
    _colors, rules = load_registry()
    for target in TARGETS:
        for kind in ("SAT", "TRUTH"):
            name = target.replace("SAT_", f"{kind}_", 1)
            defs = read_tlm_packets(PLUGIN / "targets" / name / "cmd_tlm")
            for rule in (r for r in rules if r.target == kind):
                for item in rule.items:
                    assert item in defs[rule.packet].items, f"{name} {rule.packet} {item}"


def test_wheel_limits_follow_the_slowest_wheel(tmp_path: Path) -> None:
    """Wheel limits scale with the slowest declared wheel; red is the FCS trip point."""
    wheels = "".join(
        f"[[spacecraft.effectors.wheels]]\nmax_speed = {s}\n" for s in (400.0, 300.0, 400.0)
    )
    scen = _scenario(tmp_path, f'[[spacecraft.effectors]]\ntype = "reactionWheels"\n{wheels}')
    _colors, rules = load_registry()
    craft = emit_limits.tomllib.loads(scen.read_text())["spacecraft"][0]
    limits = {(x.packet, x.item): x for x in resolve(rules, emit_limits.scenario_scales(craft))}
    wheel = limits[("FCS_HK_TLM", "WHEEL_SPEEDS_1")]
    assert wheel.bounds == (-285.0, -240.0, 240.0, 285.0), wheel
    assert wheel.source == "wheel_max_speed 300"
    trip = scenario_defaults(scen, "chief")["FCS.Limits"]["WheelLimit"]
    assert wheel.bounds[3] == pytest.approx(trip), "red must be where FCS trips to SAFE"
    assert WHEEL_LIMIT_FRACTION == pytest.approx(0.95)


def test_a_vehicle_without_the_device_takes_the_registry_default(tmp_path: Path) -> None:
    """With no wheels or tank declared, the bounds are the registry defaults."""
    _colors, rules = load_registry()
    limits = {(x.packet, x.item): x for x in resolve(rules, {})}
    assert limits[("FCS_HK_TLM", "WHEEL_SPEEDS_0")].source == "registry default"
    assert limits[("BSK_LINK_FUEL_STATE_TLM", "FUEL_REMAINING_KG")].bounds == (0.1, 0.5, 1000, 1001)


def test_fuel_limits_follow_the_loaded_tank(tmp_path: Path) -> None:
    """Fuel limits are fractions of the fuel the scenario loads."""
    scen = _scenario(
        tmp_path,
        '[[spacecraft.effectors]]\ntype = "thrusters"\n'
        "[spacecraft.effectors.fuel_tank]\nfuel_mass = 4.0\n",
    )
    text = next(iter(render_scenario(scen, plugin=PLUGIN).values()))
    assert "# bounds: fuel_mass 4" in text
    assert "SELECT_ITEM FUEL_REMAINING_KG\n    LIMITS DEFAULT 1 ENABLED 0.2 0.8 4.004 4.04" in text


def test_the_limits_file_loads_after_the_defs_it_selects() -> None:
    """COSMOS loads cmd_tlm files in name order, and the limits file sorts after the tlm defs."""
    for target in TARGETS:
        names = sorted(p.name for p in (PLUGIN / "targets" / target / "cmd_tlm").glob("*.txt"))
        assert names[-1] == emit_limits.limits_file(PLUGIN, target).name, names


def test_a_limit_on_missing_telemetry_is_refused(tmp_path: Path) -> None:
    """A registry row naming an item the defs lack refuses to generate."""
    registry = tmp_path / "limits.toml"
    registry.write_text(
        '[[limit]]\npacket = "FCS_HK_TLM"\nitems = ["NO_SUCH_ITEM"]\ndefault = [0, 1, 2, 3]\n',
        encoding="utf-8",
    )
    with pytest.raises(LimitsError, match="NO_SUCH_ITEM"):
        render_scenario(SCENARIOS / "pair_ops.toml", plugin=PLUGIN, registry=registry)


def test_bounds_out_of_order_are_refused(tmp_path: Path) -> None:
    """Bounds must not decrease from red low to red high."""
    registry = tmp_path / "limits.toml"
    registry.write_text(
        '[[limit]]\npacket = "FCS_HK_TLM"\nitems = ["MODE"]\ndefault = [0, 3, 2, 4]\n',
        encoding="utf-8",
    )
    with pytest.raises(LimitsError, match="must not decrease"):
        load_registry(registry)


def test_numbers_are_written_without_exponents() -> None:
    """Bounds are written as plain numbers COSMOS parses: integers bare, no exponent."""
    for target in TARGETS:
        text = emit_limits.limits_file(PLUGIN, target).read_text(encoding="utf-8")
        assert "e+" not in text and "e-" not in text
        assert "LIMITS DEFAULT 1 ENABLED -1 -1 0.5 1000000000000" in text


def cosmos_state(bounds: tuple[float, float, float, float], value: float) -> str:
    """The limits state COSMOS gives a value (Packet#handle_limits_values, no green band)."""
    red_low, yellow_low, yellow_high, red_high = bounds
    if value > yellow_low:
        if value < yellow_high:
            return "GREEN"
        return "YELLOW" if value < red_high else "RED"
    return "YELLOW" if value > red_low else "RED"


def test_counters_are_green_at_zero_and_not_after_one_count() -> None:
    """Under COSMOS's comparisons a zero counter is green and its first count is not."""
    _colors, rules = load_registry()
    limits = {(x.packet, x.item): x.bounds for x in resolve(rules, {"wheel_max_speed": 628.0})}
    for key in (("FCS_HK_TLM", "TABLE_REJECTS"), ("GS_TCP_VCC_TLM", "REJECTED_TAGGED")):
        assert cosmos_state(limits[key], 0) == "GREEN", key
        assert cosmos_state(limits[key], 1) == "YELLOW", key
    assert cosmos_state(limits[("GS_TCP_VCC_TLM", "GCC_LOST")], 1) == "YELLOW"
    assert cosmos_state(limits[("BSK_LINK_FUEL_STATE_TLM", "TICKS_STARVED")], 1) == "RED"
    wheel = limits[("FCS_HK_TLM", "WHEEL_SPEEDS_0")]
    assert cosmos_state(wheel, 0.0) == "GREEN"
    assert cosmos_state(wheel, -510.0) == "YELLOW"
    assert cosmos_state(wheel, 596.6) == "RED", "the FCS trip point is red"
    assert cosmos_state(limits[("OBC_HK_TLM", "AGE_SENSOR_TICKS")], 1) == "GREEN"
    assert cosmos_state(limits[("BSK_LINK_POWER_STATE_TLM", "BATTERY_LEVEL_FRAC")], 1.0) == "GREEN"
