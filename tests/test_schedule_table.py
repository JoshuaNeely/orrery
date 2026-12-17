"""The tick_sch schedule only addresses apps the vehicle runs, and each row names its command.

`registry/schedule.toml` lists the periodic requests; codegen/emit_tables keeps the rows for
core services and the vehicle's own apps, so a scenario can omit an app without a scheduled
message stranded on the bus. Camera housekeeping stays ground-polled. When a mission build
exists, the built table's MsgIds resolve to the same owners.
"""

from __future__ import annotations

import functools
import re
import struct
from collections import Counter
from pathlib import Path

import pytest

from codegen.eds2cosmos import build_eds, mission_packets
from codegen.eds_model import Packet
from codegen.emit_startup import load_apps, select_apps
from codegen.emit_tables import (
    ScheduleEntry,
    TableError,
    default_header,
    load_schedule,
    render_schedule,
    vehicle_header,
    vehicle_schedule,
)
from sim.parts import REPO, load_registry

SCENARIOS = REPO / "sim" / "scenarios"
TABLE_BIN = REPO / "cfs_mission" / "mission" / "build" / "exe" / "cpu1" / "cf" / "tick_sch.tbl"
CFS = REPO / "cfs_mission" / "cFS"
MISSION_DEFS = REPO / "cfs_mission" / "mission" / "orrery_defs" / "eds"
INC = REPO / "cfs_mission" / "mission" / "orrery_defs" / "inc"

CORE = "core"
CMD_MID_BASE = 0x1800


@functools.lru_cache(maxsize=1)
def packets_by_name() -> dict[str, Packet]:
    """The mission's EDS packets by name."""
    return {p.name: p for p in mission_packets(build_eds(CFS, MISSION_DEFS).packets())}


def owner_of(package: str) -> str:
    """The app owning an EDS package, or core for cFE services."""
    if package.startswith("CFE_"):
        return CORE
    return next(row.name for row in load_apps() if package in row.eds_packages)


def header_rows(header: str) -> list[str]:
    """The MsgId macro of each schedule row in a generated orrery_tables.h."""
    return re.findall(r"\{(\w+_MID), \d+u, \d+u, TICK_SCH_CLOCK_\w+, \w+\}, /\*", header)


def mission_mid_values() -> dict[str, int]:
    """MsgId values of the orrery_msgids.h command macros a schedule row may name."""
    topics = {
        name: int(value)
        for name, value in re.findall(
            r"#define (\w+_TOPICID) (\d+)\b",
            (INC / "orrery_topicids.h").read_text(encoding="utf-8"),
        )
    }
    mids = {}
    for name, topic in re.findall(
        r"#define (\w+_MID)\s+\(SAMPLE_CPU1_CMD_MID_BASE \+ (\w+_TOPICID)\)",
        (INC / "orrery_msgids.h").read_text(encoding="utf-8"),
    ):
        mids[name] = CMD_MID_BASE + topics[topic]
    return mids


# --- the registry ------------------------------------------------------------------


def test_every_row_addresses_core_or_an_inventory_app() -> None:
    """Each schedule row's app is core or a row of registry/apps.toml."""
    apps = {row.name for row in load_apps()}
    for entry in load_schedule():
        assert entry.app == CORE or entry.app in apps, f"{entry.message}: unknown app {entry.app!r}"


def test_every_row_names_a_command_its_app_owns() -> None:
    """The EDS packet a row names exists and belongs to the row's app."""
    known = packets_by_name()
    for entry in load_schedule():
        assert entry.message in known, f"{entry.message} is no EDS packet"
        package = known[entry.message].target_app
        assert owner_of(package) == entry.app, (
            f"{entry.message}: owned by {package}, row says {entry.app}"
        )


def test_mission_macros_resolve_to_the_named_packet() -> None:
    """A row's orrery_msgids.h macro has the MsgId of the EDS packet the row names."""
    known, mids = packets_by_name(), mission_mid_values()
    for entry in load_schedule():
        if entry.mid.startswith("CFE_"):
            continue
        assert entry.mid in mids, f"{entry.message}: {entry.mid} is not a command MsgId macro"
        msgid = known[entry.message].msgid
        assert mids[entry.mid] == msgid, (
            f"{entry.mid} = 0x{mids[entry.mid]:04X}, {entry.message} is 0x{msgid:04X}"
        )


def test_the_camera_is_never_scheduled() -> None:
    """No CAM message is scheduled; camera housekeeping is ground-polled."""
    assert not [e for e in load_schedule() if e.app == "cam" or e.message.startswith("CAM_")]


def test_the_first_sc_housekeeping_request_goes_on_the_first_frame() -> None:
    """SC_SEND_HK has offset 0: SC starts its boot RTS on the first request."""
    (sc,) = [e for e in load_schedule() if e.message == "SC_SEND_HK"]
    assert sc.offset == 0.0


def test_a_row_past_a_day_is_refused(tmp_path: Path) -> None:
    """A period longer than the table can hold is a TableError, not a wrapped integer."""
    path = tmp_path / "schedule.toml"
    path.write_text(
        '[[entry]]\nmessage = "X"\nmid = "X_MID"\napp = "core"\nperiod = 90000.0\noffset = 0.0\n',
        encoding="utf-8",
    )
    with pytest.raises(TableError, match="period"):
        load_schedule(path)


# --- per vehicle --------------------------------------------------------------------


def vehicle_apps(scenario: Path, vehicle: str) -> set[str]:
    """The apps a scenario's vehicle starts."""
    return {row.name for row in select_apps(load_apps(), load_registry(), scenario, vehicle)}


@pytest.mark.parametrize(
    ("scenario", "vehicle"),
    [
        ("chief.toml", "chief"),
        ("camera_ops.toml", "chief"),
        ("fault_protection_overspeed.toml", "chief"),
        ("lesson_wheel_failure_pyramid.toml", "chief"),
    ],
)
def test_a_vehicle_schedules_only_its_own_apps(scenario: str, vehicle: str) -> None:
    """The header's rows are the registry rows for core and the apps the vehicle runs."""
    path = SCENARIOS / scenario
    apps = vehicle_apps(path, vehicle)
    rows = header_rows(vehicle_header(path, vehicle))
    assert rows == [e.mid for e in vehicle_schedule(apps)]
    owners = {e.mid: e.app for e in load_schedule()}
    assert {owners[mid] for mid in rows} <= apps | {CORE}


def test_lc_housekeeping_is_scheduled_only_with_fault_protection() -> None:
    """LC_SEND_HK appears exactly on the vehicles that run lc."""
    protected = vehicle_header(SCENARIOS / "fault_protection_overspeed.toml", "chief")
    plain = vehicle_header(SCENARIOS / "chief.toml", "chief")
    assert "ORRERY_LC_SEND_HK_MID" in header_rows(protected)
    assert "ORRERY_LC_SEND_HK_MID" not in header_rows(plain)


def test_the_default_header_schedules_every_app() -> None:
    """With no scenario every registry row is scheduled (the all-parts build runs every app)."""
    assert header_rows(default_header()) == [e.mid for e in load_schedule()]


def test_a_row_outside_the_vehicle_is_dropped() -> None:
    """vehicle_schedule keeps core rows and the named apps' rows, in registry order."""
    rows = vehicle_schedule({"fcs"})
    assert {e.app for e in rows} == {CORE, "fcs"}
    assert all(isinstance(e, ScheduleEntry) for e in rows)


def test_only_the_cf_wakeup_keeps_host_time() -> None:
    """Every row follows sim time except CF's wakeup, whose timers face a wall-clock peer."""
    host = [e.message for e in load_schedule() if e.clock == "host"]
    assert host == ["CF_WAKE_UP"]


def test_a_row_renders_its_clock() -> None:
    """The header row carries the clock macro tick_sch_tbl.h defines and the payload word."""
    rows = render_schedule(
        [
            ScheduleEntry("A", "A_MID", "core", 4.0, 1.0),
            ScheduleEntry("B", "B_MID", "core", 0.1, 0.0, "host"),
            ScheduleEntry("C", "C_MID", "core", 1.0, 0.0, arg="OUT_MID"),
        ]
    )
    assert "        {A_MID, 4000u, 1000u, TICK_SCH_CLOCK_SIM, 0u}, /* A */ \\" in rows
    assert "        {B_MID, 100u, 0u, TICK_SCH_CLOCK_HOST, 0u}, /* B */ \\" in rows
    assert "        {C_MID, 1000u, 0u, TICK_SCH_CLOCK_SIM, OUT_MID}, /* C */ \\" in rows


@pytest.mark.parametrize(("clock", "period"), [("wall", 1.0), ("host", 0.0), ("host", 0.005)])
def test_a_bad_clock_row_is_refused(tmp_path: Path, clock: str, period: float) -> None:
    """An unknown clock, or a host row faster than 10 ms, is a TableError."""
    path = tmp_path / "schedule.toml"
    path.write_text(
        f'[[entry]]\nmessage = "X"\nmid = "X_MID"\napp = "core"\nperiod = {period}\n'
        f'offset = 0.0\nclock = "{clock}"\n',
        encoding="utf-8",
    )
    with pytest.raises(TableError, match="clock"):
        load_schedule(path)


# --- built table, when a mission build exists -------------------------------------


@pytest.mark.skipif(not TABLE_BIN.exists(), reason="no mission build on this machine")
def test_the_built_table_schedules_every_registry_row() -> None:
    """The all-parts build's table holds one row per registry row, with the same owners.

    Layout: big-endian cFE header (64 B), table header (12 B + 40 B name), then data from
    byte 116 in native order: 32 rows of (MsgId, PeriodMs, OffsetMs, Clock, Arg) u32.
    """
    raw = TABLE_BIN.read_bytes()
    assert struct.unpack_from(">I", raw, 0)[0] == 0x63464531  # 'cFE1'
    assert raw[76:93].split(b"\0")[0] == b"TICK_SCH.Schedule"
    data = raw[116:]
    rows = [struct.unpack_from("<IIIII", data, i * 20) for i in range(32)]
    built = [row for row in rows if row[0] != 0]
    registry = load_schedule()
    assert [row[1:4] for row in built] == [
        (round(e.period * 1000), round(e.offset * 1000), int(e.clock == "host")) for e in registry
    ]
    byid = {p.msgid: p for p in mission_packets(build_eds(CFS, MISSION_DEFS).packets())}
    assert Counter(owner_of(byid[row[0]].target_app) for row in built) == Counter(
        e.app for e in registry
    )
