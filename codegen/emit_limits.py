"""Generate each vehicle's COSMOS limits from registry/limits.toml and its scenario.

Writes `cmd_tlm/<target>_tlm_limits.txt` beside the target's generated defs, for the
flight target and, for rows with `target = "TRUTH"`, the vehicle's truth target. The
name sorts after `<target>_tlm_def.txt`, which COSMOS must load first. A limit
names only items that exist in those defs. State colours are not written here:
`codegen/eds2cosmos` emits them on the STATE lines (`state_colors`), except the LC
actionpoint items this module adds for a vehicle with fault protection.
"""

from __future__ import annotations

import argparse
import functools
import re
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from codegen.emit_screens import PLUGIN, REPO, DefItems, read_tlm_packets
from sim import fault_protection as fp
from sim.fleet import sat_target, truth_target
from sim.pdu import Pdu, sections

REGISTRY = REPO / "registry" / "limits.toml"
COLORS = ("GREEN", "YELLOW", "RED")
SCALES = ("wheel_max_speed", "fuel_mass", "bus_voltage_full", "heater_setpoints")
#: Which of a vehicle's COSMOS targets a row's packet belongs to.
TARGETS = ("SAT", "TRUTH")

#: (packet, item) -> {state name: colour}
StateColors = Mapping[tuple[str, str], Mapping[str, str]]
Bounds = tuple[float, float, float, float]

#: LC_HK_TLM's 2-bit actionpoint fields (lc_msgdefs.h LC_HKAR_*): state names by value.
AP_FIELDS = {
    "state": ("NOT_USED", "ACTIVE", "PASSIVE", "DISABLED"),
    "result": ("PASS", "FAIL", "ERROR", "STALE"),
}


class LimitsError(ValueError):
    """Raised for a malformed registry row or a limit naming missing telemetry."""


@dataclass(frozen=True)
class LimitRule:
    """One `[[limit]]` row: items of one packet and where their bounds come from."""

    packet: str
    items: tuple[str, ...]
    default: Bounds
    scale: str | None = None
    fraction: Bounds | None = None
    offset: Bounds | None = None
    target: str = "SAT"


@dataclass(frozen=True)
class Limit:
    """One item's resolved bounds and the source they came from."""

    packet: str
    item: str
    bounds: Bounds
    source: str
    target: str = "SAT"


def _bounds(raw: object, where: str) -> Bounds:
    if not isinstance(raw, list) or len(raw) != 4:
        raise LimitsError(
            f"{where}: needs four numbers [red_low, yellow_low, yellow_high, red_high]"
        )
    values = tuple(float(v) for v in raw)
    if list(values) != sorted(values):
        raise LimitsError(f"{where}: bounds must not decrease, got {list(values)}")
    return values[0], values[1], values[2], values[3]


def load_registry(path: Path = REGISTRY) -> tuple[StateColors, list[LimitRule]]:
    """Return the registry's state colours and limit rules; raises LimitsError."""
    doc = tomllib.loads(path.read_text(encoding="utf-8"))
    colors: dict[tuple[str, str], dict[str, str]] = {}
    for row in doc.get("state", []):
        items = row["items"] if "items" in row else [row["item"]]
        table = {str(k): str(v).upper() for k, v in dict(row["colors"]).items()}
        for item in items:
            key = (str(row["packet"]), str(item))
            bad = sorted(c for c in table.values() if c not in COLORS)
            if bad:
                raise LimitsError(f"{key}: colours must be one of {COLORS}, got {bad}")
            if key in colors:
                raise LimitsError(f"{key}: two [[state]] rows")
            colors[key] = table
    rules: list[LimitRule] = []
    for row in doc.get("limit", []):
        where = f"{row.get('packet')} {row.get('items')}"
        scale = row.get("scale")
        if scale is not None and scale not in SCALES:
            raise LimitsError(f"{where}: scale must be one of {SCALES}, got {scale!r}")
        key = "offset" if scale == "heater_setpoints" else "fraction"
        if (scale is None) != (key not in row):
            raise LimitsError(f"{where}: scale {scale!r} goes with `{key}`")
        target = str(row.get("target", "SAT"))
        if target not in TARGETS:
            raise LimitsError(f"{where}: target must be one of {TARGETS}, got {target!r}")
        rules.append(
            LimitRule(
                packet=str(row["packet"]),
                items=tuple(str(i) for i in row["items"]),
                default=_bounds(row["default"], where),
                scale=scale,
                fraction=_bounds(row["fraction"], where) if "fraction" in row else None,
                offset=_bounds(row["offset"], where) if "offset" in row else None,
                target=target,
            )
        )
    return colors, rules


@functools.cache
def state_colors() -> StateColors:
    """The registry's state colours, for codegen/eds2cosmos."""
    return load_registry()[0]


def scenario_scales(craft: Mapping[str, Any], pdu: Pdu | None = None) -> dict[str, float]:
    """The physical scales one `[[spacecraft]]` block and its PDU declare, by scale name.

    A heater's setpoints are ``heater<n>_low`` and ``heater<n>_high``, n from 0.
    """
    scales: dict[str, float] = {}
    speeds: list[float] = []
    fuel = 0.0
    tanks = 0
    for effector in craft.get("effectors", []):
        if not isinstance(effector, Mapping):
            continue
        if effector.get("type") == "reactionWheels":
            speeds += [
                float(w["max_speed"]) for w in effector.get("wheels", []) if "max_speed" in w
            ]
        tank = effector.get("fuel_tank")
        if isinstance(tank, Mapping) and "fuel_mass" in tank:
            fuel += float(tank["fuel_mass"])
            tanks += 1
    if speeds:
        scales["wheel_max_speed"] = min(speeds)
    if tanks:
        scales["fuel_mass"] = fuel
    if pdu is not None:
        scales["bus_voltage_full"] = pdu.bus_voltage_full_v
        for n, heater in enumerate(pdu.heaters):
            scales[f"heater{n}_low"] = float(heater.low_c or 0.0)
            scales[f"heater{n}_high"] = float(heater.high_c or 0.0)
    return scales


def resolve(rules: list[LimitRule], scales: Mapping[str, float]) -> list[Limit]:
    """Each rule's items with bounds: scaled where the vehicle declares the scale.

    A ``heater_setpoints`` item ending ``_<n>`` sits ``offset`` from heater n's band.
    """
    out: list[Limit] = []
    for rule in rules:
        if rule.scale == "heater_setpoints" and rule.offset is not None:
            for item in rule.items:
                n = re.search(r"_(\d+)$", item)
                low, high = (scales.get(f"heater{n[1] if n else 'x'}_{e}") for e in ("low", "high"))
                if low is None or high is None:
                    out.append(Limit(rule.packet, item, rule.default, "registry default"))
                    continue
                o = rule.offset
                bounds4 = (low + o[0], low + o[1], high + o[2], high + o[3])
                source = f"heater setpoints {low:g}..{high:g} C"
                out.append(Limit(rule.packet, item, bounds4, source))
            continue
        if rule.scale and rule.fraction and rule.scale in scales:
            value = scales[rule.scale]
            bounds = tuple(round(f * value, 3) for f in rule.fraction)
            source = f"{rule.scale} {value:g}"
        else:
            bounds, source = rule.default, "registry default"
        for item in rule.items:
            four = (bounds[0], bounds[1], bounds[2], bounds[3])
            out.append(Limit(rule.packet, item, four, source, rule.target))
    return out


def _num(value: float) -> str:
    """A bound as COSMOS reads it: integers bare, never an exponent."""
    return str(int(value)) if value.is_integer() else repr(value)


def limits_text(
    target: str, vehicle: str, scenario: Path, limits: list[Limit], defs: dict[str, DefItems]
) -> str:
    """Render one target's limits file; raises LimitsError on a missing packet or item."""
    for limit in limits:
        packet = defs.get(limit.packet)
        if packet is None or limit.item not in packet.items:
            raise LimitsError(
                f"{vehicle}: limit on {limit.packet} {limit.item}, absent from {target}'s defs"
            )
    lines = [
        "# GENERATED by codegen/emit_limits.py - do not edit: each run rewrites this.",
        f"# {vehicle}: registry/limits.toml with the scales of {scenario.as_posix()}.",
        "# Loads after the tlm defs; a `bounds:` comment names where the values came from.",
    ]
    current, source = None, None
    for limit in sorted(limits, key=lambda x: (x.packet, x.item)):
        if limit.packet != current:
            current, source = limit.packet, None
            lines += ["", f"SELECT_TELEMETRY {target} {limit.packet}"]
        if limit.source != source:
            source = limit.source
            lines.append(f"  # bounds: {source}")
        rl, yl, yh, rh = (_num(v) for v in limit.bounds)
        lines.append(f"  SELECT_ITEM {limit.item}")
        lines.append(f"    LIMITS DEFAULT 1 ENABLED {rl} {yl} {yh} {rh}")
    return "\n".join(lines) + "\n"


def actionpoint_colors(path: Path = REGISTRY) -> dict[str, dict[str, str]]:
    """The registry's ``[actionpoint]`` colours, per field; raises LimitsError."""
    table = tomllib.loads(path.read_text(encoding="utf-8")).get("actionpoint", {})
    out: dict[str, dict[str, str]] = {}
    for field, names in AP_FIELDS.items():
        colors = {str(k): str(v).upper() for k, v in dict(table.get(field, {})).items()}
        if sorted(colors) != sorted(names) or not set(colors.values()) <= set(COLORS):
            raise LimitsError(f"[actionpoint] {field} must colour {names} with {COLORS}")
        out[field] = colors
    return out


def actionpoint_text(target: str, rules: list[fp.Rule], colors: dict[str, dict[str, str]]) -> str:
    """LC_HK_TLM items AP<n>_<RULE>_STATE and _RESULT, unpacked from APRESULTS, coloured."""
    lines = [
        "",
        "# LC actionpoints of this vehicle's fault-protection rules.",
        f"SELECT_TELEMETRY {target} LC_HK_TLM",
    ]
    for rule in rules:
        offsets = dict(zip(AP_FIELDS, fp.ap_result_bits(rule.number), strict=True))
        for field, names in AP_FIELDS.items():
            item = f"AP{rule.number}_{rule.name.upper()}_{field.upper()}"
            lines.append(
                f'  ITEM {item} {offsets[field]} 2 UINT "LC actionpoint {rule.number}'
                f' ({rule.name}) {field}"'
            )
            lines += [
                f"    STATE {name} {value} {colors[field][name]}"
                for value, name in enumerate(names)
            ]
    return "\n".join(lines) + "\n"


def limits_file(plugin: Path, target: str) -> Path:
    """Where a target's generated limits live."""
    return plugin / "targets" / target / "cmd_tlm" / f"{target.lower()}_tlm_limits.txt"


def render_scenario(
    scenario: Path,
    plugin: Path = PLUGIN,
    registry: Path = REGISTRY,
    skip: frozenset[str] = frozenset(),
) -> dict[Path, str]:
    """Return {limits file: text} for every spacecraft of a scenario not in ``skip``."""
    doc = tomllib.loads(scenario.read_text(encoding="utf-8"))
    _colors, rules = load_registry(registry)
    pdus = sections(doc)
    shown = Path(scenario.name)
    out: dict[Path, str] = {}
    for craft in doc.get("spacecraft", []):
        vehicle = str(craft.get("name"))
        if vehicle in skip:
            continue
        target = sat_target(vehicle)
        defs_dir = plugin / "targets" / target / "cmd_tlm"
        if not defs_dir.is_dir():
            raise LimitsError(f"{vehicle}: no generated defs at {defs_dir}; run regen_defs.sh")
        limits = resolve(rules, scenario_scales(craft, pdus.get(vehicle)))
        flight = [lim for lim in limits if lim.target == "SAT"]
        text = limits_text(target, vehicle, shown, flight, read_tlm_packets(defs_dir))
        protection = fp.vehicle_rules(doc, vehicle)
        if protection:
            text += actionpoint_text(target, protection, actionpoint_colors(registry))
        out[limits_file(plugin, target)] = text
        truth = [lim for lim in limits if lim.target == "TRUTH"]
        truth_dir = plugin / "targets" / truth_target(target) / "cmd_tlm"
        if truth and truth_dir.is_dir():
            out[limits_file(plugin, truth_target(target))] = limits_text(
                truth_target(target), vehicle, shown, truth, read_tlm_packets(truth_dir)
            )
    return out


def main(argv: list[str] | None = None) -> int:
    """CLI entry: write the scenario's limits files beside its generated defs."""
    ap = argparse.ArgumentParser(prog="emit_limits", description=__doc__.splitlines()[0])
    ap.add_argument("--scenario", type=Path, required=True)
    ap.add_argument("--plugin", type=Path, default=PLUGIN)
    args = ap.parse_args(argv)
    try:
        files = render_scenario(args.scenario, plugin=args.plugin)
    except (LimitsError, FileNotFoundError) as exc:
        print(f"emit_limits: {exc}", file=sys.stderr)
        return 1
    for path, text in files.items():
        path.write_text(text, encoding="utf-8")
        print(f"wrote {path.relative_to(REPO) if path.is_relative_to(REPO) else path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
