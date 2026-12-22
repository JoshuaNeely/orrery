"""The imaging payload: the scenario's ``[payload.<vehicle>]`` instrument, storage and targets.

A vehicle with this section flies a bskforge ``[spacecraft.data]`` section: one
``payload`` instrument writing into storage with one partition per target. It runs
the ``payload`` app.
The instrument draws power through the PDU switch of kind ``payload``. Each target names
the pointing mode (``[[spacecraft.fsw.modes]]``) that points the boresight at it; those
become the default PAYLOAD.Targets table.

    [payload.chief]
    rate_bps = 8000.0            # instrument data rate while collecting
    capacity_bits = 2.0e6        # storage, shared by the partitions
    max_error_deg = 2.0          # collection runs only within this attitude error
    max_collect_s = 60.0
    [[payload.chief.target]]
    name = "delta"
    mode = "point_delta"
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

#: The scenario section that declares a payload, one table per vehicle.
SECTION = "payload"
#: The instrument's name in the vehicle's bskforge data section.
INSTRUMENT = "payload"
#: Partitions the wire carries (``BSK_LINK_MAX_PARTITIONS``), so targets per vehicle.
MAX_TARGETS = 8


class PayloadError(ValueError):
    """A ``[payload.<vehicle>]`` section that does not parse or does not fit its vehicle."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Target(_Strict):
    """One ground target: ``[[payload.<vehicle>.target]]``."""

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,15}$")
    mode: str


class Payload(_Strict):
    """One vehicle's instrument, storage and targets."""

    rate_bps: float = Field(8000.0, gt=0.0)
    capacity_bits: float = Field(2.0e6, gt=0.0)
    max_error_deg: float = Field(2.0, gt=0.0, le=180.0)
    max_collect_s: float = Field(60.0, gt=0.0, le=3600.0)
    target: list[Target] = Field(min_length=1, max_length=MAX_TARGETS)

    @model_validator(mode="after")
    def _unique(self) -> Payload:
        names = [t.name for t in self.target]
        if len(set(names)) != len(names):
            raise ValueError(f"target names repeat: {names}")
        return self

    def index(self, name: str) -> int:
        """The 0-based partition of a target."""
        return next(i for i, t in enumerate(self.target) if t.name == name)

    def data_section(self) -> dict[str, Any]:
        """The bskforge ``[spacecraft.data]`` table: the instrument starts off."""
        return {
            "capacity_bits": self.capacity_bits,
            "partitions": [t.name for t in self.target],
            "instrument": [
                {
                    "name": INSTRUMENT,
                    "data_name": self.target[0].name,
                    "rate_bps": self.rate_bps,
                    "on": False,
                }
            ],
        }


def _modes(doc: Mapping[str, Any], vehicle: str) -> list[str]:
    craft = next(
        (
            s
            for s in doc.get("spacecraft", [])
            if isinstance(s, Mapping) and s.get("name") == vehicle
        ),
        {},
    )
    fsw = craft.get("fsw", {}) if isinstance(craft, Mapping) else {}
    return [str(m.get("name")) for m in fsw.get("modes", []) if isinstance(m, Mapping)]


def sections(doc: Mapping[str, Any]) -> dict[str, Payload]:
    """Every vehicle's payload from a scenario document; raises PayloadError."""
    raw = doc.get(SECTION, {})
    if not isinstance(raw, Mapping):
        raise PayloadError("[payload] holds one table per spacecraft: [payload.<vehicle>]")
    vehicles = {str(s.get("name")) for s in doc.get("spacecraft", []) if isinstance(s, Mapping)}
    out: dict[str, Payload] = {}
    for vehicle, table in raw.items():
        if vehicle not in vehicles:
            raise PayloadError(
                f"[payload.{vehicle}] names no spacecraft; this scenario has "
                f"{', '.join(sorted(vehicles))}"
            )
        try:
            payload = Payload.model_validate(table)
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(p) for p in first.get("loc", ()))
            raise PayloadError(f"[payload.{vehicle}] {where}: {first['msg']}") from None
        modes = _modes(doc, str(vehicle))
        for target in payload.target:
            if target.mode not in modes:
                raise PayloadError(
                    f"[payload.{vehicle}] target {target.name!r} names mode {target.mode!r}; "
                    f"the vehicle's modes are {', '.join(modes) or 'none'}"
                )
        out[str(vehicle)] = payload
    return out


def vehicle_payload(doc: Mapping[str, Any], vehicle: str) -> Payload | None:
    """One vehicle's payload from a scenario document, or None without one."""
    return sections(doc).get(vehicle)


def load(path: str | Path) -> dict[str, Payload]:
    """Every vehicle's payload from a scenario file; raises PayloadError."""
    return sections(tomllib.loads(Path(path).read_text(encoding="utf-8")))


def mode_ids(doc: Mapping[str, Any], vehicle: str, payload: Payload) -> list[int]:
    """Each target's pointing mode id, 1-based in the vehicle's mode order."""
    modes = _modes(doc, vehicle)
    return [modes.index(t.mode) + 1 for t in payload.target]
