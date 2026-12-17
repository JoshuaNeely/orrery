"""Flight tracks (``sim/track.py``) for the console's Visualize page.

Control mirrors the world's track directory into the run while it flies and copies it into
the flight record. Readers ask for exact rows over a time window, the access changes, or a
path: a spacecraft's positions in a chosen frame, reduced to the recorded steps a polyline
needs to stay within a stated distance of every recorded step. A version 1 track, newline-
delimited JSON, reads as rows at its sample times.
"""

from __future__ import annotations

import bisect
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from sim.track import ACCESS_FILE, HEADER_FILE, LEADING, PER_SPACECRAFT, ROWS_FILE, row_width

TRACK_DIR = "track"
LEGACY_FILE = "track.ndjson"
FRAMES = ("inertial", "fixed", "ric")
#: The most bytes one rows response carries; a reader asks for the rest from where it stopped.
MAX_ROW_BYTES = 8 << 20
#: The most row bytes one path request reads.
MAX_PATH_BYTES = 1 << 30


class TrackError(ValueError):
    """A request the track cannot answer, such as a window too long to reduce at once."""


@dataclass
class TrackData:
    """A track's header, its rows (one per recorded step) and its access changes."""

    header: dict[str, Any]
    rows: np.ndarray
    access: list[dict[str, Any]]

    @property
    def width(self) -> int:
        """Float64 values per row."""
        return int(self.header["row"]["width"])

    def time(self, i: int) -> float:
        """Sim time of row ``i``."""
        return float(self.rows[i, 0])

    def window(self, since: float | None, until: float | None) -> tuple[int, int]:
        """Row indices ``[i0, i1)`` covering ``[since, until]`` plus the rows bracketing it."""
        n = len(self.rows)
        keyed = range(n)
        i0 = 0 if since is None else max(0, bisect.bisect_right(keyed, since, key=self.time) - 1)
        i1 = n if until is None else min(n, bisect.bisect_left(keyed, until, key=self.time) + 1)
        return i0, max(i0, i1)

    def summary(self) -> dict[str, Any]:
        """The header, the recorded time span and the row count."""
        n = len(self.rows)
        span = [self.time(0), self.time(n - 1)] if n else None
        return {"header": self.header, "span": span, "rows": n}


def _whole_lines(path: Path) -> list[bytes]:
    if not path.is_file():
        return []
    data = path.read_bytes()
    end = data.rfind(b"\n")
    return [line for line in data[: end + 1].splitlines() if line.strip()]


_legacy: dict[Path, tuple[tuple[int, int], TrackData]] = {}


def _legacy_track(path: Path) -> TrackData | None:
    """A version 1 track as rows at its sample times; cached until the file changes."""
    stat = path.stat()
    key = (stat.st_mtime_ns, stat.st_size)
    cached = _legacy.get(path)
    if cached and cached[0] == key:
        return cached[1]
    header: dict[str, Any] | None = None
    samples: list[dict[str, Any]] = []
    for raw in _whole_lines(path):
        item = json.loads(raw)
        if item.get("type") == "header":
            header = item
        else:
            samples.append(item)
    if header is None:
        return None
    count = len(header["spacecraft"])
    width = row_width(count)
    rows = np.full((len(samples), width), np.nan)
    access: list[dict[str, Any]] = []
    for i, s in enumerate(samples):
        rows[i, 0] = s["t"]
        rows[i, 1:10] = s["pfix"]
        rows[i, 10:13] = s["sun"]
        if s.get("moon"):
            rows[i, 13:16] = s["moon"]
        for k, sc in enumerate(s["sc"][:count]):
            rows[i, LEADING + PER_SPACECRAFT * k : LEADING + PER_SPACECRAFT * (k + 1)] = sc
        pairs = [list(p) for p in s.get("access", [])]
        if not access or access[-1]["pairs"] != pairs:
            access.append({"t": s["t"], "pairs": pairs})
    period = float(header.get("period_s", 5.0))
    head = {
        **header,
        "dt_s": period,
        "sampled_s": period,
        "moon": any(s.get("moon") for s in samples),
        "row": {"width": width, "leading": LEADING, "per_spacecraft": PER_SPACECRAFT},
    }
    data = TrackData(head, rows, access)
    _legacy[path] = (key, data)
    return data


def open_track(base: Path) -> TrackData | None:
    """The track recorded under a run or flight directory, or None when it has none yet."""
    directory = base / TRACK_DIR
    head_lines = _whole_lines(directory / HEADER_FILE)
    if head_lines:
        header = json.loads(head_lines[0])
        width = int(header["row"]["width"])
        path = directory / ROWS_FILE
        n = path.stat().st_size // (8 * width) if path.is_file() else 0
        rows = (
            np.memmap(path, dtype="<f8", mode="r", shape=(n, width)) if n else np.empty((0, width))
        )
        access = [json.loads(line) for line in _whole_lines(directory / ACCESS_FILE)]
        return TrackData(header, rows, access)
    if (base / LEGACY_FILE).is_file():
        return _legacy_track(base / LEGACY_FILE)
    return None


def has_track(base: Path) -> bool:
    """Whether a run or flight directory holds a track."""
    return (base / TRACK_DIR / HEADER_FILE).is_file() or (base / LEGACY_FILE).is_file()


def rows_bytes(track: TrackData, since: float | None, until: float | None) -> tuple[bytes, int]:
    """The exact rows covering ``[since, until]`` from its start, at most ``MAX_ROW_BYTES``."""
    i0, i1 = track.window(since, until)
    i1 = min(i1, i0 + max(1, MAX_ROW_BYTES // (8 * track.width)))
    block = np.ascontiguousarray(track.rows[i0:i1], dtype="<f8")
    return block.tobytes(), len(block)


def access_events(
    track: TrackData, since: float | None, until: float | None
) -> list[dict[str, Any]]:
    """The access in force at ``since`` and every change up to ``until``."""
    events = track.access
    times = [e["t"] for e in events]
    first = 0 if since is None else max(0, bisect.bisect_right(times, since) - 1)
    last = len(events) if until is None else bisect.bisect_right(times, until)
    return events[first:last]


def positions(block: np.ndarray, frame: str, k: int, ref: int) -> np.ndarray:
    """Spacecraft ``k``'s positions over ``block`` in ``frame``; RIC is relative to ``ref``."""
    at = LEADING + PER_SPACECRAFT * k
    r = block[:, at : at + 3]
    if frame == "inertial":
        return np.array(r)
    if frame == "fixed":
        pfix = block[:, 1:10].reshape(-1, 3, 3)
        return np.einsum("nij,nj->ni", pfix, r)
    at_ref = LEADING + PER_SPACECRAFT * ref
    r_ref = block[:, at_ref : at_ref + 3]
    v_ref = block[:, at_ref + 3 : at_ref + 6]
    with np.errstate(invalid="ignore", divide="ignore"):
        rhat = r_ref / np.linalg.norm(r_ref, axis=1, keepdims=True)
        h = np.cross(r_ref, v_ref)
        chat = h / np.linalg.norm(h, axis=1, keepdims=True)
    ihat = np.cross(chat, rhat)
    d = r - r_ref
    return np.stack(
        [
            np.einsum("ni,ni->n", d, rhat),
            np.einsum("ni,ni->n", d, ihat),
            np.einsum("ni,ni->n", d, chat),
        ],
        axis=1,
    )


def _segment_distance(p: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    ab = b - a
    length2 = np.einsum("ni,ni->n", ab, ab)
    with np.errstate(invalid="ignore", divide="ignore"):
        u = np.clip(np.einsum("ni,ni->n", p - a, ab) / length2, 0.0, 1.0)
    u = np.where(length2 > 0, u, 0.0)
    return np.linalg.norm(p - (a + u[:, None] * ab), axis=1)


@dataclass(frozen=True)
class Follow:
    """A camera following spacecraft ``k`` at ``offset`` from sim time ``since`` to ``until``.

    The offset is in inertial axes in the inertial frame and east-north-up in the fixed frame.
    """

    k: int
    offset: np.ndarray
    since: float
    until: float


def _east_north_up(p: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    up = p / np.linalg.norm(p, axis=1, keepdims=True)
    east = np.cross([0.0, 0.0, 1.0], up)
    east /= np.linalg.norm(east, axis=1, keepdims=True)
    return east, np.cross(up, east), up


def follow_distance(
    p: np.ndarray, t: np.ndarray, followed: np.ndarray, frame: str, follow: Follow
) -> np.ndarray:
    """How close a following camera comes to each point, near the point's own time.

    Within the follow span the camera's path at a step is the line through its place then, along
    its motion; outside it, the camera's place at the nearer end of the span.
    """
    if frame == "fixed":
        east, north, up = _east_north_up(followed)
        o = follow.offset
        eye = followed + east * o[0] + north * o[1] + up * o[2]
    else:
        eye = followed + follow.offset
    inside = (t >= follow.since) & (t <= follow.until)
    ends = np.clip(np.searchsorted(t, [follow.since, follow.until]), 0, len(t) - 1)
    end = np.where(t < follow.since, ends[0], ends[1])
    out = np.linalg.norm(p - eye[end], axis=1)
    if len(t) > 1 and inside.any():
        along = np.gradient(eye, axis=0)
        with np.errstate(invalid="ignore", divide="ignore"):
            along /= np.linalg.norm(along, axis=1, keepdims=True)
        v = p - eye
        perp = v - np.einsum("ni,ni->n", v, along)[:, None] * along
        line = np.linalg.norm(np.where(np.isfinite(perp), perp, v), axis=1)
        out = np.where(inside, line, out)
    return out


#: Points the first, subsampled pass of :func:`simplify` looks at.
SEED_POINTS = 2048


def simplify(points: np.ndarray, allowed: np.ndarray) -> np.ndarray:
    """Indices of the points a polyline keeps so each point lies within its ``allowed`` distance.

    Douglas-Peucker seeded from a subsample's vertices; every point is checked at full resolution.
    """
    n = len(points)
    if n <= 2:
        return np.arange(n)
    seeds = np.array([0, n - 1])
    if n > 2 * SEED_POINTS:
        sample = np.unique(np.r_[np.arange(0, n, n // SEED_POINTS), n - 1])
        seeds = sample[_refine(points[sample], allowed[sample], np.array([0, len(sample) - 1]))]
    return _refine(points, allowed, seeds)


def _refine(points: np.ndarray, allowed: np.ndarray, seeds: np.ndarray) -> np.ndarray:
    """Douglas-Peucker from the sorted vertices ``seeds``, splitting every open segment per pass."""
    x, y, z = (np.ascontiguousarray(points[:, i]) for i in range(3))
    limit = allowed * allowed
    keep = np.zeros(len(points), dtype=bool)
    keep[seeds] = True
    starts, ends = seeds[:-1], seeds[1:]
    while len(starts):
        lengths = ends - starts - 1
        open_ = lengths > 0
        starts, ends, lengths = starts[open_], ends[open_], lengths[open_]
        if not len(starts):
            break
        offsets = np.cumsum(lengths) - lengths
        seg = np.repeat(np.arange(len(starts)), lengths)
        idx = np.arange(len(seg)) + np.repeat(starts + 1 - offsets, lengths)
        a, b = np.repeat(starts, lengths), np.repeat(ends, lengths)
        abx, aby, abz = x[b] - x[a], y[b] - y[a], z[b] - z[a]
        apx, apy, apz = x[idx] - x[a], y[idx] - y[a], z[idx] - z[a]
        length2 = abx * abx + aby * aby + abz * abz
        with np.errstate(invalid="ignore", divide="ignore"):
            u = np.clip((apx * abx + apy * aby + apz * abz) / length2, 0.0, 1.0)
        u[length2 == 0] = 0.0
        dx, dy, dz = apx - u * abx, apy - u * aby, apz - u * abz
        ratio = (dx * dx + dy * dy + dz * dz) / limit[idx]
        worst = np.maximum.reduceat(ratio, offsets)
        # Split each segment at the first point with its worst ratio.
        hits = np.flatnonzero(ratio == worst[seg])
        split = idx[hits[np.r_[True, seg[hits][1:] != seg[hits][:-1]]]]
        over = worst > 1.0
        keep[split[over]] = True
        starts = np.concatenate([starts[over], split[over]])
        ends = np.concatenate([split[over], ends[over]])
    return np.flatnonzero(keep)


def path_arrays(
    track: TrackData,
    frame: str,
    ref: int,
    since: float | None,
    until: float | None,
    tol: float,
    angle: float,
    eye: np.ndarray | None,
    craft: list[int] | None = None,
    follow: Follow | None = None,
) -> list[np.ndarray]:
    """Per spacecraft, ``(t, x, y, z)`` rows of the recorded steps its path keeps.

    A kept polyline passes within ``tol + angle * distance`` of every recorded step in the
    window, the distance to ``eye`` or, nearer, to the camera's path while it follows a
    spacecraft. Non-finite steps are left out.
    """
    if frame not in FRAMES:
        raise TrackError(f"frame must be one of {', '.join(FRAMES)}")
    count = len(track.header["spacecraft"])
    if not 0 <= ref < count:
        raise TrackError(f"ref must name one of the {count} spacecraft")
    i0, i1 = track.window(since, until)
    if (i1 - i0) * track.width * 8 > MAX_PATH_BYTES:
        raise TrackError("window too long to reduce at once; ask for a shorter one")
    block = np.asarray(track.rows[i0:i1], dtype=float)
    t = block[:, 0]
    followed = None
    if follow is not None and eye is not None and angle > 0:
        if frame == "ric" or not 0 <= follow.k < count:
            raise TrackError("follow names a spacecraft, in the inertial or fixed frame")
        followed = positions(block, frame, follow.k, ref)
    out: list[np.ndarray] = []
    for k in range(count):
        if craft is not None and k not in craft:
            out.append(np.empty((0, 4)))
            continue
        p = positions(block, frame, k, ref)
        finite = np.flatnonzero(np.isfinite(p).all(axis=1))
        p, tk = p[finite], t[finite]
        allowed = np.full(len(p), max(tol, 0.0))
        if eye is not None and angle > 0:
            distance = np.linalg.norm(p - eye, axis=1)
            if followed is not None and follow is not None:
                distance = np.minimum(
                    distance, follow_distance(p, tk, followed[finite], frame, follow)
                )
            allowed += angle * distance
        kept = simplify(p, np.maximum(allowed, 1e-9))
        out.append(np.column_stack([tk[kept], p[kept]]))
    return out


def path_bytes(paths: list[np.ndarray]) -> bytes:
    """Paths as little-endian float64: per spacecraft its vertex count, then ``t, x, y, z`` each."""
    parts: list[np.ndarray] = []
    for path in paths:
        parts.append(np.array([len(path)], dtype=float))
        parts.append(path.reshape(-1))
    return np.concatenate(parts).astype("<f8").tobytes() if parts else b""
