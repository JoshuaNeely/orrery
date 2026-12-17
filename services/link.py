"""The link agent: run one ground link emulator per spacecraft of a run (``sim/link_emulator.py``).

Each emulator owns its spacecraft's published ground ports and dials that spacecraft's
gs_tcp on its flight computer. Instructor modes land in a per-spacecraft mode file the
emulator reads at each tick.

    python -m services.link
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import sys
import threading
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
from sim.link_emulator import MODES

log = logging.getLogger("orrery.link")

VEHICLE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
HOST = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]*$")
EMULATOR = (sys.executable, "-m", "sim.link_emulator")


@dataclass(frozen=True)
class Settings:
    """Where runs live and where the API listens."""

    work: Path
    host: str
    port: int

    @classmethod
    def from_env(cls) -> Settings:
        """Read ``ORRERY_LINK_WORK``, ``HOST`` and ``PORT``."""
        return cls(
            work=Path(os.environ.get("ORRERY_LINK_WORK", "/var/lib/orrery/link")),
            host=os.environ.get("HOST", "0.0.0.0"),
            port=env_int("PORT", 8493),
        )


class Links:
    """The emulators of the current run."""

    def __init__(self, settings: Settings) -> None:
        """Start idle."""
        self.settings = settings
        self.root = settings.work / "run"
        self.stem = ""
        self.emulators: dict[str, Process] = {}
        self.modes: dict[str, str] = {}
        self.lock = threading.Lock()

    def mode_file(self, vehicle: str) -> Path:
        """Return the mode file the vehicle's emulator reads."""
        return self.root / "mode" / vehicle

    def describe(self) -> dict[str, Any]:
        """Return every emulator's state and mode."""
        return {
            "stem": self.stem,
            "running": any(p.running for p in self.emulators.values()),
            "links": {
                name: {**proc.describe(), "mode": self.modes.get(name, "enforce")}
                for name, proc in self.emulators.items()
            },
        }

    def start(self, body: dict[str, Any]) -> dict[str, Any]:
        """Start one emulator per spacecraft in ``body``, replacing any earlier run."""
        stem = require(body, "stem", str)
        world_host = require(body, "world_host", str)
        raw = require(body, "vehicles", list)
        if not HOST.match(world_host):
            raise HttpError(HTTPStatus.BAD_REQUEST, f"'{world_host}' is not a host name")
        vehicles: list[tuple[str, int, str]] = []
        for item in raw:
            if not isinstance(item, dict) or not VEHICLE.match(str(item.get("name", ""))):
                raise HttpError(HTTPStatus.BAD_REQUEST, "each vehicle needs a name and instance")
            radio = str(item.get("radio_host", ""))
            if not HOST.match(radio):
                raise HttpError(HTTPStatus.BAD_REQUEST, f"'{radio}' is not a radio host")
            vehicles.append((str(item["name"]), int(item.get("instance", 0)), radio))
        with self.lock:
            stop_all(self.emulators.values(), 5)
            shutil.rmtree(self.root, ignore_errors=True)
            (self.root / "mode").mkdir(parents=True)
            self.stem = stem
            self.emulators = {}
            self.modes = {}
            env = {**os.environ, "PYTHONUNBUFFERED": "1"}
            for name, instance, radio in vehicles:
                proc = Process(
                    f"link-{name}",
                    [
                        *EMULATOR,
                        "--instance",
                        str(instance),
                        "--name",
                        name,
                        "--world-host",
                        world_host,
                        "--radio-host",
                        radio,
                        "--mode-file",
                        str(self.mode_file(name)),
                    ],
                    cwd=Path.cwd(),
                    env=env,
                    log_path=self.root / f"link-{name}.log",
                )
                proc.start()
                self.emulators[name] = proc
            log.info("link: %s with %d spacecraft", stem, len(vehicles))
            return self.describe()

    def stop(self) -> dict[str, Any]:
        """Stop every emulator."""
        with self.lock:
            stop_all(self.emulators.values(), 5)
        return self.describe()

    def set_mode(self, vehicle: str, mode: str, note: str) -> dict[str, Any]:
        """Write the vehicle's instructor mode; its emulator applies it at the next tick."""
        if mode not in MODES:
            raise HttpError(HTTPStatus.BAD_REQUEST, f"mode must be one of {', '.join(MODES)}")
        if vehicle not in self.emulators:
            raise HttpError(HTTPStatus.NOT_FOUND, f"no link for spacecraft {vehicle}")
        target = self.mode_file(vehicle)
        partial = target.with_name(f".{vehicle}")
        partial.write_text(f"{mode}\n{note}\n", encoding="utf-8")
        partial.replace(target)
        self.modes[vehicle] = mode
        return self.describe()


def build_server(links: Links) -> Server:
    """Return the HTTP API over ``links``."""
    server = Server("link")

    @server.route("GET", "/health")
    def health(_: Request) -> Reply:
        running = any(p.running for p in links.emulators.values())
        return Reply(json={"service": "link", "ok": True, "running": running})

    @server.route("PUT", "/run")
    def start(request: Request) -> Reply:
        return Reply(json=links.start(request.json()))

    @server.route("GET", "/run")
    def show(_: Request) -> Reply:
        return Reply(json=links.describe())

    @server.route("POST", "/run/stop")
    def stop(_: Request) -> Reply:
        return Reply(json=links.stop())

    @server.route("PUT", "/run/mode/(?P<vehicle>[a-z0-9][a-z0-9_-]*)")
    def mode(request: Request) -> Reply:
        body = request.json()
        note = body.get("note", "")
        return Reply(
            json=links.set_mode(
                request.params["vehicle"],
                require(body, "mode", str),
                note if isinstance(note, str) else "",
            )
        )

    @server.route("GET", "/run/(?P<vehicle>[a-z0-9][a-z0-9_-]*)/log")
    def link_log(request: Request) -> Reply:
        return lines_reply(
            links.emulators.get(request.params["vehicle"]), request.query.get("since")
        )

    return server


def main() -> None:
    """Serve the link API."""
    configure_logging()
    settings = Settings.from_env()
    build_server(Links(settings)).serve(settings.host, settings.port)


if __name__ == "__main__":
    main()
