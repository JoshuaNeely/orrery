"""Flight tracks (``sim/track.py``) for the console's Visualize page: playback and live following.

Control mirrors the world's track into the run's directory while it flies and copies it
into the flight record. A reader asks for a window of samples, thinned to a budget, then
follows the file for samples newer than the last one it holds.
"""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

TRACK_FILE = "track.ndjson"
#: Samples one window returns by default; longer windows are thinned evenly.
MAX_SAMPLES = 20_000
#: Samples per live event, so one event never carries a whole long flight.
LIVE_BATCH = 2_000
FOLLOW_INTERVAL_S = 1.0
KEEPALIVE_S = 15.0


def _parse(lines: list[bytes]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    header: dict[str, Any] | None = None
    samples: list[dict[str, Any]] = []
    for raw in lines:
        if not raw.strip():
            continue
        item = json.loads(raw)
        if item.get("type") == "header":
            header = item
        else:
            samples.append(item)
    return header, samples


def read_track(
    path: Path,
    since: float | None = None,
    until: float | None = None,
    max_samples: int = MAX_SAMPLES,
) -> dict[str, Any]:
    """Return the header and the samples in ``[since, until]``, thinned to ``max_samples``."""
    if not path.is_file():
        return {"header": None, "samples": [], "stride": 1, "total": 0, "span": None}
    with path.open("rb") as handle:
        header, samples = _parse(handle.read().splitlines())
    span = [samples[0]["t"], samples[-1]["t"]] if samples else None
    window = [
        s
        for s in samples
        if (since is None or s["t"] >= since) and (until is None or s["t"] <= until)
    ]
    stride = max(1, math.ceil(len(window) / max_samples))
    kept = window[::stride]
    if window and kept[-1] is not window[-1]:
        kept.append(window[-1])
    return {"header": header, "samples": kept, "stride": stride, "total": len(window), "span": span}


def _event(kind: str, data: object) -> str:
    return f"event: {kind}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


async def follow_track(
    path: Path,
    after: float | None,
    live: Callable[[], bool],
    disconnected: Callable[[], Any],
) -> AsyncIterator[str]:
    """Yield SSE events: the header, then samples later than ``after`` as the file grows.

    Ends with ``end`` once the run has finished and the file is read to its end.
    """
    offset = 0
    sent_header = False
    last = after
    quiet = 0.0
    while True:
        still_live = live()
        data = b""
        if path.is_file():
            with path.open("rb") as handle:
                handle.seek(offset)
                data = handle.read()
        end = data.rfind(b"\n")
        whole = data[: end + 1] if end >= 0 else b""
        offset += len(whole)
        header, samples = _parse(whole.splitlines())
        if header is not None and not sent_header:
            sent_header = True
            yield _event("header", header)
        fresh = [s for s in samples if last is None or s["t"] > last]
        for start in range(0, len(fresh), LIVE_BATCH):
            yield _event("samples", fresh[start : start + LIVE_BATCH])
        if fresh:
            last = fresh[-1]["t"]
            quiet = 0.0
        if not still_live and not whole:
            yield _event("end", {"last": last})
            return
        if await disconnected():
            return
        await asyncio.sleep(FOLLOW_INTERVAL_S)
        quiet += FOLLOW_INTERVAL_S
        if quiet >= KEEPALIVE_S:
            quiet = 0.0
            yield ": keepalive\n\n"
