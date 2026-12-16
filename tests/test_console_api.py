"""The console HTTP API: scenario library, edits, validation and the run lifecycle.

A fake fleet backend stands in for Docker; it writes frames and log lines like a real flight.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("tomlkit")

from fastapi.testclient import TestClient

from console.api import create_app
from console.backend_local import LocalFleetBackend
from console.config import Settings
from console.runs import Outcome, RunBusy, RunContext, RunOptions, RunRecord
from console.schema import scenario_schema

REPO = Path(__file__).resolve().parent.parent
FIXTURE = REPO / "console" / "web" / "src" / "schema" / "__fixtures__" / "scenario-schema.json"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


class FakeFleet:
    """Flies instantly, or until stopped when ``hold`` is set."""

    name = "fake"

    def __init__(self, *, hold: bool = False, busy: bool = False) -> None:
        """Hold the flight open until stopped, or refuse to start, as asked."""
        self.hold = hold
        self.busy = busy
        self.flown: list[str] = []

    async def preflight(self) -> None:
        """Refuse when ``busy`` stands in for a foreign fleet."""
        if self.busy:
            raise RunBusy("another fleet is running")

    async def fly(self, ctx: RunContext) -> Outcome:
        """Record the snapshot, log a line, write three frames and finish."""
        self.flown.append(ctx.scenario_path.read_text(encoding="utf-8"))
        ctx.phase("booting")
        ctx.log("fleet", "\x1b[32mworld up (fake)\x1b[0m")
        ctx.phase("flying")
        ctx.frames_dir.mkdir(parents=True, exist_ok=True)
        for i in range(3):
            (ctx.frames_dir / f"{i:03d}-cam1.png").write_bytes(PNG)
        if self.hold:
            await ctx.stopping.wait()
            return Outcome("stopped", exit_code=0)
        await asyncio.sleep(0.6)
        return Outcome("succeeded", exit_code=0)

    async def stop(self, ctx: RunContext) -> None:
        """End a held flight."""
        ctx.stopping.set()

    async def describe(self) -> dict[str, Any]:
        """Name the backend."""
        return {"backend": self.name}

    async def stop_fleet(self) -> tuple[int, str]:
        """Succeed without a fleet to stop."""
        return 0, ""


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        repo=REPO,
        state_dir=tmp_path / "state",
        library_dir=tmp_path / "state" / "console" / "scenarios",
        examples_dir=REPO / "sim" / "scenarios",
        examples_writable=False,
        host="127.0.0.1",
        port=0,
        web_dist=tmp_path / "no-dist",
    )


@pytest.fixture()
def fleet() -> FakeFleet:
    """A backend that finishes each run at once."""
    return FakeFleet()


@pytest.fixture()
def client(tmp_path: Path, fleet: FakeFleet) -> Iterator[TestClient]:
    """The app on a scratch state directory, with the shipped scenarios as examples."""
    with TestClient(create_app(_settings(tmp_path), fleet)) as c:
        yield c


def _wait_status(client: TestClient, run_id: str, statuses: set[str]) -> dict[str, Any]:
    for _ in range(100):
        record = client.get(f"/api/runs/{run_id}").json()
        if record["status"] in statuses:
            return record
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} never reached {statuses}: {record['status']}")


def test_the_examples_are_listed_read_only(client: TestClient) -> None:
    """Shipped scenarios appear under 'examples' and refuse writes."""
    listed = client.get("/api/scenarios").json()
    examples = [s for s in listed["scenarios"] if s["library"] == "examples"]
    assert any(s["stem"] == "pair_cam" for s in examples), examples
    found = client.get("/api/scenarios/examples/pair_cam").json()
    put = client.put(
        "/api/scenarios/examples/pair_cam", json={"text": found["text"], "etag": found["etag"]}
    )
    assert put.status_code == 403, put.text


def test_a_copy_saves_with_its_etag_and_refuses_a_stale_one(client: TestClient) -> None:
    """Saving needs the tag the text was read with; a second writer gets 409."""
    made = client.post("/api/scenarios", json={"stem": "mine1", "source": "examples/pair_cam"})
    assert made.status_code == 201, made.text
    first = client.get("/api/scenarios/mine/mine1").json()
    edited = first["text"].replace("duration = 240.0", "duration = 30.0")
    saved = client.put("/api/scenarios/mine/mine1", json={"text": edited, "etag": first["etag"]})
    assert saved.status_code == 200, saved.text
    stale = client.put("/api/scenarios/mine/mine1", json={"text": edited, "etag": first["etag"]})
    assert stale.status_code == 409, stale.text


@pytest.mark.parametrize("stem", ["../escape", "", "a" * 65, ".hidden"])
def test_an_unsafe_scenario_name_is_refused(client: TestClient, stem: str) -> None:
    """Names that could leave the library or hide a file are rejected."""
    made = client.post("/api/scenarios", json={"stem": stem, "blank": True})
    assert made.status_code in (400, 404, 422), made.text


def test_an_edit_coerces_numbers_and_reports_orrery_rules(client: TestClient) -> None:
    """Integer input for a float field lands as a float; a second magnetometer is flagged."""
    text = client.get("/api/scenarios/examples/pair_cam").json()["text"]
    ops = [
        {"op": "set", "path": ["spacecraft", 0, "hub", "mass"], "value": 450},
        {
            "op": "append",
            "path": ["spacecraft", 1, "sensors"],
            "value": {"type": "magnetometer", "name": "mag2"},
        },
    ]
    out = client.post("/api/edit", json={"text": text, "stem": "pair_cam", "ops": ops}).json()
    assert "mass = 450.0" in out["text"], out["text"]
    messages = [d["message"] for d in out["report"]["diagnostics"]]
    assert any("magnetometer" in m for m in messages), messages


def test_validation_locates_a_misspelt_field(client: TestClient) -> None:
    """An unknown key is reported at its line with a suggestion."""
    text = client.get("/api/scenarios/examples/pair_cam").json()["text"]
    broken = text.replace("duration = 240.0", "duraton = 240.0")
    report = client.post("/api/validate", json={"text": broken, "stem": "pair_cam"}).json()
    errors = [d for d in report["diagnostics"] if d["severity"] == "error"]
    assert errors and "did you mean 'duration'" in errors[0]["message"], errors
    assert broken.splitlines()[errors[0]["line"] - 1].startswith("duraton"), errors[0]


def test_a_run_flies_the_saved_snapshot_and_serves_its_frames(
    client: TestClient, fleet: FakeFleet
) -> None:
    """A run snapshots the scenario, ends succeeded, keeps its log and lists camera frames."""
    started = client.post("/api/runs", json={"scenario_id": "examples/pair_cam", "duration": 5})
    assert started.status_code == 201, started.text
    run_id = started.json()["id"]
    record = _wait_status(client, run_id, {"succeeded", "failed"})
    assert record["status"] == "succeeded", record
    assert record["options"]["duration"] == 5
    assert fleet.flown == [client.get(f"/api/runs/{run_id}/scenario").json()["text"]]
    frames = client.get(f"/api/runs/{run_id}/frames").json()["cameras"]
    assert frames["1"]["count"] == 3, frames
    name = frames["1"]["frames"][-1]["name"]
    assert client.get(f"/api/runs/{run_id}/frames/{name}").content == PNG
    assert client.get(f"/api/runs/{run_id}/frames/..%2F..%2Fsecret").status_code == 404


def test_a_scenario_with_errors_does_not_fly(client: TestClient, fleet: FakeFleet) -> None:
    """Launching an invalid scenario answers 422 with the report and starts nothing."""
    client.post("/api/scenarios", json={"stem": "bad", "text": "[simulation]\nduraton = 1\n"})
    refused = client.post("/api/runs", json={"scenario_id": "mine/bad"})
    assert refused.status_code == 422, refused.text
    assert refused.json()["report"]["diagnostics"], refused.json()
    assert fleet.flown == []


def test_one_run_at_a_time_and_stop_ends_it(tmp_path: Path) -> None:
    """A second launch while one flies is refused; stop ends the first as stopped."""
    fleet = FakeFleet(hold=True)
    with TestClient(create_app(_settings(tmp_path), fleet)) as client:
        first = client.post("/api/runs", json={"scenario_id": "examples/pair_cam"}).json()
        _wait_status(client, first["id"], {"flying"})
        second = client.post("/api/runs", json={"scenario_id": "examples/pair_cam"})
        assert second.status_code == 409, second.text
        client.post(f"/api/runs/{first['id']}/stop")
        assert _wait_status(client, first["id"], {"stopped"})["status"] == "stopped"


def test_a_foreign_fleet_blocks_a_launch(tmp_path: Path) -> None:
    """When the backend sees another fleet, the launch is refused with 409."""
    with TestClient(create_app(_settings(tmp_path), FakeFleet(busy=True))) as client:
        refused = client.post("/api/runs", json={"scenario_id": "examples/pair_cam"})
        assert refused.status_code == 409, refused.text


def test_the_run_log_streams_with_escapes_removed(client: TestClient) -> None:
    """Run events replay the log lines a backend wrote, without terminal colour codes."""
    run_id = client.post("/api/runs", json={"scenario_id": "examples/pair_cam"}).json()["id"]
    _wait_status(client, run_id, {"succeeded"})
    with client.stream("GET", f"/api/runs/{run_id}/events") as stream:
        lines: list[str] = []
        for line in stream.iter_lines():
            lines.append(line)
            if line.startswith("data:") and "world up" in line:
                break
    logged = [json.loads(line[5:]) for line in lines if line.startswith("data:")]
    assert any(e.get("line") == "world up (fake)" for e in logged), logged


def test_the_frontend_schema_fixture_matches_bskforge() -> None:
    """The web tests' schema copy equals the live schema; regenerate it when bskforge changes."""
    live = json.loads(json.dumps(scenario_schema()))
    assert json.loads(FIXTURE.read_text(encoding="utf-8")) == live, (
        "console/web/src/schema/__fixtures__/scenario-schema.json is stale: regenerate with "
        "uv run --group console python -c 'import json; from console.schema import "
        "scenario_schema; print(json.dumps(scenario_schema(), indent=2))' > <that file>"
    )


@pytest.mark.parametrize(("pace", "kept"), [(5, 5.0), (None, None), (0.5, 0.5)])
def test_a_run_keeps_its_pace(client: TestClient, pace: float | None, kept: float | None) -> None:
    """The requested pace, or None for unpaced, is stored with the run."""
    body = {"scenario_id": "examples/pair_cam", "pace": pace}
    started = client.post("/api/runs", json=body)
    assert started.status_code == 201, started.text
    assert started.json()["options"]["pace"] == kept


@pytest.mark.parametrize("pace", [0, -1, 5000])
def test_an_impossible_pace_is_refused(client: TestClient, fleet: FakeFleet, pace: float) -> None:
    """A pace that is not a positive rate up to 1000 is rejected before anything flies."""
    refused = client.post("/api/runs", json={"scenario_id": "examples/pair_cam", "pace": pace})
    assert refused.status_code == 422, refused.text
    assert fleet.flown == []


@pytest.mark.parametrize(("pace", "arg"), [(1.0, "--pace 1"), (12.5, "--pace 12.5"), (None, "")])
def test_the_local_backend_hands_the_pace_to_the_world(
    tmp_path: Path, pace: float | None, arg: str
) -> None:
    """ORRERY_PACE_ARG carries the rate to compose; empty starts the world unpaced."""
    settings = _settings(tmp_path)
    record = SimpleNamespace(options=RunOptions(duration=30.0, pace=pace))
    ctx = SimpleNamespace(record=record, frames_dir=settings.state_dir / "console" / "f")
    env = LocalFleetBackend(settings).environment(cast(RunContext, ctx))
    assert env["ORRERY_PACE_ARG"] == arg


def test_a_record_with_an_option_the_console_dropped_still_loads() -> None:
    """Run records keep loading when they carry an option the console no longer offers."""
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
    assert record.options == RunOptions(duration=20.0, gpu="", pace=1.0)
