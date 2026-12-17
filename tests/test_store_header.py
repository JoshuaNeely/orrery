"""``codegen/emit_store`` compiles the scenario's [[store]] rows into a header for the build.

The firmware hash changes with store sizes. A writer with no sized store is rejected before
compiling, duplicating bskforge's schema rule. With no scenario the header declares no store.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from codegen.emit_store import StoreConfigError, render, store_rows, write_header

REPO = Path(__file__).resolve().parents[1]
SCENARIOS = REPO / "sim" / "scenarios"

FORMATION_CAMERA = SCENARIOS / "formation_camera.toml"
TWO_CAMERAS = SCENARIOS / "two_cameras.toml"


def without_store(scenario: Path, tmp_path: Path) -> Path:
    """Write the scenario with its [[store]] rows removed and return the path."""
    text = scenario.read_text().split("\n[[store]]")[0]
    path = tmp_path / scenario.name
    path.write_text(text + "\n")
    assert "[[store]]" not in path.read_text(), "the helper kept the recorder"
    return path


def test_a_recording_vehicle_lands_its_recorder(tmp_path: Path) -> None:
    """A recording scenario's header has a row with its vehicle and both bounds."""
    header = write_header(FORMATION_CAMERA, tmp_path / "orrery_store.h").read_text()
    assert '{"chief", "cam", 67108864ULL, 512U}' in header
    assert "Written for formation_camera.toml: 1 recorder row(s)" in header


def test_two_cameras_share_the_one_row_they_declare() -> None:
    """Two recording cameras on one vehicle share one store row."""
    rows = store_rows(TWO_CAMERAS)
    assert [(vehicle, payload) for vehicle, payload, _, _ in rows] == [("chief", "cam")]
    recording = 2  # [[camera]] blocks with record_rate > 0
    assert len(rows) < recording, "two cameras declared two budgets: the rule regressed"


def test_an_outlet_with_no_recorder_is_refused(tmp_path: Path) -> None:
    """A recording camera with no store raises `StoreConfigError`."""
    with pytest.raises(StoreConfigError, match="no sized recorder"):
        store_rows(without_store(FORMATION_CAMERA, tmp_path))


def test_an_undersized_recorder_is_refused(tmp_path: Path) -> None:
    """A store with zero capacity raises `StoreConfigError`."""
    broken = tmp_path / "zero.toml"
    broken.write_text(
        FORMATION_CAMERA.read_text().replace("capacity_bytes = 67108864", "capacity_bytes = 0")
    )
    with pytest.raises(StoreConfigError, match="not sized"):
        store_rows(broken)


def test_one_recorder_per_vehicle(tmp_path: Path) -> None:
    """Two store rows for one vehicle raise `StoreConfigError`."""
    text = FORMATION_CAMERA.read_text()
    broken = tmp_path / "two_rows.toml"
    broken.write_text(text + "\n" + text[text.index("[[store]]") :])
    with pytest.raises(StoreConfigError, match="two truths"):
        store_rows(broken)


def test_a_recorder_beyond_the_logs_reach_is_refused(tmp_path: Path) -> None:
    """A file capacity beyond the onboard index raises `StoreConfigError`."""
    broken = tmp_path / "wide.toml"
    broken.write_text(
        FORMATION_CAMERA.read_text().replace("capacity_files = 512", "capacity_files = 4096")
    )
    with pytest.raises(StoreConfigError, match="cannot honor its bounds"):
        store_rows(broken)


def test_the_union_default_claims_no_recorder() -> None:
    """With no scenario the header declares no store."""
    header = render([], None)
    assert '{"", "", 0ULL, 0U}' in header
    assert "no vehicle claims a recorder" in header


def test_an_unchanged_store_header_is_not_rewritten(tmp_path: Path) -> None:
    """Writing the same header twice keeps its mtime, so make does not rebuild bsk_link."""
    out = write_header(None, tmp_path / "orrery_store.h")
    first = out.stat().st_mtime_ns
    write_header(None, out)
    assert out.stat().st_mtime_ns == first, "an identical header was rewritten"
