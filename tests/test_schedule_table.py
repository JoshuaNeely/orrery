"""The SCH_LAB schedule table only targets the core and baseline apps every vehicle runs.

Optional app housekeeping such as CAM_HK is polled from the ground through the scoped dictionary,
so a scenario can omit an app without a timer commanding it. `LEDGER` lists the scheduled
messages; when a mission build exists, the built .tbl's MsgIds resolve to the same owners.
"""

from __future__ import annotations

import functools
import re
import struct
from collections import Counter

import pytest

from codegen.eds2cosmos import build_eds, mission_packets
from codegen.emit_startup import load_apps
from sim.parts import REPO

TABLE_SRC = REPO / "cfs_mission" / "mission" / "orrery_defs" / "tables" / "sch_lab_table.c"
TABLE_BIN = REPO / "cfs_mission" / "mission" / "build" / "exe" / "cpu1" / "cf" / "sch_lab_table.tbl"
CFS = REPO / "cfs_mission" / "cFS"
MISSION_DEFS = REPO / "cfs_mission" / "mission" / "orrery_defs" / "eds"

CORE = "core"

# Scheduled topicid stems (macro name minus _MID) and the app each belongs to.
LEDGER = {
    "CFE_ES_SEND_HK": CORE,
    "CFE_EVS_SEND_HK": CORE,
    "CFE_TIME_SEND_HK": CORE,
    "CFE_SB_SEND_HK": CORE,
    "CFE_TBL_SEND_HK": CORE,
    "CF_SEND_HK": "cf",
    "CF_WAKE_UP": "cf",
    "FCS_SEND_HK": "fcs",
    "OBC_HK_SEND_HK": "obc_hk",
    "SC_SEND_HK": "sc",
}

ENTRY = re.compile(r"CFE_SB_MSGID_WRAP_VALUE\((\w+)_MID\)")
GUARD = re.compile(r"#ifdef\s+(\w+)")


def scheduled_stems() -> set[str]:
    """Return every scheduled topicid stem in the table source.

    The table has no #ifdef guards; any new guard fails the test rather than being parsed.
    """
    stems: set[str] = set()
    guards: set[str] = set()
    depth = 0
    for line in TABLE_SRC.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("#ifdef"):
            guards.update(m.group(1) for m in GUARD.finditer(line))
            depth += 1
        elif line.lstrip().startswith("#endif"):
            depth -= 1
        elif depth == 0:
            stems.update(m.group(1) for m in ENTRY.finditer(line))
    assert not guards, f"schedule guards returned: {sorted(guards)}"
    return stems


@functools.lru_cache(maxsize=1)
def scheduled_msgids() -> list[int]:
    """Return the nonzero MsgIds of the built table, in slot order.

    Layout: big-endian cFE header (64 B), big-endian table header (12 B + 40 B name), then data from
    byte 116 in native order: TickRate u32 and 32 entries of stride 76 with MsgId u32 first. No CRC.
    """
    raw = TABLE_BIN.read_bytes()
    assert struct.unpack_from(">I", raw, 0)[0] == 0x63464531  # 'cFE1'
    assert raw[76:93].split(b"\0")[0] == b"SCH_LAB.Schedule"
    data = raw[116:]
    return [mid for i in range(32) if (mid := struct.unpack_from("<I", data, 4 + i * 76)[0]) != 0]


@functools.lru_cache(maxsize=1)
def owners_on_wire() -> Counter[str]:
    """Return the owning app of each scheduled MsgId, resolved through the EDS."""
    byid = {p.msgid: p for p in mission_packets(build_eds(CFS, MISSION_DEFS).packets())}
    owner = {pkg: row.name for row in load_apps() for pkg in row.eds_packages}
    seen: Counter[str] = Counter()
    for mid in scheduled_msgids():
        pkg = byid[mid].target_app
        seen[CORE if pkg.startswith("CFE_") else owner[pkg]] += 1
    return seen


# --- committed table source ------------------------------------------------------


def test_the_committed_schedule_is_exactly_the_ledger() -> None:
    """The table source schedules exactly the messages in `LEDGER`."""
    stems, ledger = scheduled_stems(), set(LEDGER)
    assert stems == ledger, (
        f"schedule moved: gained {sorted(stems - ledger)}, lost {sorted(ledger - stems)}"
    )


def test_every_timer_target_is_an_organ_every_vehicle_grows() -> None:
    """Every scheduled app is core or a baseline app in the inventory."""
    rows = {row.name: row for row in load_apps()}
    for stem, app in LEDGER.items():
        if app == CORE:
            continue
        assert app in rows, f"{stem}: scheduled app {app!r} is not in the inventory"
        assert rows[app].baseline, f"{stem}: the timer may not speak to declared {app!r}"


def test_the_eye_never_ticks_from_the_timer() -> None:
    """No CAM message is scheduled; camera housekeeping is ground-polled."""
    assert "cam" not in LEDGER.values()
    assert not [stem for stem in scheduled_stems() if stem.startswith("CAM_")]


# --- built table, when a mission build exists -------------------------------------


@pytest.mark.skipif(not TABLE_BIN.exists(), reason="no mission build on this machine")
def test_the_built_table_schedules_exactly_the_ledger() -> None:
    """The built table has the same count and owners as `LEDGER`.

    Owners are compared because topicid macro names differ from packet names
    (OBC_HK_SEND_HK_MID schedules OBC_SEND_HK).
    """
    assert len(scheduled_msgids()) == len(LEDGER)
    assert owners_on_wire() == Counter(a for a in LEDGER.values() if a != CORE) + Counter(
        {CORE: sum(1 for a in LEDGER.values() if a == CORE)}
    )
