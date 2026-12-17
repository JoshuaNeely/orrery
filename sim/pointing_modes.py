"""Pointing modes of one spacecraft as the flight software numbers them.

A scenario's ``[[spacecraft.fsw.modes]]`` become mode ids 1..N in declaration order. Each
mode's runtime parameters (bskforge ``runtime_parameters``) fill the ``Params`` slots of a
``FCS_SET_POINTING`` command in order: a 3-vector takes three slots, a number or a vehicle
one. A vehicle is sent as its 1-based position among the scenario's ``[[spacecraft]]``.
The same catalogue feeds the firmware (``codegen/emit_tables``), the world, the COSMOS
mode states and procedures, and ``[[events]]`` pointing actions.
"""

from __future__ import annotations

import math
import struct
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

#: ``Params`` slots in ``FCS_SET_POINTING`` and ``BSK_LINK/PointingCommand``.
SLOTS = 6
#: Mode name length the firmware's catalogue holds, terminator included.
NAME_BYTES = 32
#: ``FCS/SetPointingPayload``: ModeId, ParamCount, 6 pad bytes, 6 little-endian doubles.
SET_POINTING_LAYOUT = struct.Struct("<BB6x6d")

#: Accepted range per parameter component, as FCS checks it.
BOUNDS: dict[str, tuple[float, float]] = {
    "sigma_R0N": (-1.0, 1.0),
    "lat": (-90.0, 90.0),
    "lon": (-360.0, 360.0),
    "alt": (-1.0e4, 1.0e8),
    "target_position_N": (-1.0e12, 1.0e12),
}


class PointingError(ValueError):
    """A mode or parameter the catalogue does not hold, or a value out of range."""


@dataclass(frozen=True)
class Slot:
    """One ``Params`` slot: which parameter component it carries and its accepted range."""

    param: str
    index: int  # component of a 3-vector, else 0
    low: float
    high: float
    whole: bool  # a vehicle number: an integer


@dataclass(frozen=True)
class PointingMode:
    """One mode: its id, name, guidance type and parameter layout."""

    id: int
    name: str
    guidance: str
    params: tuple[tuple[str, str], ...]  # (name, kind) in slot order
    slots: tuple[Slot, ...]

    def pack(self, values: Mapping[str, Any], vehicles: Sequence[str]) -> list[float]:
        """Return the slot values for ``values``, which must name every parameter."""
        missing = [name for name, _ in self.params if name not in values]
        unknown = sorted(set(values) - {name for name, _ in self.params})
        if unknown:
            raise PointingError(
                f"mode {self.name!r} has no parameter {unknown[0]!r}; "
                f"parameters: {[name for name, _ in self.params] or 'none'}"
            )
        if values and missing:
            raise PointingError(f"mode {self.name!r} needs every parameter; missing {missing}")
        out: list[float] = []
        for name, kind in self.params if values else ():
            value = values[name]
            if kind == "vehicle":
                if value not in vehicles:
                    raise PointingError(f"{name}: {value!r} is not a spacecraft of this scenario")
                out.append(float(vehicles.index(value) + 1))
            elif kind == "vec3":
                if not isinstance(value, Sequence) or len(value) != 3:
                    raise PointingError(f"{name}: needs 3 numbers, got {value!r}")
                out += [float(v) for v in value]
            else:
                out.append(float(value))
        for slot, number in zip(self.slots, out, strict=False):
            if not math.isfinite(number) or not slot.low <= number <= slot.high:
                raise PointingError(
                    f"{slot.param}: {number:g} outside [{slot.low:g}, {slot.high:g}]"
                )
        return out

    def unpack(self, slots: Sequence[float], count: int, vehicles: Sequence[str]) -> dict[str, Any]:
        """Return the parameters ``count`` slots carry; zero slots set none."""
        if count == 0:
            return {}
        if count != len(self.slots):
            raise PointingError(
                f"mode {self.name!r} takes {len(self.slots)} parameter values, got {count}"
            )
        out: dict[str, Any] = {}
        cursor = 0
        for name, kind in self.params:
            if kind == "vec3":
                out[name] = [float(v) for v in slots[cursor : cursor + 3]]
                cursor += 3
                continue
            value = float(slots[cursor])
            cursor += 1
            if kind == "vehicle":
                index = int(value)
                if index != value or not 1 <= index <= len(vehicles):
                    raise PointingError(f"{name}: {value:g} is not a spacecraft number")
                out[name] = vehicles[index - 1]
            else:
                out[name] = value
        return out


def _slots(params: Mapping[str, str], vehicles: int) -> tuple[Slot, ...]:
    out: list[Slot] = []
    for name, kind in params.items():
        if kind == "vehicle":
            out.append(Slot(name, 0, 1.0, float(vehicles), True))
            continue
        low, high = BOUNDS[name]
        for index in range(3 if kind == "vec3" else 1):
            out.append(Slot(name, index, low, high, False))
    return tuple(out)


def catalogue(config: Any, vehicle: str) -> list[PointingMode]:  # noqa: ANN401 - bskforge ScenarioConfig
    """Return ``vehicle``'s modes in id order; empty when it declares none."""
    # Imported here so the no-scenario table header builds against any bskforge release.
    from bskforge.schema.fsw import runtime_parameters

    craft = next((sc for sc in config.spacecraft if sc.name == vehicle), None)
    if craft is None:
        raise PointingError(f"the scenario has no spacecraft {vehicle!r}")
    if craft.fsw is None:
        return []
    count = len(config.spacecraft)
    modes = []
    for number, mode in enumerate(craft.fsw.modes, start=1):
        params = runtime_parameters(mode.guidance)
        slots = _slots(params, count)
        if len(slots) > SLOTS:
            raise PointingError(f"mode {mode.name!r} needs {len(slots)} slots; {SLOTS} exist")
        if len(mode.name) >= NAME_BYTES:
            raise PointingError(f"mode name {mode.name!r} is longer than {NAME_BYTES - 1}")
        modes.append(
            PointingMode(number, mode.name, mode.guidance.type, tuple(params.items()), slots)
        )
    return modes


def default_mode_id(config: Any, vehicle: str) -> int:  # noqa: ANN401 - bskforge ScenarioConfig
    """Return the id of ``vehicle``'s default mode, or 0 when it declares none."""
    craft = next(sc for sc in config.spacecraft if sc.name == vehicle)
    if craft.fsw is None or craft.fsw.default_mode is None:
        return 0
    return next(m.id for m in catalogue(config, vehicle) if m.name == craft.fsw.default_mode)


def by_name(modes: Sequence[PointingMode], name: str) -> PointingMode:
    """Return the mode called ``name``."""
    for mode in modes:
        if mode.name == name:
            return mode
    raise PointingError(f"no mode {name!r}; modes: {[m.name for m in modes] or 'none'}")


def by_id(modes: Sequence[PointingMode], number: int) -> PointingMode:
    """Return the mode with id ``number``."""
    if not 1 <= number <= len(modes):
        raise PointingError(f"no mode id {number}; ids are 1..{len(modes)}")
    return modes[number - 1]


def set_pointing_payload(mode_id: int, values: Sequence[float] = ()) -> bytes:
    """Pack the ``FCS_SET_POINTING`` payload for ``mode_id`` and its slot values."""
    if len(values) > SLOTS:
        raise PointingError(f"SET_POINTING carries at most {SLOTS} values, got {len(values)}")
    padded = [float(v) for v in values] + [0.0] * (SLOTS - len(values))
    return SET_POINTING_LAYOUT.pack(mode_id, len(values), *padded)
