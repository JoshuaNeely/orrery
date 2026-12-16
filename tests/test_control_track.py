"""Following a growing flight track: samples arrive as the world appends them."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from control import track


def _line(t: float) -> str:
    return json.dumps({"t": t, "sc": []}) + "\n"


def test_follow_sends_appended_samples_and_ends_after_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A half-written line waits for its newline; the stream ends once the run is over."""
    monkeypatch.setattr(track, "FOLLOW_INTERVAL_S", 0.01)
    path = tmp_path / "track.ndjson"
    path.write_text(
        json.dumps({"type": "header"}) + "\n" + _line(0.0) + '{"t": 5', encoding="utf-8"
    )
    state = {"live": True, "polls": 0}

    async def disconnected() -> bool:
        state["polls"] += 1
        if state["polls"] == 2:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(', "sc": []}\n' + _line(10.0))
        if state["polls"] == 4:
            state["live"] = False
        return False

    async def collect() -> list[tuple[str, Any]]:
        out = []
        async for event in track.follow_track(
            path, None, lambda: bool(state["live"]), disconnected
        ):
            if event.startswith(":"):
                continue
            kind, data = event.strip().split("\n")
            out.append((kind.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
        return out

    events = asyncio.run(asyncio.wait_for(collect(), timeout=5))
    kinds = [kind for kind, _ in events]
    assert kinds == ["header", "samples", "samples", "end"], events
    times = [[s["t"] for s in data] for kind, data in events if kind == "samples"]
    assert times == [[0.0], [5.0, 10.0]], times


def test_a_missing_track_reads_as_empty(tmp_path: Path) -> None:
    """A run that recorded no track answers with no header and no samples."""
    empty = track.read_track(tmp_path / "none.ndjson")
    assert empty["header"] is None and empty["samples"] == [] and empty["span"] is None
