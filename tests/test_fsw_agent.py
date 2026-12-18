"""The flight-computer agent: slots, fresh workspaces, restarts and the agent plumbing.

A stand-in ``container-start`` plays the core: it prints its arguments, environment and the
startup table, writes a store file, and sleeps until stopped. A ``cf/reset-request`` file
makes it exit as cFE does on a reset it asked for; ``cf/crash`` makes it exit without one.
"""

from __future__ import annotations

import ctypes
import os
import re
import time
from pathlib import Path
from typing import cast

import pytest

from services import fsw
from services.agent import HttpError, Process, Reply, Request, Server
from services.fsw import Firmware, FlightComputer, Settings

STAMP = "a" * 64
CORE = """#!/usr/bin/env bash
echo "args [$*]"
echo "env ORRERY_VEHICLE=$ORRERY_VEHICLE ORRERY_TLM_PORT=$ORRERY_TLM_PORT"
echo "secret=${SECRET:-unset}"
table="cf/cfe_es_startup.$ORRERY_VEHICLE.scr"
echo "startup table: scenario table ($ORRERY_VEHICLE) $(grep -o '# [a-z]*' "$table")"
mkdir -p cf/img && { [ -e cf/img/1.png ] || echo frame > cf/img/1.png; }
echo "store holds $(cat cf/img/1.png)"
trap 'echo "core stopping"; exit 0' TERM
while :; do
    if [ -e cf/reset-request ]; then
        rm cf/reset-request
        echo "CFE_PSP: Exiting cFE with PROCESSOR Reset status."
        exit 0
    fi
    if [ -e cf/crash ]; then rm cf/crash; echo "crashed"; exit 3; fi
    sleep 0.1
done
"""


class StubFirmware:
    """Hands out one fake build, as the firmware service's archive would unpack."""

    def __init__(self, root: Path) -> None:
        """Lay out a build with the stand-in core."""
        self.root = root / "build"
        cpu = self.root / "exe" / "cpu1"
        (cpu / "cf").mkdir(parents=True)
        (cpu / "cf" / "fcs.so").write_bytes(b"")
        (cpu / "container-start").write_text(CORE, encoding="utf-8")

    def unpacked(self, stamp: str) -> Path:
        """Return the build for any stamp."""
        return self.root


def _computer(tmp_path: Path, *, index: int = 0, slots: int = 2) -> FlightComputer:
    settings = Settings(
        index=index,
        slots=slots,
        firmware_url="http://firmware.invalid:8480",
        work=tmp_path / "work",
        host="",
        port=0,
    )
    computer = FlightComputer(settings)
    computer.firmware = cast(Firmware, StubFirmware(tmp_path))
    return computer


def _wait_log(computer: FlightComputer, n: int, pattern: str, since: int = 0) -> str:
    proc = computer.slots[n].process
    assert proc is not None
    line = proc.wait_for(re.compile(pattern), timeout=10)
    assert line is not None, f"slot {n} never logged {pattern!r}: {proc.lines(since)[0]}"
    return line


def _start(computer: FlightComputer, n: int, vehicle: str, **extra: object) -> dict:
    body = {
        "vehicle": vehicle,
        "stamp": STAMP,
        "startup_table": f"CFE_APP, fcs.so, FCS_AppMain, FCS, 50, 16384, 0x0, 0; # {vehicle}\n",
        "env": {"ORRERY_TLM_PORT": str(5050 + 2 * n)},
        **extra,
    }
    return computer.start(computer.slot(str(n)), body)


@pytest.fixture()
def computer(tmp_path: Path):  # noqa: ANN201 - a fixture that stops what it starts
    """A two-slot computer whose cores are stopped after the test."""
    found = _computer(tmp_path)
    yield found
    for slot in found.slots.values():
        found.stop(slot)


def test_a_computer_owns_its_block_of_slots(tmp_path: Path) -> None:
    """fsw-<i> with K slots owns i*K..i*K+K-1 and refuses any other slot with 404."""
    computer = _computer(tmp_path, index=1, slots=3)
    assert sorted(computer.slots) == [3, 4, 5]
    with pytest.raises(HttpError) as refused:
        computer.slot("0")
    assert refused.value.status == 404


def test_two_cores_share_one_computer_each_on_its_own_table(computer: FlightComputer) -> None:
    """Two spacecraft boot side by side, each on its own table and port, in its own workspace."""
    _start(computer, 0, "chief")
    _start(computer, 1, "deputy")
    assert "ORRERY_TLM_PORT=5050" in _wait_log(computer, 0, r"^env ")
    assert "ORRERY_TLM_PORT=5052" in _wait_log(computer, 1, r"^env ")
    assert "# chief" in _wait_log(computer, 0, r"startup table: scenario table \(chief\)")
    assert "# deputy" in _wait_log(computer, 1, r"startup table: scenario table \(deputy\)")
    a, b = computer.slots[0].cpu, computer.slots[1].cpu
    assert a != b and not a.is_relative_to(b.parent.parent)
    states = {s["slot"]: s["state"] for s in (computer.slots[n].describe() for n in (0, 1))}
    assert states == {0: "running", 1: "running"}
    assert computer.slots[0].describe()["apps"] == ["fcs"]


def test_the_core_sees_only_the_orrery_environment_it_was_given(
    computer: FlightComputer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent's own environment does not leak into a core; non-ORRERY keys are refused."""
    monkeypatch.setenv("SECRET", "agent-only")
    _start(computer, 0, "chief")
    assert _wait_log(computer, 0, r"^secret=") == "secret=unset"
    with pytest.raises(HttpError) as refused:
        _start(computer, 1, "deputy", env={"LD_PRELOAD": "/tmp/x.so"})
    assert refused.value.status == 400


def test_every_start_is_a_fresh_workspace_unless_the_store_is_kept(
    computer: FlightComputer,
) -> None:
    """A new flight never inherits the last one's frames; keep_store carries them over."""
    _start(computer, 0, "chief")
    assert _wait_log(computer, 0, r"^store holds") == "store holds frame"
    store = computer.slots[0].cpu / "cf" / "img" / "1.png"
    store.write_text("old flight\n", encoding="utf-8")
    _start(computer, 0, "chief")
    assert _wait_log(computer, 0, r"^store holds") == "store holds frame", (
        "a fresh flight booted on the last flight's frames"
    )
    store.write_text("kept\n", encoding="utf-8")
    _start(computer, 0, "chief", keep_store=True)
    assert _wait_log(computer, 0, r"^store holds") == "store holds kept", (
        "keep_store dropped the frames it was asked to keep"
    )


def test_a_restart_keeps_the_workspace_and_continues_the_log(computer: FlightComputer) -> None:
    """A restart re-runs the core on the same files, counts the boot and keeps numbering lines."""
    _start(computer, 0, "chief")
    _wait_log(computer, 0, r"startup table")
    slot = computer.slots[0]
    marker = slot.cpu / "cf" / "cds-survivor"
    marker.write_text("x", encoding="utf-8")
    before = slot.process.next_line if slot.process else 0
    described = computer.restart(slot)
    assert described["boots"] == 2 and described["state"] == "running"
    assert marker.exists(), "a restart wiped the workspace"
    _wait_log(computer, 0, r"startup table")
    assert slot.process is not None
    lines, nxt = slot.process.lines(before)
    assert lines and nxt > before, "the log restarted its numbering, so followers miss lines"


def test_a_reset_names_its_type_and_subtype_to_the_core(computer: FlightComputer) -> None:
    """A processor reset boots the core with -R PR and a power-on reset with -R PO."""
    _start(computer, 0, "chief")
    _wait_log(computer, 0, r"args \[\]")
    slot = computer.slots[0]
    computer.restart(slot, "processor", 4)
    _wait_log(computer, 0, r"args \[-R PR -S 4\]")
    computer.restart(slot, "power_on", 1)
    _wait_log(computer, 0, r"args \[-R PO -S 1\]")
    assert computer.slots[0].boots == 3, computer.slots[0].describe()


def test_only_a_power_on_reset_clears_the_critical_data_store(
    computer: FlightComputer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The slot's shared memory, which holds the CDS, is released for a power-on reset only."""
    released: list[Path] = []
    monkeypatch.setattr(fsw, "release_shared_memory", lambda cpu: released.append(cpu) or 0)
    _start(computer, 0, "chief")
    _wait_log(computer, 0, r"startup table")
    slot = computer.slots[0]
    released.clear()
    computer.restart(slot, "processor", 5)
    assert released == [], "a processor reset released the critical data store"
    computer.restart(slot, "power_on", 1)
    assert released == [slot.cpu], released


def test_a_reset_request_is_refused_unless_cfe_takes_it(computer: FlightComputer) -> None:
    """An unknown reset type or a subtype outside 1-5 is refused before the core stops."""
    _start(computer, 0, "chief")
    slot = computer.slots[0]
    for reset, subtype in (("warm", 5), ("processor", 0), ("power_on", 6)):
        with pytest.raises(HttpError) as refused:
            computer.restart(slot, reset, subtype)
        assert refused.value.status == 400, refused.value.message
    assert slot.boots == 1, slot.describe()


def test_a_core_that_exits_on_a_cfe_reset_boots_again(computer: FlightComputer) -> None:
    """A reset cFE asked for (HS, ES RESTART) reboots the core on its workspace, no -R given."""
    _start(computer, 0, "chief")
    _wait_log(computer, 0, r"startup table")
    slot = computer.slots[0]
    first = slot.process
    (slot.cpu / "cf" / "reset-request").write_text("", encoding="utf-8")
    deadline = time.monotonic() + 10
    while (slot.process is first or slot.boots < 2) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert slot.boots == 2 and slot.process is not first, slot.describe()
    _wait_log(computer, 0, r"args \[\]")
    assert slot.describe()["state"] in ("running", "restarting"), slot.describe()
    assert slot.process is not None
    lines, _ = slot.process.lines(0)
    assert any("Exiting cFE" in line for line in lines), "the first boot's last lines were lost"


def test_a_core_that_exits_without_a_cfe_reset_stays_down(computer: FlightComputer) -> None:
    """A core that exits on its own, without cFE's reset line, is left exited for control."""
    _start(computer, 0, "chief")
    _wait_log(computer, 0, r"startup table")
    slot = computer.slots[0]
    (slot.cpu / "cf" / "crash").write_text("", encoding="utf-8")
    assert slot.process is not None and slot.process.wait(10) == 3
    time.sleep(0.3)
    assert slot.describe()["state"] == "exited" and slot.boots == 1, slot.describe()


def test_a_file_hash_stays_inside_the_slot(computer: FlightComputer) -> None:
    """``sha256`` hashes /cf files and refuses paths that leave the slot."""
    _start(computer, 0, "chief")
    slot = computer.slots[0]
    (slot.cpu / "cf" / "probe.bin").write_bytes(b"abc")
    got = computer.sha256(slot, "/cf/probe.bin")["sha256"]
    assert got == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    for bad in ("/cf/../../../etc/passwd", "/etc/passwd", "/cf/missing"):
        with pytest.raises(HttpError):
            computer.sha256(slot, bad)


SHM_HEADER = "       key      shmid perms                  size  cpid  lpid nattch   uid"


def _shm_table(path: Path, rows: list[tuple[int, int, int, int]]) -> Path:
    """Write a /proc/sysvipc/shm stand-in from ``(key, shmid, nattch, uid)`` rows."""
    lines = [SHM_HEADER] + [
        f"{k:10d} {i:10d}  644  131072  1  1 {n:6d} {u:5d}" for k, i, n, u in rows
    ]
    path.write_text("\n".join(lines) + "\n")
    return path


def test_ftok_matches_the_c_library(tmp_path: Path) -> None:
    """The agent derives the same key the PSP gets from glibc's ftok."""
    key_file = tmp_path / ".resetkeyfile"
    key_file.touch()
    libc = ctypes.CDLL(None)
    libc.ftok.restype = ctypes.c_int
    want = libc.ftok(str(key_file).encode(), ord("R")) & 0xFFFFFFFF
    assert fsw.ftok(key_file) == want, f"ftok {fsw.ftok(key_file)} != libc {want}"


def test_a_workspace_releases_only_its_own_unattached_segments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A workspace's unattached segments go; attached and foreign segments stay."""
    cpu = tmp_path / "cpu1"
    cpu.mkdir()
    for name in fsw.SHM_KEY_FILES:
        (cpu / name).touch()
    cds, reset, reserved = (fsw.ftok(cpu / n) for n in fsw.SHM_KEY_FILES)
    table = _shm_table(
        tmp_path / "shm",
        [
            (cds, 1, 0, 10001),
            (reset, 2, 1, 10001),
            (reserved, 3, 0, 10001),
            (12345, 4, 0, 10001),
        ],
    )
    removed: list[int] = []
    monkeypatch.setattr(fsw, "remove_segment", removed.append)
    assert fsw.release_shared_memory(cpu, table) == 2
    assert removed == [1, 3], f"removed {removed}: an attached or foreign segment went"


def test_a_starting_agent_releases_every_unattached_segment_it_owns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At agent start no core runs, so every unattached segment of this user is stale."""
    me = os.getuid()
    table = _shm_table(tmp_path / "shm", [(-7, 1, 0, me), (8, 2, 1, me), (9, 3, 0, me + 1)])
    removed: list[int] = []
    monkeypatch.setattr(fsw, "remove_segment", removed.append)
    assert fsw.release_own_segments(table) == 1
    assert removed == [1], f"removed {removed}"


def test_a_process_stops_its_whole_group(tmp_path: Path) -> None:
    """Stopping a process also stops the children it started."""
    script = "sleep 30 & echo child $!; wait"
    proc = Process("p", ["bash", "-c", script], cwd=tmp_path, env={}, log_path=tmp_path / "p.log")
    proc.start()
    line = proc.wait_for(re.compile(r"^child \d+"), timeout=5)
    assert line is not None
    child = int(line.split()[1])
    proc.stop(grace=5)
    for _ in range(50):
        if not Path(f"/proc/{child}").exists():
            break
        time.sleep(0.05)
    assert not Path(f"/proc/{child}").exists(), "the core's children outlived it"
    assert "child" in (tmp_path / "p.log").read_text(encoding="utf-8")


def test_the_server_maps_refusals_and_unknown_routes() -> None:
    """Unknown paths are 404, wrong methods 405, and an HttpError keeps its status."""
    server = Server("t")

    @server.route("GET", "/thing/(?P<n>\\d+)")
    def thing(request: Request) -> Reply:
        raise HttpError(409, f"thing {request.params['n']} is busy")

    def call(method: str, path: str) -> int:
        return server.dispatch(Request(method, path, {}, {}, b"", {})).status

    assert call("GET", "/thing/3") == 409
    assert call("POST", "/thing/3") == 405
    assert call("GET", "/other") == 404
