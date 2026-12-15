"""The yard's own door (`scripts/fleet.sh`), read as the contract it advertises.

These are the rules a passing flight cannot show on its own: what a door refuses
before it raises anything, what it lands before it tears anything down, and which
process the container's stop signal reaches. `tests/test_flight_receipt.py`
grades the evidence; this file grades the sequence that lands it.
"""

from __future__ import annotations

import re

from sim.parts import REPO

DOOR = REPO / "scripts" / "fleet.sh"


def _body(text: str, start: str, stop: str) -> str:
    """One function's text, so a rule is read against the door it governs."""
    at = text.index(start)
    return text[at : text.index(stop, at)]


def test_the_door_lands_evidence_before_it_teardowns() -> None:
    """`run` cannot tear down first: the frame store lives inside the world container."""
    door = DOOR.read_text(encoding="utf-8")
    run = _body(door, "scenario_run() {", 'command="${1:-}"')
    assert "scenario_wait" in run and "fleet_down" in run
    assert run.index("scenario_wait") < run.index("fleet_down"), "teardown beats the copy"
    wait = _body(door, "scenario_wait() {", "scenario_run() {")
    assert "sim/flight_receipt" in wait, "wait no longer lands a receipt"


def test_a_perpetual_flight_is_not_asked_to_end_itself() -> None:
    """`run` waits for an end that DURATION=inf never sends, so it refuses that mode."""
    door = DOOR.read_text(encoding="utf-8")
    run = _body(door, "scenario_run() {", "\n}\n")
    assert '"$DURATION" = inf' in run and "exit 2" in run


def test_every_door_that_raises_craft_passes_the_provenance_gate() -> None:
    """`run` raises craft too: it may not fly a binary that `up` would refuse."""
    door = DOOR.read_text(encoding="utf-8")
    up_case = _body(door, "    up)\n", "    down)\n")
    assert "firmware.sh" not in up_case, "a gate inside one case label is a gate `run` walks past"
    up = _body(door, "scenario_up() {", "legacy_pids_down() {")
    assert "plane_inventory" in up, "the raising door no longer asks what this tree built"
    assert 'ORRERY_VEHICLE="$_v" bash "$REPO/scripts/firmware.sh" check' in up, (
        "a craft is no longer graded against its own plane's stamp"
    )


def test_a_teardown_sweeps_every_cut_and_reinstalls_no_binary() -> None:
    """A quiet tree carries no scenario's cuts, and there is no default plane to restore.

    `up` lands this world's fragment and store header before it asks what is
    stale, so sweeping at teardown costs a rebuild only when the world actually
    moved. The all-parts list in targets.cmake belongs to a build that named no
    vehicle, which no fleet service mounts.
    """
    door = DOOR.read_text(encoding="utf-8")
    down = _body(door, "fleet_down() {", "scenario_status() {")
    assert "emit_applist --sweep-all" in down, "a quiet tree kept a scenario's build list"
    assert "codegen.emit_store >/dev/null" in down, "a dead scenario's sizes survive"
    assert "mission_build.sh" not in down, "a teardown restored a binary no face asked for"
    assert 'inc/orrery_store.h" ]' not in down, "a build re-lands the header: it can be no trigger"


def test_the_door_names_no_shared_plane() -> None:
    """Every firmware path in the launcher is ONE bird's plane.

    The all-parts list survives in targets.cmake, for a build that named no
    vehicle. A launcher that could touch `mission/build` is a launcher that
    could fly a binary no scenario cut, which is the failure this whole change
    is about - so it is pinned as an absence rather than as a comment.
    """
    door = DOOR.read_text(encoding="utf-8")
    assert "mission/build/" not in door, "the launcher reaches the all-parts plane"
    assert "ORRERY_VEHICLES=" in door, "the init is no longer told which planes to build"
    assert "--vehicle" in door, "a wake table or fragment is no longer landed per bird"


def test_a_teardown_says_which_planes_it_left_behind() -> None:
    """Planes are kept on purpose - a current one flies, a stale one rebuilds.

    Kept space has to be named where the operator can see it, or the next
    `df` is a surprise and the first `rm -rf` that follows it is the one that
    costs a rebuild nobody meant to pay for.
    """
    door = DOOR.read_text(encoding="utf-8")
    down = _body(door, "fleet_down() {", "scenario_status() {")
    assert "planes on disk:" in down, "the teardown stopped naming what it kept"


def test_the_stop_reaches_the_core_it_signals() -> None:
    """The craft's command execs, so the container's signal lands on the core itself."""
    compose = (REPO / "compose.yml").read_text(encoding="utf-8")
    assert compose.count("&& exec ./container-start") == 2, "every craft service execs its core"
    core = REPO / "cfs_mission/mission/orrery_defs/cpu1/container-start"
    started = core.read_text(encoding="utf-8").rstrip()
    assert started.endswith("exec ./core-cpu1"), started[-40:]
    generated = (REPO / "codegen" / "compose_fleet.py").read_text(encoding="utf-8")
    assert "&& exec ./container-start" in generated, "a generated bird must stop the same way"


def test_an_echoed_command_is_never_a_backtick() -> None:
    """An echoed backtick is a command substitution: the launcher RUNS the text.

    Prose that names a command for an operator quotes it with ' or not at all.
    A backtick pair inside a message runs with the launcher's own permissions,
    and the parse that breaks it happens when the line is reached, not when the
    file is read, so a syntax check on the file proves nothing about it.
    """
    offenders = [
        f"{script.name}:{number}"
        for script in sorted((REPO / "scripts").glob("*.sh"))
        for number, line in enumerate(script.read_text(encoding="utf-8").splitlines(), 1)
        if re.match(r"\s*(echo|printf)\b", line) and "`" in line
    ]
    assert not offenders, f"an echoed backtick is a command that runs: {offenders}"
