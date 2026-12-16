"""`scripts/firmware.sh`: the flight binary must match a content hash of its build inputs.

The build stamps the hash and every launcher checks it. These tests cover the hash input
set (Markdown excluded), each check outcome, every launcher calling the check, and the
cFS core pin in `cfs_mission/cfs.lock`.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
GUARD = REPO / "scripts" / "firmware.sh"
SCRIPTS = REPO / "scripts"
LOCK = REPO / "cfs_mission" / "cfs.lock"
CORE = REPO / "cfs_mission" / "cFS"

# Tests that need the fetched cFS core.
needs_core = pytest.mark.skipif(
    not CORE.is_dir(), reason="pinned cFS core not fetched here: scripts/fetch_cfs.sh"
)


def _pin_of_the_lock() -> str:
    """Read the cFS commit from cfs.lock with a real TOML parser.

    The fetcher and the guard both grep the file, so this checks them against a parser.
    """
    with LOCK.open("rb") as handle:
        return str(tomllib.load(handle)["commit"])


# Files whose bytes change the mission binary and must be hash inputs.
PROVENANCE_INPUTS = (
    "cfs_mission/mission/orrery_defs/inc/orrery_frames.h",  # the baked registry digest
    "cfs_mission/mission/orrery_defs/eds/bsk_link.xml",  # the link schema
    "cfs_mission/mission/orrery_defs/inc/orrery_part_msgids.h",  # generated identity
    "cfs_mission/mission/orrery_defs/inc/orrery_part_topicids.h",
    "cfs_mission/mission/orrery_defs/targets.cmake",  # which apps are compiled in
    "cfs_mission/mission/apps/bsk_link/fsw/src/bsk_link.c",
    "cfs_mission/mission/apps/bsk_link/fsw/src/bsk_link_store.c",
    "cfs_mission/mission/apps/bsk_link/fsw/src/bsk_link_internal.h",
)


def _guard(verb: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(GUARD), verb],
        cwd=REPO,
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
        check=False,
    )


def _fake_tables(tmp_path: Path, *, with_binary: bool = True) -> dict[str, str]:
    """Environment pointing the guard at a scratch build tree."""
    exe = tmp_path / "exe"
    exe.mkdir(parents=True, exist_ok=True)
    if with_binary:
        (exe / "core-cpu1").write_text("#!/bin/sh\n", encoding="utf-8")
        (exe / "core-cpu1").chmod(0o755)
    return {"EXE_DIR": str(exe), "STAMP_FILE": str(tmp_path / "orrery_firmware.sha")}


def _run(verb: str, cwd: Path, env: dict[str, str] | None = None, guard: Path = GUARD) -> str:
    """Run ``guard`` with ``verb`` from ``cwd``; stdout on success, else an ERROR line."""
    result = subprocess.run(
        ["bash", str(guard), verb],
        cwd=cwd,
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout if result.returncode == 0 else f"ERROR: {result.stdout}{result.stderr}"


def test_the_hash_means_the_same_thing_from_any_directory(tmp_path: Path) -> None:
    """The hash is the same from the repo root, cfs_mission/ and an unrelated directory."""
    from_root = _run("hash", REPO)
    from_mission = _run("hash", REPO / "cfs_mission")
    from_elsewhere = _run("hash", tmp_path)
    assert from_root == from_mission == from_elsewhere, (
        "provenance must not depend on the caller's directory"
    )


@needs_core
def test_a_stamp_taken_in_the_container_checks_out_on_the_host(tmp_path: Path) -> None:
    """A stamp taken from cfs_mission/ (as in the build container) passes a check from the root."""
    env = _fake_tables(tmp_path)
    assert _run("stamp", REPO / "cfs_mission", env).startswith("firmware: stamped")
    checked = _run("check", REPO, env)
    assert checked.startswith("firmware: provenance OK"), checked


def test_the_guard_hash_is_cheap_and_stable() -> None:
    """Two hash runs agree and produce a 64-character digest."""
    first, second = _guard("hash"), _guard("hash")
    assert first.returncode == 0, first.stderr
    assert first.stdout.strip() == second.stdout.strip()
    assert len(first.stdout.strip()) == 64


def _scratch_repo(tmp_path: Path) -> Path:
    """A git repo holding the guard, the cFS pin and one tracked mission source."""
    repo = tmp_path / "repo"
    (repo / "cfs_mission" / "mission").mkdir(parents=True)
    (repo / "scripts").mkdir()
    shutil.copy(GUARD, repo / "scripts" / "firmware.sh")
    shutil.copy(REPO / "cfs_mission" / "cfs.lock", repo / "cfs_mission" / "cfs.lock")
    (repo / "cfs_mission" / "mission" / "app.c").write_text("void app(void) {}\n", encoding="utf-8")
    for args in (
        ["init", "-q"],
        ["-c", "user.email=t@invalid", "-c", "user.name=test", "add", "-A"],
        ["-c", "user.email=t@invalid", "-c", "user.name=test", "commit", "-qm", "fixture"],
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    return repo


def test_a_missing_input_fails_instead_of_hashing_what_remains(tmp_path: Path) -> None:
    """A tracked input missing from disk makes hash fail with no digest on stdout."""
    repo = _scratch_repo(tmp_path)
    source = repo / "cfs_mission" / "mission" / "app.c"

    assert _run("hash", repo).strip(), "the fixture cannot hash its own tracked file"

    source.unlink()  # tracked but missing
    result = subprocess.run(
        ["bash", str(repo / "scripts" / "firmware.sh"), "hash"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0, result.stdout
    assert not result.stdout.strip(), f"a truncated digest escaped as a stamp: {result.stdout!r}"
    assert "missing from the tree" in result.stderr + result.stdout


def test_the_core_is_fetched_and_never_committed() -> None:
    """The cFS core is git-ignored and not a submodule; cfs.lock pins it."""
    tracked = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "--", "cfs_mission/cFS"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert tracked == [], f"the core is in the index again: {tracked}"

    assert not (REPO / ".gitmodules").exists(), ".gitmodules is back; the pin is the mechanism now"

    ignored = subprocess.run(
        ["git", "-C", str(REPO), "check-ignore", "-q", "cfs_mission/cFS/Makefile"],
        check=False,
    )
    assert ignored.returncode == 0, "the core is not ignored, so a build could dirty the tree"

    with LOCK.open("rb") as handle:
        pin = tomllib.load(handle)
    assert pin["checkout"] == "cfs_mission/cFS"
    assert len(pin["commit"]) == 40 and pin["tag"], pin
    assert pin["verify"]["required_paths"], "a pin nobody can check is a rumour"


@pytest.mark.skipif(not CORE.is_dir(), reason="cFS is not fetched: run scripts/fetch_cfs.sh")
def test_the_pin_describes_the_core_that_is_actually_here() -> None:
    """`fetch_cfs.sh --verify` confirms the checked-out core matches cfs.lock."""
    result = subprocess.run(
        ["bash", str(SCRIPTS / "fetch_cfs.sh"), "--verify"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "core OK" in result.stdout, result.stdout


def test_prose_is_not_a_build_input() -> None:
    """The hash inputs exclude Markdown and include every file in PROVENANCE_INPUTS."""
    listed = _guard("inputs").stdout.split()
    assert listed, "the guard reports no inputs at all"
    assert not [path for path in listed if path.endswith(".md")], "prose re-entered the stamp"
    assert "cfs_mission/cfs.lock" not in listed, "the lock is an input twice over"
    for path in PROVENANCE_INPUTS:
        assert path in listed, f"{path} left the stamp: the guard now sees less"


def test_the_pin_moves_the_stamp_without_being_hashed_as_a_file(tmp_path: Path) -> None:
    """The cfs.lock commit enters the hash as `cfs-pin <sha>`, so changing it changes the hash."""
    baseline = _guard("hash").stdout.strip()
    moved = tmp_path / "cfs.lock"
    moved.write_text(
        LOCK.read_text(encoding="utf-8").replace(_pin_of_the_lock(), "f" * 40),
        encoding="utf-8",
    )

    result = subprocess.run(
        ["bash", str(GUARD), "hash"],
        cwd=REPO,
        env={**os.environ, "CFS_LOCK": str(moved)},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() != baseline, "a different core would wear the same stamp"


@needs_core
def test_the_guard_and_the_fetcher_read_the_same_pin(tmp_path: Path) -> None:
    """The guard and `fetch_cfs.sh --print` read the same commit from cfs.lock."""
    printed = subprocess.run(
        ["bash", str(SCRIPTS / "fetch_cfs.sh"), "--print"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    pin = dict(line.split("=", 1) for line in printed.splitlines())
    assert len(pin["commit"]) == 40, pin

    env = _fake_tables(tmp_path)
    stamped = _run("stamp", REPO / "cfs_mission", env)
    assert pin["commit"][:7] in stamped, f"the guard names a different cFS: {stamped}"
    assert pin["commit"] == _pin_of_the_lock(), "the two readers disagree about the pin"


def test_the_hash_covers_the_inputs_that_change_the_binary() -> None:
    """Every file in PROVENANCE_INPUTS is tracked by git."""
    tracked = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "--", "cfs_mission"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()

    for path in PROVENANCE_INPUTS:
        assert path in tracked, f"{path} is no longer tracked - the stamp cannot see it"


def test_the_recorder_sizes_are_a_stamp_input(tmp_path: Path) -> None:
    """The generated `orrery_store.h` is a hash input, so `[[store]]` capacities move the stamp."""
    from codegen.emit_store import write_header

    repo = _scratch_repo(tmp_path)
    guard = repo / "scripts" / "firmware.sh"
    header = "cfs_mission/mission/orrery_defs/inc/orrery_store.h"
    write_header(None, repo / header)  # default: no vehicle has a recorder
    assert header in _run("inputs", repo, guard=guard).split(), (
        "the recorder table left the input set"
    )
    quiet = _run("hash", repo, guard=guard).strip()
    write_header(REPO / "sim" / "scenarios" / "camera_record.toml", repo / header)
    assert _run("hash", repo, guard=guard).strip() != quiet, "the stamp ignored a recorder size"


def test_an_unstamped_tree_is_refused(tmp_path: Path) -> None:
    """The check refuses a binary with no stamp."""
    result = _guard("check", _fake_tables(tmp_path))
    assert result.returncode == 1
    assert "no provenance stamp" in result.stdout


def test_a_missing_binary_is_refused_with_the_build_command(tmp_path: Path) -> None:
    """The check refuses a missing binary and prints the build command."""
    result = _guard("check", _fake_tables(tmp_path, with_binary=False))
    assert result.returncode == 1
    assert "nothing built" in result.stdout
    assert "build.sh all" in result.stdout, "the refusal should hand over the fix"


def test_a_mismatched_stamp_is_refused_loudly(tmp_path: Path) -> None:
    """The check refuses a mismatched stamp with a clear message."""
    env = _fake_tables(tmp_path)
    Path(env["STAMP_FILE"]).write_text("0" * 64 + "\n", encoding="utf-8")

    result = _guard("check", env)
    assert result.returncode == 1
    assert "NOT BUILT FROM THIS TREE" in result.stdout
    assert "stamped 000000000000" in result.stdout


@needs_core
def test_a_matching_stamp_launches_and_records_which_firmware(tmp_path: Path) -> None:
    """The check passes a matching stamp and prints the short hash."""
    env = _fake_tables(tmp_path)
    want = _guard("hash").stdout.strip()

    stamp = _guard("stamp", env)
    assert stamp.returncode == 0, stamp.stderr
    assert Path(env["STAMP_FILE"]).read_text(encoding="utf-8").strip() == want

    result = _guard("check", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "provenance OK" in result.stdout
    assert want[:12] in result.stdout


@needs_core
def test_current_says_yes_in_silence_and_no_without_a_sentence(tmp_path: Path) -> None:
    """`current` reports the check result as a silent exit status."""
    env = _fake_tables(tmp_path)
    assert _guard("stamp", env).returncode == 0
    fresh = _guard("current", env)
    assert fresh.returncode == 0, fresh.stdout + fresh.stderr
    assert fresh.stdout == "" and fresh.stderr == "", f"the yes spoke: {fresh.stdout!r}"

    Path(env["STAMP_FILE"]).write_text("0" * 64 + "\n", encoding="utf-8")
    assert _guard("current", env).returncode != 0, "a stale build read as current"

    missing = _guard("current", _fake_tables(tmp_path / "bare", with_binary=False))
    assert missing.returncode != 0, "nothing built is not a build to fly"

    # ORRERY_ALLOW_STALE also makes `current` succeed.
    overridden = _guard("current", {**env, "ORRERY_ALLOW_STALE": "1"})
    assert overridden.returncode == 0, "the override still forced a rebuild"


def test_the_override_flies_with_a_banner(tmp_path: Path) -> None:
    """ORRERY_ALLOW_STALE=1 is allowed and cannot be mistaken for a clean run."""
    env = _fake_tables(tmp_path)
    Path(env["STAMP_FILE"]).write_text("0" * 64 + "\n", encoding="utf-8")

    result = _guard("check", {**env, "ORRERY_ALLOW_STALE": "1"})
    assert result.returncode == 0
    assert "STALE FLYING" in result.stdout


def test_every_container_launcher_demands_provenance() -> None:
    """Every script that starts flight containers calls `firmware.sh check`."""
    # Launch forms: `./container-start` and `$COMPOSE up`. `render` runs no flight firmware.
    launchers = sorted(
        p
        for p in SCRIPTS.glob("*.sh")
        if "./container-start" in (text := p.read_text())
        or any("$COMPOSE up" in line and "render" not in line for line in text.splitlines())
    )
    assert launchers, "no script launches a spacecraft: this guard's subject has moved, name where"
    assert "fleet.sh" in [p.name for p in launchers], "orrery's check raises spacecraft"

    forgotten = [
        p.name
        for p in launchers
        if "firmware.sh" not in p.read_text() or 'firmware.sh" check' not in p.read_text()
    ]
    assert not forgotten, f"launchers that would fly unverified firmware: {forgotten}"


def test_fleet_sh_guards_launch_not_shutdown() -> None:
    """fleet.sh checks provenance on launch but never on `down`."""
    text = (SCRIPTS / "fleet.sh").read_text()
    down = text.index("    down)")
    down_branch = text[down : text.index("    status)")]
    assert "firmware.sh" not in down_branch, "the down path grew a trap"
    launch = text[: text.index("legacy_pids_down()")]
    assert 'firmware.sh" check' in launch, "the launch path lost its provenance check"


def test_the_mission_build_stamps_itself() -> None:
    """cfs_mission/build.sh stamps after build, install and all."""
    text = (REPO / "cfs_mission" / "build.sh").read_text()
    assert "firmware.sh" in text, "the build no longer stamps its own provenance"
    stamped = {
        "build": "build)   build && stamp",
        "install": "install) install && stamp",
        "all": "all)     prep && build && install && stamp",
    }
    for verb, expected in stamped.items():
        assert expected in text, f"the {verb} verb no longer stamps its provenance"


def test_the_eds_archive_is_rebuilt_when_the_xml_moves(tmp_path: Path) -> None:
    """build.sh rebuilds ``orrery_eds_db.a`` when any EDS XML is newer than it."""
    text = (REPO / "cfs_mission" / "build.sh").read_text()
    assert re.search(
        r"""find\s+"[^"]*orrery_defs/eds"\s+-name\s+'\*\.xml'\s+-newer\s+"\$archive\"""",
        text,
    ), "edslink_prep must rebuild the schema archive when any EDS XML is newer than it"

    # Exercise the same find condition both ways.
    eds = tmp_path / "orrery_defs" / "eds"
    eds.mkdir(parents=True)
    archive = tmp_path / "obj" / "orrery_eds_db.a"
    archive.parent.mkdir()
    archive.write_bytes(b"")
    old = time.time() - 3600.0
    os.utime(archive, (old, old))
    (eds / "bsk_link.xml").write_text('<Container name="PowerState"/>\n', encoding="utf-8")
    probe = 'find "$1" -name \'*.xml\' -newer "$2" | grep -q .'
    stale = subprocess.run(["bash", "-c", probe, "x", str(eds), str(archive)], check=False)
    assert stale.returncode == 0, "an XML newer than the archive must read stale"
    future = time.time() + 3600.0
    os.utime(archive, (future, future))
    fresh = subprocess.run(["bash", "-c", probe, "x", str(eds), str(archive)], check=False)
    assert fresh.returncode != 0, "an archive newer than every XML must not rebuild"


# --- per-vehicle stamps ---------------


def test_a_vehicle_stamp_hashes_its_own_fragment(tmp_path: Path) -> None:
    """With ORRERY_VEHICLE set, the hash covers that vehicle's app list, not the all-parts one."""
    repo = _scratch_repo(tmp_path)
    guard = repo / "scripts" / "firmware.sh"
    defs = repo / "cfs_mission" / "mission" / "orrery_defs"
    defs.mkdir(parents=True, exist_ok=True)
    (defs / "mission_applist.cmake").write_text("set(ORRERY_SCENARIO_APPLIST)\n", encoding="utf-8")
    frag = defs / "mission_applist_testveh.cmake"
    env = {"ORRERY_VEHICLE": "testveh"}
    frag.write_text("set(ORRERY_SCENARIO_APPLIST fcs)\n", encoding="utf-8")
    listed = _run("inputs", repo, env, guard).split()
    assert any(p.endswith("mission_applist_testveh.cmake") for p in listed), listed
    assert not any(p.endswith("defs/mission_applist.cmake") for p in listed), listed
    first = _run("hash", repo, env, guard)
    frag.write_text("set(ORRERY_SCENARIO_APPLIST fcs cam)\n", encoding="utf-8")
    assert _run("hash", repo, env, guard) != first, "the stamp ignored a changed app list"


def test_a_vehicle_stamp_without_its_fragment_refuses() -> None:
    """A named vehicle with no app list fragment is refused."""
    missing = _guard("inputs", {"ORRERY_VEHICLE": "testveh"})
    assert missing.returncode != 0
    assert "needs its fragment" in missing.stderr


def test_a_vehicle_name_that_names_no_build_is_refused() -> None:
    """Vehicle names that are not safe path components are refused."""
    for bad in ("Bad Name", "../outside", "chief/../deputy"):
        result = _guard("inputs", {"ORRERY_VEHICLE": bad})
        assert result.returncode != 0, f"{bad!r} reached a path unchecked"


def test_a_guard_with_no_vehicle_grades_the_all_parts_build() -> None:
    """With no vehicle named, the hash is stable and includes no per-vehicle app list."""
    first = _guard("hash")
    second = _guard("hash")
    assert first.returncode == 0 and first.stdout == second.stdout
    listed = _guard("inputs").stdout.split()
    assert not any("mission_applist_" in p for p in listed)


def test_a_build_is_a_launcher_fact_not_a_mount_accident() -> None:
    """fleet.sh and compose.yml declare each vehicle's own build directory and check its stamp."""
    fleet = (SCRIPTS / "fleet.sh").read_text()
    assert 'ORRERY_VEHICLE="$_v" bash "$REPO/scripts/firmware.sh" check' in fleet
    assert "emit_applist --sweep-all" in fleet, "down left build fragments standing"
    assert "ORRERY_FACTORY" not in fleet, "a flag still chooses between build faces"
    assert "ORRERY_VEHICLES=" in fleet, "the launcher no longer names the builds to build"
    assert "ORRERY_BUILD_" in fleet and "mission/build-" in fleet, (
        "fleet.sh no longer declares each vehicle's build: the build would be chosen by "
        "which build directory happens to be on disk"
    )
    compose = (REPO / "compose.yml").read_text(encoding="utf-8")
    assert (
        "${ORRERY_BUILD_CHIEF:-./cfs_mission/mission/build-chief}"
        ":/work/cfs_mission/mission/build" in compose
    ), "compose no longer mounts the declared build: a vehicle would boot another's binary"
    # The boot wait requires the scenario startup table message.
    assert 'grep -q "startup table: scenario table"' in fleet, (
        "the boot wait stopped demanding the scenario table"
    )
