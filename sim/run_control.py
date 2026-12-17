"""The world's run-control channel: commands from the instructor, applied between ticks.

The world binds a ZMQ REP socket and serves it only at tick boundaries, so a command never
lands inside a tick. A request is one JSON object with a ``kind``; the reply comes once the
command is applied and names the tick it applied at. Every applied command is printed to
the world log and appended to the events file as one JSON line.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import zmq

#: The events file name, in the world's workspace and in the flight record.
EVENTS_FILE = "events.jsonl"

Handler = Callable[[dict[str, Any]], dict[str, Any]]


class Refused(ValueError):
    """A command the world will not apply; the message goes back to the caller."""


class RunControl:
    """A REP socket served between ticks, a handler per command kind and the events file."""

    def __init__(self, endpoint: str, events: Path | None = None) -> None:
        """Bind ``endpoint``; applied commands are appended to ``events`` when given."""
        self.handlers: dict[str, Handler] = {}
        self.events = events
        self.applied = 0
        self._sock = zmq.Context.instance().socket(zmq.REP)
        self._sock.setsockopt(zmq.LINGER, 0)
        self._sock.bind(endpoint)

    def register(self, kind: str, handler: Handler) -> None:
        """Route commands of ``kind`` to ``handler``, which returns the reply's fields."""
        self.handlers[kind] = handler

    def serve(self, tick: int, sim_time_s: float, timeout_s: float = 0.0) -> int:
        """Answer every waiting request, waiting up to ``timeout_s`` for the first one.

        Returns how many requests were answered.
        """
        answered = 0
        wait_ms = max(0, int(timeout_s * 1000))
        while self._sock.poll(wait_ms if answered == 0 else 0, zmq.POLLIN):
            raw = self._sock.recv()
            self._sock.send_string(json.dumps(self._apply(raw, tick, sim_time_s)))
            answered += 1
        return answered

    def _apply(self, raw: bytes, tick: int, sim_time_s: float) -> dict[str, Any]:
        """Run one request's handler and return its reply."""
        where = {"tick": tick, "sim_time_s": sim_time_s}
        try:
            command = json.loads(raw)
            if not isinstance(command, dict):
                raise Refused("a command is a JSON object")
            kind = command.get("kind")
            handler = self.handlers.get(kind) if isinstance(kind, str) else None
            if handler is None:
                raise Refused(f"unknown command kind {kind!r}; known: {sorted(self.handlers)}")
            result = handler(command)
        except (ValueError, TypeError) as exc:
            print(f"control: tick {tick} refused: {exc}", flush=True)
            return {"ok": False, "error": str(exc), **where}
        self.applied += 1
        args = {k: v for k, v in command.items() if k != "kind"}
        event = {"kind": kind, "args": args, "result": result, **where, "wall_utc": time.time()}
        detail = " ".join(f"{k}={v}" for k, v in result.items())
        print(f"control: tick {tick} t={sim_time_s:.3f} s {kind} {detail}".rstrip(), flush=True)
        if self.events is not None:
            with self.events.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, separators=(",", ":")) + "\n")
        return {"ok": True, "kind": kind, **result, **where}

    def close(self) -> None:
        """Release the socket."""
        self._sock.close()


def send_command(endpoint: str, command: dict[str, Any], timeout_s: float) -> dict[str, Any]:
    """Send one command to a world's control socket and return its reply.

    Raises ``TimeoutError`` when the world does not reach a tick boundary in time.
    """
    sock = zmq.Context.instance().socket(zmq.REQ)
    sock.setsockopt(zmq.LINGER, 0)
    try:
        sock.connect(endpoint)
        sock.send_string(json.dumps(command))
        if not sock.poll(int(timeout_s * 1000), zmq.POLLIN):
            raise TimeoutError(f"the world did not reach a tick boundary within {timeout_s:g} s")
        return json.loads(sock.recv())
    finally:
        sock.close()
