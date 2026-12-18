"""The agent toolkit: supervised child processes and a small JSON-over-HTTP server.

Standard library only. A ``Process`` owns one child: its log goes to a file and to
numbered lines a client reads with ``since``. A ``Server`` routes requests by method
and path pattern to handlers that return a ``Reply``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import parse_qs, urlsplit

log = logging.getLogger("orrery.agent")

#: Lines a process keeps in memory for clients; the log file keeps everything.
KEEP_LINES = 5000


class Process:
    """One supervised child process with a numbered, readable log."""

    def __init__(
        self,
        name: str,
        argv: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        log_path: Path,
        first_line: int = 0,
    ) -> None:
        """Describe the child; ``start`` runs it. Its log lines are numbered from ``first_line``."""
        self.name = name
        self.argv = argv
        self.cwd = cwd
        self.env = env
        self.log_path = log_path
        self._lines: deque[tuple[int, str]] = deque(maxlen=KEEP_LINES)
        self._next = first_line
        self._lock = threading.Condition()
        self._proc: subprocess.Popen[bytes] | None = None
        self._reader: threading.Thread | None = None
        self.started: float | None = None
        self.exit_code: int | None = None
        # Set by ``stop``: the child exits because it was asked to.
        self.stopping = False
        # Called on the log thread with the exit code before ``running`` turns false.
        self.on_exit: Callable[[Process, int], None] | None = None

    def start(self) -> None:
        """Start the child in its own process group, logging stdout and stderr together."""
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._proc = subprocess.Popen(
            self.argv,
            cwd=self.cwd,
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        self.started = time.time()
        self._reader = threading.Thread(target=self._read, name=f"log-{self.name}", daemon=True)
        self._reader.start()

    def _read(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        with self.log_path.open("ab") as sink:
            for raw in self._proc.stdout:
                sink.write(raw)
                sink.flush()
                self._append(raw.decode("utf-8", errors="replace").rstrip("\n"))
        code = self._proc.wait()
        if self.on_exit is not None:
            try:
                self.on_exit(self, code)
            except Exception:
                log.exception("%s: exit handler failed", self.name)
        with self._lock:
            self.exit_code = code
            self._lock.notify_all()
        self._append(f"[agent] {self.name} exited {code}")

    def carry(self, old: Process) -> None:
        """Keep ``old``'s log readable, so a reader polling across a relaunch misses nothing."""
        with old._lock:
            kept = list(old._lines)
            after = old._next
        with self._lock:
            self._lines.extend(kept)
            self._next = max(self._next, after)

    def _append(self, text: str) -> None:
        with self._lock:
            self._lines.append((self._next, text))
            self._next += 1
            self._lock.notify_all()

    @property
    def running(self) -> bool:
        """True from ``start`` until the child has exited and its log is drained."""
        return self._proc is not None and self.exit_code is None

    @property
    def pid(self) -> int | None:
        """The child's process id, once started."""
        return self._proc.pid if self._proc is not None else None

    @property
    def next_line(self) -> int:
        """The number the next log line gets."""
        with self._lock:
            return self._next

    def lines(self, since: int = 0) -> tuple[list[str], int]:
        """Return log lines numbered ``since`` and later, and the number to ask for next."""
        with self._lock:
            out = [text for seq, text in self._lines if seq >= since]
            return out, self._next

    def wait_for(self, pattern: re.Pattern[str], timeout: float) -> str | None:
        """Return the first log line matching ``pattern``, or None on timeout or exit."""
        deadline = time.monotonic() + timeout
        seen = 0
        with self._lock:
            while True:
                for seq, text in self._lines:
                    if seq >= seen and pattern.search(text):
                        return text
                seen = self._next
                left = deadline - time.monotonic()
                if left <= 0 or self.exit_code is not None:
                    return None
                self._lock.wait(left)

    def wait(self, timeout: float | None = None) -> int | None:
        """Wait for the child to exit; return its code, or None on timeout."""
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._lock:
            while self.exit_code is None:
                left = None if deadline is None else deadline - time.monotonic()
                if left is not None and left <= 0:
                    return None
                self._lock.wait(left)
            return self.exit_code

    def signal(self, sig: int) -> None:
        """Send ``sig`` to the child's process group, if it is still running."""
        if self._proc is None or self.exit_code is not None:
            return
        try:
            os.killpg(self._proc.pid, sig)
        except ProcessLookupError:
            pass

    def stop(self, grace: float) -> int | None:
        """Ask the child to stop with SIGTERM, then SIGKILL after ``grace`` seconds."""
        self.stopping = True
        self.signal(signal.SIGTERM)
        code = self.wait(grace)
        if code is None:
            self.signal(signal.SIGKILL)
            code = self.wait(10)
        return code

    def describe(self) -> dict[str, Any]:
        """Return the process's state for an API response."""
        return {
            "name": self.name,
            "pid": self.pid,
            "running": self.running,
            "exit_code": self.exit_code,
            "started": self.started,
        }


class HttpError(Exception):
    """A request the handler refuses, with the status and message the client gets."""

    def __init__(self, status: int, message: str) -> None:
        """Carry ``status`` and ``message`` to the response."""
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class Request:
    """What a handler sees of one HTTP request."""

    method: str
    path: str
    params: dict[str, str]
    query: dict[str, str]
    body: bytes
    headers: dict[str, str]

    def json(self) -> dict[str, Any]:
        """Return the body as a JSON object, refusing anything else with 400."""
        try:
            value = json.loads(self.body or b"{}")
        except ValueError as exc:
            raise HttpError(HTTPStatus.BAD_REQUEST, f"body is not JSON: {exc}") from exc
        if not isinstance(value, dict):
            raise HttpError(HTTPStatus.BAD_REQUEST, "body must be a JSON object")
        return value


@dataclass
class Reply:
    """A handler's answer: JSON, bytes, or a file streamed from disk."""

    status: int = HTTPStatus.OK
    json: Any = None
    body: bytes | None = None
    file: Path | None = None
    content_type: str = "application/json"
    headers: dict[str, str] = field(default_factory=dict)


Handler = Callable[[Request], Reply]


class Server:
    """Route requests by method and path pattern; serve them on a thread per request."""

    def __init__(self, name: str) -> None:
        """Name the server for logs and its health answer."""
        self.name = name
        self._routes: list[tuple[str, re.Pattern[str], Handler]] = []

    def route(self, method: str, pattern: str) -> Callable[[Handler], Handler]:
        """Register a handler for ``method`` and a path regex with named groups."""

        def register(handler: Handler) -> Handler:
            self._routes.append((method, re.compile(f"^{pattern}$"), handler))
            return handler

        return register

    def dispatch(self, request: Request) -> Reply:
        """Run the matching handler, mapping refusals and crashes to error replies."""
        allowed = False
        for method, pattern, handler in self._routes:
            match = pattern.match(request.path)
            if match is None:
                continue
            allowed = True
            if method != request.method:
                continue
            request.params = match.groupdict()
            try:
                return handler(request)
            except HttpError as exc:
                return Reply(exc.status, {"error": exc.message})
            except Exception as exc:
                log.exception("%s %s failed", request.method, request.path)
                problem = f"{type(exc).__name__}: {exc}"
                return Reply(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": problem})
        if allowed:
            return Reply(HTTPStatus.METHOD_NOT_ALLOWED, {"error": f"{request.method} not allowed"})
        return Reply(HTTPStatus.NOT_FOUND, {"error": f"no route for {request.path}"})

    def serve(self, host: str, port: int) -> None:
        """Serve until interrupted."""
        server = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _handle(self) -> None:
                parts = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                request = Request(
                    method=self.command,
                    path=parts.path,
                    params={},
                    query={k: v[-1] for k, v in parse_qs(parts.query).items()},
                    body=self.rfile.read(length) if length else b"",
                    headers={k.lower(): v for k, v in self.headers.items()},
                )
                _send(self, server.dispatch(request))

            do_GET = do_POST = do_PUT = do_DELETE = _handle

            def log_message(self, format: str, *args: object) -> None:
                log.debug("%s " + format, self.address_string(), *args)

        httpd = ThreadingHTTPServer((host, port), _Handler)
        httpd.daemon_threads = True
        log.info("%s listening on %s:%d", self.name, host, port)
        try:
            httpd.serve_forever()
        finally:
            httpd.server_close()


def _send(handler: BaseHTTPRequestHandler, reply: Reply) -> None:
    if reply.file is not None:
        size = reply.file.stat().st_size
        handler.send_response(reply.status)
        handler.send_header("Content-Type", reply.content_type)
        handler.send_header("Content-Length", str(size))
        for key, value in reply.headers.items():
            handler.send_header(key, value)
        handler.end_headers()
        with reply.file.open("rb") as source:
            _copy(source, handler.wfile)
        return
    if reply.body is not None:
        payload = reply.body
    else:
        payload = json.dumps(reply.json if reply.json is not None else {}).encode()
    handler.send_response(reply.status)
    handler.send_header("Content-Type", reply.content_type)
    handler.send_header("Content-Length", str(len(payload)))
    for key, value in reply.headers.items():
        handler.send_header(key, value)
    handler.end_headers()
    handler.wfile.write(payload)


def _copy(source: BinaryIO, sink: Any, chunk: int = 1 << 16) -> None:  # noqa: ANN401 - socket file
    while block := source.read(chunk):
        sink.write(block)


def lines_reply(proc: Process | None, since: str | None) -> Reply:
    """Answer a log request for ``proc`` from line ``since``."""
    if proc is None:
        return Reply(json={"lines": [], "next": 0})
    try:
        start = int(since or 0)
    except ValueError as exc:
        raise HttpError(HTTPStatus.BAD_REQUEST, "since must be an integer") from exc
    lines, nxt = proc.lines(start)
    return Reply(json={"lines": lines, "next": nxt})


def require(body: dict[str, Any], key: str, kind: type) -> Any:  # noqa: ANN401 - typed by kind
    """Return ``body[key]`` if it has type ``kind``; otherwise refuse with 400."""
    value = body.get(key)
    if not isinstance(value, kind):
        raise HttpError(HTTPStatus.BAD_REQUEST, f"'{key}' must be a {kind.__name__}")
    return value


def env_int(name: str, default: int) -> int:
    """Read an integer setting from the environment."""
    raw = os.environ.get(name, "")
    return int(raw) if raw.strip() else default


def configure_logging() -> None:
    """Log agent messages to stderr with a timestamp."""
    logging.basicConfig(
        level=os.environ.get("ORRERY_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )


def stop_all(processes: Iterable[Process], grace: float) -> None:
    """Stop every running process, each with ``grace`` seconds before SIGKILL."""
    procs = list(processes)
    for proc in procs:
        proc.signal(signal.SIGTERM)
    deadline = time.monotonic() + grace
    for proc in procs:
        if proc.wait(max(0.0, deadline - time.monotonic())) is None:
            proc.signal(signal.SIGKILL)
            proc.wait(10)
