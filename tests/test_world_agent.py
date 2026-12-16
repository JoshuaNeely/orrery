"""The world agent turns a run's options into the world's command line."""

from __future__ import annotations

from itertools import pairwise
from pathlib import Path

import pytest

from services.world import Run, World, track_chunk


def _argv(tmp_path: Path, **body: object) -> list[str]:
    return World._argv(Run(tmp_path, "pair_ops", [("chief", 0)]), body)


@pytest.mark.parametrize(
    ("body", "want", "absent"),
    [
        ({"duration": 30, "pace": 12.5}, [("--duration", "30"), ("--pace", "12.5")], []),
        ({"duration": None, "pace": None}, [("--duration", "inf")], ["--pace"]),
        ({"duration": 5}, [("--duration", "5"), ("--pace", "1")], []),
    ],
)
def test_duration_and_pace_reach_the_world(
    tmp_path: Path, body: dict, want: list[tuple[str, str]], absent: list[str]
) -> None:
    """None means until stopped or unpaced; an omitted pace is real time."""
    argv = _argv(tmp_path, **body)
    pairs = list(pairwise(argv))
    for pair in want:
        assert pair in pairs, f"{pair} missing from {argv}"
    for flag in absent:
        assert flag not in argv, f"{flag} reached an unpaced world: {argv}"


def test_world_options_and_equipment_tests_become_flags(tmp_path: Path) -> None:
    """Pointing and every equipment-handshake option reach the world as its own flags."""
    argv = _argv(
        tmp_path,
        duration=5,
        pointing="deputy:chief:0",
        equipment_declare=["gnss"],
        equipment_hide=["imu", "st"],
        equipment_declare_id=["gnss=7"],
        equipment_digest="deadbeef",
    )
    pairs = list(pairwise(argv))
    for pair in [
        ("--pointing", "deputy:chief:0"),
        ("--equipment-declare", "gnss"),
        ("--equipment-hide", "imu"),
        ("--equipment-hide", "st"),
        ("--equipment-declare-id", "gnss=7"),
        ("--equipment-digest", "deadbeef"),
    ]:
        assert pair in pairs, f"{pair} missing from {argv}"


def test_every_world_records_its_track_in_the_run(tmp_path: Path) -> None:
    """The world appends its flight track to the run's track file."""
    argv = _argv(tmp_path, duration=5)
    assert ("--track", str(tmp_path / "track.ndjson")) in list(pairwise(argv)), argv


def test_a_track_chunk_holds_only_whole_lines(tmp_path: Path) -> None:
    """A reader tailing the track never sees a half-written line and resumes where it stopped."""
    path = tmp_path / "track.ndjson"
    path.write_bytes(b'{"a":1}\n{"b":2}\n{"c":')
    first = track_chunk(path, 0)
    assert first == b'{"a":1}\n{"b":2}\n', first
    assert track_chunk(path, len(first)) == b"", "the unfinished line waits"
    assert track_chunk(path, 0, limit=10) == b'{"a":1}\n', "a capped chunk ends at a line"
    assert track_chunk(tmp_path / "missing.ndjson", 0) == b""
