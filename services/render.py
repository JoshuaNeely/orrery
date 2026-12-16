"""The render agent: run scryer for one run at a time and serve the frames it dumps.

scryer keeps its scene and its dump directory for its lifetime, so each run starts
a fresh scryer on an empty frame directory. Readiness is a listening socket in
``/proc/net/tcp``: a probe connection would break the world's first request.

    python3 -m services.render
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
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
)

log = logging.getLogger("orrery.render")

FRAME = re.compile(r"^\d+-cam-?\d+\.png$")
#: TCP state LISTEN in /proc/net/tcp.
LISTEN = "0A"


@dataclass(frozen=True)
class Settings:
    """Where scryer lives, the port it binds and where frames land."""

    scryer: Path
    assets: Path
    scene_port: int
    device: str
    work: Path
    host: str
    port: int

    @classmethod
    def from_env(cls) -> Settings:
        """Read the scryer paths, scene port, device label and API address."""
        return cls(
            scryer=Path(os.environ.get("SCRYER_BIN", "/usr/local/bin/scryer")),
            assets=Path(os.environ.get("SCRYER_ASSETS", "/opt/scryer/assets")),
            scene_port=env_int("ORRERY_SCENE_PORT", 5556),
            device=os.environ.get("ORRERY_RENDER_DEVICE", "software (lavapipe)"),
            work=Path(os.environ.get("ORRERY_RENDER_WORK", "/var/lib/orrery/render")),
            host=os.environ.get("HOST", "0.0.0.0"),
            port=env_int("PORT", 8492),
        )


def listening(port: int, table: Path = Path("/proc/net/tcp")) -> bool:
    """True when some socket in ``table`` listens on ``port``."""
    want = f":{port:04X}"
    for line in table.read_text().splitlines()[1:]:
        fields = line.split()
        if len(fields) > 3 and fields[1].endswith(want) and fields[3] == LISTEN:
            return True
    return False


class Renderer:
    """The scryer process of the current run."""

    def __init__(self, settings: Settings) -> None:
        """Start idle."""
        self.settings = settings
        self.process: Process | None = None
        self.lock = threading.Lock()
        self._identity: dict[str, Any] | None = None

    @property
    def frames(self) -> Path:
        """Where scryer dumps this run's frames."""
        return self.settings.work / "frames"

    def identity(self) -> dict[str, Any]:
        """Return the renderer record a flight manifest carries."""
        if self._identity is None:
            facts: dict[str, str] = {}
            version = Path(os.environ.get("SCRYER_VERSION_FILE", "/opt/scryer/VERSION"))
            if version.is_file():
                for line in version.read_text(encoding="utf-8").splitlines():
                    key, _, value = line.partition("=")
                    facts[key.strip()] = value.strip()
            binary = self.settings.scryer
            self._identity = {
                "name": "scryer",
                "version": facts.get("version", "unknown"),
                "commit": facts.get("commit", "unknown"),
                "binary": str(binary),
                "sha256": hashlib.sha256(binary.read_bytes()).hexdigest()
                if binary.is_file()
                else "unknown",
                "port": self.settings.scene_port,
                "backend": "service",
                "device": self.settings.device,
            }
        return self._identity

    def start(self, timeout: float = 30) -> dict[str, Any]:
        """Start a fresh scryer on an empty frame directory and wait until it listens."""
        with self.lock:
            self._stop()
            shutil.rmtree(self.frames, ignore_errors=True)
            self.frames.mkdir(parents=True)
            port = self.settings.scene_port
            if listening(port):
                raise HttpError(HTTPStatus.CONFLICT, f"tcp/{port} already has a listener")
            self.process = Process(
                "scryer",
                [
                    str(self.settings.scryer),
                    *("--bind", f"tcp://0.0.0.0:{port}"),
                    *("--assets", str(self.settings.assets)),
                    *("--dump-images", str(self.frames)),
                ],
                cwd=self.settings.work,
                env=dict(os.environ),
                log_path=self.settings.work / "scryer.log",
            )
            self.process.start()
            deadline = time.monotonic() + timeout
            while not listening(port):
                if not self.process.running:
                    tail = self.process.lines()[0][-5:]
                    raise HttpError(
                        HTTPStatus.BAD_GATEWAY, "scryer exited before binding: " + " | ".join(tail)
                    )
                if time.monotonic() > deadline:
                    self.process.stop(grace=2)
                    raise HttpError(
                        HTTPStatus.GATEWAY_TIMEOUT, f"scryer bound nothing on tcp/{port}"
                    )
                time.sleep(0.25)
            log.info("scryer listening on tcp/%d", port)
            return self.describe()

    def _stop(self) -> None:
        if self.process is not None and self.process.running:
            # scryer ignores SIGTERM; the grace only covers a future build that honours it.
            self.process.stop(grace=2)

    def stop(self) -> dict[str, Any]:
        """Stop scryer and keep the frames for collection."""
        with self.lock:
            self._stop()
            return self.describe()

    def describe(self) -> dict[str, Any]:
        """Return the renderer's state for an API response."""
        running = self.process is not None and self.process.running
        return {
            "state": "running" if running else ("exited" if self.process else "idle"),
            "process": self.process.describe() if self.process else None,
            "record": self.identity(),
            "frames": len(self.frame_names()),
        }

    def frame_names(self) -> list[str]:
        """Return the frame file names dumped so far."""
        if not self.frames.is_dir():
            return []
        return sorted(p.name for p in self.frames.iterdir() if FRAME.match(p.name))


def build_server(renderer: Renderer) -> Server:
    """Return the HTTP API over ``renderer``."""
    server = Server("render")

    @server.route("GET", "/health")
    def health(_: Request) -> Reply:
        return Reply(json={"service": "render", "ok": renderer.settings.scryer.is_file()})

    @server.route("GET", "/run")
    def show(_: Request) -> Reply:
        return Reply(json=renderer.describe())

    @server.route("PUT", "/run")
    def start(_: Request) -> Reply:
        return Reply(json=renderer.start())

    @server.route("POST", "/run/stop")
    def stop(_: Request) -> Reply:
        return Reply(json=renderer.stop())

    @server.route("GET", "/run/log")
    def scryer_log(request: Request) -> Reply:
        return lines_reply(renderer.process, request.query.get("since"))

    @server.route("GET", "/frames")
    def frames(_: Request) -> Reply:
        return Reply(json={"frames": renderer.frame_names()})

    @server.route("GET", "/frames/(?P<name>\\d+-cam-?\\d+\\.png)")
    def frame(request: Request) -> Reply:
        path = renderer.frames / request.params["name"]
        if not path.is_file():
            raise HttpError(HTTPStatus.NOT_FOUND, "no such frame")
        return Reply(file=path, content_type="image/png")

    return server


def main() -> None:
    """Serve the render API."""
    configure_logging()
    settings = Settings.from_env()
    settings.work.mkdir(parents=True, exist_ok=True)
    build_server(Renderer(settings)).serve(settings.host, settings.port)


if __name__ == "__main__":
    main()
