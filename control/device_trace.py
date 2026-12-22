"""A mission pack's device trace (``sim/pack_devices.py``) for the console, a page at a time."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from sim.contract import TRACE_KINDS
from sim.pack_devices import FORMAT

#: The most records one page returns.
PAGE = 500
#: The record kinds a page may filter on.
KINDS = frozenset(TRACE_KINDS.values())


@lru_cache(maxsize=8)
def _parse(
    path: str, size: int, mtime_ns: int
) -> tuple[dict[str, Any], tuple[dict[str, Any], ...]]:
    """The header's spacecraft and every whole line, numbered; a grown file misses the cache."""
    del size, mtime_ns
    spacecraft: dict[str, Any] = {}
    lines: list[dict[str, Any]] = []
    with Path(path).open(encoding="utf-8") as handle:
        for n, text in enumerate(handle):
            if not text.endswith("\n"):
                break
            try:
                line = json.loads(text)
            except json.JSONDecodeError:
                continue
            if not isinstance(line, dict):
                continue
            if n == 0 and line.get("format") == FORMAT:
                spacecraft = line.get("spacecraft") or {}
                continue
            lines.append({"n": n, **line})
    return spacecraft, tuple(lines)


def _matches(
    line: dict[str, Any], vehicle: str | None, device: str | None, kind: str | None, faulted: bool
) -> bool:
    if vehicle is not None and line.get("vehicle") != vehicle:
        return False
    if "dropped" in line:
        return device is None and kind is None and not faulted
    if device is not None and line.get("device") != device:
        return False
    if kind is not None and line.get("kind") != kind:
        return False
    return not faulted or bool(line.get("faulted"))


def trace_page(
    path: Path,
    *,
    vehicle: str | None = None,
    device: str | None = None,
    kind: str | None = None,
    faulted: bool = False,
    after: int = 0,
    limit: int = PAGE,
) -> dict[str, Any]:
    """Return the trace's devices, counts per device, and the first matching records past ``after``.

    ``after`` is a record's ``n``, its line in the file; ``more`` says matches follow the page.
    """
    stat = path.stat()
    spacecraft, lines = _parse(str(path), stat.st_size, stat.st_mtime_ns)
    summary: dict[str, dict[str, dict[str, int]]] = {}
    dropped = 0
    matched = 0
    records: list[dict[str, Any]] = []
    more = False
    for line in lines:
        if "dropped" in line:
            dropped += int(line.get("dropped") or 0)
        else:
            counts = summary.setdefault(str(line.get("vehicle")), {}).setdefault(
                str(line.get("device")), {"records": 0, "faulted": 0}
            )
            counts["records"] += 1
            counts["faulted"] += bool(line.get("faulted"))
        if not _matches(line, vehicle, device, kind, faulted):
            continue
        matched += 1
        if line["n"] <= after:
            continue
        if len(records) < limit:
            records.append(line)
        else:
            more = True
    return {
        "spacecraft": spacecraft,
        "summary": summary,
        "dropped": dropped,
        "matched": matched,
        "records": records,
        "more": more,
    }
