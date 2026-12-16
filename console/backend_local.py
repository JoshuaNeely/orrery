"""Fly runs on this host's Docker with ``scripts/fleet.sh``: ``up``, then ``wait``, then ``down``.

``fleet.sh up`` writes each spacecraft's startup table, app list and store sizes, and the
``mission`` init service builds stale firmware inside ``orrery-cfs:dev`` before the
spacecraft boot. The console adds no build path of its own; it follows the build and
world containers' logs so the run view can show them.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import signal
from collections.abc import Callable
from typing import Any

from console.config import Settings
from console.runs import Outcome, RunBusy, RunContext, RunError

IMAGES = {
    "orrery-cfs:dev": "flight-software builder and runtime",
    "orrery-bsk:dev": "Basilisk world and truth gateways",
    "orrery-render:dev": "scryer renderer",
}
_EVIDENCE = re.compile(r"\] evidence: (\S+)\s*$")
_LINE_LIMIT = 1 << 20


class LocalFleetBackend:
    """The fleet backend for a single Docker host."""

    name = "local"

    def __init__(self, settings: Settings, runtime: str = "docker") -> None:
        """Run ``fleet.sh`` from ``settings.repo`` against ``runtime``."""
        self.settings = settings
        self.runtime = runtime
        self.script = settings.repo / "scripts" / "fleet.sh"
        self._verbs: dict[str, tuple[str, asyncio.subprocess.Process]] = {}

    # ---- host facts ----------------------------------------------------------------

    async def _capture(self, *args: str, timeout: float = 15) -> tuple[int, str]:
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
        except FileNotFoundError:
            return 127, f"{args[0]} is not installed"
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            return 124, f"{' '.join(args[:2])} did not answer within {timeout:.0f} s"
        return proc.returncode or 0, out.decode("utf-8", errors="replace")

    async def running_fleet(self) -> list[dict[str, str]]:
        """Return the running ``orrery-*`` containers."""
        rc, out = await self._capture(
            self.runtime, "ps", "--filter", "name=^orrery-", "--format", "{{json .}}"
        )
        if rc != 0:
            return []
        rows = []
        for line in out.splitlines():
            with contextlib.suppress(ValueError):
                row = json.loads(line)
                rows.append({"name": row.get("Names", ""), "status": row.get("Status", "")})
        return rows

    async def describe(self) -> dict[str, Any]:
        """Return Docker, image and fleet facts for the system view."""
        rc, version = await self._capture(
            self.runtime, "version", "--format", "{{.Server.Version}}", timeout=10
        )
        docker = {"ok": rc == 0, "detail": version.strip()}
        images = []
        for image, role in IMAGES.items():
            irc, created = await self._capture(
                self.runtime, "image", "inspect", "--format", "{{.Created}}", image
            )
            images.append(
                {
                    "image": image,
                    "role": role,
                    "present": irc == 0,
                    "created": created.strip() if irc == 0 else None,
                }
            )
        return {
            "backend": self.name,
            "docker": docker,
            "images": images,
            "containers": await self.running_fleet() if docker["ok"] else [],
        }

    async def preflight(self) -> None:
        """Refuse to start when Docker is down or a fleet is already flying."""
        rc, detail = await self._capture(self.runtime, "info", "--format", "{{.ServerVersion}}")
        if rc != 0:
            raise RunError(f"Docker is not answering: {detail.strip()[:300]}")
        running = [c["name"] for c in await self.running_fleet()]
        if running:
            raise RunBusy(
                "a fleet is already running on this host ("
                + ", ".join(running)
                + "); stop it from the System page or with scripts/fleet.sh down"
            )

    async def stop_fleet(self) -> tuple[int, str]:
        """Stop whatever fleet is running here (``fleet.sh down``)."""
        env = {**os.environ, "STATE_DIR": str(self.settings.state_dir)}
        proc = await asyncio.create_subprocess_exec(
            "bash",
            str(self.script),
            "down",
            cwd=self.settings.repo,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await proc.communicate()
        return proc.returncode or 0, out.decode("utf-8", errors="replace")

    # ---- one run -------------------------------------------------------------------

    def environment(self, ctx: RunContext) -> dict[str, str]:
        """Return the environment ``fleet.sh`` runs under for ``ctx``."""
        options = ctx.record.options
        dump = "/state/" + str(ctx.frames_dir.relative_to(self.settings.state_dir))
        env = {
            **os.environ,
            "STATE_DIR": str(self.settings.state_dir),
            "DURATION": "inf" if options.duration is None else f"{options.duration:g}",
            "RENDERER": "scryer",
            "SCRYER_ARGS": f"--dump-images {dump}",
            # compose starts the world with this; empty runs it unpaced.
            "ORRERY_PACE_ARG": f"--pace {options.pace:g}" if options.pace else "",
        }
        if options.gpu:
            env["RENDER_GPU"] = options.gpu
        return env

    async def fly(self, ctx: RunContext) -> Outcome:
        """Bring the fleet up, wait for the world to finish, then take it down."""
        env = self.environment(ctx)
        since = ctx.record.created
        followers = [
            asyncio.create_task(
                self._follow(
                    ctx,
                    "orrery-mission-build",
                    "build",
                    since,
                    on_start=lambda: ctx.phase("building"),
                    on_end=lambda code: ctx.phase("booting") if code == 0 else None,
                )
            ),
            asyncio.create_task(
                self._follow(
                    ctx,
                    "orrery-world",
                    "world",
                    since,
                    on_start=lambda: None,
                    on_end=lambda _code: ctx.phase("collecting"),
                )
            ),
        ]
        flight_dir: list[str] = []

        def watch_up(line: str) -> None:
            if "world up (" in line:
                ctx.phase("flying")

        def watch_wait(line: str) -> None:
            if (match := _EVIDENCE.search(line)) is not None:
                flight_dir.append(match.group(1))

        try:
            rc = await self._script(ctx, "up", env, watch_up)
            if ctx.stopping.is_set():
                return Outcome("stopped", exit_code=rc)
            if rc != 0:
                return Outcome(
                    "failed",
                    exit_code=rc,
                    error=f"the fleet did not come up (fleet.sh up exited {rc}): see the log",
                )
            ctx.phase("flying")
            rc = await self._script(ctx, "wait", env, watch_wait)
            found = flight_dir[-1] if flight_dir else None
            if ctx.stopping.is_set():
                return Outcome("stopped", exit_code=rc, flight_dir=found)
            if rc != 0:
                return Outcome(
                    "failed", exit_code=rc, flight_dir=found, error=f"the world exited {rc}"
                )
            return Outcome("succeeded", exit_code=rc, flight_dir=found)
        finally:
            ctx.phase("finishing")
            await asyncio.shield(self._script(ctx, "down", env, lambda _line: None))
            for task in followers:
                task.cancel()
            for task in followers:
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    async def stop(self, ctx: RunContext) -> None:
        """End the launch, or ask the world to stop at a tick boundary and keep its record."""
        current = self._verbs.get(ctx.record.id)
        if current is None:
            return
        verb, proc = current
        if verb == "up":
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
        elif verb == "wait":
            rc, out = await self._capture(
                self.runtime, "stop", "-t", "35", "orrery-world", timeout=60
            )
            if rc != 0:
                ctx.log("console", f"docker stop orrery-world: {out.strip()}")

    async def _script(
        self, ctx: RunContext, verb: str, env: dict[str, str], on_line: Callable[[str], None]
    ) -> int:
        args = ["bash", str(self.script), verb, str(ctx.scenario_path)]
        ctx.log("console", f"$ scripts/fleet.sh {verb} {ctx.scenario_path.name}")
        proc = await asyncio.create_subprocess_exec(
            *args,
            cwd=self.settings.repo,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
            limit=_LINE_LIMIT,
        )
        self._verbs[ctx.record.id] = (verb, proc)
        try:
            assert proc.stdout is not None
            async for raw in proc.stdout:
                line = raw.decode("utf-8", errors="replace").rstrip("\n")
                ctx.log("fleet", line)
                on_line(line)
            return await proc.wait()
        finally:
            if self._verbs.get(ctx.record.id, (None, None))[1] is proc:
                self._verbs.pop(ctx.record.id, None)

    async def _follow(
        self,
        ctx: RunContext,
        container: str,
        source: str,
        since: str,
        *,
        on_start: Callable[[], None],
        on_end: Callable[[int | None], None],
    ) -> None:
        """Stream one container's log for this run, once it starts after ``since``."""
        cutoff = since[:19]
        while True:
            rc, started = await self._capture(
                self.runtime, "inspect", "--format", "{{.State.StartedAt}}", container
            )
            if rc == 0 and started.strip()[:19] >= cutoff:
                break
            await asyncio.sleep(1)
        on_start()
        proc = await asyncio.create_subprocess_exec(
            self.runtime,
            "logs",
            "--follow",
            "--since",
            since,
            container,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            limit=_LINE_LIMIT,
        )
        try:
            assert proc.stdout is not None
            async for raw in proc.stdout:
                ctx.log(source, raw.decode("utf-8", errors="replace"))
            await proc.wait()
        finally:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
        rc, code = await self._capture(
            self.runtime, "inspect", "--format", "{{.State.ExitCode}}", container
        )
        on_end(int(code.strip()) if rc == 0 and code.strip().lstrip("-").isdigit() else None)
