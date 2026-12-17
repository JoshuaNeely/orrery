"""The world agent: run one scenario's Basilisk world and its truth gateways on request.

A run gets a fresh workspace holding the scenario, the renderer record and the
camera stores (the world's ``TMPDIR``). The world
ends at its duration or at its next tick after SIGTERM; the truth gateways are
stopped with it. Logs, facts, stores and the flight track (``sim/track.py``) are served
to the control service. Run-control commands (pause, resume, pace) go to the world's
control socket and apply at its next tick boundary (``sim/run_control.py``).

    python -m services.world
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import shutil
import sys
import tarfile
import threading
import time
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Any

from services.agent import (
    HttpError,
    Process,
    Reply,
    Request,
    Server,
    configure_logging,
    env_int,
    lines_reply,
    require,
    stop_all,
)
from sim.run_control import EVENTS_FILE, send_command
from sim.samples import SAMPLES_FILE, last_sample, link_delays
from sim.track import ACCESS_FILE, HEADER_FILE, ROWS_FILE

log = logging.getLogger("orrery.world")

STEM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
VEHICLE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
STORE = re.compile(r"^cam_store_\w+$")
#: World options a run may pass through, by flag; values are checked by the world itself.
WORLD_FLAGS = {
    "port_base": "--port-base",
    "pointing": "--pointing",
    "equipment_digest": "--equipment-digest",
}
#: The world's stop grace: it finishes the tick it is on and writes its record.
STOP_GRACE = 35
TRUTH = (sys.executable, "-m", "sim.truth_gateway")
#: The most track bytes one request returns; a reader asks again from where it stopped.
TRACK_CHUNK = 4 << 20
#: How long a run-control command may wait for the world's next tick boundary.
CONTROL_TIMEOUT = 30.0


def track_chunk(path: Path, offset: int, limit: int = TRACK_CHUNK, row: int = 0) -> bytes:
    """Return whole records of ``path`` from byte ``offset``, at most ``limit`` bytes.

    A record is ``row`` bytes when ``row`` is set, else one line.
    """
    if offset < 0:
        raise HttpError(HTTPStatus.BAD_REQUEST, "offset must not be negative")
    if not path.is_file():
        return b""
    with path.open("rb") as handle:
        handle.seek(offset)
        data = handle.read(max(limit, row))
    if row:
        return data[: len(data) - len(data) % row]
    end = data.rfind(b"\n")
    return data[: end + 1] if end >= 0 else b""


def track_file(directory: Path, name: str, offset: int) -> bytes:
    """Return whole records of the track file ``name`` from byte ``offset``."""
    if name not in (HEADER_FILE, ROWS_FILE, ACCESS_FILE):
        raise HttpError(HTTPStatus.NOT_FOUND, f"no track file {name!r}")
    if name != ROWS_FILE:
        return track_chunk(directory / name, offset)
    head = track_chunk(directory / HEADER_FILE, 0)
    if not head:
        return b""
    width = int(json.loads(head)["row"]["width"]) * 8
    return track_chunk(directory / name, offset, row=width)


@dataclass(frozen=True)
class Settings:
    """Where runs live and where the API listens."""

    work: Path
    host: str
    port: int

    @classmethod
    def from_env(cls) -> Settings:
        """Read ``ORRERY_WORLD_WORK``, ``HOST`` and ``PORT``."""
        return cls(
            work=Path(os.environ.get("ORRERY_WORLD_WORK", "/var/lib/orrery/world")),
            host=os.environ.get("HOST", "0.0.0.0"),
            port=env_int("PORT", 8491),
        )


class Run:
    """One scenario's world, its truth gateways and its workspace."""

    def __init__(self, root: Path, stem: str, vehicles: list[tuple[str, int]]) -> None:
        """A run keeps everything under ``root``."""
        self.root = root
        self.stem = stem
        self.vehicles = vehicles
        self.world: Process | None = None
        self.truth: dict[str, Process] = {}
        self.argv: list[str] = []
        self.started = time.time()
        self.finished: float | None = None
        # The world's paused state and pace as of its last control reply.
        self.clock: dict[str, Any] = {"paused": False, "pace": None}

    @property
    def scenario(self) -> Path:
        """The scenario file the world flies."""
        return self.root / f"{self.stem}.toml"

    @property
    def track(self) -> Path:
        """The flight track directory the world appends to."""
        return self.root / "track"

    @property
    def stores(self) -> Path:
        """The world's TMPDIR, where camera stores land."""
        return self.root / "tmp"

    @property
    def control_endpoint(self) -> str:
        """The world's run-control socket."""
        return f"ipc://{self.root / 'control.ipc'}"

    @property
    def events(self) -> Path:
        """The applied run-control commands, one JSON line each."""
        return self.root / EVENTS_FILE

    @property
    def samples(self) -> Path:
        """Each spacecraft's truth and FCS mode at every tick."""
        return self.root / SAMPLES_FILE

    def describe(self) -> dict[str, Any]:
        """Return the run's state for an API response."""
        world = self.world.describe() if self.world else None
        return {
            "stem": self.stem,
            "state": "running" if self.world and self.world.running else "finished",
            "world": world,
            "argv": self.argv,
            "started": self.started,
            "finished": self.finished,
            "clock": self.clock,
            "truth": {name: proc.describe() for name, proc in self.truth.items()},
            "stores": sorted(p.name for p in self.stores.glob("cam_store_*") if p.is_dir()),
            "link_delays": link_delays(last_sample(self.samples)),
        }


class World:
    """The single run this agent hosts at a time."""

    def __init__(self, settings: Settings) -> None:
        """Start idle."""
        self.settings = settings
        self.run: Run | None = None
        self.lock = threading.Lock()

    def current(self) -> Run:
        """Return the hosted run, refusing with 404 when there is none."""
        if self.run is None:
            raise HttpError(HTTPStatus.NOT_FOUND, "no run on this world")
        return self.run

    def start(self, body: dict[str, Any]) -> dict[str, Any]:
        """Start a world for the scenario in ``body``, replacing any finished run."""
        stem = require(body, "stem", str)
        text = require(body, "scenario", str)
        raw_vehicles = require(body, "vehicles", list)
        if not STEM.match(stem):
            raise HttpError(HTTPStatus.BAD_REQUEST, f"'{stem}' is not a scenario stem")
        vehicles: list[tuple[str, int]] = []
        for item in raw_vehicles:
            if not isinstance(item, dict) or not VEHICLE.match(str(item.get("name", ""))):
                raise HttpError(HTTPStatus.BAD_REQUEST, "each vehicle needs a name and instance")
            vehicles.append((str(item["name"]), int(item.get("instance", 0))))
        with self.lock:
            if self.run is not None and self.run.world and self.run.world.running:
                raise HttpError(HTTPStatus.CONFLICT, f"the world is flying {self.run.stem}")
            if self.run is not None:
                stop_all(self.run.truth.values(), 5)
            root = self.settings.work / "run"
            shutil.rmtree(root, ignore_errors=True)
            run = Run(root, stem, vehicles)
            run.stores.mkdir(parents=True)
            run.scenario.write_text(text, encoding="utf-8")
            record = body.get("renderer")
            env = {
                **os.environ,
                "OMP_NUM_THREADS": "1",
                "PYTHONUNBUFFERED": "1",
                "TMPDIR": str(run.stores),
            }
            if isinstance(record, dict):
                (root / "renderer.json").write_text(json.dumps(record), encoding="utf-8")
                env["ORRERY_RENDERER_RECORD"] = str(root / "renderer.json")
            render_host = body.get("render_host")
            if isinstance(render_host, str) and render_host:
                env["ORRERY_RENDER_HOST"] = render_host
            link_host = body.get("link_host")
            relay = ["--link-host", link_host] if isinstance(link_host, str) and link_host else []
            run.argv = [*self._argv(run, body), *relay]
            pace = body.get("pace", 1.0)
            run.clock = {"paused": False, "pace": None if pace is None else float(pace)}
            for name, instance in vehicles:
                gateway = Process(
                    f"truth-{name}",
                    [*TRUTH, "--instance", str(instance), "--name", name, *relay],
                    cwd=Path.cwd(),
                    env=env,
                    log_path=root / f"truth-{name}.log",
                )
                gateway.start()
                run.truth[name] = gateway
            run.world = Process(
                "world", run.argv, cwd=Path.cwd(), env=env, log_path=root / "world.log"
            )
            run.world.start()
            threading.Thread(target=self._reap, args=(run,), daemon=True).start()
            self.run = run
            log.info("world: %s with %d spacecraft", stem, len(vehicles))
            return run.describe()

    @staticmethod
    def _argv(run: Run, body: dict[str, Any]) -> list[str]:
        duration = body.get("duration")
        argv = [sys.executable, "-m", "sim.forge_scenario", "--scenario", str(run.scenario)]
        argv += ["--duration", "inf" if duration is None else f"{float(duration):g}", "--zmq"]
        argv += ["--track", str(run.track)]
        argv += ["--control", run.control_endpoint, "--events", str(run.events)]
        argv += ["--samples", str(run.samples)]
        pace = body.get("pace", 1.0)
        if pace is not None:
            argv += ["--pace", f"{float(pace):g}"]
        for key, flag in WORLD_FLAGS.items():
            value = body.get(key)
            if value not in (None, ""):
                argv += [flag, str(value)]
        for part in body.get("equipment_declare", []) or []:
            argv += ["--equipment-declare", str(part)]
        for part in body.get("equipment_hide", []) or []:
            argv += ["--equipment-hide", str(part)]
        for claim in body.get("equipment_declare_id", []) or []:
            argv += ["--equipment-declare-id", str(claim)]
        return argv

    def _reap(self, run: Run) -> None:
        """Stop the truth gateways once the world has exited."""
        assert run.world is not None
        run.world.wait()
        run.finished = time.time()
        stop_all(run.truth.values(), 5)

    def stop(self) -> dict[str, Any]:
        """Ask the world to finish at its next tick; it writes its record on the way out."""
        run = self.current()
        if run.world is not None and run.world.running:
            run.world.stop(grace=STOP_GRACE)
        stop_all(run.truth.values(), 5)
        return run.describe()

    def control(self, command: dict[str, Any]) -> dict[str, Any]:
        """Send a run-control command to the flying world; reply once it is applied."""
        run = self.current()
        if run.world is None or not run.world.running:
            raise HttpError(HTTPStatus.CONFLICT, f"the world is not flying {run.stem}")
        require(command, "kind", str)
        try:
            reply = send_command(run.control_endpoint, command, CONTROL_TIMEOUT)
        except TimeoutError as exc:
            raise HttpError(HTTPStatus.GATEWAY_TIMEOUT, str(exc)) from exc
        if not reply.get("ok"):
            raise HttpError(HTTPStatus.BAD_REQUEST, str(reply.get("error", "refused")))
        if "paused" in reply:
            run.clock = {"paused": bool(reply["paused"]), "pace": reply.get("pace")}
        log.info("world: %s at tick %s", command["kind"], reply.get("tick"))
        return reply

    def store_archive(self, name: str) -> bytes:
        """Return one camera store as an uncompressed tar."""
        run = self.current()
        source = run.stores / name
        if not STORE.match(name) or not source.is_dir():
            raise HttpError(HTTPStatus.NOT_FOUND, f"no camera store {name}")
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as tar:
            tar.add(source, arcname=name)
        return buffer.getvalue()


def build_server(world: World) -> Server:
    """Return the HTTP API over ``world``."""
    server = Server("world")

    @server.route("GET", "/health")
    def health(_: Request) -> Reply:
        flying = world.run is not None and world.run.world is not None and world.run.world.running
        return Reply(json={"service": "world", "ok": True, "flying": flying})

    @server.route("PUT", "/run")
    def start(request: Request) -> Reply:
        return Reply(json=world.start(request.json()))

    @server.route("GET", "/run")
    def show(_: Request) -> Reply:
        return Reply(json=world.current().describe())

    @server.route("POST", "/run/stop")
    def stop(_: Request) -> Reply:
        return Reply(json=world.stop())

    @server.route("POST", "/run/control")
    def control(request: Request) -> Reply:
        return Reply(json=world.control(request.json()))

    @server.route("GET", "/run/events.jsonl")
    def events(_: Request) -> Reply:
        path = world.current().events
        return Reply(body=path.read_bytes() if path.is_file() else b"", content_type="text/plain")

    @server.route("GET", "/run/samples.jsonl")
    def samples(_: Request) -> Reply:
        path = world.current().samples
        if not path.is_file():
            raise HttpError(HTTPStatus.NOT_FOUND, "the run wrote no samples")
        return Reply(file=path, content_type="text/plain")

    @server.route("GET", "/run/log")
    def world_log(request: Request) -> Reply:
        return lines_reply(world.current().world, request.query.get("since"))

    @server.route("GET", "/run/world.log")
    def world_log_file(_: Request) -> Reply:
        return Reply(file=world.current().root / "world.log", content_type="text/plain")

    @server.route("GET", "/run/truth/(?P<vehicle>[a-z0-9][a-z0-9_-]*)/log")
    def truth_log(request: Request) -> Reply:
        return lines_reply(
            world.current().truth.get(request.params["vehicle"]), request.query.get("since")
        )

    @server.route("GET", "/run/track/(?P<name>[a-z0-9.]+)")
    def track(request: Request) -> Reply:
        raw = request.query.get("offset", "0")
        if not raw.isdigit():
            raise HttpError(HTTPStatus.BAD_REQUEST, "offset must be a byte count")
        return Reply(
            body=track_file(world.current().track, request.params["name"], int(raw)),
            content_type="application/octet-stream",
        )

    @server.route("GET", "/run/stores/(?P<name>cam_store_\\w+)\\.tar")
    def store(request: Request) -> Reply:
        return Reply(
            body=world.store_archive(request.params["name"]), content_type="application/x-tar"
        )

    return server


def main() -> None:
    """Serve the world API."""
    configure_logging()
    settings = Settings.from_env()
    build_server(World(settings)).serve(settings.host, settings.port)


if __name__ == "__main__":
    main()
