"""The console reads a pack device trace a filtered page at a time, live and from the record."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from fastapi.testclient import TestClient

from control.api import create_app
from control.backend import ServicesBackend
from control.device_trace import trace_page
from services.world import track_chunk
from tests.test_control_api import FakeBackend, _settings

HEADER = {
    "format": "orrery-device-trace",
    "version": 1,
    "spacecraft": {"chief": ["gyro", "wheels"]},
}
LINES = [
    {"t": 1.0, "vehicle": "chief", "step": 1, "device": "gyro", "kind": "i2c", "faulted": False,
     "address": 104, "write": "10", "read": "0012"},
    {"t": 1.0, "vehicle": "chief", "step": 1, "device": "wheels", "kind": "can_out",
     "faulted": False, "id": 385, "data": "0000803f"},
    {"t": 2.0, "vehicle": "chief", "step": 2, "device": "gyro", "kind": "i2c_nak", "faulted": True,
     "address": 104, "write": "10"},
    {"t": 2.0, "vehicle": "chief", "step": 2, "dropped": 3},
    {"t": 3.0, "vehicle": "chief", "step": 3, "device": "gyro", "kind": "i2c", "faulted": False,
     "address": 104, "write": "10", "read": "0013"},
]  # fmt: skip


def _trace(path: Path, partial: str = "") -> Path:
    text = "".join(json.dumps(line) + "\n" for line in [HEADER, *LINES])
    path.write_text(text + partial, encoding="utf-8")
    return path


def test_a_page_filters_counts_and_continues_after_its_last_line(tmp_path: Path) -> None:
    """Counts cover the whole trace; a page holds the matches past ``after``; a torn line waits."""
    path = _trace(tmp_path / "devices.jsonl", partial='{"t": 4.0, "vehi')
    whole = trace_page(path)
    assert whole["spacecraft"] == HEADER["spacecraft"]
    assert whole["summary"] == {
        "chief": {"gyro": {"records": 3, "faulted": 1}, "wheels": {"records": 1, "faulted": 0}}
    }
    assert (whole["dropped"], whole["matched"], whole["more"]) == (3, 5, False), whole
    gyro = trace_page(path, device="gyro", limit=1)
    assert [r["n"] for r in gyro["records"]] == [1] and gyro["more"] and gyro["matched"] == 3
    rest = trace_page(path, device="gyro", after=1)
    assert [r["n"] for r in rest["records"]] == [3, 5] and not rest["more"]
    faulted = trace_page(path, faulted=True)
    assert [r["kind"] for r in faulted["records"]] == ["i2c_nak"], faulted["records"]
    assert [r.get("kind") for r in trace_page(path, kind="can_out")["records"]] == ["can_out"]
    assert trace_page(path, vehicle="deputy")["matched"] == 0


def test_a_flight_record_serves_its_trace_and_refuses_an_unknown_kind(tmp_path: Path) -> None:
    """The flight route filters like a page; no trace is 404, a bad kind 422."""
    settings = _settings(tmp_path)
    flight = settings.flights_dir / "demo-20261220T000000Z"
    flight.mkdir(parents=True)
    with TestClient(create_app(settings, cast(ServicesBackend, FakeBackend()))) as client:
        url = f"/api/flights/{flight.name}/devices"
        assert client.get(url).status_code == 404
        _trace(flight / "devices.jsonl")
        reply = client.get(url, params={"device": "gyro", "faulted": "true"})
        assert reply.status_code == 200, reply.text
        assert [r["n"] for r in reply.json()["records"]] == [3]
        refused = client.get(url, params={"kind": "spi"})
        assert refused.status_code == 422 and "i2c_nak" in refused.text, refused.text


class _World:
    """The world's trace route over ``source``, a few lines a call."""

    def __init__(self, source: Path) -> None:
        self.source = source
        self.calls = 0

    def of(self, run_id: str) -> _World:
        assert run_id == "r1"
        return self

    async def device_trace(self, offset: int) -> bytes:
        self.calls += 1
        return track_chunk(self.source, offset, limit=300)


def test_control_mirrors_the_live_trace_whole_lines_at_a_time(tmp_path: Path) -> None:
    """Each pass appends what the world wrote since; a run without devices asks for nothing."""
    source = _trace(tmp_path / "world.jsonl")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    backend = cast(Any, ServicesBackend.__new__(ServicesBackend))
    backend.world = _World(source)
    ctx = SimpleNamespace(
        record=SimpleNamespace(id="r1", devices={"chief": ["gyro"]}), run_dir=run_dir
    )
    asyncio.run(backend._mirror_device_trace(ctx))
    assert (run_dir / "devices.jsonl").read_bytes() == source.read_bytes()
    assert backend.world.calls > 2, "a trace longer than one chunk takes several calls"
    with source.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({**LINES[0], "t": 9.0, "step": 9}) + "\n")
    asyncio.run(backend._mirror_device_trace(ctx))
    assert (run_dir / "devices.jsonl").read_bytes() == source.read_bytes()
    backend.world.calls = 0
    ctx.record.devices = {"chief": []}
    asyncio.run(backend._mirror_device_trace(ctx))
    assert backend.world.calls == 0
