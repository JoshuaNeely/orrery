"""HTTP API and static web app for the orrery console."""

from __future__ import annotations

import asyncio
import json
import re
import tomllib
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from codegen.emit_startup import load_apps
from console.backend_local import LocalFleetBackend
from console.config import Settings
from console.events import Channel
from console.firmware import FirmwareError, FirmwarePlanner
from console.frames import dump_frames, resolve_frame, store_frames
from console.runs import (
    FleetBackend,
    RunError,
    RunManager,
    RunOptions,
    read_flight_summary,
    strip_ansi,
)
from console.scenarios import BLANK_TEMPLATE, STEM, LibraryError, ScenarioStore, summarize
from console.schema import SchemaIndex, scenario_schema
from console.tomledit import EditError, Op, apply_ops, parse_ops
from console.validation import validate_text
from sim.parts import load_registry

_FLIGHT = re.compile(r"^[A-Za-z0-9_-]+-\d{8}T\d{6}Z$")


class SaveBody(BaseModel):
    """Replace a scenario's text; ``etag`` is the tag it was read with."""

    text: str
    etag: str


class CreateBody(BaseModel):
    """Create a scenario from text, another scenario, or the blank template."""

    library: str = "mine"
    stem: str
    text: str | None = None
    source: str | None = Field(default=None, description="'<library>/<stem>' to copy")


class TextBody(BaseModel):
    """Scenario text to check, planned as the file ``<stem>.toml``."""

    text: str
    stem: str = "scenario"


class EditBody(BaseModel):
    """Structured edits to apply to scenario text."""

    text: str
    stem: str = "scenario"
    ops: list[dict[str, Any]]


class RunBody(BaseModel):
    """Fly a saved scenario."""

    scenario_id: str
    etag: str | None = None
    duration: float | None = Field(default=None, gt=0)
    run_until_stopped: bool = False
    gpu: Literal["", "dri", "nvidia"] = ""
    pace: float | None = Field(default=1.0, gt=0, le=1000, description="None runs unpaced")


def _split_id(scenario_id: str) -> tuple[str, str]:
    library, _, stem = scenario_id.partition("/")
    if not library or not stem:
        raise HTTPException(400, f"{scenario_id!r} is not '<library>/<stem>'")
    return library, stem


def _coerce_ops(ops: list[Op], text: str, index: SchemaIndex) -> list[Op]:
    """Give each operation's value the number types the schema expects."""
    try:
        doc: Any = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return ops
    out: list[Op] = []
    for op in ops:
        if op.op == "set":
            node = _child_node(index, op.path, doc)
            out.append(Op(op.op, op.path, index.coerce(node, op.value), op.to))
        elif op.op == "append":
            array = index.node_at(op.path, doc)
            items = array.get("items") if array else None
            out.append(Op(op.op, op.path, index.coerce(items, op.value), op.to))
        else:
            out.append(op)
    return out


def _child_node(index: SchemaIndex, path: tuple[Any, ...], doc: object) -> Mapping[str, Any] | None:
    parent = index.node_at(path[:-1], doc)
    if parent is None:
        return None
    key = path[-1]
    if isinstance(key, int):
        prefix = parent.get("prefixItems")
        return prefix[key] if prefix and key < len(prefix) else parent.get("items")
    props = parent.get("properties", {})
    return props.get(key)


async def _sse(channel: Channel, since: int, request: Request) -> AsyncIterator[str]:
    stream = channel.subscribe(since)
    yield "retry: 2000\n\n"
    while True:
        try:
            event = await asyncio.wait_for(anext(stream), timeout=15)
        except TimeoutError:
            if await request.is_disconnected():
                return
            yield ": keep-alive\n\n"
            continue
        except StopAsyncIteration:
            yield "event: end\ndata: {}\n\n"
            return
        payload = json.dumps(event.data, separators=(",", ":"))
        yield f"id: {event.seq}\nevent: {event.kind}\ndata: {payload}\n\n"


def _sse_response(channel: Channel, since: int, request: Request) -> StreamingResponse:
    return StreamingResponse(
        _sse(channel, since, request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def create_app(settings: Settings | None = None, backend: FleetBackend | None = None) -> FastAPI:
    """Build the console application; ``backend`` defaults to the local Docker backend."""
    settings = settings or Settings.from_env()
    settings.ensure_dirs()
    store = ScenarioStore(settings)
    planner = FirmwarePlanner(settings.repo)
    fleet = backend if backend is not None else LocalFleetBackend(settings)
    runs = RunManager(settings, fleet)
    index = SchemaIndex()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        yield
        await runs.shutdown()

    app = FastAPI(title="orrery console", lifespan=lifespan)
    app.state.settings = settings
    app.state.runs = runs

    @app.exception_handler(LibraryError)
    async def _library_error(_request: Request, exc: LibraryError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.exception_handler(RunError)
    async def _run_error(_request: Request, exc: RunError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.exception_handler(EditError)
    async def _edit_error(_request: Request, exc: EditError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    # ---- reference data ------------------------------------------------------------

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "backend": fleet.name}

    @app.get("/api/schema")
    def schema() -> dict[str, Any]:
        return scenario_schema()

    @app.get("/api/registry")
    def registry() -> dict[str, Any]:
        parts = load_registry()
        return {
            "parts": [
                {
                    "name": p.name,
                    "display": p.display,
                    "bskforge_types": list(p.bskforge_types),
                    "fsw_apps": list(p.fsw_apps),
                }
                for p in parts
            ],
            "apps": [
                {"name": a.name, "baseline": a.baseline, "requires": list(a.requires)}
                for a in load_apps()
            ],
        }

    # ---- scenarios -----------------------------------------------------------------

    @app.get("/api/scenarios")
    def list_scenarios() -> dict[str, Any]:
        return {
            "libraries": [
                {
                    "key": lib.key,
                    "title": lib.title,
                    "writable": lib.writable,
                    "root": str(lib.root),
                }
                for lib in store.libraries.values()
            ],
            "scenarios": store.summaries(),
        }

    @app.get("/api/scenarios/{library}/{stem}")
    def read_scenario(library: str, stem: str) -> dict[str, Any]:
        found = store.read(library, stem)
        return {
            "id": found.id,
            "library": found.library,
            "stem": found.stem,
            "text": found.text,
            "etag": found.etag,
            "writable": found.writable,
        }

    @app.put("/api/scenarios/{library}/{stem}")
    def save_scenario(library: str, stem: str, body: SaveBody) -> dict[str, Any]:
        saved = store.write(library, stem, body.text, if_match=body.etag, create=False)
        return {"id": saved.id, "etag": saved.etag}

    @app.post("/api/scenarios", status_code=201)
    def create_scenario(body: CreateBody) -> dict[str, Any]:
        if body.text is not None:
            text = body.text
        elif body.source:
            text = store.read(*_split_id(body.source)).text
        else:
            text = BLANK_TEMPLATE.format(title=body.stem.replace("_", " "))
        saved = store.write(body.library, body.stem, text, if_match=None, create=True)
        return {"id": saved.id, "etag": saved.etag}

    @app.delete("/api/scenarios/{library}/{stem}", status_code=204)
    def delete_scenario(library: str, stem: str, etag: str | None = None) -> None:
        store.delete(library, stem, if_match=etag)

    # ---- editing and checking ------------------------------------------------------

    @app.post("/api/validate")
    def validate(body: TextBody) -> dict[str, Any]:
        stem = body.stem if STEM.match(body.stem) else "scenario"
        return validate_text(body.text, stem=stem, scratch=settings.scratch_dir).to_json()

    @app.post("/api/edit")
    def edit(body: EditBody) -> dict[str, Any]:
        ops = _coerce_ops(parse_ops(body.ops), body.text, index)
        text = apply_ops(body.text, ops)
        stem = body.stem if STEM.match(body.stem) else "scenario"
        report = validate_text(text, stem=stem, scratch=settings.scratch_dir)
        return {"text": text, "report": report.to_json()}

    @app.post("/api/firmware/plan")
    def firmware_plan(body: TextBody) -> dict[str, Any]:
        stem = body.stem if STEM.match(body.stem) else "scenario"
        try:
            return planner.plan(body.text, stem, settings.scratch_dir).to_json()
        except tomllib.TOMLDecodeError as exc:
            raise HTTPException(422, f"the TOML does not parse: {exc}") from exc
        except FirmwareError as exc:
            raise HTTPException(500, str(exc)) from exc

    # ---- runs ----------------------------------------------------------------------

    @app.get("/api/runs")
    def list_runs() -> dict[str, Any]:
        return {"runs": [r.to_json() for r in runs.records()]}

    @app.post("/api/runs", status_code=201, response_model=None)
    async def start_run(body: RunBody) -> dict[str, Any] | JSONResponse:
        library, stem = _split_id(body.scenario_id)
        found = store.read(library, stem)
        if body.etag is not None and body.etag != found.etag:
            raise HTTPException(409, "the scenario changed on disk: save or reload before flying")
        report = await asyncio.to_thread(
            validate_text, found.text, stem=stem, scratch=settings.scratch_dir
        )
        if not report.ok:
            return JSONResponse(
                {"detail": "the scenario has errors", "report": report.to_json()}, status_code=422
            )
        plan = await asyncio.to_thread(planner.plan, found.text, stem, settings.scratch_dir)
        summary = summarize(found.text)
        duration = None if body.run_until_stopped else (body.duration or summary.get("duration"))
        if duration is None and not body.run_until_stopped:
            raise HTTPException(422, "give a duration, or run until stopped")
        record = await runs.start(
            scenario_id=found.id,
            stem=stem,
            text=found.text,
            summary=summary,
            options=RunOptions(
                duration=float(duration) if duration is not None else None,
                gpu=body.gpu,
                pace=body.pace,
            ),
            firmware=plan.to_json(),
        )
        return record.to_json()

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        return runs.get(run_id).to_json()

    @app.post("/api/runs/{run_id}/stop")
    async def stop_run(run_id: str) -> dict[str, Any]:
        return (await runs.stop(run_id)).to_json()

    @app.delete("/api/runs/{run_id}", status_code=204)
    def delete_run(run_id: str) -> None:
        runs.delete(run_id)

    @app.get("/api/runs/{run_id}/events")
    def run_events(run_id: str, request: Request, since: int = Query(0, ge=0)) -> StreamingResponse:
        last = request.headers.get("last-event-id")
        start = int(last) if last and last.isdigit() else since
        return _sse_response(runs.channel(run_id), start, request)

    @app.get("/api/runs/{run_id}/scenario")
    def run_scenario(run_id: str) -> dict[str, Any]:
        record = runs.get(run_id)
        path = runs.run_dir(run_id) / f"{record.stem}.toml"
        return {"text": path.read_text("utf-8") if path.is_file() else ""}

    @app.get("/api/runs/{run_id}/frames")
    def run_frames(run_id: str) -> dict[str, Any]:
        runs.get(run_id)
        return _frames_json(dump_frames(runs.run_dir(run_id) / "frames"))

    @app.get("/api/runs/{run_id}/frames/{name:path}")
    def run_frame(run_id: str, name: str) -> FileResponse:
        runs.get(run_id)
        return _frame_file(runs.run_dir(run_id) / "frames", name)

    @app.get("/api/events")
    def global_events(request: Request) -> StreamingResponse:
        return _sse_response(runs.updates, 0, request)

    # ---- flight records written by fleet.sh -----------------------------------------

    flights_root = settings.state_dir / "flights"

    def flight_dir(name: str) -> Path:
        if not _FLIGHT.match(name) or not (flights_root / name).is_dir():
            raise HTTPException(404, f"no flight record {name!r}")
        return flights_root / name

    @app.get("/api/flights")
    def list_flights() -> dict[str, Any]:
        out = []
        if flights_root.is_dir():
            for entry in sorted(flights_root.iterdir(), reverse=True):
                if not _FLIGHT.match(entry.name) or not entry.is_dir():
                    continue
                cameras = store_frames(entry / "store")
                out.append(
                    {
                        "name": entry.name,
                        "flight": read_flight_summary(str(entry)),
                        "cameras": {cam: len(frames) for cam, frames in cameras.items()},
                    }
                )
        return {"flights": out}

    @app.get("/api/flights/{name}/frames")
    def flight_frames(name: str) -> dict[str, Any]:
        return _frames_json(store_frames(flight_dir(name) / "store"))

    @app.get("/api/flights/{name}/frames/{frame:path}")
    def flight_frame(name: str, frame: str) -> FileResponse:
        return _frame_file(flight_dir(name) / "store", frame)

    @app.get("/api/flights/{name}/log")
    def flight_log(name: str) -> dict[str, Any]:
        path = flight_dir(name) / "world.log"
        text = path.read_text("utf-8", errors="replace") if path.is_file() else ""
        return {"text": strip_ansi(text)}

    # ---- system --------------------------------------------------------------------

    @app.get("/api/system")
    async def system() -> dict[str, Any]:
        facts = await fleet.describe()
        active = runs.active()
        facts["active_run"] = active.to_json() if active else None
        facts["cfs_core_fetched"] = await asyncio.to_thread(planner.core_fetched)
        facts["paths"] = {
            "repo": str(settings.repo),
            "state": str(settings.state_dir),
            "library": str(settings.library_dir),
        }
        return facts

    @app.post("/api/system/fleet/stop")
    async def stop_foreign_fleet() -> dict[str, Any]:
        if runs.active() is not None:
            raise HTTPException(409, "a console run is active: stop it from its run page")
        rc, out = await fleet.stop_fleet()
        return {"exit_code": rc, "output": out[-4000:]}

    # ---- the web app ---------------------------------------------------------------

    dist = settings.web_dist

    @app.get("/{path:path}", include_in_schema=False)
    def web(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise HTTPException(404)
        if not (dist / "index.html").is_file():
            raise HTTPException(404, "the web app is not built: run `npm run build` in console/web")
        candidate = (dist / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(dist):
            return FileResponse(candidate)
        return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})

    return app


def _frames_json(cameras: dict[str, list[Any]]) -> dict[str, Any]:
    return {
        "cameras": {
            camera: {"count": len(frames), "frames": [f.to_json() for f in frames]}
            for camera, frames in sorted(cameras.items(), key=lambda kv: kv[0])
        }
    }


def _frame_file(root: Path, name: str) -> FileResponse:
    path = resolve_frame(root, name)
    if path is None:
        raise HTTPException(404, f"no frame {name!r}")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "max-age=86400"})
