"""Reading a flight track: exact windows, access changes, reduced paths and the version 1 format."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from control import track
from sim.track import ACCESS_FILE, HEADER_FILE, ROWS_FILE, row_width

R = 6.9e6
N = 1.1e-3  # orbit rate, rad/s


def write_track(base: Path, times: np.ndarray, count: int = 2, partial: bool = False) -> None:
    """A track of ``count`` spacecraft on circular orbits, the second 100 m ahead in-track."""
    directory = base / track.TRACK_DIR
    directory.mkdir(parents=True, exist_ok=True)
    width = row_width(count)
    head = {"format": "orrery-track", "version": 2, "spacecraft": [f"sc{k}" for k in range(count)]}
    head["row"] = {"width": width, "leading": 16, "per_spacecraft": 9}
    (directory / HEADER_FILE).write_text(json.dumps(head) + "\n")
    rows = np.zeros((len(times), width))
    rows[:, 0] = times
    angle = N * times
    pfix = np.zeros((len(times), 3, 3))
    pfix[:, 0, 0] = pfix[:, 1, 1] = np.cos(7.29e-5 * times)
    pfix[:, 0, 1] = np.sin(7.29e-5 * times)
    pfix[:, 1, 0] = -pfix[:, 0, 1]
    pfix[:, 2, 2] = 1
    rows[:, 1:10] = pfix.reshape(-1, 9)
    for k in range(count):
        a = angle + k * 100 / R
        at = 16 + 9 * k
        rows[:, at : at + 3] = np.column_stack([R * np.cos(a), R * np.sin(a), 0 * a])
        rows[:, at + 3 : at + 6] = np.column_stack([-R * N * np.sin(a), R * N * np.cos(a), 0 * a])
    data = rows.astype("<f8").tobytes()
    (directory / ROWS_FILE).write_bytes(data + (data[:20] if partial else b""))
    (directory / ACCESS_FILE).write_text(
        '{"t":0.0,"pairs":[]}\n{"t":3.0,"pairs":[[0,1]]}\n{"t":7.0,"pairs":[]}\n{"t":9'
    )


def test_a_window_holds_its_rows_and_the_rows_bracketing_it(tmp_path: Path) -> None:
    """Rows on each side of the window let a reader interpolate at its edges."""
    write_track(tmp_path, np.arange(101) / 10)
    data = track.open_track(tmp_path)
    assert data is not None
    i0, i1 = data.window(2.05, 3.05)
    assert [data.time(i) for i in (i0, i1 - 1)] == [2.0, 3.1], (i0, i1)
    body, count = track.rows_bytes(data, 2.05, 3.05)
    rows = np.frombuffer(body, dtype="<f8").reshape(count, data.width)
    assert rows[0, 0] == 2.0 and rows[-1, 0] == 3.1 and count == 12


def test_a_half_written_row_is_left_until_it_is_whole(tmp_path: Path) -> None:
    """A reader following a live track sees only whole rows and whole access lines."""
    write_track(tmp_path, np.arange(10) / 10, partial=True)
    data = track.open_track(tmp_path)
    assert data is not None
    assert len(data.rows) == 10 and data.summary()["span"] == [0.0, 0.9]
    assert [e["t"] for e in data.access] == [0.0, 3.0, 7.0], "the unfinished line waits"


def test_access_starts_with_the_state_in_force_at_the_window(tmp_path: Path) -> None:
    """A window starting mid-contact includes the change that began it."""
    write_track(tmp_path, np.arange(10) / 10)
    data = track.open_track(tmp_path)
    assert data is not None
    assert track.access_events(data, 4.0, 8.0) == [
        {"t": 3.0, "pairs": [[0, 1]]},
        {"t": 7.0, "pairs": []},
    ]


def test_a_reduced_path_stays_within_its_tolerance_of_every_recorded_step(tmp_path: Path) -> None:
    """A 90-minute orbit at 0.1 s steps reduces to far fewer vertices, all recorded steps."""
    times = np.arange(54_000) / 10
    write_track(tmp_path, times)
    data = track.open_track(tmp_path)
    assert data is not None
    for frame in ("inertial", "fixed"):
        path = track.path_arrays(data, frame, 0, None, None, 50.0, 0.0, None)[0]
        assert 10 < len(path) < 2000, (frame, len(path))
        assert np.isin(path[:, 0], times).all(), "every vertex is a recorded step"
        full = track.positions(np.asarray(data.rows), frame, 0, 0)
        seg = np.clip(np.searchsorted(path[:, 0], times, side="right") - 1, 0, len(path) - 2)
        error = track._segment_distance(full, path[seg, 1:], path[seg + 1, 1:])
        assert error.max() <= 50.0, (frame, error.max())


def test_an_angular_tolerance_keeps_more_vertices_near_the_eye(tmp_path: Path) -> None:
    """Steps near the eye must lie within a smaller distance than steps far from it."""
    times = np.arange(54_000) / 10
    write_track(tmp_path, times)
    data = track.open_track(tmp_path)
    assert data is not None
    eye = np.array([R + 1000.0, 0.0, 0.0])
    path = track.path_arrays(data, "inertial", 0, None, None, 0.0, 1e-4, eye)[0]
    near = np.linalg.norm(path[:, 1:] - eye, axis=1) < 200e3
    gaps = np.diff(path[:, 0])
    assert gaps[near[:-1]].mean() < gaps[~near[:-1]].mean() / 10, "denser near the eye"


def test_a_following_camera_bounds_each_step_by_how_close_the_camera_passes(
    tmp_path: Path,
) -> None:
    """Each step lies within ``angle`` times the camera's closest pass over the follow span."""
    times = np.arange(54_000) / 10
    write_track(tmp_path, times)
    data = track.open_track(tmp_path)
    assert data is not None
    offset = np.array([-2000.0, 1500.0, 800.0])
    follow = track.Follow(0, offset, 1000.0, 2000.0)
    camera = track.positions(np.asarray(data.rows), "inertial", 0, 0) + offset
    eye = camera[10_000]
    angle = 1e-4
    path = track.path_arrays(data, "inertial", 0, None, None, 0.0, angle, eye, None, follow)[0]
    full = track.positions(np.asarray(data.rows), "inertial", 0, 0)
    seg = np.clip(np.searchsorted(path[:, 0], times, side="right") - 1, 0, len(path) - 2)
    off = track._segment_distance(full, path[seg, 1:], path[seg + 1, 1:])
    span = camera[10_000:20_001]
    probe = np.arange(0, len(full), 97)
    closest = np.array([np.linalg.norm(span - full[i], axis=1).min() for i in probe])
    worst = np.max(off[probe] / (angle * closest))
    assert worst <= 1.0 + 1e-6, f"a step lies {worst:.3f} times its bound"
    standing = track.path_arrays(data, "inertial", 0, None, None, 0.0, angle, eye)[0]
    assert len(path) > len(standing), f"following keeps more steps: {len(path)} vs {len(standing)}"


def test_follow_names_a_spacecraft_outside_the_ric_frame(tmp_path: Path) -> None:
    """A follow in the RIC frame, or of a spacecraft that is not there, is refused."""
    write_track(tmp_path, np.arange(100) / 10)
    data = track.open_track(tmp_path)
    assert data is not None
    eye = np.zeros(3)
    for frame, k in (("ric", 0), ("inertial", 5)):
        follow = track.Follow(k, np.zeros(3), 0.0, 5.0)
        with pytest.raises(track.TrackError):
            track.path_arrays(data, frame, 0, None, None, 0.0, 1e-4, eye, None, follow)


def test_ric_positions_are_relative_to_the_reference(tmp_path: Path) -> None:
    """The second spacecraft sits 100 m ahead in-track of the first."""
    write_track(tmp_path, np.arange(10) / 10)
    data = track.open_track(tmp_path)
    assert data is not None
    ric = track.positions(np.asarray(data.rows), "ric", 1, 0)
    assert np.allclose(ric[:, 1], 100.0, atol=1e-3) and np.allclose(ric[:, [0, 2]], 0, atol=1e-3)


def test_path_bytes_lead_each_spacecraft_with_its_vertex_count() -> None:
    """A reader walks the buffer: count, then that many t, x, y, z."""
    paths = [np.array([[0.0, 1, 2, 3], [1.0, 4, 5, 6]]), np.empty((0, 4))]
    values = np.frombuffer(track.path_bytes(paths), dtype="<f8")
    assert list(values) == [2, 0, 1, 2, 3, 1, 4, 5, 6, 0]


def test_a_path_refuses_an_unknown_frame_or_reference(tmp_path: Path) -> None:
    """Bad requests name what was wrong instead of returning an empty path."""
    write_track(tmp_path, np.arange(10) / 10)
    data = track.open_track(tmp_path)
    assert data is not None
    with pytest.raises(track.TrackError, match="frame"):
        track.path_arrays(data, "galactic", 0, None, None, 1.0, 0.0, None)
    with pytest.raises(track.TrackError, match="ref"):
        track.path_arrays(data, "ric", 5, None, None, 1.0, 0.0, None)


def test_a_version_1_track_reads_as_rows_at_its_sample_times(tmp_path: Path) -> None:
    """A newline-delimited track keeps its samples and states its sample period."""
    lines = [{"type": "header", "spacecraft": ["chief"], "period_s": 5.0}]
    for i in range(3):
        lines.append(
            {
                "t": 5.0 * i,
                "pfix": list(np.eye(3).reshape(-1)),
                "sun": [1.5e11, 0, 0],
                "sc": [[7e6, 0, 0, 0, 7546, 0, 0, 0, 0]],
                "access": [[0, 0]] if i == 1 else [],
            }
        )
    (tmp_path / track.LEGACY_FILE).write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    data = track.open_track(tmp_path)
    assert data is not None and track.has_track(tmp_path)
    assert list(data.rows[:, 0]) == [0.0, 5.0, 10.0] and data.rows[1, 16] == 7e6
    assert data.header["sampled_s"] == 5.0 and data.header["moon"] is False
    assert [e["t"] for e in data.access] == [0.0, 5.0, 10.0]


def test_a_directory_without_a_track_reads_as_none(tmp_path: Path) -> None:
    """A run that has not recorded yet answers with nothing rather than failing."""
    assert track.open_track(tmp_path) is None and not track.has_track(tmp_path)
