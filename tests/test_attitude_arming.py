"""The attitude controller produces torque only after the ground sends ENABLE.

``fcs`` boots in ``FCS_MODE_DISABLED`` and ``scripts/fleet.sh`` sends no commands, so a
spinning scenario flown through ``fleet.sh`` alone prints ``DETUMBLE FAILED``. The
static checks are free; the Docker flight is opt-in:

    ORRERY_FLEET_TESTS=1 .venv/bin/pytest -q tests/test_attitude_arming.py
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
FCS_DIR = REPO / "cfs_mission" / "mission" / "apps" / "fcs" / "fsw" / "src"
APP_C = (FCS_DIR / "fcs_app.c").read_text(encoding="utf-8")
APP_H = (FCS_DIR / "fcs_app.h").read_text(encoding="utf-8")
EVENTS_H = (FCS_DIR / "fcs_events.h").read_text(encoding="utf-8")
BENCH = (REPO / "sim" / "command_count.py").read_text(encoding="utf-8")

# Single-spacecraft scenario that starts spinning, has a ground station and no camera.
SCENARIO = REPO / "sim" / "scenarios" / "chief_contact.toml"
SPACECRAFT = "orrery-chief"

# Text of the FCS_ENABLE_INF_EID event that the flight test waits on.
ENABLE_WORDS = "control loop ENABLED"

# Wall-clock budgets: boot, arm, then the 180 sim-s horizon at 1x.
BOOT_TIMEOUT_S = 150.0
FLIGHT_TIMEOUT_S = 420.0

FLIGHT = os.environ.get("ORRERY_FLEET_TESTS") == "1"
needs_fleet = pytest.mark.skipif(
    not FLIGHT,
    reason="flies the full stack in Docker: set ORRERY_FLEET_TESTS=1 (needs a built "
    "mission and sole use of the stack)",
)


def _fleet(
    *args: str, env: dict[str, str] | None = None, timeout: int = 600
) -> subprocess.CompletedProcess[str]:
    """Run `scripts/fleet.sh` with captured output; a non-zero return does not raise."""
    merged = {**os.environ, **(env or {})}
    return subprocess.run(
        ["bash", str(REPO / "scripts" / "fleet.sh"), *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
        env=merged,
        timeout=timeout,
    )


def _console(spacecraft: str = SPACECRAFT) -> str:
    """Return the spacecraft container's console output since boot."""
    return subprocess.run(
        ["docker", "logs", spacecraft],
        capture_output=True,
        text=True,
        check=False,
    ).stdout


def _world_running() -> bool:
    state = subprocess.run(
        ["docker", "inspect", "-f", "{{.State.Status}}", "orrery-world"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    return state == "running"


def _wait_for(said: Callable[[], bool], limit: float, why: str) -> None:
    """Poll a predicate once a second until it holds, or raise with `why` after `limit` s."""
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if said():
            return
        time.sleep(1.0)
    raise AssertionError(why)


def _send_enable() -> None:
    """Send FCS ENABLE over the ground uplink, as `sim/command_count.py` does."""
    from codegen.eds2cosmos import build_eds
    from sim.command_count import FCS_ENABLE_FC
    from sim.fleet import ports
    from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd

    packets = {p.name: p for p in build_eds(CFS, MISSION_DEFS).packets()}
    enable, resync = packets["FCS_CMD"], packets["GS_TCP_RESYNC"]
    block = ports(0)
    deadline = time.monotonic() + 60.0
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            client = GroundClient(
                tlm_port=block.downlink, cmd_port=block.uplink, resync_msgid=resync.msgid
            )
            client.send_packet(build_cmd(enable.msgid, FCS_ENABLE_FC))
            client.close()
            return
        except OSError as exc:  # gateway socket not open yet
            last = exc
            time.sleep(1.0)
    raise AssertionError(f"the spacecraft's uplink never listened on {block.uplink}: {last}")


@pytest.fixture()
def armed_flight() -> Iterator[Path]:
    """Fly a spinning scenario with the controller enabled from the ground; yield its run dir."""
    before = set((REPO / "state" / "flights").glob(f"{SCENARIO.stem}-*"))
    _fleet("down")
    up = _fleet("up", str(SCENARIO.relative_to(REPO)), env={"DURATION": "180"})
    assert up.returncode == 0, f"the fleet would not start: {up.stdout}{up.stderr}"
    try:
        _wait_for(
            lambda: "gs_tcp downlink" in _console(),
            BOOT_TIMEOUT_S,
            "the spacecraft's ground gateway never opened; its log ends: " + _console()[-400:],
        )
        _send_enable()
        _wait_for(
            lambda: ENABLE_WORDS in _console(),
            90.0,
            "fcs never reported the controller armed; its log ends: " + _console()[-400:],
        )
        _wait_for(lambda: not _world_running(), FLIGHT_TIMEOUT_S, "the flying world never stopped")
        # `wait` copies the world's logs out before teardown; the test checks the result.
        _fleet("wait", str(SCENARIO.relative_to(REPO)), timeout=300)
        landed = [
            run
            for run in (REPO / "state" / "flights").glob(f"{SCENARIO.stem}-*")
            if run not in before
        ]
        assert landed, "the flight landed no evidence directory under state/flights"
        yield max(landed, key=lambda p: p.name)
    finally:
        _fleet("down")


def test_the_scenario_starts_spinning_and_can_be_commanded() -> None:
    """The flight scenario starts with a tumble, has a ground station and no camera."""
    import tomllib

    with SCENARIO.open("rb") as handle:
        sim = tomllib.load(handle)
    spacecraft = sim["spacecraft"][0]
    omega = spacecraft["attitude"]["initial"]["omega_BN_B"]
    rate = sum(component * component for component in omega) ** 0.5
    assert rate > 0.05, f"{SCENARIO.name} starts at {rate:.4f} rad/s: nothing to detumble"
    stations = len(sim.get("ground_station", [])) + len(spacecraft.get("ground_stations", []))
    assert stations, (
        f"{SCENARIO.name} names no ground station: ENABLE has no route to the spacecraft"
    )
    assert not (sim.get("camera") or spacecraft.get("camera")), (
        f"{SCENARIO.name} draws frames: the flight would wait on a renderer"
    )


def test_fcs_boots_unarmed_so_enable_is_the_step_that_matters() -> None:
    """`FCS_AppInit` boots disabled, and ENABLE is function code 1 in C and Python."""
    boots = re.search(r"static int32 FCS_AppInit\(void\).*?\n\}", APP_C, re.DOTALL)
    assert boots, "FCS_AppInit not found: this seat no longer reads the boot path"
    assert "FCS_MODE_DISABLED" in boots.group(0), "fcs no longer boots in FCS_MODE_DISABLED"
    assert "FCS_MODE_ENABLED" not in boots.group(0), (
        "fcs boots armed: nothing arms it from the ground now"
    )
    assert "FCS_MODE_DISABLED = 0" in APP_H and "FCS_MODE_ENABLED  = 1" in APP_H, (
        "the mode enum moved: check what the boot path and the command handler now mean"
    )
    assert re.search(r"case\s+1:\s*/\*\s*ENABLE\s*\*/", APP_C), (
        "ENABLE is no longer function code 1"
    )
    assert re.search(r"^FCS_ENABLE_FC = 1\b", BENCH, re.MULTILINE), (
        "sim/command_count.py no longer pins FCS_ENABLE_FC = 1 against fcs_app.c"
    )


def test_the_spacecraft_still_says_the_words_the_flight_listens_for() -> None:
    """`ENABLE_WORDS` matches the text fcs sends with FCS_ENABLE_INF_EID."""
    assert "#define FCS_ENABLE_INF_EID" in EVENTS_H, "the ENABLE event id is gone from fcs_events.h"
    spoken = re.search(r"CFE_EVS_SendEvent\(\s*FCS_ENABLE_INF_EID.*?\);", APP_C, re.DOTALL)
    assert spoken, "nothing sends FCS_ENABLE_INF_EID: the event exists only on paper"
    assert ENABLE_WORDS in " ".join(spoken.group(0).split()), (
        f"fcs no longer prints {ENABLE_WORDS!r}: the flight waits on words it stopped saying"
    )


@needs_fleet
def test_ground_enable_arms_the_controller_and_the_spin_damps(armed_flight: Path) -> None:
    """One ground ENABLE makes fcs command torque, and the rate falls below the acceptance ratio."""
    from sim.detumble_scenario import CONVERGENCE_RATIO

    log = (armed_flight / "world.log").read_text(encoding="utf-8", errors="replace")

    peak = re.search(r"peak torque = ([0-9.]+) N m", log)
    assert peak, f"no peak torque in the world's summary: {log[-400:]}"
    assert float(peak.group(1)) > 0.0, (
        f"peak torque is {peak.group(1)} N m: the spacecraft received ENABLE and still commanded "
        "nothing, so the loop never closed"
    )

    final = re.search(r"final\s+\|omega\|\s*=\s*([0-9.]+) rad/s \(([0-9.]+)% of initial\)", log)
    assert final, f"no final rate line in the world's summary: {log[-400:]}"
    percent = float(final.group(2))
    assert percent < CONVERGENCE_RATIO * 100.0, (
        f"the spin ended at {percent:.1f}% of its initial rate ({final.group(1)} rad/s), "
        f"and the scenario asks for under {CONVERGENCE_RATIO * 100:.0f}%: torque moved, "
        "but not enough of it"
    )
    assert "DETUMBLE FAILED" not in log, (
        f"the world still graded the flight as a failure: {log[-300:]}"
    )
