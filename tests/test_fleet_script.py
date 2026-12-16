"""Static checks on `scripts/fleet.sh`: what it refuses, copies before teardown, and signals."""

from __future__ import annotations

import re

from sim.parts import REPO

FLEET_SH = REPO / "scripts" / "fleet.sh"


def _body(text: str, start: str, stop: str) -> str:
    """Return the text from ``start`` up to the next ``stop``."""
    at = text.index(start)
    return text[at : text.index(stop, at)]


def test_the_check_lands_evidence_before_it_teardowns() -> None:
    """`run` writes the run report before teardown, since frames live in the world container."""
    fleet = FLEET_SH.read_text(encoding="utf-8")
    run = _body(fleet, "scenario_run() {", 'command="${1:-}"')
    assert "scenario_wait" in run and "fleet_down" in run
    assert run.index("scenario_wait") < run.index("fleet_down"), "teardown beats the copy"
    wait = _body(fleet, "scenario_wait() {", "scenario_run() {")
    assert "sim/flight_report" in wait, "wait no longer lands a report"


def test_a_perpetual_flight_is_not_asked_to_end_itself() -> None:
    """`run` refuses DURATION=inf, since it waits for the run to end."""
    fleet = FLEET_SH.read_text(encoding="utf-8")
    run = _body(fleet, "scenario_run() {", "\n}\n")
    assert '"$DURATION" = inf' in run and "exit 2" in run


def test_every_check_that_raises_spacecraft_passes_the_provenance_check() -> None:
    """The firmware check lives in scenario_up, so both `up` and `run` perform it per vehicle."""
    fleet = FLEET_SH.read_text(encoding="utf-8")
    up_case = _body(fleet, "    up)\n", "    down)\n")
    assert "firmware.sh" not in up_case, "a check inside one case label is a check `run` walks past"
    up = _body(fleet, "scenario_up() {", "legacy_pids_down() {")
    assert "build_inventory" in up, "the raising fleet no longer asks what this tree built"
    assert 'ORRERY_VEHICLE="$_v" bash "$REPO/scripts/firmware.sh" check' in up, (
        "a spacecraft is no longer graded against its own build's stamp"
    )


def test_a_teardown_sweeps_every_cut_and_reinstalls_no_binary() -> None:
    """Teardown removes per-scenario app lists and store headers and rebuilds nothing."""
    fleet = FLEET_SH.read_text(encoding="utf-8")
    down = _body(fleet, "fleet_down() {", "scenario_status() {")
    assert "emit_applist --sweep-all" in down, "a quiet tree kept a scenario's build list"
    assert "codegen.emit_store >/dev/null" in down, "a dead scenario's sizes survive"
    assert "mission_build.sh" not in down, "a teardown restored a binary no face asked for"
    assert 'inc/orrery_store.h" ]' not in down, "a build re-lands the header: it can be no trigger"


def test_the_check_names_no_shared_build() -> None:
    """fleet.sh only uses per-vehicle build directories, never the shared `mission/build`."""
    fleet = FLEET_SH.read_text(encoding="utf-8")
    assert "mission/build/" not in fleet, "the launcher reaches the all-parts build"
    assert "ORRERY_VEHICLES=" in fleet, "the init is no longer told which builds to build"
    assert "--vehicle" in fleet, "a wake table or fragment is no longer landed per vehicle"


def test_a_teardown_says_which_fleet_firmware_it_left_behind() -> None:
    """Teardown lists the per-vehicle build directories it keeps on disk."""
    fleet = FLEET_SH.read_text(encoding="utf-8")
    down = _body(fleet, "fleet_down() {", "scenario_status() {")
    assert "builds on disk:" in down, "the teardown stopped naming what it kept"


def test_the_stop_reaches_the_core_it_signals() -> None:
    """Spacecraft services exec the cFS core so the container's stop signal reaches it."""
    compose = (REPO / "compose.yml").read_text(encoding="utf-8")
    assert compose.count("&& exec ./container-start") == 2, (
        "every spacecraft service execs its core"
    )
    core = REPO / "cfs_mission/mission/orrery_defs/cpu1/container-start"
    started = core.read_text(encoding="utf-8").rstrip()
    assert started.endswith("exec ./core-cpu1"), started[-40:]
    generated = (REPO / "codegen" / "compose_fleet.py").read_text(encoding="utf-8")
    assert "&& exec ./container-start" in generated, "a generated vehicle must stop the same way"


def test_an_echoed_command_is_never_a_backtick() -> None:
    """No echo or printf line in scripts/ contains a backtick, which bash would execute."""
    offenders = [
        f"{script.name}:{number}"
        for script in sorted((REPO / "scripts").glob("*.sh"))
        for number, line in enumerate(script.read_text(encoding="utf-8").splitlines(), 1)
        if re.match(r"\s*(echo|printf)\b", line) and "`" in line
    ]
    assert not offenders, f"an echoed backtick is a command that runs: {offenders}"


def test_a_launch_selects_each_build_between_its_inputs_and_its_startup_table() -> None:
    """Stamp inputs land first, then the cached build is chosen, then its startup table."""
    fleet = FLEET_SH.read_text(encoding="utf-8")
    up = _body(fleet, "scenario_up() {", "legacy_pids_down() {")
    store = up.index("codegen.emit_store --scenario")
    select = up.index("scripts/firmware_cache.sh select")
    startup = up.index("codegen.emit_startup --scenario")
    assert store < select < startup, "a build was chosen before its inputs, or after its table"
