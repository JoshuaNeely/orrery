"""Flight track: every spacecraft's truth state, sampled for the console's 3D view.

The file is newline-delimited JSON, appended while the world flies so a reader can tail
it. The first line is the header; every later line is one sample:

    {"t": s, "pfix": [9], "sun": [3], "moon": [3],
     "sc": [[r3, v3, sigma3], ...], "access": [[i, j]]}

Positions and velocities are inertial and relative to the central body; ``pfix`` is the
central body's inertial-to-fixed rotation (row major) as the simulation models it, so the
view places spacecraft over the same ground the simulation does. ``sc`` follows the
header's spacecraft order; ``access`` lists ``[station, spacecraft]`` index pairs in view.
``moon`` appears only when the world's ephemeris has the Moon. The header's ``cameras``
give each camera's boresight in its spacecraft's body frame.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

FORMAT = "orrery-track"
VERSION = 1
#: Sim seconds between samples; the view interpolates between them with the velocities.
DEFAULT_PERIOD_S = 5.0

Vec3 = Sequence[float]


@dataclass(frozen=True)
class Station:
    """A ground station as the header describes it."""

    name: str
    lat_deg: float
    lon_deg: float
    alt_m: float
    min_elevation_deg: float


@dataclass(frozen=True)
class Camera:
    """A camera as the header describes it: its spacecraft index, boresight and field of view."""

    name: str
    spacecraft: int
    boresight_B: Vec3
    fov_rad: float


@dataclass(frozen=True)
class Sources:
    """What a sample reads; each callable returns the state at the current tick."""

    states: Callable[[], list[tuple[Vec3, Vec3, Vec3]]]
    planet: Callable[[], tuple[Sequence[float], Vec3]]
    sun: Callable[[], Vec3]
    access: Callable[[], list[tuple[int, int]]]
    moon: Callable[[], Vec3] | None = None


def camera_boresight(sigma_CB: Vec3) -> list[float]:
    """The camera's +z axis (its boresight) in body components, from the MRP ``sigma_CB``."""
    sx, sy, sz = (float(c) for c in sigma_CB)
    s2 = sx * sx + sy * sy + sz * sz
    d = (1.0 + s2) ** 2
    # Row 3 of [CB] (Basilisk MRP2C) is the camera's z axis written in B.
    return [
        (8 * sx * sz + 4 * sy * (1 - s2)) / d,
        (8 * sy * sz - 4 * sx * (1 - s2)) / d,
        (4 * (-sx * sx - sy * sy + sz * sz) + (1 - s2) ** 2) / d,
    ]


def _round(values: Sequence[float], digits: int) -> list[float]:
    return [round(float(v), digits) for v in values]


class TrackRecorder:
    """Append samples to a track file at most once per ``period_s`` of sim time."""

    def __init__(
        self,
        path: Path,
        header: dict[str, Any],
        sources: Sources,
        period_s: float = DEFAULT_PERIOD_S,
    ) -> None:
        """Open ``path`` and write the header line."""
        if not period_s > 0:
            raise ValueError(f"track period must be positive, got {period_s}")
        self.path = path
        self.sources = sources
        self.period_s = period_s
        self.samples = 0
        self.skipped = 0
        self._next_t: float | None = None
        self._last_t: float | None = None
        self._fh: IO[str] | None = path.open("w", encoding="utf-8")
        self._write({"type": "header", "format": FORMAT, "version": VERSION, **header})

    def tick(self, sim_time_s: float) -> None:
        """Record a sample when ``sim_time_s`` reaches the next sample time."""
        if self._next_t is not None and sim_time_s < self._next_t:
            return
        self.sample(sim_time_s)
        self._next_t = (math.floor(sim_time_s / self.period_s) + 1) * self.period_s

    def sample(self, sim_time_s: float) -> None:
        """Record the state at ``sim_time_s`` unconditionally, once per time."""
        if self._fh is None or sim_time_s == self._last_t:
            return
        pfix, center = self.sources.planet()
        states = self.sources.states()
        sun = self.sources.sun()
        rows = [
            [
                *_round([r[i] - center[i] for i in range(3)], 3),
                *_round(v, 6),
                *_round(sigma[:3], 7),
            ]
            for r, v, sigma in states
        ]
        line = {
            "t": round(float(sim_time_s), 6),
            "pfix": _round(pfix, 12),
            "sun": _round([sun[i] - center[i] for i in range(3)], 0),
            "sc": rows,
            "access": [list(pair) for pair in self.sources.access()],
        }
        if self.sources.moon is not None:
            moon = self.sources.moon()
            line["moon"] = _round([moon[i] - center[i] for i in range(3)], 0)
        try:
            self._write(line)
        except ValueError:
            # A non-finite state would make the file unreadable; the next tick retries.
            self.skipped += 1
            return
        self._last_t = sim_time_s
        self.samples += 1

    def close(self, sim_time_s: float | None = None) -> None:
        """Record the final state at ``sim_time_s`` if given, then close the file."""
        if self._fh is None:
            return
        if sim_time_s is not None:
            self.sample(sim_time_s)
        self._fh.close()
        self._fh = None

    def _write(self, obj: dict[str, Any]) -> None:
        assert self._fh is not None
        text = json.dumps(obj, separators=(",", ":"), allow_nan=False)
        self._fh.write(text + "\n")
        self._fh.flush()


def header(
    *,
    scenario: str,
    central_body: str,
    radius_m: float,
    epoch: str | None,
    period_s: float,
    spacecraft: Sequence[str],
    stations: Sequence[Station],
    cameras: Sequence[Camera] = (),
) -> dict[str, Any]:
    """Return the header fields a track file starts with."""
    return {
        "scenario": scenario,
        "central_body": central_body,
        "radius_m": float(radius_m),
        "epoch": epoch,
        "period_s": float(period_s),
        "spacecraft": list(spacecraft),
        "stations": [
            {
                "name": s.name,
                "lat_deg": s.lat_deg,
                "lon_deg": s.lon_deg,
                "alt_m": s.alt_m,
                "min_elevation_deg": s.min_elevation_deg,
            }
            for s in stations
        ],
        "cameras": [
            {
                "name": c.name,
                "spacecraft": c.spacecraft,
                "boresight_B": _round(c.boresight_B, 9),
                "fov_rad": float(c.fov_rad),
            }
            for c in cameras
        ],
    }
