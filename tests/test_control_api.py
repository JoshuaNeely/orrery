"""The control service's run lifecycle: start, events, frames, stop, one run at a time."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from control.api import create_app
from control.backend import ServicesBackend
from control.config import Settings
from control.runs import Outcome, RunBusy, RunContext, RunOptions, RunRecord

REPO = Path(__file__).resolve().parent.parent
PAIR_CAM = REPO / "sim" / "scenarios" / "pair_cam.toml"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


TRACK = (
    "\n".join(
        [json.dumps({"type": "header", "format": "orrery-track", "spacecraft": ["chief"]})]
        + [json.dumps({"t": 5.0 * i, "sc": [[7e6, 0, 0, 0, 7546, 0, 0, 0, 0]]}) for i in range(50)]
    )
    + "\n"
)


class FakeBackend:
    """Flies instantly, or until stopped when ``hold`` is set."""

    name = "fake"

    def __init__(self, *, hold: bool = False, busy: bool = False) -> None:
        """Hold the flight open until stopped, or refuse to start, as asked."""
        self.hold = hold
        self.busy = busy
        self.flown: list[str] = []
        self.contacts: list[tuple[str, str, str]] = []

    async def preflight(self) -> None:
        """Refuse when ``busy`` stands in for a world that is already flying."""
        if self.busy:
            raise RunBusy("the world is already flying")

    async def fly(self, ctx: RunContext) -> Outcome:
        """Record the snapshot, log a line, write three frames and finish."""
        self.flown.append(ctx.scenario_path.read_text(encoding="utf-8"))
        ctx.phase("booting")
        ctx.log("control", "\x1b[32mworld up (fake)\x1b[0m")
        ctx.phase("flying")
        ctx.frames_dir.mkdir(parents=True, exist_ok=True)
        for i in range(3):
            (ctx.frames_dir / f"{i:03d}-cam1.png").write_bytes(PNG)
        (ctx.run_dir / "track.ndjson").write_text(TRACK, encoding="utf-8")
        if self.hold:
            await ctx.stopping.wait()
            return Outcome("stopped", exit_code=0)
        await asyncio.sleep(0.6)
        return Outcome("succeeded", exit_code=0)

    async def stop(self, ctx: RunContext) -> None:
        """End a held flight."""
        ctx.stopping.set()

    async def contact(self, ctx: RunContext, vehicle: str, state: str, note: str) -> list[str]:
        """Record the contact change."""
        self.contacts.append((vehicle, state, note))
        return [vehicle]

    async def describe(self) -> dict[str, Any]:
        """Name the backend."""
        return {"backend": self.name, "services": {}, "flight_computers": [], "slots": []}

    async def reset(self) -> tuple[int, str]:
        """Succeed with nothing to stop."""
        return 0, "idle"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        state_dir=tmp_path / "control",
        firmware_url="http://firmware.invalid:8480",
        world_url="http://world.invalid:8491",
        render_url="http://render.invalid:8492",
        fsw_urls=("http://fsw-0.invalid:8490",),
        world_host="world",
        render_host="render",
        host="127.0.0.1",
        port=0,
    )


def _body(**extra: Any) -> dict[str, Any]:  # noqa: ANN401 - request fields
    return {
        "scenario_id": "examples/pair_cam",
        "stem": "pair_cam",
        "text": PAIR_CAM.read_text(encoding="utf-8"),
        "duration": 5,
        **extra,
    }


def _app(tmp_path: Path, backend: FakeBackend) -> TestClient:
    return TestClient(create_app(_settings(tmp_path), cast(ServicesBackend, backend)))


@pytest.fixture()
def backend() -> FakeBackend:
    """A backend that finishes each run at once."""
    return FakeBackend()


@pytest.fixture()
def client(tmp_path: Path, backend: FakeBackend) -> Iterator[TestClient]:
    """Control on a scratch state directory."""
    with _app(tmp_path, backend) as c:
        yield c


def _wait_status(client: TestClient, run_id: str, statuses: set[str]) -> dict[str, Any]:
    record: dict[str, Any] = {}
    for _ in range(100):
        record = client.get(f"/api/runs/{run_id}").json()
        if record["status"] in statuses:
            return record
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} never reached {statuses}: {record.get('status')}")


def test_a_run_flies_the_text_it_was_given_and_serves_its_frames(
    client: TestClient, backend: FakeBackend
) -> None:
    """A run flies a snapshot of the posted text, ends succeeded and lists camera frames."""
    started = client.post("/api/runs", json=_body())
    assert started.status_code == 201, started.text
    run_id = started.json()["id"]
    record = _wait_status(client, run_id, {"succeeded", "failed"})
    assert record["status"] == "succeeded", record
    assert record["options"]["duration"] == 5
    assert backend.flown == [PAIR_CAM.read_text(encoding="utf-8")]
    assert client.get(f"/api/runs/{run_id}/scenario").json()["text"] == backend.flown[0]
    frames = client.get(f"/api/runs/{run_id}/frames").json()["cameras"]
    assert frames["1"]["count"] == 3, frames
    name = frames["1"]["frames"][-1]["name"]
    assert client.get(f"/api/runs/{run_id}/frames/{name}").content == PNG
    assert client.get(f"/api/runs/{run_id}/frames/..%2F..%2Fsecret").status_code == 404
    for last, want in ((1, [name]), (0, []), (10, [f["name"] for f in frames["1"]["frames"]])):
        index = client.get(f"/api/runs/{run_id}/frames", params={"last": last}).json()
        newest = index["cameras"]["1"]
        listed = [f["name"] for f in newest["frames"]]
        assert newest["count"] == 3, f"last={last} changes the count: {newest}"
        assert listed == want, f"last={last} lists {listed}, want {want}"


@pytest.mark.parametrize(
    ("change", "why"),
    [({"stem": "../escape"}, "stem"), ({"text": "[[spacecraft]\n"}, "parse")],
)
def test_a_bad_stem_or_unparsable_text_does_not_fly(
    client: TestClient, backend: FakeBackend, change: dict[str, str], why: str
) -> None:
    """Control refuses a stem unsafe for a file name and text that is not TOML."""
    refused = client.post("/api/runs", json=_body(**change))
    assert refused.status_code == 422, refused.text
    assert why in refused.json()["detail"], refused.json()
    assert backend.flown == []


def test_a_run_until_stopped_has_no_duration(client: TestClient) -> None:
    """``run_until_stopped`` overrides any duration and records None."""
    started = client.post("/api/runs", json=_body(run_until_stopped=True))
    assert started.status_code == 201, started.text
    assert started.json()["options"]["duration"] is None


def test_one_run_at_a_time_and_stop_ends_it(tmp_path: Path) -> None:
    """A second launch while one flies is refused; stop ends the first as stopped."""
    with _app(tmp_path, FakeBackend(hold=True)) as client:
        first = client.post("/api/runs", json=_body()).json()
        _wait_status(client, first["id"], {"flying"})
        second = client.post("/api/runs", json=_body())
        assert second.status_code == 409, second.text
        assert client.post("/api/system/reset").status_code == 409, "reset under a live run"
        client.post(f"/api/runs/{first['id']}/stop")
        assert _wait_status(client, first["id"], {"stopped"})["status"] == "stopped"


def test_a_flying_world_blocks_a_launch(tmp_path: Path) -> None:
    """When the backend reports the world busy, the launch is refused with 409."""
    with _app(tmp_path, FakeBackend(busy=True)) as client:
        refused = client.post("/api/runs", json=_body())
        assert refused.status_code == 409, refused.text


def test_contact_reaches_the_backend_only_while_a_run_is_active(tmp_path: Path) -> None:
    """Contact changes go to the active run's spacecraft; a finished run refuses them."""
    backend = FakeBackend(hold=True)
    with _app(tmp_path, backend) as client:
        run_id = client.post("/api/runs", json=_body()).json()["id"]
        _wait_status(client, run_id, {"flying"})
        body = {"vehicle": "chief", "state": "force-link", "note": "pass"}
        assert client.post(f"/api/runs/{run_id}/contact", json=body).status_code == 200
        assert backend.contacts == [("chief", "force-link", "pass")]
        bad = client.post(f"/api/runs/{run_id}/contact", json={**body, "state": "open"})
        assert bad.status_code == 422, "an unknown contact state reached the spacecraft"
        client.post(f"/api/runs/{run_id}/stop")
        _wait_status(client, run_id, {"stopped"})
        late = client.post(f"/api/runs/{run_id}/contact", json=body)
        assert late.status_code == 400, late.text


def test_the_run_log_streams_with_escapes_removed(client: TestClient) -> None:
    """Run events replay the log lines a backend wrote, without terminal colour codes."""
    run_id = client.post("/api/runs", json=_body()).json()["id"]
    _wait_status(client, run_id, {"succeeded"})
    with client.stream("GET", f"/api/runs/{run_id}/events") as stream:
        lines: list[str] = []
        for line in stream.iter_lines():
            lines.append(line)
            if line.startswith("data:") and "world up" in line:
                break
    logged = [json.loads(line[5:]) for line in lines if line.startswith("data:")]
    assert any(e.get("line") == "world up (fake)" for e in logged), logged


@pytest.mark.parametrize(("pace", "kept"), [(5, 5.0), (None, None), (0.5, 0.5)])
def test_a_run_keeps_its_pace(client: TestClient, pace: float | None, kept: float | None) -> None:
    """The requested pace, or None for unpaced, is stored with the run."""
    started = client.post("/api/runs", json=_body(pace=pace))
    assert started.status_code == 201, started.text
    assert started.json()["options"]["pace"] == kept


@pytest.mark.parametrize("pace", [0, -1, 5000])
def test_an_impossible_pace_is_refused(
    client: TestClient, backend: FakeBackend, pace: float
) -> None:
    """A pace that is not a positive rate up to 1000 is rejected before anything flies."""
    refused = client.post("/api/runs", json=_body(pace=pace))
    assert refused.status_code == 422, refused.text
    assert backend.flown == []


def test_a_record_with_an_option_control_dropped_still_loads() -> None:
    """A run record loads when it carries an option control does not offer."""
    record = RunRecord.from_json(
        {
            "id": "r1",
            "scenario_id": "examples/camera_snap",
            "stem": "camera_snap",
            "title": None,
            "vehicles": ["chief"],
            "cameras": [],
            "status": "succeeded",
            "created": "2026-12-16T00:00:00+00:00",
            "options": {"duration": 20.0, "renderer": "host", "gpu": "", "pace": 1.0},
        }
    )
    assert record.options == RunOptions(duration=20.0, pace=1.0)


def test_a_run_serves_its_track_thinned_to_a_budget(client: TestClient) -> None:
    """The whole track comes back by default; a budget thins it evenly and keeps the last sample."""
    run_id = client.post("/api/runs", json=_body()).json()["id"]
    _wait_status(client, run_id, {"succeeded"})
    whole = client.get(f"/api/runs/{run_id}/track").json()
    assert whole["header"]["spacecraft"] == ["chief"], whole["header"]
    assert len(whole["samples"]) == 50 and whole["span"] == [0.0, 245.0], whole["span"]
    assert whole["live"] is False
    thin = client.get(f"/api/runs/{run_id}/track", params={"max_samples": 10}).json()
    times = [s["t"] for s in thin["samples"]]
    assert thin["stride"] == 5 and times[-1] == 245.0, times
    window = client.get(f"/api/runs/{run_id}/track", params={"since": 100, "until": 120}).json()
    assert [s["t"] for s in window["samples"]] == [100.0, 105.0, 110.0, 115.0, 120.0]


def test_a_finished_runs_track_stream_sends_what_is_newer_and_ends(client: TestClient) -> None:
    """Following a finished run sends the header, the samples after ``after`` and ``end``."""
    run_id = client.post("/api/runs", json=_body()).json()["id"]
    _wait_status(client, run_id, {"succeeded"})
    text = client.get(f"/api/runs/{run_id}/track/events", params={"after": 230}).text
    events = [block.split("\n") for block in text.strip().split("\n\n")]
    kinds = [lines[0].removeprefix("event: ") for lines in events]
    assert kinds == ["header", "samples", "end"], kinds
    samples = json.loads(events[1][1].removeprefix("data: "))
    assert [s["t"] for s in samples] == [235.0, 240.0, 245.0], samples
