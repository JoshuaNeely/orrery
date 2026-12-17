"""COSMOS packets for a vehicle's ``[[telemetry.<vehicle>]]`` sets.

Every set travels as ``BSK_LINK_MODULE_TELEMETRY_TLM``; the set id tells them apart. For a
vehicle with sets, the generic packet in its defs is replaced by one packet per set,
``MODULE_<SET>``, identified by MsgId and ``SET_ID`` and naming each value with its unit and
limits. A vehicle without sets keeps the generic packet.
"""

from __future__ import annotations

from collections.abc import Sequence

from sim.module_telemetry import MAX_VALUES, Item, TelemetrySet

#: The generic packet every set travels in.
GENERIC = "BSK_LINK_MODULE_TELEMETRY_TLM"
#: Bits per carried value (float64).
VALUE_BITS = 64


class ModuleTlmError(ValueError):
    """The reference defs lack the generic packet a set needs."""


def packet_name(tset: TelemetrySet) -> str:
    """The COSMOS packet of a set."""
    return f"MODULE_{tset.name.upper()}"


def _split(defs: str, target: str) -> tuple[list[str], list[str]]:
    """Return (defs without the generic packet, the generic packet's lines)."""
    lines = defs.splitlines()
    head = f"TELEMETRY {target} {GENERIC} "
    start = next((i for i, line in enumerate(lines) if line.startswith(head)), None)
    if start is None:
        raise ModuleTlmError(f"no {GENERIC} packet for {target} in the reference defs")
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].startswith("TELEMETRY ")),
        len(lines),
    )
    return lines[:start] + lines[end:], lines[start:end]


def _header(generic: list[str], set_id: int) -> list[str]:
    """The generic packet's items before the values, with ``SET_ID`` as an id item."""
    out: list[str] = []
    for line in generic[1:]:
        words = line.split()
        if words[:2] == ["APPEND_ITEM", "VALUES_0"]:
            return out
        if words[:2] == ["APPEND_ITEM", "SET_ID"]:
            name, bits, kind = words[1:4]
            line = (
                f'  APPEND_ID_ITEM {name} {bits} {kind} {set_id} "telemetry set id" LITTLE_ENDIAN'
            )
        out.append(line)
    raise ModuleTlmError(f"{GENERIC} has no VALUES_0 item")


def _quote(text: str) -> str:
    return '"' + text.replace('"', "'") + '"'


def set_packet(
    target: str, generic: list[str], set_id: int, tset: TelemetrySet, items: Sequence[Item]
) -> list[str]:
    """The lines of one set's packet."""
    source = f"{tset.module}.{tset.message}"
    lines = [
        f"TELEMETRY {target} {packet_name(tset)} BIG_ENDIAN {_quote(f'{source} ({tset.name})')}"
    ]
    lines += _header(generic, set_id)
    for item in items:
        lines.append(
            f"  APPEND_ITEM {item.cosmos} {VALUE_BITS} FLOAT {_quote(f'{source} {item.name}')} "
            "LITTLE_ENDIAN"
        )
        unit = tset.units.get(item.field)
        if unit:
            lines.append(f"    UNITS {_quote(unit)} {_quote(unit)}")
        bounds = tset.limits.get(item.field)
        if bounds is not None:
            lines.append("    LIMITS DEFAULT 1 ENABLED " + " ".join(f"{b:.10g}" for b in bounds))
    spare = MAX_VALUES - len(items)
    if spare:
        lines.append(
            f'  APPEND_ITEM UNFILLED {spare * VALUE_BITS} BLOCK "value slots the set leaves empty"'
        )
    return lines


def apply(defs: str, target: str, layouts: Sequence[tuple[TelemetrySet, list[Item]]]) -> str:
    """Return a vehicle's telemetry defs with its sets in place of the generic packet."""
    if not layouts:
        return defs
    rest, generic = _split(defs, target)
    packets: list[str] = []
    for set_id, (tset, items) in enumerate(layouts, start=1):
        packets += ["", *set_packet(target, generic, set_id, tset, items)]
    return "\n".join(rest + packets) + "\n"
