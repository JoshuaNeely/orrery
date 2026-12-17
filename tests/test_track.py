"""The flight track: every dynamics step of every recorder, its layout, access and header."""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from sim.track import (
    ACCESS_FILE,
    FORMAT,
    HEADER_FILE,
    ROWS_FILE,
    VERSION,
    Camera,
    Recorders,
    Station,
    TrackRecorder,
    camera_boresight,
    header,
    row_width,
)

CENTER = (10.0, 20.0, 30.0)


class FakeRecorder:
    """A Basilisk recorder stand-in: ``times()`` in ns, fields as arrays, ``clear()``."""

    def __init__(self, **fields: float | list[float]) -> None:
        """Record ``fields`` at each step unless a step overrides them."""
        self.fields = fields
        self.ns: list[int] = []
        self.values: dict[str, list] = {name: [] for name in fields}
        self.cleared = 0

    def step(self, ns: int, **overrides: float | list[float]) -> None:
        """Record one step at ``ns``."""
        self.ns.append(ns)
        for name, value in self.fields.items():
            self.values[name].append(overrides.get(name, value))

    def times(self) -> list[int]:
        """Recorded step times in nanoseconds."""
        return list(self.ns)

    def clear(self) -> None:
        """Drop every recorded step."""
        self.ns.clear()
        for name in self.values:
            self.values[name].clear()
        self.cleared += 1

    def __getattr__(self, name: str) -> np.ndarray:
        """A field's recorded values, one per step."""
        if name in ("fields", "values", "ns", "cleared"):
            raise AttributeError(name)
        return np.array(self.values[name], dtype=float)


def _recorders(moon: bool = False, access: bool = False) -> Recorders:
    sc = FakeRecorder(
        r_BN_N=[7e6 + CENTER[0], CENTER[1], CENTER[2]],
        v_BN_N=[0, 7546.1, 0],
        sigma_BN=[0.1, 0.2, 0.3],
    )
    pfix = list(np.eye(3).reshape(-1))
    return Recorders(
        spacecraft=[sc],
        planet=FakeRecorder(J20002Pfix=pfix, PositionVector=list(CENTER)),
        sun=FakeRecorder(PositionVector=[1.5e11, 0, 0]),
        moon=FakeRecorder(PositionVector=[3.844e8, 0, 0]) if moon else None,
        access=[(0, 0, FakeRecorder(hasAccess=0))] if access else [],
    )


def _step(rec: Recorders, ns: int, has: int = 0) -> None:
    for r in rec.all():
        r.step(ns, hasAccess=has) if "hasAccess" in r.fields else r.step(ns)


def _head() -> dict:
    return header(
        scenario="pair",
        central_body="earth",
        radius_m=6378136.6,
        epoch=None,
        dt_s=0.1,
        spacecraft=["chief"],
        stations=[Station("hq", 40.0, -105.0, 1600.0, 5.0)],
    )


def _rows(directory: Path) -> np.ndarray:
    return np.fromfile(directory / ROWS_FILE, dtype="<f8").reshape(-1, row_width(1))


def test_every_recorded_step_becomes_one_row(tmp_path: Path) -> None:
    """Each tick writes every step the recorders hold and clears them."""
    rec = _recorders()
    track = TrackRecorder(tmp_path, _head(), rec)
    for i in range(11):
        _step(rec, i * 100_000_000)
    track.tick()
    for i in range(11, 21):
        _step(rec, i * 100_000_000)
    track.tick()
    track.close()
    times = _rows(tmp_path)[:, 0]
    assert np.allclose(times, np.arange(21) / 10), times
    assert times[12] == 1.2, "times come from integer nanoseconds, so 1.2 s is exact"
    assert rec.planet.cleared >= 2 and not rec.planet.ns


def test_a_row_holds_the_rotation_sun_moon_and_states_relative_to_the_central_body(
    tmp_path: Path,
) -> None:
    """Positions subtract the central body; velocity and attitude are copied as recorded."""
    rec = _recorders(moon=True)
    track = TrackRecorder(tmp_path, _head(), rec, time_origin_s=100.0)
    _step(rec, 0)
    track.close()
    row = _rows(tmp_path)[0]
    assert row[0] == 100.0, "the clock origin shifts the recorded time"
    assert list(row[1:10]) == list(np.eye(3).reshape(-1))
    assert list(row[10:13]) == [1.5e11 - CENTER[0], -CENTER[1], -CENTER[2]]
    assert list(row[13:16]) == [3.844e8 - CENTER[0], -CENTER[1], -CENTER[2]]
    assert list(row[16:19]) == [7e6, 0.0, 0.0]
    assert list(row[19:22]) == [0.0, 7546.1, 0.0]
    assert list(row[22:25]) == [0.1, 0.2, 0.3]


def test_a_world_without_the_moon_records_nan_for_it(tmp_path: Path) -> None:
    """The Moon's columns are NaN and the header says the track has no Moon."""
    rec = _recorders()
    track = TrackRecorder(tmp_path, _head(), rec)
    _step(rec, 0)
    track.close()
    assert all(math.isnan(x) for x in _rows(tmp_path)[0, 13:16])
    assert json.loads((tmp_path / HEADER_FILE).read_text())["moon"] is False


def test_access_is_written_only_when_it_changes(tmp_path: Path) -> None:
    """A step whose access matches the step before adds no line; the first step states it."""
    rec = _recorders(access=True)
    track = TrackRecorder(tmp_path, _head(), rec)
    for i, has in enumerate([0, 0, 1, 1, 1, 0]):
        _step(rec, i * 100_000_000, has=has)
    track.close()
    lines = [json.loads(x) for x in (tmp_path / ACCESS_FILE).read_text().splitlines()]
    assert lines == [
        {"t": 0.0, "pairs": []},
        {"t": 0.2, "pairs": [[0, 0]]},
        {"t": 0.5, "pairs": []},
    ], lines


def test_the_header_names_the_format_layout_and_stations(tmp_path: Path) -> None:
    """The header alone tells a reader how to cut the rows."""
    TrackRecorder(tmp_path, _head(), _recorders()).close()
    head = json.loads((tmp_path / HEADER_FILE).read_text())
    assert head["format"] == FORMAT and head["version"] == VERSION, head
    assert head["dt_s"] == 0.1 and head["spacecraft"] == ["chief"]
    assert head["row"] == {"width": 25, "leading": 16, "per_spacecraft": 9}, head["row"]
    assert head["stations"][0]["name"] == "hq"


def test_the_header_lists_each_camera_with_its_spacecraft_and_boresight() -> None:
    """A viewer draws a camera's boresight from the header alone."""
    head = header(
        scenario="pair",
        central_body="earth",
        radius_m=6378136.6,
        epoch=None,
        dt_s=0.1,
        spacecraft=["chief", "deputy"],
        stations=[],
        cameras=[Camera("camera 1", 1, (0.0, -1.0, 0.0), 0.87)],
    )
    assert head["cameras"] == [
        {"name": "camera 1", "spacecraft": 1, "boresight_B": [0.0, -1.0, 0.0], "fov_rad": 0.87}
    ]


@pytest.mark.parametrize(
    ("sigma", "expected"),
    [
        ((0.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
        # 90 degrees about body x: the camera's z axis lies along body -y.
        ((math.tan(math.pi / 8), 0.0, 0.0), (0.0, -1.0, 0.0)),
        # 90 degrees about body y: the camera's z axis lies along body +x.
        ((0.0, math.tan(math.pi / 8), 0.0), (1.0, 0.0, 0.0)),
    ],
)
def test_a_camera_boresight_is_its_z_axis_in_the_body_frame(
    sigma: tuple[float, float, float], expected: tuple[float, float, float]
) -> None:
    """sigma_CB turns the camera's +z into body components."""
    got = camera_boresight(sigma)
    assert got == pytest.approx(expected, abs=1e-12), got


def test_a_world_lists_its_rendered_cameras_on_their_spacecraft() -> None:
    """pair_cam mounts camera 1 on chief, looking along chief's body +z."""
    from bskforge.loader import load_scenario

    from sim.forge_scenario.world import _ForgeWorld

    config = load_scenario(Path(__file__).parents[1] / "sim" / "scenarios" / "pair_cam.toml")
    world = SimpleNamespace(config=config)
    cameras = _ForgeWorld._track_cameras(world, {"chief": 0, "deputy": 1})  # ty: ignore[invalid-argument-type]
    assert [(c.name, c.spacecraft) for c in cameras] == [("camera 1", 0)], cameras
    assert cameras[0].boresight_B == pytest.approx([0.0, 0.0, 1.0])
    assert cameras[0].fov_rad == pytest.approx(0.8726646)


def test_a_world_records_every_dynamics_step_through_basilisk_recorders(tmp_path: Path) -> None:
    """chief.toml steps dynamics every 0.1 s: two seconds give 21 rows matching the truth."""
    import sim.forge_scenario as fz

    world = fz.ForgeScenario(Path(__file__).parents[1] / "sim" / "scenarios" / "chief.toml")
    world.attach_track(tmp_path)
    world.run_to(2.0)
    truth = world.body.state()
    world.close()
    rows = _rows(tmp_path)
    assert np.allclose(rows[:, 0], np.arange(len(rows)) / 10) and len(rows) >= 20, rows[:, 0]
    planet = world._planet_msg.read()
    center = np.asarray(planet.PositionVector, dtype=float)
    assert np.allclose(rows[-1, 16:19], np.asarray(truth[0]) - center, rtol=0, atol=1e-6)
    assert list(rows[-1, 22:25]) == pytest.approx(truth[2], abs=1e-12)
