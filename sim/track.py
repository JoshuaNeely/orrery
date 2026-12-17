"""Flight track: every spacecraft's truth at every dynamics step, for the console's views.

A track is a directory the world appends to while it flies, so a reader can follow it:

    track.json    the header: spacecraft, stations, cameras, step and row layout
    track.f64     one little-endian float64 row per dynamics step
    access.ndjson ``{"t": s, "pairs": [[station, spacecraft], ...]}`` each time access changes

A row is ``t, pfix[9], sun[3], moon[3]`` then ``r[3], v[3], sigma[3]`` per spacecraft in
header order. Positions are inertial and relative to the central body; ``pfix`` is its
inertial-to-fixed rotation, row major. ``moon`` is NaN when the ephemeris has no Moon.
Values come from Basilisk message recorders on the dynamics task, unrounded.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

import numpy as np

FORMAT = "orrery-track"
VERSION = 2
HEADER_FILE = "track.json"
ROWS_FILE = "track.f64"
ACCESS_FILE = "access.ndjson"
#: Columns before the spacecraft: t, pfix, sun, moon.
LEADING = 16
#: Columns per spacecraft: r, v, sigma.
PER_SPACECRAFT = 9

Vec3 = Sequence[float]


def row_width(spacecraft: int) -> int:
    """Float64 values in one row for ``spacecraft`` spacecraft."""
    return LEADING + PER_SPACECRAFT * spacecraft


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


@dataclass
class Recorders:
    """Basilisk message recorders, all on the dynamics task so they share step times."""

    spacecraft: list[Any]
    planet: Any
    sun: Any
    moon: Any | None = None
    #: ``(station, spacecraft, recorder)`` per ground-access message.
    access: list[tuple[int, int, Any]] = field(default_factory=list)

    def all(self) -> list[Any]:
        """Every recorder, for adding to the task and clearing."""
        extra = [self.moon] if self.moon is not None else []
        return [*self.spacecraft, self.planet, self.sun, *extra, *(r for _, _, r in self.access)]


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


def _field(recorder: Any, name: str, n: int, width: int) -> np.ndarray:  # noqa: ANN401 - Basilisk recorder
    """Recorder field ``name`` as an ``(n, width)`` float array."""
    return np.asarray(getattr(recorder, name), dtype=float).reshape(n, width)


class TrackRecorder:
    """Drain the recorders into the track directory; call ``tick`` after each control tick."""

    def __init__(
        self,
        directory: Path,
        head: dict[str, Any],
        recorders: Recorders,
        time_origin_s: float = 0.0,
    ) -> None:
        """Create the directory and write the header."""
        self.directory = directory
        self.recorders = recorders
        self.time_origin_s = time_origin_s
        self.width = row_width(len(recorders.spacecraft))
        self.rows = 0
        self._access: list[list[int]] | None = None
        directory.mkdir(parents=True, exist_ok=True)
        meta = {
            "format": FORMAT,
            "version": VERSION,
            **head,
            "moon": recorders.moon is not None,
            "row": {"width": self.width, "leading": LEADING, "per_spacecraft": PER_SPACECRAFT},
        }
        (directory / HEADER_FILE).write_text(json.dumps(meta, separators=(",", ":")) + "\n")
        self._rows: IO[bytes] | None = (directory / ROWS_FILE).open("wb")
        self._pairs: IO[str] | None = (directory / ACCESS_FILE).open("w", encoding="utf-8")

    def tick(self, _sim_time_s: float = 0.0) -> None:
        """Write every step recorded since the last call, then clear the recorders."""
        if self._rows is None:
            return
        ns = np.asarray(self.recorders.planet.times(), dtype=np.int64)
        if len(ns):
            self._write_rows(ns)
            self._write_access(ns)
        for r in self.recorders.all():
            r.clear()

    def _write_rows(self, ns: np.ndarray) -> None:
        rec = self.recorders
        n = len(ns)
        out = np.empty((n, self.width), dtype="<f8")
        out[:, 0] = self.time_origin_s + ns / 1e9
        out[:, 1:10] = _field(rec.planet, "J20002Pfix", n, 9)
        center = _field(rec.planet, "PositionVector", n, 3)
        out[:, 10:13] = _field(rec.sun, "PositionVector", n, 3) - center
        out[:, 13:16] = (
            _field(rec.moon, "PositionVector", n, 3) - center if rec.moon is not None else np.nan
        )
        for k, sc in enumerate(rec.spacecraft):
            at = LEADING + PER_SPACECRAFT * k
            out[:, at : at + 3] = _field(sc, "r_BN_N", n, 3) - center
            out[:, at + 3 : at + 6] = _field(sc, "v_BN_N", n, 3)
            out[:, at + 6 : at + 9] = _field(sc, "sigma_BN", n, 3)
        assert self._rows is not None
        self._rows.write(out.tobytes())
        self._rows.flush()
        self.rows += n

    def _write_access(self, ns: np.ndarray) -> None:
        rec = self.recorders
        n = len(ns)
        assert self._pairs is not None
        flags = [np.asarray(r.hasAccess, dtype=int).reshape(n) for _, _, r in rec.access]
        for i in range(n):
            pairs = [[s, k] for (s, k, _), f in zip(rec.access, flags, strict=True) if f[i]]
            if pairs == self._access:
                continue
            self._access = pairs
            t = self.time_origin_s + int(ns[i]) / 1e9
            self._pairs.write(json.dumps({"t": t, "pairs": pairs}, separators=(",", ":")) + "\n")
        self._pairs.flush()

    def close(self) -> None:
        """Write the steps left since the last tick and close the files."""
        if self._rows is None:
            return
        self.tick()
        self._rows.close()
        self._rows = None
        assert self._pairs is not None
        self._pairs.close()
        self._pairs = None


def header(
    *,
    scenario: str,
    central_body: str,
    radius_m: float,
    epoch: str | None,
    dt_s: float,
    spacecraft: Sequence[str],
    stations: Sequence[Station],
    cameras: Sequence[Camera] = (),
) -> dict[str, Any]:
    """Return the scenario fields of a track header."""
    return {
        "scenario": scenario,
        "central_body": central_body,
        "radius_m": float(radius_m),
        "epoch": epoch,
        "dt_s": float(dt_s),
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
                "boresight_B": [float(x) for x in c.boresight_B],
                "fov_rad": float(c.fov_rad),
            }
            for c in cameras
        ],
    }
