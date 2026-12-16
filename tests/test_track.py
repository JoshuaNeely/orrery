"""The flight track file: header, sample cadence, frames and the final sample."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from sim.track import FORMAT, Sources, Station, TrackRecorder, header

CENTER = (10.0, 20.0, 30.0)


def _recorder(path: Path, period_s: float = 5.0, r: float = 7.0e6) -> TrackRecorder:
    """A one-spacecraft recorder whose central body sits at CENTER."""
    sources = Sources(
        states=lambda: [
            ((r + CENTER[0], CENTER[1], CENTER[2]), (0.0, 7546.1, 0.0), (0.1, 0.2, 0.3, 0.0))
        ],
        planet=lambda: ([1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0], CENTER),
        sun=lambda: (1.5e11, 0.0, 0.0),
        access=lambda: [(0, 0)],
    )
    head = header(
        scenario="pair",
        central_body="earth",
        radius_m=6378136.6,
        epoch=None,
        period_s=period_s,
        spacecraft=["chief"],
        stations=[Station("hq", 40.0, -105.0, 1600.0, 5.0)],
    )
    return TrackRecorder(path, head, sources, period_s)


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_the_header_names_the_format_spacecraft_and_stations(tmp_path: Path) -> None:
    """The first line describes the file, so a reader needs nothing else."""
    _recorder(tmp_path / "t.ndjson").close()
    head = _lines(tmp_path / "t.ndjson")[0]
    assert head["format"] == FORMAT and head["version"] == 1, head
    assert head["spacecraft"] == ["chief"]
    assert head["stations"][0] == {
        "name": "hq",
        "lat_deg": 40.0,
        "lon_deg": -105.0,
        "alt_m": 1600.0,
        "min_elevation_deg": 5.0,
    }


def test_samples_fall_once_per_period_on_the_period_grid(tmp_path: Path) -> None:
    """Ticks every second record at 0, 5, 10 ... and the close adds the final state."""
    rec = _recorder(tmp_path / "t.ndjson")
    for t in range(13):
        rec.tick(float(t))
    rec.close(12.5)
    times = [line["t"] for line in _lines(tmp_path / "t.ndjson")[1:]]
    assert times == [0.0, 5.0, 10.0, 12.5], times


def test_a_close_at_a_recorded_time_adds_no_duplicate(tmp_path: Path) -> None:
    """The final sample is skipped when the last tick already recorded that time."""
    rec = _recorder(tmp_path / "t.ndjson")
    rec.tick(0.0)
    rec.close(0.0)
    assert [line["t"] for line in _lines(tmp_path / "t.ndjson")[1:]] == [0.0]


def test_positions_are_relative_to_the_central_body(tmp_path: Path) -> None:
    """A sample subtracts the central body's position from the spacecraft and the sun."""
    rec = _recorder(tmp_path / "t.ndjson")
    rec.tick(0.0)
    rec.close()
    sample = _lines(tmp_path / "t.ndjson")[1]
    assert sample["sc"][0][:3] == [7.0e6, 0.0, 0.0], sample["sc"]
    assert sample["sc"][0][3:6] == [0.0, 7546.1, 0.0]
    assert sample["sc"][0][6:] == [0.1, 0.2, 0.3], "the MRP keeps three components"
    assert sample["sun"] == [1.5e11 - CENTER[0], -CENTER[1], -CENTER[2]]
    assert sample["access"] == [[0, 0]]


def test_a_non_finite_state_skips_the_sample_and_keeps_the_file_readable(tmp_path: Path) -> None:
    """JSON has no NaN, so an unrecordable tick is counted and left out."""
    rec = _recorder(tmp_path / "t.ndjson", r=math.nan)
    rec.tick(0.0)
    rec.close()
    assert rec.skipped == 1 and rec.samples == 0
    assert len(_lines(tmp_path / "t.ndjson")) == 1, "only the header remains"


def test_a_period_must_be_positive(tmp_path: Path) -> None:
    """A zero period would record every tick forever."""
    with pytest.raises(ValueError, match="positive"):
        _recorder(tmp_path / "t.ndjson", period_s=0.0)
