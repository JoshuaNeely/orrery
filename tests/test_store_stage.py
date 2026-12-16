"""scripts/store_stage.sh clears a vehicle's onboard store (`/cf/img` and manifests) before boot.

The store lives in the host build tree and survives `down`, so without the sweep a new run
inherits old files. Both fleet.sh `up` and the container boot script call the sweep, because
a launcher that runs the container directly never goes through `up`. The sweep runs at
container boot, before cFE starts; sweeping after ES boot would delete the published inventory.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FENCE = REPO / "scripts" / "store_stage.sh"
BOOT_CHECK = REPO / "cfs_mission" / "mission" / "orrery_defs" / "cpu1" / "container-start"
STACK_CHECK = REPO / "scripts" / "fleet.sh"
WORLD = REPO / "sim" / "forge_scenario"


def run(
    stage: Path,
    *args: str,
    fresh: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the sweep script as a container boot or fleet.sh would."""
    env = dict(os.environ)
    env.pop("FRESH_STORE", None)
    if fresh is not None:
        env["FRESH_STORE"] = fresh
    return subprocess.run(
        ["bash", str(FENCE), *args, "--stage", str(stage)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def seed(stage: Path) -> dict[str, Path]:
    """Create a store directory as a previous run leaves it, plus build files beside it.

    The build files must survive the sweep.
    """
    made = {
        "img": stage / "img",
        "manifest.txt": stage / "manifest.txt",
        "manifest.part": stage / "manifest.part",
        "cfe_es_startup.chief.scr": stage / "cfe_es_startup.chief.scr",
        "cf.so": stage / "cf.so",
    }
    made["img"].mkdir(parents=True)
    (made["img"] / "frame_1_1.png").write_bytes(b"\x89PNG")
    (made["img"] / "frame_1_2.png").write_bytes(b"\x89PNG")
    made["manifest.txt"].write_text(
        "path,size_bytes,created_utc\n/cf/img/frame_1_1.png,1200,now\n", encoding="utf-8"
    )
    made["manifest.part"].write_text("half a census", encoding="utf-8")
    made["cfe_es_startup.chief.scr"].write_text("; wake list\n", encoding="utf-8")
    made["cf.so"].write_bytes(b"\x7fELF")
    return made


def test_a_fresh_boot_sweeps_the_store_and_only_the_store(tmp_path: Path) -> None:
    """The sweep removes img/ and both manifests, keeps build files and prints a notice."""
    made = seed(tmp_path)
    done = run(tmp_path, "sweep", "--who", "test", "--scenario", "sim/scenarios/chief.toml")
    assert done.returncode == 0, done.stderr
    for name in ("img", "manifest.txt", "manifest.part"):
        assert not (tmp_path / name).exists(), f"the sweep left {name} behind for the next flight"
    for name in ("cfe_es_startup.chief.scr", "cf.so"):
        assert made[name].exists(), f"the sweep deleted a build file ({name}): worse than no fence"
    assert "nothing to stage" in done.stdout, "a fence that fires in silence is one nobody trusts"


def test_a_clean_stage_gives_the_fence_nothing_to_say(tmp_path: Path) -> None:
    """Sweeping an empty or missing directory prints nothing."""
    done = run(tmp_path, "sweep", "--who", "test", "--scenario", "chief.toml")
    assert done.returncode == 0 and done.stdout.strip() == ""
    missing = run(tmp_path / "no-such-build", "sweep", "--who", "test")
    assert missing.returncode == 0 and missing.stdout.strip() == ""


def test_a_named_override_keeps_the_store_and_announces_itself(tmp_path: Path) -> None:
    """FRESH_STORE=0 keeps the store, prints a notice and writes the scenario stem to KEEP_STORE."""
    made = seed(tmp_path)
    done = run(
        tmp_path,
        "sweep",
        "--who",
        "fleet.sh up camera_store",
        "--scenario",
        "sim/scenarios/camera_store.toml",
        fresh="0",
    )
    assert made["img"].exists() and made["manifest.txt"].exists()
    assert "FRESH_STORE=0" in done.stdout and "inheritance is the thing under test" in done.stdout
    # The marker holds the scenario stem because containers see a different path.
    assert (tmp_path / "KEEP_STORE").read_text(encoding="utf-8").strip() == "camera_store"


def test_an_unparsable_override_is_refused_rather_than_guessed(tmp_path: Path) -> None:
    """An invalid FRESH_STORE value fails without touching the store."""
    made = seed(tmp_path)
    done = run(tmp_path, "sweep", "--who", "test", fresh="maybe")
    assert done.returncode != 0, "an ambiguous override must stop the boot, not choose a side"
    assert "must be 1 (wipe, the default) or 0 (named override)" in done.stderr
    assert made["img"].exists(), "a refused sweep must not have touched the store"


def test_a_spacecraft_honors_the_marker_and_a_second_spacecraft_honors_it_too(
    tmp_path: Path,
) -> None:
    """KEEP_STORE protects the store for every vehicle of the same scenario.

    A different scenario booting clears the store and reports the stale marker.
    """
    seed(tmp_path)
    run(
        tmp_path,
        "sweep",
        "--who",
        "check",
        "--scenario",
        "sim/scenarios/camera_store.toml",
        fresh="0",
    )
    for spacecraft in ("chief", "deputy"):
        done = run(
            tmp_path,
            "sweep",
            "--who",
            f"container-start ({spacecraft})",
            "--scenario",
            "/work/sim/scenarios/camera_store.toml",
        )
        assert (tmp_path / "img").exists(), f"{spacecraft} swept the store its scenario seeded"
        assert "names this scenario (camera_store)" in done.stdout

    # The override ends when a different scenario boots or `fleet.sh down` clears it.
    other = run(
        tmp_path,
        "sweep",
        "--who",
        "container-start (chief)",
        "--scenario",
        "/work/sim/scenarios/camera_ack.toml",
    )
    assert not (tmp_path / "img").exists(), "a later flight inherited the seeded store"
    assert "stale KEEP_STORE" in other.stdout, "the fence must say it ended someone's override"


def test_a_seed_written_for_one_sim_does_not_vouch_for_another(tmp_path: Path) -> None:
    """A KEEP_STORE marker for another scenario is removed and the store swept."""
    seed(tmp_path)
    (tmp_path / "KEEP_STORE").write_text("camera_store\n", encoding="utf-8")
    done = run(
        tmp_path, "sweep", "--who", "test", "--scenario", "/work/sim/scenarios/camera_ack.toml"
    )
    assert not (tmp_path / "img").exists(), "another scenario's marker kept this store full"
    assert "stale" in done.stdout and "camera_store" in done.stdout, (
        "the refusal names what it swept"
    )
    assert not (tmp_path / "KEEP_STORE").exists()


def test_the_inherited_bytes_that_broke_the_sequence_cannot_survive_a_boot(
    tmp_path: Path,
) -> None:
    """A sweep removes inherited images and manifest so an empty-store check sees none."""
    seed(tmp_path)
    run(tmp_path, "sweep", "--who", "test", "--scenario", "sim/scenarios/chief.toml")
    assert not (tmp_path / "manifest.txt").exists(), "an inherited inventory outlived the sweep"
    assert not (tmp_path / "img").exists()


def test_both_checks_speak_the_rule_and_neither_invents_its_own() -> None:
    """container-start and fleet.sh both call store_stage.sh; neither deletes the store itself."""
    boot = BOOT_CHECK.read_text(encoding="utf-8")
    assert "store_stage.sh" in boot, "the vehicle's boot script no longer sweeps the store"
    assert boot.index("store_stage.sh") < boot.index("./core-cpu1"), (
        "the sweep must run BEFORE the core: the store's inventory is a census "
        "published at ES boot, so a later sweep deletes the proof it is alive"
    )
    assert "refusing to boot onto an unswept store" in boot, (
        "a missing fence must stop the boot, not let the spacecraft adopt whatever was there"
    )

    stack = STACK_CHECK.read_text(encoding="utf-8")
    assert "bash scripts/store_stage.sh sweep" in stack, "fleet.sh no longer sweeps on up"
    assert '--stage "cfs_mission/mission/build-$_v/exe/cpu1/cf"' in stack, (
        "the sweep is not aimed at each vehicle's own build"
    )
    assert '--scenario "$SCENARIO"' in stack, (
        "a sweep that cannot see the scenario cannot scope a named override"
    )
    assert 'rm -rf "$CF_STAGE/img"' not in stack, (
        "the store deletion is duplicated: the fence owns it"
    )
    assert "swept the store-seed override" in stack, "down must end a marker a crashed bench left"


def test_the_world_does_not_sweep_and_that_is_not_an_oversight() -> None:
    """`sim.forge_scenario` does not sweep the store.

    The simulation starts after flight software has published its inventory, so sweeping there
    would delete it.
    """
    world = "".join(path.read_text(encoding="utf-8") for path in sorted(WORLD.glob("*.py")))
    assert "store_stage.sh sweep" not in world, (
        "the world must not sweep the stage: it boots after the spacecraft's census"
    )
    assert "KEEP_STORE" not in world, (
        "override knowledge belongs to the launch scripts, not the physics"
    )
