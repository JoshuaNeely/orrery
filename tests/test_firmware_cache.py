"""`scripts/firmware_cache.sh`: each vehicle's finished builds are kept by stamp and reused.

A scratch git repo stands in for orrery; a "build" is a core-cpu1 file plus a stamp that
`firmware.sh hash` computed, which is what `cfs_mission/build.sh` leaves behind.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
CACHE_SH = REPO / "scripts" / "firmware_cache.sh"


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    """A git repo with the guard, the cache script, the cFS pin and one tracked source."""
    root = tmp_path / "repo"
    mission = root / "cfs_mission" / "mission"
    (mission / "apps" / "fcs").mkdir(parents=True)
    (mission / "orrery_defs").mkdir()
    (root / "scripts").mkdir()
    shutil.copy(REPO / "scripts" / "firmware.sh", root / "scripts" / "firmware.sh")
    shutil.copy(CACHE_SH, root / "scripts" / "firmware_cache.sh")
    shutil.copy(REPO / "cfs_mission" / "cfs.lock", root / "cfs_mission" / "cfs.lock")
    (mission / "apps" / "fcs" / "fcs.c").write_text("void fcs(void) {}\n", encoding="utf-8")
    for args in (
        ["init", "-q"],
        ["-c", "user.email=t@invalid", "-c", "user.name=test", "add", "-A"],
        ["-c", "user.email=t@invalid", "-c", "user.name=test", "commit", "-qm", "fixture"],
    ):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    return root


def _land(repo: Path, apps: str) -> None:
    """Write chief's app-list fragment, as codegen.emit_applist does."""
    frag = repo / "cfs_mission" / "mission" / "orrery_defs" / "mission_applist_chief.cmake"
    frag.write_text(f"set(ORRERY_SCENARIO_APPLIST {apps})\n", encoding="utf-8")


def _cache(repo: Path, *args: str, keep: int = 8) -> str:
    result = subprocess.run(
        ["bash", str(repo / "scripts" / "firmware_cache.sh"), *args],
        cwd=repo,
        env={**os.environ, "ORRERY_FIRMWARE_CACHE_KEEP": str(keep)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _build(repo: Path, marker: str) -> str:
    """Finish chief's build in place: a binary tagged ``marker`` and its stamp."""
    build = repo / "cfs_mission" / "mission" / "build-chief"
    exe = build / "exe" / "cpu1"
    exe.mkdir(parents=True, exist_ok=True)
    (exe / "core-cpu1").write_text(marker, encoding="utf-8")
    (exe / "core-cpu1").chmod(0o755)
    stamp = subprocess.run(
        ["bash", str(repo / "scripts" / "firmware.sh"), "hash"],
        cwd=repo,
        env={**os.environ, "ORRERY_VEHICLE": "chief"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    (build / "orrery_firmware.sha").write_text(stamp + "\n", encoding="utf-8")
    return stamp


def _flying(repo: Path) -> str:
    """Which binary build-chief holds."""
    core = repo / "cfs_mission" / "mission" / "build-chief" / "exe" / "cpu1" / "core-cpu1"
    return core.read_text(encoding="utf-8")


def _cached(repo: Path) -> set[str]:
    root = repo / "cfs_mission" / "mission" / "firmware-cache" / "chief"
    return {p.name for p in root.iterdir()} if root.is_dir() else set()


def test_a_first_launch_builds(repo: Path) -> None:
    """With nothing built, select asks for a build and leaves the app-list marker for it."""
    _land(repo, "fcs")
    assert _cache(repo, "select", "chief").startswith("build ")
    choice = repo / "cfs_mission" / "mission" / "build-chief" / "orrery_applist_choice"
    assert choice.read_text(encoding="utf-8") == "mission_applist_chief.cmake\n"


def test_the_stamp_select_predicts_is_the_stamp_the_build_gets(repo: Path) -> None:
    """The hash select reports for a missing build equals the stamp written after building."""
    _land(repo, "fcs")
    predicted = _cache(repo, "select", "chief").split()[1]
    assert _build(repo, "A").startswith(predicted)
    assert _cache(repo, "select", "chief") == f"current {predicted}"


def test_switching_back_swaps_the_cached_build_in(repo: Path) -> None:
    """A to B rebuilds and keeps A; B to A swaps A back without a build, and keeps B."""
    _land(repo, "fcs")
    _cache(repo, "select", "chief")
    stamp_a = _build(repo, "A")

    _land(repo, "fcs cam")
    assert _cache(repo, "select", "chief").startswith("build ")
    assert _cached(repo) == {stamp_a}, "the finished A build was not kept"
    assert _flying(repo) == "A", "the rebuild must start from the previous tree"
    stamp_b = _build(repo, "B")

    _land(repo, "fcs")
    assert _cache(repo, "select", "chief") == f"cached {stamp_a[:12]}"
    assert _flying(repo) == "A"
    assert _cached(repo) == {stamp_b}

    _land(repo, "fcs cam")
    assert _cache(repo, "select", "chief") == f"cached {stamp_b[:12]}"
    assert _flying(repo) == "B"


def test_a_partial_build_is_never_cached(repo: Path) -> None:
    """A tree with no stamp is not kept, and a cached build replaces it."""
    _land(repo, "fcs")
    _cache(repo, "select", "chief")
    stamp_a = _build(repo, "A")
    _land(repo, "fcs cam")
    _cache(repo, "select", "chief")
    (repo / "cfs_mission" / "mission" / "build-chief" / "orrery_firmware.sha").unlink()
    _land(repo, "fcs")
    assert _cache(repo, "select", "chief") == f"cached {stamp_a[:12]}"
    assert _cached(repo) == set(), "a build with no stamp entered the cache"


def test_the_cache_keeps_the_newest_builds_per_vehicle(repo: Path) -> None:
    """ORRERY_FIRMWARE_CACHE_KEEP bounds how many builds a vehicle keeps."""
    stamps = []
    for apps in ("fcs", "fcs cam", "fcs sc"):
        _land(repo, apps)
        _cache(repo, "select", "chief", keep=1)
        stamps.append(_build(repo, apps))
    _land(repo, "fcs hk")
    _cache(repo, "select", "chief", keep=1)
    assert _cached(repo) == {stamps[-1]}, "older builds outlived the bound"


def test_list_names_each_cached_build(repo: Path) -> None:
    """Listing prints vehicle, short stamp and size for every cached build."""
    _land(repo, "fcs")
    _cache(repo, "select", "chief")
    stamp_a = _build(repo, "A")
    _land(repo, "fcs cam")
    _cache(repo, "select", "chief")
    listed = _cache(repo, "list").split()
    assert listed[:2] == ["chief", stamp_a[:12]], listed
    assert listed[2].endswith("MB"), listed


@pytest.mark.parametrize("vehicle", ["../escape", "Chief", ""])
def test_a_vehicle_name_that_names_no_build_is_refused(repo: Path, vehicle: str) -> None:
    """Selecting refuses names that are not build directory names."""
    result = subprocess.run(
        ["bash", str(repo / "scripts" / "firmware_cache.sh"), "select", vehicle],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert not (repo / "cfs_mission" / "mission" / "firmware-cache").exists()
