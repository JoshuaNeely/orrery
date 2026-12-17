"""The onboard recorder: the scenario's ``[recorder.<vehicle>]`` and the DS tables it makes.

A vehicle with this section runs NASA DS, FM and HK. DS writes the packets each file names
into ``/cf/rec/<name>NNNNNNNN.rec`` and moves a file to ``/cf/down/`` when it reaches
``max_bytes`` or ``max_age_s``; the ground plays ``/cf/down/`` back over CFDP after a pass
(``sim/playback.py`` decodes what arrives).

    [recorder.chief]
    [[recorder.chief.file]]
    name = "hk"                          # DS basename
    packets = ["OBC_SUMMARY_TLM", "EPS_HK_TLM"]
    every = 1                            # record one packet in every ``every``
    max_bytes = 16384
    max_age_s = 300
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

#: The scenario section that declares a recorder, one table per vehicle.
SECTION = "recorder"
#: DS destination files (``DS/DEST_FILE_CNT``) and filters per packet.
MAX_FILES = 16
FILTERS_PER_PACKET = 4
#: DS packet filter entries (``DS/PACKETS_IN_FILTER_TABLE``).
MAX_PACKETS = 256
#: Where DS writes open files and where it moves closed ones.
RECORD_DIR = "/cf/rec/"
DOWN_DIR = "/cf/down/"
EXTENSION = ".rec"


class RecorderError(ValueError):
    """A ``[recorder.<vehicle>]`` section that does not parse or names unknown packets."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RecordFile(_Strict):
    """One DS destination file: ``[[recorder.<vehicle>.file]]``."""

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,15}$")
    packets: list[str] = Field(min_length=1)
    every: int = Field(1, ge=1, le=65535)
    max_bytes: int = Field(16384, ge=1024, le=1 << 30)
    max_age_s: int = Field(600, ge=1, le=86400)


class Recorder(_Strict):
    """One vehicle's recorder: the files DS writes."""

    file: list[RecordFile] = Field(min_length=1, max_length=MAX_FILES)


def sections(doc: Mapping[str, Any]) -> dict[str, Recorder]:
    """Every vehicle's recorder from a scenario document; raises RecorderError."""
    raw = doc.get(SECTION, {})
    if not isinstance(raw, Mapping):
        raise RecorderError("[recorder] holds one table per spacecraft: [recorder.<vehicle>]")
    vehicles = {str(s.get("name")) for s in doc.get("spacecraft", []) if isinstance(s, Mapping)}
    out: dict[str, Recorder] = {}
    for vehicle, table in raw.items():
        if vehicle not in vehicles:
            raise RecorderError(
                f"[recorder.{vehicle}] names no spacecraft; this scenario has "
                f"{', '.join(sorted(vehicles))}"
            )
        try:
            recorder = Recorder.model_validate(table)
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(p) for p in first.get("loc", ()))
            raise RecorderError(f"[recorder.{vehicle}] {where}: {first['msg']}") from None
        names = [f.name for f in recorder.file]
        if len(set(names)) != len(names):
            raise RecorderError(f"[recorder.{vehicle}] repeats a file name: {names}")
        out[str(vehicle)] = recorder
    return out


def vehicle_recorder(doc: Mapping[str, Any], vehicle: str) -> Recorder | None:
    """One vehicle's recorder from a scenario document, or None without one."""
    return sections(doc).get(vehicle)


def load(path: str | Path) -> dict[str, Recorder]:
    """Every vehicle's recorder from a scenario file; raises RecorderError."""
    return sections(tomllib.loads(Path(path).read_text(encoding="utf-8")))


def filters(
    recorder: Recorder, msgids: Mapping[str, int]
) -> list[tuple[int, list[tuple[int, int]]]]:
    """DS filter rows: (message id, [(file index, every)...]) in first-named order.

    ``msgids`` maps telemetry packet names to message ids; an unknown name is refused.
    """
    rows: dict[str, list[tuple[int, int]]] = {}
    for index, record in enumerate(recorder.file):
        for packet in record.packets:
            if packet not in msgids:
                raise RecorderError(f"recorder file {record.name!r}: no telemetry packet {packet}")
            rows.setdefault(packet, []).append((index, record.every))
    for packet, targets in rows.items():
        if len(targets) > FILTERS_PER_PACKET:
            raise RecorderError(
                f"{packet} goes to {len(targets)} recorder files; DS takes {FILTERS_PER_PACKET}"
            )
    if len(rows) > MAX_PACKETS:
        raise RecorderError(f"{len(rows)} recorded packets; DS takes {MAX_PACKETS}")
    return [(msgids[packet], targets) for packet, targets in rows.items()]
