"""Fault protection: LC watchpoints and actionpoints, and the SC RTSs they start.

``registry/fault_protection.toml`` holds the rules; a scenario's
``[fault_protection.<vehicle>]`` table turns them on for that vehicle and may override a
rule's ``threshold``, ``persistence`` or ``enabled``. ``codegen/emit_tables.py`` writes
the vehicle's tables into ``orrery_tables.h``; this module also builds LC table images
for ground loads.

    python -m sim.fault_protection show --scenario S --vehicle V
    python -m sim.fault_protection build --scenario S --vehicle V [--set RULE.KEY=VALUE]
"""

from __future__ import annotations

import argparse
import math
import struct
import sys
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from sim.fsw_tables import table_file

REPO = Path(__file__).resolve().parents[1]
REGISTRY = REPO / "registry" / "fault_protection.toml"
#: The scenario section that declares fault protection, one table per vehicle.
SECTION = "fault_protection"

#: FCS/MonTlm payload fields in wire order: name and type (u32 or f32).
MONITOR: tuple[tuple[str, str], ...] = (
    ("Frame", "u32"),
    ("FcsMode", "u32"),
    ("WheelCount", "u32"),
    ("MaxWheelSpeed", "f32"),
    ("AttErrorDeg", "f32"),
    ("RateErrorDps", "f32"),
    ("PointingEngaged", "u32"),
    ("PointingState", "u32"),
    ("ImuFrozenFrames", "u32"),
    ("OnboardAgeFrames", "u32"),
    ("CmdSilenceS", "f32"),
    ("BodyRateDps", "f32"),
    ("WheelMomentumNms", "f32"),
    ("UnloadArmed", "u32"),
)
#: cFE telemetry header bytes ahead of the monitor payload.
TLM_HEADER_BYTES = 16
FCS_MON_TLM_MID = 0x0800 + 229
FCS_CMD_MID = 0x1800 + 200
LC_CMD_MID = 0x1800 + 164
SC_CMD_MID = 0x1800 + 169
FCS_SAFE_FC = 4
FCS_DETUMBLE_FC = 5
FCS_UNLOAD_START_FC = 6
#: Sequence word of every RTS command: flags 01, count 0, as the ground dictionary builds.
CMD_SEQUENCE_WORD = 0x4000
LC_SET_LC_STATE_CC = 2
SC_NOOP_CC = 0
SC_ENABLE_RTS_CC = 7

# LC table geometry and codes (lc_interface_cfg.h, lc_tbldefs.h, lc_msgdefs.h).
LC_MAX_WATCHPOINTS = 176
LC_MAX_ACTIONPOINTS = 176
LC_MAX_RPN_EQU_SIZE = 20
LC_MAX_ACTION_TEXT = 32
LC_DATA_WATCH_UDWORD_LE = 10
LC_DATA_WATCH_FLOAT_LE = 12
LC_DATA_WATCH_NOT_USED = 0xFF
LC_OPER_NONE = 0xFF
LC_BITMASK_NONE = 0xFFFFFFFF
LC_RPN_AND = 0xFFF1
LC_RPN_OR = 0xFFF2
LC_RPN_EQUAL = 0xFFF5
LC_STATE_ACTIVE = 1
#: LC_HK_TLM byte offset of APResults: header, four counters and the 2-bit WPResults.
LC_HK_AP_RESULTS = 16 + 4 + LC_MAX_WATCHPOINTS // 4
LC_APSTATE_ACTIVE = 1
LC_APSTATE_DISABLED = 3
LC_APSTATE_NOT_USED = 0xFF
CFE_EVS_ERROR = 3
#: LC event id of rule n's failure is AP_EVENT_BASE + n.
AP_EVENT_BASE = 100
#: How many of each LC event an actionpoint sends before LC filters them.
AP_EVENT_LIMIT = 5
OPERATORS = {"<": 1, "<=": 2, "!=": 3, "==": 4, ">=": 5, ">": 6}
OPERATOR_MACROS = {
    "<": "LC_OPER_LT",
    "<=": "LC_OPER_LE",
    "!=": "LC_OPER_NE",
    "==": "LC_OPER_EQ",
    ">=": "LC_OPER_GE",
    ">": "LC_OPER_GT",
}
WDT_ENTRY = struct.Struct("<BBxxIIIIII")
ADT_ENTRY = struct.Struct(f"<BBBBHH{LC_MAX_RPN_EQU_SIZE}HHH{LC_MAX_ACTION_TEXT}s")

# SC RTS geometry: RTS 1 and 2 start at boot, 3 to 6 are the responses.
SC_NUMBER_OF_RTS = 6
SC_RTS_BUFF_BYTES = 150 * 2
RTS_BOOT = (1, 2)
RTS_RESPONSES = (3, 4, 5, 6)
#: FCS_CMD function code each response RTS sends.
RTS_COMMANDS = {3: FCS_SAFE_FC, 4: FCS_SAFE_FC, 5: FCS_DETUMBLE_FC, 6: FCS_UNLOAD_START_FC}
#: The word LC's event text names for each response.
RTS_ACTIONS = {3: "SAFE", 4: "SAFE", 5: "DETUMBLE", 6: "UNLOAD"}
#: The rule fcs re-arms when wheel unloading ends.
UNLOAD_RULE = "momentum_high"

WDT_NAME = "LC.LC_WDT"
ADT_NAME = "LC.LC_ADT"
#: The pointing mode SAFE selects when the vehicle declares onboard control.
SAFE_MODE_NAME = "sun_safe"


class FaultProtectionError(ValueError):
    """A rule, override or value the fault-protection tables cannot carry."""


@dataclass(frozen=True)
class Watch:
    """One LC watchpoint on a monitor field."""

    field: str
    op: str
    value: float
    threshold: bool = False
    scale: str = ""
    fraction: float = 0.0
    number: int = -1

    @property
    def ctype(self) -> str:
        """The monitor field's type, u32 or f32."""
        return dict(MONITOR)[self.field]


@dataclass(frozen=True)
class Rule:
    """One LC actionpoint: its watches, how they combine, and the RTS it starts."""

    name: str
    description: str
    combine: str
    persistence: int
    rts: int
    enabled: bool
    watches: tuple[Watch, ...]
    number: int = -1

    @property
    def event_text(self) -> str:
        """The text LC sends when the actionpoint fails."""
        return f"{self.name}: {RTS_ACTIONS[self.rts]}"[: LC_MAX_ACTION_TEXT - 1]

    def rpn(self) -> list[int]:
        """The actionpoint's reverse Polish equation over its watchpoint numbers."""
        joiner = LC_RPN_AND if self.combine == "all" else LC_RPN_OR
        terms = [self.watches[0].number]
        for watch in self.watches[1:]:
            terms += [watch.number, joiner]
        return [*terms, LC_RPN_EQUAL]


def _check_value(watch: Watch, where: str) -> Watch:
    if not math.isfinite(watch.value):
        raise FaultProtectionError(f"{where}: {watch.field} value {watch.value} is not finite")
    if watch.ctype == "u32" and (watch.value < 0 or watch.value != int(watch.value)):
        raise FaultProtectionError(f"{where}: {watch.field} holds whole numbers, not {watch.value}")
    if watch.ctype == "u32" and watch.value > 0xFFFFFFFF:
        raise FaultProtectionError(f"{where}: {watch.field} value {watch.value} exceeds 32 bits")
    return watch


def load_rules(path: Path = REGISTRY) -> list[Rule]:
    """Every registry rule in actionpoint order, numbered and checked."""
    doc = tomllib.loads(path.read_text(encoding="utf-8"))
    fields = dict(MONITOR)
    rules: list[Rule] = []
    wp = 0
    for ap, row in enumerate(doc.get("rule", [])):
        name = str(row["name"])
        watches = []
        for raw in row.get("watch", []):
            field = str(raw["field"])
            if field not in fields:
                raise FaultProtectionError(f"rule {name}: no monitor field {field!r}")
            op = str(raw["op"])
            if op not in OPERATORS:
                raise FaultProtectionError(
                    f"rule {name}: operator {op!r} is not one of {list(OPERATORS)}"
                )
            watch = Watch(
                field=field,
                op=op,
                value=float(raw["value"]),
                threshold=bool(raw.get("threshold", False)),
                scale=str(raw.get("scale", "")),
                fraction=float(raw.get("fraction", 0.0)),
                number=wp,
            )
            watches.append(_check_value(watch, f"rule {name}"))
            wp += 1
        if not watches:
            raise FaultProtectionError(f"rule {name}: no [[rule.watch]]")
        combine = str(row.get("combine", "any"))
        if combine not in ("all", "any"):
            raise FaultProtectionError(f"rule {name}: combine {combine!r} is not all or any")
        rts = int(row["rts"])
        if rts not in RTS_RESPONSES:
            raise FaultProtectionError(f"rule {name}: rts {rts} is not one of {RTS_RESPONSES}")
        rule = Rule(
            name=name,
            description=str(row.get("description", "")),
            combine=combine,
            persistence=int(row.get("persistence", 1)),
            rts=rts,
            enabled=bool(row.get("enabled", True)),
            watches=tuple(watches),
            number=ap,
        )
        _check_rule(rule)
        rules.append(rule)
    if len({r.name for r in rules}) != len(rules):
        raise FaultProtectionError(f"{path.name}: duplicate rule names")
    if wp > LC_MAX_WATCHPOINTS or len(rules) > LC_MAX_ACTIONPOINTS:
        raise FaultProtectionError(f"{path.name}: more rules than LC holds")
    return rules


def _check_rule(rule: Rule) -> None:
    if not 1 <= rule.persistence <= 0xFFFF:
        raise FaultProtectionError(
            f"rule {rule.name}: persistence {rule.persistence} is not 1..65535 frames"
        )
    if len(rule.rpn()) > LC_MAX_RPN_EQU_SIZE:
        raise FaultProtectionError(f"rule {rule.name}: too many watches for one LC equation")


def _vehicle_doc(doc: Mapping[str, Any], vehicle: str) -> Mapping[str, Any]:
    craft = next(
        (s for s in doc.get("spacecraft", []) if isinstance(s, dict) and s.get("name") == vehicle),
        None,
    )
    if craft is None:
        raise FaultProtectionError(f"the scenario has no spacecraft {vehicle!r}")
    return craft


def declared(doc: Mapping[str, Any], vehicle: str) -> bool:
    """Whether the scenario declares fault protection for ``vehicle``."""
    section = doc.get(SECTION, {})
    return isinstance(section, dict) and isinstance(section.get(vehicle), dict)


def _wheel_sets(craft: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [
        effector
        for effector in craft.get("effectors", [])
        if isinstance(effector, dict) and effector.get("type") == "reactionWheels"
    ]


def _slowest_wheel(craft: Mapping[str, Any]) -> float | None:
    speeds = [
        float(wheel["max_speed"])
        for effector in _wheel_sets(craft)
        for wheel in effector.get("wheels", [])
        if isinstance(wheel, dict) and "max_speed" in wheel
    ]
    return min(speeds) if speeds else None


def wheel_capacity_nms(craft: Mapping[str, Any]) -> float | None:
    """One wheel's momentum at its rated speed, Js x the slowest max_speed [N m s]."""
    wheels = _wheel_sets(craft)
    if not wheels:
        return None
    # bskforge's defaults: Js 0.01 kg m^2, max_speed 5500 rad/s.
    inertia = min(float(effector.get("inertia", 0.01)) for effector in wheels)
    speeds = [
        float(wheel.get("max_speed", 5500.0))
        for effector in wheels
        for wheel in effector.get("wheels", [])
        if isinstance(wheel, dict)
    ]
    return inertia * min(speeds) if speeds else None


def resolve(
    rules: Sequence[Rule],
    overrides: Mapping[str, Any],
    wheel_max_speed: float | None,
    wheel_capacity: float | None = None,
) -> list[Rule]:
    """Apply scenario scales and per-rule overrides; refuse unknown rules and keys."""
    known = {r.name: r for r in rules}
    for name, change in overrides.items():
        if name not in known:
            raise FaultProtectionError(
                f"no fault-protection rule {name!r}; rules are {list(known)}"
            )
        if not isinstance(change, dict):
            raise FaultProtectionError(
                f"{name}: an override is a table of threshold/persistence/enabled"
            )
        extra = set(change) - {"threshold", "persistence", "enabled"}
        if extra:
            raise FaultProtectionError(f"{name}: unknown override keys {sorted(extra)}")
    out = []
    for rule in rules:
        watches = []
        for watch in rule.watches:
            if watch.scale == "wheel_max_speed" and wheel_max_speed is not None:
                watch = replace(watch, value=round(watch.fraction * wheel_max_speed, 1))
            if watch.scale == "wheel_capacity" and wheel_capacity is not None:
                watch = replace(watch, value=round(watch.fraction * wheel_capacity, 4))
            watches.append(watch)
        change = overrides.get(rule.name, {})
        if "threshold" in change:
            value = float(change["threshold"])
            watches = [replace(w, value=value) if w.threshold else w for w in watches]
        rule = replace(
            rule,
            watches=tuple(_check_value(w, f"rule {rule.name}") for w in watches),
            persistence=int(change.get("persistence", rule.persistence)),
            enabled=bool(change.get("enabled", rule.enabled)),
        )
        _check_rule(rule)
        out.append(rule)
    return out


def vehicle_rules(doc: Mapping[str, Any], vehicle: str) -> list[Rule] | None:
    """The resolved rules of ``vehicle``, or None when its scenario declares none."""
    craft = _vehicle_doc(doc, vehicle)
    if not declared(doc, vehicle):
        return None
    return resolve(
        load_rules(), doc[SECTION][vehicle], _slowest_wheel(craft), wheel_capacity_nms(craft)
    )


def scenario_rules(scenario: Path, vehicle: str) -> list[Rule] | None:
    """``vehicle_rules`` for a scenario file."""
    return vehicle_rules(tomllib.loads(scenario.read_text(encoding="utf-8")), vehicle)


def safe_mode_id(config: Any, vehicle: str) -> int:  # noqa: ANN401 - bskforge ScenarioConfig
    """The id of the mode SAFE selects (``sun_safe`` with onboard control), or 0 for none."""
    craft = next((sc for sc in config.spacecraft if sc.name == vehicle), None)
    if craft is None or craft.fsw is None or craft.fsw.control is None:
        return 0
    for number, mode in enumerate(craft.fsw.modes, start=1):
        if mode.name == SAFE_MODE_NAME:
            return number
    return 0


def unload_ap(rules: Sequence[Rule] | None) -> int | None:
    """The actionpoint fcs re-arms when wheel unloading ends, or None without one."""
    rule = next((r for r in rules or () if r.name == UNLOAD_RULE), None)
    return rule.number if rule is not None and rule.enabled else None


def ap_result_bits(number: int) -> tuple[int, int]:
    """Bit offsets in LC_HK_TLM of actionpoint ``number``'s 2-bit state and result."""
    byte = LC_HK_AP_RESULTS + number // 2
    nibble = 0 if number % 2 else 4  # an odd actionpoint holds the high nibble
    return 8 * byte + nibble, 8 * byte + nibble + 2


def monitor_offset(field: str) -> int:
    """Byte offset of a monitor field from the start of FCS_MON_TLM."""
    names = [name for name, _ in MONITOR]
    return TLM_HEADER_BYTES + 4 * names.index(field)


def wdt_image(rules: Sequence[Rule]) -> bytes:
    """The LC watchpoint table for ``rules``: every entry, unused ones marked so."""
    rows = {w.number: w for rule in rules for w in rule.watches}
    data = bytearray()
    for number in range(LC_MAX_WATCHPOINTS):
        watch = rows.get(number)
        if watch is None:
            data += WDT_ENTRY.pack(
                LC_DATA_WATCH_NOT_USED, LC_OPER_NONE, 0, 0, LC_BITMASK_NONE, 0, 0, 0
            )
            continue
        if watch.ctype == "f32":
            kind, raw = (
                LC_DATA_WATCH_FLOAT_LE,
                struct.unpack("<I", struct.pack("<f", watch.value))[0],
            )
        else:
            kind, raw = LC_DATA_WATCH_UDWORD_LE, int(watch.value)
        data += WDT_ENTRY.pack(
            kind,
            OPERATORS[watch.op],
            FCS_MON_TLM_MID,
            monitor_offset(watch.field),
            LC_BITMASK_NONE,
            raw,
            0,
            0,
        )
    return bytes(data)


def adt_image(rules: Sequence[Rule]) -> bytes:
    """The LC actionpoint table for ``rules``: every entry, unused ones marked so."""
    rows = {r.number: r for r in rules}
    data = bytearray()
    for number in range(LC_MAX_ACTIONPOINTS):
        rule = rows.get(number)
        if rule is None:
            data += ADT_ENTRY.pack(
                LC_APSTATE_NOT_USED, 0, 0, 0, 0, 0, *([0] * LC_MAX_RPN_EQU_SIZE), 0, 0, b""
            )
            continue
        rpn = rule.rpn() + [0] * (LC_MAX_RPN_EQU_SIZE - len(rule.rpn()))
        data += ADT_ENTRY.pack(
            LC_APSTATE_ACTIVE if rule.enabled else LC_APSTATE_DISABLED,
            AP_EVENT_LIMIT,
            AP_EVENT_LIMIT,
            AP_EVENT_LIMIT,
            rule.rts,
            rule.persistence,
            *rpn,
            CFE_EVS_ERROR,
            AP_EVENT_BASE + rule.number,
            rule.event_text.encode(),
        )
    return bytes(data)


def command(mid: int, fc: int, payload: bytes = b"") -> bytes:
    """A cFE command image with its checksum, byte-equal to ``sim.ats_compose.build_command``."""
    head = bytearray(struct.pack(">HHHBB", mid, CMD_SEQUENCE_WORD, 8 + len(payload) - 7, fc, 0))
    image = head + payload
    fold = 0xFF
    for byte in image:
        fold ^= byte
    image[7] = fold
    return bytes(image)


def rts_image(commands: Sequence[bytes]) -> bytes:
    """An RTS buffer: per command a zero wakeup count, the image and word padding."""
    body = bytearray()
    for image in commands:
        body += struct.pack("<I", 0) + image + b"\0" * (-len(image) % 4)
    if len(body) > SC_RTS_BUFF_BYTES:
        raise FaultProtectionError(f"RTS of {len(body)} B exceeds the {SC_RTS_BUFF_BYTES} B buffer")
    return bytes(body)


def rts_images(protected: bool = True) -> dict[int, bytes]:
    """The six RTSs: boot RTSs 1 and 2, then the responses 3 to 6, one FCS_CMD each.

    SC starts a boot RTS on every vehicle. With fault protection it enables the responses
    and activates LC; without, it is one SC no-op, so the start succeeds and leaves no trace.
    """
    if protected:
        boot = [
            command(SC_CMD_MID, SC_ENABLE_RTS_CC, struct.pack("<HH", n, 0)) for n in RTS_RESPONSES
        ]
        boot.append(command(LC_CMD_MID, LC_SET_LC_STATE_CC, struct.pack("<HH", LC_STATE_ACTIVE, 0)))
    else:
        boot = [command(SC_CMD_MID, SC_NOOP_CC)]
    responses = {n: rts_image([command(FCS_CMD_MID, fc)]) for n, fc in RTS_COMMANDS.items()}
    return {1: rts_image(boot), 2: rts_image(boot), **responses}


def parse_sets(sets: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Read ``RULE.KEY=VALUE`` overrides into the scenario table's shape."""
    overrides: dict[str, dict[str, Any]] = {}
    for item in sets:
        key, _, value = item.partition("=")
        rule, _, name = key.partition(".")
        if not value or not name:
            raise FaultProtectionError(f"--set {item!r}: need RULE.KEY=VALUE")
        try:
            parsed: Any = value.lower() == "true" if name == "enabled" else float(value)
        except ValueError:
            raise FaultProtectionError(f"--set {item!r}: {value!r} is not a number") from None
        overrides.setdefault(rule, {})[name] = parsed
    return overrides


def describe(rules: Sequence[Rule]) -> str:
    """One line per rule: actionpoint, state, watches, persistence and RTS."""
    lines = []
    for rule in rules:
        watches = f" {rule.combine} ".join(
            f"WP{w.number} {w.field} {w.op} {w.value:g}" for w in rule.watches
        )
        state = "active" if rule.enabled else "disabled"
        lines.append(
            f"AP{rule.number} {rule.name} ({state}): {watches} "
            f"for {rule.persistence} frame(s) -> RTS {rule.rts}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Show a vehicle's rules or build LC table images from them."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="verb", required=True)
    for verb in ("show", "build"):
        cmd = sub.add_parser(verb)
        cmd.add_argument("--scenario", type=Path, required=True)
        cmd.add_argument("--vehicle", required=True)
        cmd.add_argument("--set", action="append", default=[], metavar="RULE.KEY=VALUE")
        if verb == "build":
            cmd.add_argument("--out", type=Path, default=Path("."))
    args = ap.parse_args(argv)
    try:
        doc = tomllib.loads(args.scenario.read_text(encoding="utf-8"))
        craft = _vehicle_doc(doc, args.vehicle)
        if not declared(doc, args.vehicle):
            print(f"{args.scenario.name} declares no [{SECTION}.{args.vehicle}]", file=sys.stderr)
            return 1
        overrides = {k: dict(v) for k, v in doc[SECTION][args.vehicle].items()}
        for rule, change in parse_sets(args.set).items():
            overrides.setdefault(rule, {}).update(change)
        rules = resolve(load_rules(), overrides, _slowest_wheel(craft), wheel_capacity_nms(craft))
    except FaultProtectionError as exc:
        print(f"fault_protection: {exc}", file=sys.stderr)
        return 1
    print(describe(rules))
    if args.verb == "build":
        args.out.mkdir(parents=True, exist_ok=True)
        for name, data, file in (
            (WDT_NAME, wdt_image(rules), "lc_def_wdt.tbl"),
            (ADT_NAME, adt_image(rules), "lc_def_adt.tbl"),
        ):
            path = args.out / file
            path.write_bytes(table_file(name, data, f"{args.vehicle} fault protection"))
            print(f"wrote {path} ({name})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
