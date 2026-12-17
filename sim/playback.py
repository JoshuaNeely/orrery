"""Recorded telemetry played back to the ground: DS files decoded into telemetry rows.

DS writes each packet it records into a file behind a cFE file header and its own header.
After a pass the ground brings those files down over CFDP; the station keeps them
(``sim/cfdp_archive.py``) and the flight record holds them under ``downlink/<vehicle>/``.
This module decodes them with the mission EDS into rows of ``{t, packet, fields}``, the
same names COSMOS shows, where ``t`` is the packet's own onboard time in seconds (cFE
time runs on simulation time from 0).

    uv run python -m sim.playback state/control/flights/<flight> [--vehicle V] [--rows]
    uv run python -m sim.playback FILE.rec ...
"""

from __future__ import annotations

import argparse
import json
import struct
import sys
from collections import Counter
from functools import cache
from pathlib import Path
from typing import Any

from codegen.eds2cosmos import build_eds
from codegen.eds_model import Leaf, Packet

REPO = Path(__file__).resolve().parents[1]
CFS = REPO / "cfs_mission/cFS"
MISSION_DEFS = REPO / "cfs_mission/mission/orrery_defs/eds"
#: Where a flight record keeps the files the ground received, per spacecraft.
DOWNLINK_DIR = "downlink"
CFE_MAGIC = 0x63464531
CFE_FS_HDR_BYTES = 64
#: DS's cFE file header subtype (DS_FILE_HDR_SUBTYPE).
DS_SUBTYPE = 0x2710
#: The DS header ahead of the packets: close time, table index, name type, then the name.
DS_HDR_FIXED = 12
PRIMARY_HDR = 6
#: Subseconds per second in a cFE telemetry time stamp.
SUBSECONDS = 65536.0


@cache
def catalogue() -> tuple[dict[int, Packet], int]:
    """Telemetry packets by message id, and DS's file name length, from the mission EDS."""
    eds = build_eds(CFS, MISSION_DEFS)
    packets = {p.msgid: p for p in eds.packets() if p.direction == "tlm"}
    return packets, eds.constants.resolve("DS/TOTAL_FNAME_BUFSIZE")


def is_ds_file(data: bytes) -> bool:
    """Whether ``data`` starts with a DS file's cFE header."""
    if len(data) < CFE_FS_HDR_BYTES:
        return False
    magic, subtype = struct.unpack(">II", data[:8])
    return magic == CFE_MAGIC and subtype == DS_SUBTYPE


def ds_packets(data: bytes) -> list[bytes]:
    """Split a DS file into its packets; a packet cut short at the end is left out."""
    if not is_ds_file(data):
        raise ValueError("not a DS file (no cFE header with DS's subtype)")
    _, name_bytes = catalogue()
    at = CFE_FS_HDR_BYTES + DS_HDR_FIXED + name_bytes
    packets = []
    while at + PRIMARY_HDR <= len(data):
        total = ((data[at + 4] << 8) | data[at + 5]) + PRIMARY_HDR + 1
        if at + total > len(data):
            break
        packets.append(data[at : at + total])
        at += total
    return packets


def _bits(data: bytes, start: int, width: int) -> int:
    first, last = start // 8, (start + width - 1) // 8
    chunk = int.from_bytes(data[first : last + 1], "big")
    shift = (last + 1) * 8 - (start + width)
    return (chunk >> shift) & ((1 << width) - 1)


def _value(leaf: Leaf, raw: bytes) -> Any:  # noqa: ANN401 - EDS scalar types
    if leaf.cbase == "float":
        return struct.unpack(("<" if not leaf.big_endian else ">") + "fd"[len(raw) // 8], raw)[0]
    if leaf.cbase == "string":
        return raw.split(b"\0", 1)[0].decode(errors="replace")
    if leaf.cbase == "binary":
        return raw.hex()
    value = int.from_bytes(raw, "big" if leaf.big_endian else "little", signed=leaf.cbase == "int")
    return leaf.states.get(value, value) if leaf.states else value


def decode(packet: bytes) -> dict[str, Any] | None:
    """Decode one telemetry packet, or None when the mission EDS does not know its id."""
    packets, _ = catalogue()
    msgid = int.from_bytes(packet[:2], "big")
    spec = packets.get(msgid)
    if spec is None:
        return None
    fields: dict[str, Any] = {}
    at = 0
    for item in spec.items:
        if at + item.bits > len(packet) * 8:
            break
        if isinstance(item, Leaf) and ".Payload." in item.name:
            name = item.name.split(".Payload.", 1)[1]
            each = item.bits // max(1, item.array_count)
            values = []
            for i in range(item.array_count):
                start = at + i * each
                if start % 8 == 0 and each % 8 == 0:
                    values.append(_value(item, packet[start // 8 : (start + each) // 8]))
                else:
                    values.append(_bits(packet, start, each))
            fields[name] = values if item.array_count > 1 else values[0]
        at += item.bits
    seconds, subseconds = struct.unpack(">IH", packet[6:12])
    return {"t": seconds + subseconds / SUBSECONDS, "packet": spec.name, "fields": fields}


def decode_files(paths: list[Path]) -> list[dict[str, Any]]:
    """Every packet in the DS files among ``paths``, decoded and in time order."""
    rows = []
    for path in sorted(paths):
        data = path.read_bytes()
        if not is_ds_file(data):
            continue
        for packet in ds_packets(data):
            row = decode(packet)
            if row is not None:
                row["file"] = path.name
                rows.append(row)
    rows.sort(key=lambda r: r["t"])
    return rows


def recorded(flight_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """Each spacecraft's played-back rows from a flight record."""
    root = flight_dir / DOWNLINK_DIR
    if not root.is_dir():
        return {}
    return {
        vehicle.name: decode_files([p for p in vehicle.iterdir() if p.is_file()])
        for vehicle in sorted(root.iterdir())
        if vehicle.is_dir()
    }


def summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Packets per name, files and the onboard time span of played-back rows."""
    return {
        "rows": len(rows),
        "files": sorted({r["file"] for r in rows}),
        "packets": dict(sorted(Counter(r["packet"] for r in rows).items())),
        "first_s": rows[0]["t"] if rows else None,
        "last_s": rows[-1]["t"] if rows else None,
    }


def main(argv: list[str] | None = None) -> int:
    """Summarise or print the played-back rows of a flight record or of DS files."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="+", type=Path, help="a flight record, or DS files")
    ap.add_argument("--vehicle", help="one spacecraft of the flight record")
    ap.add_argument("--rows", action="store_true", help="print every row as JSON")
    args = ap.parse_args(argv)
    if len(args.paths) == 1 and args.paths[0].is_dir():
        by_vehicle = recorded(args.paths[0])
    else:
        by_vehicle = {"files": decode_files(args.paths)}
    if args.vehicle:
        by_vehicle = {args.vehicle: by_vehicle.get(args.vehicle, [])}
    for vehicle, rows in by_vehicle.items():
        if args.rows:
            for row in rows:
                print(json.dumps({"vehicle": vehicle, **row}))
        else:
            print(json.dumps({"vehicle": vehicle, **summary(rows)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
