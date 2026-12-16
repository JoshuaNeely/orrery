"""Per-vehicle cFS build list (`codegen/emit_applist`): derived from the scenario's startup list.

Each vehicle gets its own fragment and build directory. Core-shipped apps stay outside the
fragment, the cmake all-parts fallback equals the app inventory, unmet `requires` are rejected
as at startup, and the startup table can only start apps the build compiled.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from codegen.emit_applist import (
    APPLIST_FRAGMENT,
    fragment_path,
    render,
    sweep_fragment,
    vehicle_apps,
    write_fragment,
)
from codegen.emit_startup import StartupTableError, load_apps, select_apps
from sim.parts import REPO, load_registry

DEFS = REPO / "cfs_mission" / "mission" / "orrery_defs"
TARGETS = DEFS / "targets.cmake"
GEN_STARTUP = DEFS / "generate_startup.cmake"
SCENARIOS = REPO / "sim" / "scenarios"


def _names(scenario: str, vehicle: str = "chief") -> list[str]:
    """Return the apps one vehicle compiles for a shipped scenario."""
    return vehicle_apps(load_apps(), load_registry(), SCENARIOS / scenario, vehicle)


# --- build list follows the startup list ---------------------------------------


def test_the_camera_is_built_only_for_the_vehicle_that_grew_it() -> None:
    """Only vehicles with a camera compile cam."""
    assert "cam" in _names("camera_ops.toml")
    assert "cam" in _names("camera_downlink.toml")
    # The GEO pair mounts cameras on both vehicles.
    assert "cam" in _names("pair_ops.toml"), "the GEO pairs declared cameras"
    for bare in ("chief.toml",):
        assert "cam" not in _names(bare), f"{bare} built an app nobody mounted"


def test_moving_an_app_between_vehicles_moves_it_between_fleet_firmware(tmp_path: Path) -> None:
    """Moving the camera mount between vehicles moves cam between their build lists."""
    text = (SCENARIOS / "camera_ops.toml").read_text(encoding="utf-8")
    apps, parts = load_apps(), load_registry()

    on_chief = tmp_path / "camera_on_chief.toml"
    on_chief.write_text(text + '\n[[spacecraft]]\nname = "deputy"\n', encoding="utf-8")
    assert "cam" in vehicle_apps(apps, parts, on_chief, "chief")
    assert "cam" not in vehicle_apps(apps, parts, on_chief, "deputy"), (
        "a build built the camera its vehicle does not carry"
    )

    on_deputy = tmp_path / "camera_on_deputy.toml"
    on_deputy.write_text(
        text.replace('name = "chief"', 'name = "deputy"', 1).replace(
            'parent = "chief"', 'parent = "deputy"', 1
        )
        + '\n[[spacecraft]]\nname = "chief"\n',
        encoding="utf-8",
    )
    assert "cam" in vehicle_apps(apps, parts, on_deputy, "deputy")
    assert "cam" not in vehicle_apps(apps, parts, on_deputy, "chief")


# --- app inventory ---------------------------------------------------------------


def test_core_shipped_apps_are_outside_the_cut() -> None:
    """Core-shipped apps (cfe_assert, sch_lab) never appear in a scenario fragment."""
    shipped = {row.name for row in load_apps() if row.core_shipped}
    assert shipped == {"cfe_assert", "sch_lab"}
    for scenario in ("chief.toml", "camera_ops.toml"):
        assert not shipped & set(_names(scenario))


def test_the_all_parts_fallback_is_the_registry() -> None:
    """targets.cmake's all-parts fallback equals the mission-built apps in the inventory.

    The core-shipped rows are exactly what the per-CPU list adds.
    """
    literal = re.search(r"set\(ORRERY_SCENARIO_APPLIST\s+([^)]+)\)", TARGETS.read_text("utf-8"))
    assert literal, "targets.cmake lost its all-parts fallback"
    rows = load_apps()
    assert set(literal.group(1).split()) == {row.name for row in rows if not row.core_shipped}
    cpu = re.search(r"SET\(cpu1_APPLIST ([^)]+)\)", TARGETS.read_text("utf-8"))
    assert cpu, "targets.cmake lost its per-CPU app list"
    assert {row.name for row in rows if row.core_shipped} - {"cfe_assert"} == set(
        cpu.group(1).split()
    )


# --- dependency checks ------------------------------------------------------------


def test_the_build_check_speaks_the_boot_check_sentence(tmp_path: Path) -> None:
    """An app whose required app is not declared is rejected before cmake runs."""
    apps = tmp_path / "apps.toml"
    apps.write_text(
        '[[app]]\nname = "bee"\nclass = "CFE_APP"\nentry = "BEE_AppMain"\nshort = "BEE"\n'
        'priority = 60\nstack = 32768\nwhen = "declared"\nrequires = ["crow"]\n\n'
        '[[app]]\nname = "crow"\nclass = "CFE_APP"\nentry = "CROW_AppMain"\nshort = "CROW"\n'
        'priority = 61\nstack = 32768\nwhen = "declared"\n',
        encoding="utf-8",
    )
    parts = tmp_path / "parts.toml"
    parts.write_text(
        '[[part]]\nname = "buzz"\ndisplay = "a part that brings the bee"\n'
        'bskforge_type = "flower"\nzmq_topic = "BUZZ"\neds_container = "LINK/Buzz"\n'
        'container_bytes = 8\ntopic_offset = 300\ntopic_name = "LINK_BUZZ_TLM_TOPICID"\n'
        'mid_name = "LINK_BUZZ_TLM"\nconsumer = "bsk_link"\nfsw_apps = ["bee"]\n\n'
        '[[part]]\nname = "flock"\ndisplay = "a part that brings the crow"\n'
        'bskforge_type = "tree"\nzmq_topic = "FLOCK"\neds_container = "LINK/Flock"\n'
        'container_bytes = 8\ntopic_offset = 301\ntopic_name = "LINK_FLOCK_TLM_TOPICID"\n'
        'mid_name = "LINK_FLOCK_TLM"\nconsumer = "bsk_link"\nfsw_apps = ["crow"]\n',
        encoding="utf-8",
    )
    scenario = tmp_path / "garden.toml"
    scenario.write_text(
        '[[spacecraft]]\nname = "chief"\n\n[[spacecraft.sensors]]\ntype = "flower"\n',
        encoding="utf-8",
    )
    with pytest.raises(StartupTableError, match=r"bee.*requires.*crow"):
        vehicle_apps(load_apps(apps, load_registry(parts)), load_registry(parts), scenario, "chief")


# --- fragment file -------------------------------------------------------------------


def test_the_fragment_is_idempotent_and_swept_clean(tmp_path: Path) -> None:
    """Writing a fragment twice gives identical bytes and sweeping removes it."""
    out = tmp_path / "mission_applist_chief.cmake"
    scenario = SCENARIOS / "camera_ops.toml"
    write_fragment(scenario, "chief", path=out)
    once = out.read_text(encoding="utf-8")
    write_fragment(scenario, "chief", path=out)
    assert out.read_text(encoding="utf-8") == once
    assert once.startswith("# AUTO-GENERATED by codegen/emit_applist - DO NOT EDIT")
    assert "cam" in once
    sweep_fragment(out)
    assert not out.exists()
    sweep_fragment(out)  # sweeping a missing fragment is a no-op


def test_the_module_answers_when_the_check_calls_it(tmp_path: Path) -> None:
    """``python -m codegen.emit_applist`` prints what it wrote and ``--sweep`` exits 0."""
    out = tmp_path / "mission_applist_chief.cmake"
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "codegen.emit_applist",
            "--scenario",
            str(SCENARIOS / "camera_ops.toml"),
            "--vehicle",
            "chief",
            "--out",
            str(out),
        ],
        capture_output=True,
        text=True,
        cwd=REPO,
    )
    assert done.returncode == 0, done.stderr
    assert "camera_ops.toml" in done.stdout
    assert out.exists()
    swept = subprocess.run(
        [sys.executable, "-m", "codegen.emit_applist", "--sweep", "--out", str(out)],
        capture_output=True,
        text=True,
        cwd=REPO,
    )
    assert swept.returncode == 0, swept.stderr
    assert not out.exists()


def test_the_module_refuses_a_world_with_no_vehicle(tmp_path: Path) -> None:
    """Writing a fragment without ``--vehicle`` exits 2."""
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "codegen.emit_applist",
            "--scenario",
            str(SCENARIOS / "camera_ops.toml"),
            "--out",
            str(tmp_path / "mission_applist.cmake"),
        ],
        capture_output=True,
        text=True,
        cwd=REPO,
    )
    assert done.returncode == 2
    assert "--vehicle" in done.stderr


def test_the_fragment_names_no_scenario(tmp_path: Path) -> None:
    """Fragments depend on the app set, not the scenario name.

    A renamed copy of pair_ops renders identically; chief.toml's different app set does not.
    """
    pair = SCENARIOS / "pair_ops.toml"
    copied = tmp_path / "pair_twice.toml"
    copied.write_text(pair.read_text(encoding="utf-8"))
    apps, parts = load_apps(), load_registry()
    a = render(vehicle_apps(apps, parts, pair, "chief"), "chief")
    b = render(vehicle_apps(apps, parts, copied, "chief"), "chief")
    assert a == b
    chief = render(vehicle_apps(apps, parts, SCENARIOS / "chief.toml", "chief"), "chief")
    assert chief != a


# --- startup table ---------------------------------------------------------------------


def test_the_build_table_can_only_wake_what_the_list_built() -> None:
    """generate_startup.cmake filters every mission app record on the build list, not cfe_assert."""
    cmake = GEN_STARTUP.read_text(encoding="utf-8")
    assert "list (FIND ARGN ${APP} SHOULD_START)" in cmake
    gated = re.search(r"foreach \(APP ([^)]+)\)", cmake)
    assert gated, "the presence check lost its app list"
    assert "cam" in gated.group(1).split()
    assert cmake.count('"CFE_APP, cam,') == 1
    assert "LINE_cfe_assert" in cmake


# --- firmware hash ----------------------------------------------------------------------


def test_the_written_fragment_moves_the_provenance_stamp() -> None:
    """scripts/firmware.sh hashes the fragment, so the hash changes with the build list.

    The fragment is untracked, so the test restores whatever was there.
    """

    def _guard(verb: str) -> str:
        done = subprocess.run(
            ["bash", str(REPO / "scripts" / "firmware.sh"), verb],
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, "ORRERY_VEHICLE": "chief"},
        )
        return done.stdout

    frag = DEFS / "mission_applist_chief.cmake"
    had = frag.read_text(encoding="utf-8") if frag.exists() else None
    try:
        write_fragment(SCENARIOS / "chief.toml", "chief")
        assert "mission_applist_chief.cmake" in _guard("inputs")
        cut = _guard("hash")
        write_fragment(SCENARIOS / "camera_ops.toml", "chief")
        assert cut != _guard("hash"), "the stamp ignored a changed build list"
    finally:
        if had is not None:
            frag.write_text(had, encoding="utf-8")
        else:
            frag.unlink(missing_ok=True)


# --- one fragment per vehicle --------


def test_the_camera_is_compiled_only_for_the_vehicle_that_mounted_it() -> None:
    """In pair_cam only chief compiles cam, and deputy's list is a subset of chief's."""
    apps, parts = load_apps(), load_registry()
    world = SCENARIOS / "pair_cam.toml"
    chief = vehicle_apps(apps, parts, world, "chief")
    deputy = vehicle_apps(apps, parts, world, "deputy")
    assert "cam" in chief
    assert "cam" not in deputy, "a build built an app its vehicle never mounted"
    assert set(deputy) < set(chief), "the bare vehicle must be a subset, not a different story"


def test_a_build_list_is_the_boot_list_minus_core(tmp_path: Path) -> None:
    """Each vehicle's build list equals its non-core startup list."""
    apps, parts = load_apps(), load_registry()
    world = SCENARIOS / "pair_cam.toml"
    for vehicle in ("chief", "deputy"):
        rows = select_apps(apps, parts, world, vehicle)
        boots = {row.name for row in rows if not row.core_shipped}
        assert set(vehicle_apps(apps, parts, world, vehicle)) == boots


def test_a_build_header_names_the_rule_that_governs_it(tmp_path: Path) -> None:
    """A per-vehicle fragment header states that the build fails when it is absent."""
    header = render(["fcs"], vehicle="chief")
    assert "REFUSES when it is absent" in header
    assert "all-parts list" in header


def test_fragment_names_are_checked_before_any_path(tmp_path: Path) -> None:
    """Invalid vehicle names are rejected before forming a fragment path."""
    for bad in ("Chief", "chief vehicle", "chief/", "", "-chief"):
        with pytest.raises(StartupTableError):
            fragment_path(bad)
    assert fragment_path() == APPLIST_FRAGMENT
    assert fragment_path("chief").name == "mission_applist_chief.cmake"


def test_a_vehicle_the_world_never_wrote_refuses(tmp_path: Path) -> None:
    """A vehicle not in the scenario raises the same error as startup selection."""
    with pytest.raises(StartupTableError, match=r"no \[\[spacecraft\]\]"):
        vehicle_apps(load_apps(), load_registry(), SCENARIOS / "pair_cam.toml", "ghost")


def test_write_and_sweep_round_trip_one_build(tmp_path: Path) -> None:
    """A per-vehicle fragment is written with its header and swept on its own."""
    out = tmp_path / "mission_applist_chief.cmake"
    write_fragment(SCENARIOS / "pair_cam.toml", path=out, vehicle="chief")
    assert "REFUSES when it is absent" in out.read_text(encoding="utf-8")
    sweep_fragment(out)
    assert not out.exists()


def test_sweep_all_clears_every_build_and_the_fallback_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`sweep_all_fragments` removes every fragment and nothing else."""
    import codegen.emit_applist as ea

    monkeypatch.setattr(ea, "DEFS", tmp_path)
    keep = tmp_path / "targets.cmake"
    keep.write_text("# untouched\n", encoding="utf-8")
    for name in ("mission_applist.cmake", "mission_applist_chief.cmake"):
        (tmp_path / name).write_text("set(ORRERY_SCENARIO_APPLIST fcs)\n", encoding="utf-8")
    swept = ea.sweep_all_fragments()
    assert swept == ["mission_applist.cmake", "mission_applist_chief.cmake"]
    assert not list(tmp_path.glob("mission_applist*.cmake"))
    assert keep.exists()


def test_targets_cmake_binds_a_build_to_its_named_fragment() -> None:
    """targets.cmake reads the fragment named by a marker file and fails if it is absent.

    A ``-D`` option does not reach cFS's per-CPU cmake invocation, hence the marker file.
    """
    text = TARGETS.read_text(encoding="utf-8")
    assert re.search(r'set\(ORRERY_APPLIST_FILE "mission_applist\.cmake"\)', text)
    assert "orrery_applist_choice" in text
    assert "${MISSION_BINARY_DIR}/orrery_applist_choice" in text
    assert "never falls back to the union" in text
    assert re.search(r"FATAL_ERROR", text)
