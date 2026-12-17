"""Fleet addressing: port blocks and target names derived from the scenario.

A vehicle's block index is its port slot, its name gives the COSMOS target, and
cosmos_plugin/plugin.txt must agree.
"""

from __future__ import annotations

import math
import re
import tomllib
from pathlib import Path

import pytest

from sim.fleet import (
    Vehicle,
    cfdp_route,
    flight_interface,
    ports,
    sat_target,
    scenario_spacecraft,
    scenario_vehicles,
    truth_interface,
    truth_target,
)

REPO = Path(__file__).resolve().parent.parent
PAIR_OPS = REPO / "sim" / "scenarios" / "pair_ops.toml"


def test_instance_zero_is_the_legacy_port_set() -> None:
    """Instance 0 uses the base port set."""
    p = ports(0)
    assert (p.downlink, p.uplink) == (5050, 5051)
    assert p.sensor_endpoint == "tcp://*:5580"
    assert p.link_cmd_endpoint == "tcp://*:5581"
    assert p.truth_endpoint == "tcp://*:5590"
    assert p.echo_endpoint == "tcp://*:5591"
    assert p.echo_dial == "tcp://127.0.0.1:5591"
    assert p.truth_tcp == 5150
    assert p.cfdp == 5060
    assert p.radio_cfdp == 5500


def test_port_blocks_never_collide_across_the_fleet() -> None:
    """No two of the first 32 instances share a port."""
    seen: dict[int, str] = {}
    for n in range(32):
        p = ports(n)
        for field in (
            "downlink",
            "uplink",
            "sensor",
            "link_cmd",
            "truth",
            "echo",
            "truth_tcp",
            "cfdp",
            "radio_downlink",
            "radio_uplink",
            "radio_cfdp",
            "link_state",
        ):
            value = getattr(p, field)
            label = f"{field}@{n}"
            assert value not in seen, f"{label} collides with {seen[value]}"
            seen[value] = label


def test_negative_instance_is_a_loud_error() -> None:
    """A negative instance raises."""
    with pytest.raises(ValueError, match="instance"):
        ports(-1)


def test_truth_targets_derive_and_never_share_a_namespace() -> None:
    """Each flight target derives one truth target, and the two name sets are disjoint."""
    assert truth_target("SAT_CHIEF") == "TRUTH_CHIEF"
    assert truth_target("SAT_DEPUTY") == "TRUTH_DEPUTY"
    flight = {v.cosmos_target for v in scenario_vehicles(PAIR_OPS)}
    truth = {truth_target(t) for t in flight}
    assert flight.isdisjoint(truth), "a truth target must never BE a flight target"


# ---------------------------------------------------------------------------
# Vehicle identity derived from the scenario.


def test_sat_target_derives_from_the_spacecraft_name() -> None:
    """The COSMOS target is SAT_ plus the upper-cased spacecraft name."""
    assert sat_target("chief") == "SAT_CHIEF"
    assert sat_target("deputy") == "SAT_DEPUTY"
    flight = {sat_target(n) for n in ("chief", "deputy")}
    assert flight.isdisjoint({truth_target(t) for t in flight})


def test_scenario_vehicles_derive_the_fleet_in_block_order() -> None:
    """Vehicles come out in scenario order with derived targets."""
    vehicles = scenario_vehicles(REPO / "sim" / "scenarios" / "chief.toml")
    assert vehicles == [
        Vehicle(
            name="chief",
            instance=0,
            cosmos_target="SAT_CHIEF",
            truth_target="TRUTH_CHIEF",
        )
    ]
    assert vehicles[0].ports.downlink == 5050
    assert scenario_spacecraft(REPO / "sim" / "scenarios" / "detumble_forge.toml") == ["w0"]


def test_port_base_shifts_slots_never_identities() -> None:
    """port_base shifts every vehicle's ports and keeps the names."""
    base = scenario_vehicles(REPO / "sim" / "scenarios" / "pair_ops.toml")
    shifted = scenario_vehicles(REPO / "sim" / "scenarios" / "pair_ops.toml", port_base=2)
    assert [(v.name, v.cosmos_target) for v in shifted] == [(v.name, v.cosmos_target) for v in base]
    assert [v.instance for v in shifted] == [2, 3]
    assert shifted[0].ports.downlink == 5054  # 5050 + 2*2, the block arithmetic
    assert shifted[1].ports.sensor_endpoint == "tcp://*:5640"  # 5580 + 20*3


def test_interface_names_follow_the_plugin_convention() -> None:
    """Interface names follow the plugin convention."""
    base = scenario_vehicles(REPO / "sim" / "scenarios" / "pair_ops.toml")
    assert [(flight_interface(v), truth_interface(v)) for v in base] == [
        ("SAT_CHIEF_INT", "TRUTH_CHIEF_INT"),
        ("SAT_DEPUTY_INT", "TRUTH_DEPUTY_INT"),
    ]


def test_every_vehicle_has_its_own_cfdp_engine_on_its_slots_ground_port() -> None:
    """Each vehicle's CFDP route is named for it and its engine port follows its slot."""
    routes = [cfdp_route(v) for v in scenario_vehicles(REPO / "sim/scenarios/pair_ops.toml")]
    assert [(r.target, r.interface, r.microservice, r.prefix, r.port) for r in routes] == [
        ("CFDP_CHIEF", "CFDP_CHIEF_INT", "CFDP_CHIEF", "/cfdp-chief", 2910),
        ("CFDP_DEPUTY", "CFDP_DEPUTY_INT", "CFDP_DEPUTY", "/cfdp-deputy", 2911),
    ]


def test_plugin_map_agrees_with_the_derived_fleet() -> None:
    """Every derived target maps to the matching ports in the hand-written plugin.txt.

    plugin.txt is ERB-templated, so VARIABLEs are resolved before parsing.
    """
    text = (REPO / "cosmos_plugin" / "plugin.txt").read_text()
    variables = dict(re.findall(r"^VARIABLE (\w+) (\S+)", text, re.MULTILINE))
    resolved = re.sub(r"<%=\s*(\w+)\s*%>", lambda m: variables.get(m.group(1), ""), text)
    target_ports: dict[str, tuple[int, int]] = {}
    current: tuple[int, int] | None = None
    for line in resolved.splitlines():
        iface = re.match(r"INTERFACE \S+ \S+ \S+ (\d+) (\d+)", line)
        if iface:
            current = (int(iface.group(1)), int(iface.group(2)))
            continue
        mapped = re.match(r"\s+MAP_TARGET (\S+)", line)
        if mapped and current is not None:
            target_ports[mapped.group(1)] = current
    for scenario in ("chief.toml", "pair_ops.toml"):
        for vehicle in scenario_vehicles(REPO / "sim" / "scenarios" / scenario):
            assert vehicle.cosmos_target in target_ports, f"{vehicle.cosmos_target} unmapped"
            assert vehicle.truth_target in target_ports, f"{vehicle.truth_target} unmapped"
            block = vehicle.ports
            # flight interface: write = uplink, read = downlink
            assert target_ports[vehicle.cosmos_target] == (block.uplink, block.downlink)
            # truth interface: one port for read and write (telemetry only)
            assert target_ports[vehicle.truth_target] == (block.truth_tcp, block.truth_tcp)


# --- orbital sanity ---------------------------------------------

_MU_EARTH = 3.986004418e14  # m^3/s^2, WGS-84 gravitational constant


def _rv_blocks() -> list[tuple[str, list[float], list[float]]]:
    """(file, position, velocity) for every declared rv orbit, raw TOML."""
    rows: list[tuple[str, list[float], list[float]]] = []
    for path in sorted((REPO / "sim" / "scenarios").glob("*.toml")):
        with path.open("rb") as fh:
            doc = tomllib.load(fh)
        for sc in doc.get("spacecraft", []):
            orbit = sc.get("orbit", {})
            if orbit.get("type") == "rv" and "rv" in orbit:
                rows.append((path.name, orbit["rv"]["position"], orbit["rv"]["velocity"]))
    return rows


def test_declared_orbits_orbit_and_do_not_fall() -> None:
    """Every rv orbit has a near-circular speed in m/s, catching km/s values the schema accepts."""
    rows = _rv_blocks()
    assert rows, "no rv orbits found - did the scenario format change?"
    for name, r, v in rows:
        r_norm = math.sqrt(sum(c * c for c in r))
        v_norm = math.sqrt(sum(c * c for c in v))
        circular = math.sqrt(_MU_EARTH / r_norm)
        assert 0.9 * circular <= v_norm <= 1.1 * circular, (
            f"{name}: |v|={v_norm:.1f} m/s at r={r_norm:.0f} m, but circular "
            f"speed is {circular:.1f} m/s - this vehicle is falling (or "
            "escaping); check the units: BSK is SI, metres per second"
        )
