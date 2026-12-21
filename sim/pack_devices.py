"""A mission pack's devices in the world: their names, and the trace of their bus traffic.

Control passes each pack spacecraft's device names, in mapping order, through ``ENV``. The
flight image sends the step's device transactions as ``DEVTRACE``; ``DeviceTrace`` writes
them to ``devices.jsonl`` in the flight record:

    {"format": "orrery-device-trace", "version": 1, "spacecraft": {"chief": ["gyro"]}}
    {"t": 3.0, "vehicle": "chief", "step": 3, "device": "gyro", "kind": "i2c",
     "faulted": false, "address": 104, "write": "10", "read": "00120034ff9c"}

``kind`` is ``serial_in`` (driver to device), ``serial_out``, ``i2c``, ``i2c_nak``,
``can_in`` or ``can_out``; serial and CAN records carry ``data``, CAN records ``id``.
``faulted`` marks traffic a fault dropped or altered. A line with ``dropped`` counts records
the flight image could not hold.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

from sim.contract import TraceRecord, unpack_device_trace

#: Each pack spacecraft's device names, as JSON: ``{"chief": ["gyro", "wheels"]}``.
ENV = "ORRERY_PACK_DEVICES"
#: The trace's name in a run's directory and in its flight record.
TRACE_FILE = "devices.jsonl"
FORMAT = "orrery-device-trace"
VERSION = 1


class PackDeviceError(ValueError):
    """``ORRERY_PACK_DEVICES`` that does not parse."""


def declared(environ: Mapping[str, str] | None = None) -> dict[str, list[str]]:
    """Return each pack spacecraft's device names from the environment."""
    raw = (os.environ if environ is None else environ).get(ENV, "")
    if not raw:
        return {}
    try:
        found = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PackDeviceError(f"{ENV} is not JSON: {exc}") from exc
    if not isinstance(found, dict) or not all(
        isinstance(names, list) and all(isinstance(n, str) for n in names)
        for names in found.values()
    ):
        raise PackDeviceError(f"{ENV} maps each spacecraft to a list of device names")
    return {str(vehicle): list(names) for vehicle, names in found.items()}


def _record(record: TraceRecord, names: list[str]) -> dict[str, object]:
    """One transaction as a trace line's fields."""
    device = names[record.device] if record.device < len(names) else f"#{record.device}"
    out: dict[str, object] = {
        "step": record.step,
        "device": device,
        "kind": record.kind,
        "faulted": record.faulted,
    }
    if record.kind in ("i2c", "i2c_nak"):
        written = record.ident >> 16
        out["address"] = record.ident & 0x3FF
        out["write"] = record.data[:written].hex()
        if record.kind == "i2c":
            out["read"] = record.data[written:].hex()
    else:
        if record.kind.startswith("can"):
            out["id"] = record.ident
        out["data"] = record.data.hex()
    return out


class DeviceTrace:
    """Appends each spacecraft's ``DEVTRACE`` frames to one JSON-lines file."""

    def __init__(self, path: Path, devices: Mapping[str, list[str]]) -> None:
        """Write the header naming every spacecraft's devices."""
        self.path = path
        self.devices = {vehicle: list(names) for vehicle, names in devices.items()}
        self.records = 0
        self.dropped = 0
        self.malformed = 0
        header = {"format": FORMAT, "version": VERSION, "spacecraft": self.devices}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(header) + "\n", encoding="utf-8")

    def write(self, vehicle: str, sim_time_s: float, body: bytes) -> None:
        """Append one ``DEVTRACE`` frame; a malformed one is counted and skipped."""
        try:
            step, dropped, records = unpack_device_trace(body)
        except ValueError:
            self.malformed += 1
            return
        names = self.devices.get(vehicle, [])
        lines = [
            {"t": sim_time_s, "vehicle": vehicle, **_record(record, names)} for record in records
        ]
        if dropped:
            lines.append({"t": sim_time_s, "vehicle": vehicle, "step": step, "dropped": dropped})
        self.records += len(records)
        self.dropped += dropped
        with self.path.open("a", encoding="utf-8") as handle:
            for line in lines:
                handle.write(json.dumps(line, separators=(",", ":")) + "\n")
