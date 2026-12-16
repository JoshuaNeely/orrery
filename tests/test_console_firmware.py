"""The console predicts the stamp `scripts/firmware.sh` computes, before anything builds."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from codegen.emit_store import render as render_store
from console.firmware import FirmwarePlanner

REPO = Path(__file__).resolve().parent.parent
GUARD = REPO / "scripts" / "firmware.sh"
SCENARIOS = REPO / "sim" / "scenarios"


def _scratch_repo(tmp_path: Path) -> Path:
    """A git repo with the guard, the cFS pin, one tracked source and one excluded README."""
    repo = tmp_path / "repo"
    mission = repo / "cfs_mission" / "mission"
    (mission / "apps" / "fcs").mkdir(parents=True)
    (repo / "scripts").mkdir()
    shutil.copy(GUARD, repo / "scripts" / "firmware.sh")
    shutil.copy(REPO / "cfs_mission" / "cfs.lock", repo / "cfs_mission" / "cfs.lock")
    (mission / "apps" / "fcs" / "fcs.c").write_text("void fcs(void) {}\n", encoding="utf-8")
    (mission / "README.md").write_text("prose is not hashed\n", encoding="utf-8")
    for args in (
        ["init", "-q"],
        ["-c", "user.email=t@invalid", "-c", "user.name=test", "add", "-A"],
        ["-c", "user.email=t@invalid", "-c", "user.name=test", "commit", "-qm", "fixture"],
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    return repo


def _guard_hash(repo: Path, vehicle: str) -> str:
    result = subprocess.run(
        ["bash", str(repo / "scripts" / "firmware.sh"), "hash"],
        cwd=repo,
        env={**os.environ, "ORRERY_VEHICLE": vehicle},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _land(repo: Path, generated: dict[str, str]) -> None:
    for rel, text in generated.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("apps", [["fcs"], ["fcs", "cam"], []])
def test_the_predicted_stamp_matches_the_guard(tmp_path: Path, apps: list[str]) -> None:
    """With the generated files landed, firmware.sh hashes exactly what the planner predicted."""
    repo = _scratch_repo(tmp_path)
    planner = FirmwarePlanner(repo)
    generated = planner.generated_inputs("chief", apps, render_store([], "pair.toml"))
    predicted = planner.provenance(generated)
    _land(repo, generated)
    assert _guard_hash(repo, "chief") == predicted


def test_the_prediction_follows_tracked_source_edits(tmp_path: Path) -> None:
    """Editing a tracked mission source moves the prediction the way it moves the guard."""
    repo = _scratch_repo(tmp_path)
    planner = FirmwarePlanner(repo)
    generated = planner.generated_inputs("chief", ["fcs"], render_store([], "pair.toml"))
    _land(repo, generated)
    before = planner.provenance(generated)
    source = repo / "cfs_mission" / "mission" / "apps" / "fcs" / "fcs.c"
    source.write_text("void fcs(void) { return; }\n", encoding="utf-8")
    after = planner.provenance(generated)
    assert after != before, "a source edit did not move the predicted stamp"
    assert _guard_hash(repo, "chief") == after


def test_a_vehicle_whose_build_is_missing_plans_a_first_build(tmp_path: Path) -> None:
    """A spacecraft never built on this machine is a build, not a rebuild."""
    text = (SCENARIOS / "pair_cam.toml").read_text(encoding="utf-8")
    renamed = text.replace('name = "deputy"', 'name = "never-built-here"')
    plan = FirmwarePlanner(REPO).plan(renamed, "pair_cam", tmp_path)
    by_name = {v.vehicle: v for v in plan.vehicles}
    assert by_name["never-built-here"].status == "build", by_name["never-built-here"]
    assert plan.needs_build


def test_adding_a_camera_names_the_woken_app() -> None:
    """A camera on a vehicle whose build lacks cam explains the rebuild as '+cam'."""
    planner = FirmwarePlanner(REPO)
    if not planner.stamped("chief"):
        pytest.skip("no chief build on this machine")
    text = (SCENARIOS / "pair_cam.toml").read_text(encoding="utf-8")
    plan = planner.plan(text, "pair_cam", REPO / "state" / "console" / "scratch")
    chief = next(v for v in plan.vehicles if v.vehicle == "chief")
    built = planner.built_apps("chief")
    if built is None or "cam" in built:
        pytest.skip("chief is built with cam here")
    assert chief.status == "rebuild"
    assert "cam" in chief.apps_added


def test_a_cached_build_is_planned_as_a_swap_not_a_build(tmp_path: Path) -> None:
    """When firmware-cache holds a build with the predicted stamp, launching builds nothing."""
    repo = _scratch_repo(tmp_path)
    planner = FirmwarePlanner(repo)
    text = (SCENARIOS / "pair_cam.toml").read_text(encoding="utf-8")
    first = planner.plan(text, "pair_cam", tmp_path / "scratch")
    chief = next(v for v in first.vehicles if v.vehicle == "chief")
    assert chief.status == "build" and chief.predicted, chief
    cached = repo / "cfs_mission" / "mission" / "firmware-cache" / "chief" / chief.predicted
    (cached / "exe" / "cpu1").mkdir(parents=True)
    (cached / "exe" / "cpu1" / "core-cpu1").write_text("", encoding="utf-8")
    (cached / "orrery_firmware.sha").write_text(chief.predicted + "\n", encoding="utf-8")
    again = planner.plan(text, "pair_cam", tmp_path / "scratch")
    by_name = {v.vehicle: v for v in again.vehicles}
    assert by_name["chief"].status == "cached", by_name["chief"]
    assert by_name["deputy"].status == "build", "one vehicle's cache answered for another"
