"""The world agent turns a run's options into the world's command line."""

from __future__ import annotations

from itertools import pairwise
from pathlib import Path

import pytest

from services.world import Run, World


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
