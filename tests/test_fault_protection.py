"""Fault protection: rules and overrides, LC table and SC RTS images, and the generated header."""

from __future__ import annotations

import re
import struct
import tomllib
from pathlib import Path

import pytest

from codegen.emit_limits import AP_FIELDS, actionpoint_colors, actionpoint_text
from codegen.emit_tables import default_header, vehicle_header
from sim import fault_protection as fp

REPO = Path(__file__).resolve().parents[1]
SCENARIOS = REPO / "sim" / "scenarios"
FP_SCENARIO = SCENARIOS / "fault_protection_overspeed.toml"
INC = REPO / "cfs_mission" / "mission" / "orrery_defs" / "inc"
CFS = REPO / "cfs_mission" / "cFS"
MISSION_DEFS = REPO / "cfs_mission" / "mission" / "orrery_defs" / "eds"
needs_eds = pytest.mark.skipif(not CFS.is_dir(), reason="cFS is not fetched")


def _doc(text: str) -> dict:
    craft = (
        '[[spacecraft]]\nname = "chief"\n[[spacecraft.effectors]]\ntype = "reactionWheels"\n'
        "[[spacecraft.effectors.wheels]]\nmax_speed = 400.0\n"
    )
    return tomllib.loads(craft + text)


def test_the_registry_holds_the_default_rules_in_actionpoint_order() -> None:
    """Four SAFE rules, then high_rate and momentum_high; command_loss and the last two are off."""
    rules = fp.load_rules()
    assert [r.name for r in rules] == [
        "wheel_overspeed",
        "pointing_error",
        "sensor_stale",
        "command_loss",
        "high_rate",
        "momentum_high",
    ]
    assert [r.number for r in rules] == [0, 1, 2, 3, 4, 5]
    assert [r.enabled for r in rules] == [True, True, True, False, False, False]
    assert [r.rts for r in rules] == [3, 3, 3, 4, 5, 6]
    numbers = [w.number for r in rules for w in r.watches]
    assert numbers == list(range(len(numbers))), numbers


def test_a_vehicle_without_the_section_runs_no_fault_protection() -> None:
    """No [fault_protection.<vehicle>] table means no rules, not the defaults."""
    assert fp.vehicle_rules(_doc(""), "chief") is None
    assert fp.vehicle_rules(_doc("[fault_protection.deputy]\n"), "chief") is None


def test_the_overspeed_threshold_follows_the_slowest_wheel() -> None:
    """With no override the overspeed watch sits at 0.90 of the slowest wheel's max speed."""
    rules = fp.vehicle_rules(_doc("[fault_protection.chief]\n"), "chief")
    assert rules is not None
    assert rules[0].watches[0].value == pytest.approx(360.0)


def test_overrides_set_threshold_persistence_and_enabled() -> None:
    """A rule's table overrides its threshold watch, persistence and enabled flag."""
    text = (
        "[fault_protection.chief.wheel_overspeed]\nthreshold = 150.0\npersistence = 3\n"
        "[fault_protection.chief.command_loss]\nenabled = true\nthreshold = 600.0\n"
    )
    rules = {r.name: r for r in fp.vehicle_rules(_doc(text), "chief") or []}
    assert rules["wheel_overspeed"].watches[0].value == 150.0
    assert rules["wheel_overspeed"].persistence == 3
    assert rules["command_loss"].enabled
    assert rules["command_loss"].watches[0].value == 600.0
    assert rules["pointing_error"].watches[1].value == 1  # not a threshold watch


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[fault_protection.chief.wheel_spin]\nthreshold = 1.0\n", "no fault-protection rule"),
        ("[fault_protection.chief.wheel_overspeed]\nlimit = 1.0\n", "unknown override keys"),
    ],
)
def test_an_unknown_rule_or_key_is_refused(text: str, message: str) -> None:
    """A misspelt rule or override key is an error, not a silent default."""
    with pytest.raises(fp.FaultProtectionError, match=message):
        fp.vehicle_rules(_doc(text), "chief")


def test_the_wdt_image_carries_each_watch_at_its_monitor_offset() -> None:
    """Watchpoint 0 compares FCS_MON_TLM MaxWheelSpeed as a float; unused slots are marked."""
    rules = fp.vehicle_rules(tomllib.loads(FP_SCENARIO.read_text()), "chief")
    assert rules is not None
    image = fp.wdt_image(rules)
    assert len(image) == fp.LC_MAX_WATCHPOINTS * fp.WDT_ENTRY.size == 4928
    kind, op, mid, offset, mask, value, _age, _arg = fp.WDT_ENTRY.unpack_from(image, 0)
    assert (kind, op, mid) == (fp.LC_DATA_WATCH_FLOAT_LE, fp.OPERATORS[">"], fp.FCS_MON_TLM_MID)
    assert offset == fp.monitor_offset("MaxWheelSpeed") == 16 + 12
    assert mask == fp.LC_BITMASK_NONE
    assert struct.unpack("<f", struct.pack("<I", value))[0] == 150.0
    used = sum(len(r.watches) for r in rules)
    unused = fp.WDT_ENTRY.unpack_from(image, fp.WDT_ENTRY.size * used)
    assert unused[:2] == (fp.LC_DATA_WATCH_NOT_USED, fp.LC_OPER_NONE)


def test_the_adt_image_starts_the_rules_rts_after_its_persistence() -> None:
    """Actionpoint 1 (pointing_error) is ACTIVE, starts RTS 3 after 300 fails, ANDs WP1 and WP2."""
    rules = fp.vehicle_rules(tomllib.loads(FP_SCENARIO.read_text()), "chief")
    assert rules is not None
    image = fp.adt_image(rules)
    assert len(image) == fp.LC_MAX_ACTIONPOINTS * fp.ADT_ENTRY.size == 14784
    fields = fp.ADT_ENTRY.unpack_from(image, fp.ADT_ENTRY.size)
    assert fields[0] == fp.LC_APSTATE_ACTIVE
    assert rules[1].rpn() == [1, 2, fp.LC_RPN_AND, fp.LC_RPN_EQUAL]
    assert 3 in fields and 300 in fields
    disabled = fp.ADT_ENTRY.unpack_from(image, fp.ADT_ENTRY.size * 3)
    assert disabled[0] == fp.LC_APSTATE_DISABLED
    after = fp.ADT_ENTRY.unpack_from(image, fp.ADT_ENTRY.size * len(rules))
    assert after[0] == fp.LC_APSTATE_NOT_USED


@pytest.mark.parametrize("protected", [True, False])
def test_the_rts_images_fit_and_check_their_sums(protected: bool) -> None:
    """Every RTS fits SC's buffer and the XOR of each command's bytes is 0xFF."""
    images = fp.rts_images(protected)
    assert sorted(images) == [1, 2, 3, 4, 5, 6]
    for number, image in images.items():
        assert len(image) <= fp.SC_RTS_BUFF_BYTES, number
        at = 0
        while at < len(image):
            assert struct.unpack_from("<I", image, at)[0] == 0
            length = struct.unpack_from(">H", image, at + 8)[0] + 7
            fold = 0
            for byte in image[at + 4 : at + 4 + length]:
                fold ^= byte
            assert fold == 0xFF, f"RTS {number} command at {at}: checksum fold {fold:#x}"
            at += 4 + length + (-length % 4)


@needs_eds
def test_the_rts_commands_equal_the_ground_dictionary() -> None:
    """Each RTS command is byte-equal to the ground's build of the same dictionary command."""
    from sim.ats_compose import build_command

    assert fp.command(fp.FCS_CMD_MID, fp.FCS_SAFE_FC) == build_command("FCS_CMD.SafeCmd")
    enable = fp.command(fp.SC_CMD_MID, fp.SC_ENABLE_RTS_CC, struct.pack("<HH", 3, 0))
    assert enable == build_command("SC_CMD.EnableRtsCmd", {"RtsNum": 3})
    active = fp.command(fp.LC_CMD_MID, fp.LC_SET_LC_STATE_CC, struct.pack("<HH", 1, 0))
    assert active == build_command("LC_CMD.SetLCStateCmd", {"NewLCState": 1})
    assert fp.command(fp.SC_CMD_MID, fp.SC_NOOP_CC) == build_command("SC_CMD.NoopCmd")


def test_an_unprotected_vehicle_boots_a_no_op_rts() -> None:
    """Without fault protection RTS 1 and 2 hold one SC no-op, so SC's boot start succeeds."""
    images = fp.rts_images(protected=False)
    noop = fp.rts_image([fp.command(fp.SC_CMD_MID, fp.SC_NOOP_CC)])
    assert images[1] == images[2] == noop


@needs_eds
def test_the_monitor_fields_match_the_eds_packet() -> None:
    """MONITOR lists FCS_MON_TLM's payload in wire order with its types."""
    from codegen.eds2cosmos import build_eds, mission_packets
    from codegen.eds_model import Leaf

    packets = mission_packets(build_eds(CFS, MISSION_DEFS).packets())
    mon = next(p for p in packets if p.name == "FCS_MON_TLM")
    assert mon.msgid == fp.FCS_MON_TLM_MID
    payload = [
        leaf
        for leaf in mon.items
        if isinstance(leaf, Leaf) and leaf.name.startswith("FCS.Payload.")
    ]
    seen = [(leaf.name.removeprefix("FCS.Payload."), leaf.cbase, leaf.bits) for leaf in payload]
    kinds = {"u32": "uint", "f32": "float"}
    assert seen == [(name, kinds[kind], 32) for name, kind in fp.MONITOR]


def test_the_c_mirror_matches_the_monitor_size() -> None:
    """orrery_bus_msg.h asserts the monitor payload size that MONITOR implies."""
    header = (INC / "orrery_bus_msg.h").read_text(encoding="utf-8")
    m = re.search(r"sizeof\(FcsMon_Payload_t\) == (\d+)", header)
    assert m and int(m.group(1)) == 4 * len(fp.MONITOR)


def test_the_actionpoint_items_sit_in_lc_housekeeping() -> None:
    """AP n's state and result bits follow LC's packing: odd actionpoints take the high nibble."""
    assert fp.LC_HK_AP_RESULTS == 64
    assert fp.ap_result_bits(0) == (8 * 64 + 4, 8 * 64 + 6)
    assert fp.ap_result_bits(1) == (8 * 64, 8 * 64 + 2)
    assert fp.ap_result_bits(2) == (8 * 65 + 4, 8 * 65 + 6)
    rules = fp.vehicle_rules(tomllib.loads(FP_SCENARIO.read_text()), "chief") or []
    text = actionpoint_text("SAT_CHIEF", rules, actionpoint_colors())
    assert "ITEM AP0_WHEEL_OVERSPEED_STATE 516 2 UINT" in text
    assert text.count("ITEM ") == len(rules) * len(AP_FIELDS)
    assert "STATE PASSIVE 2 RED" in text


def test_the_vehicle_header_carries_the_tables_and_the_safe_mode() -> None:
    """A fault-protection vehicle's header switches LC on and names sun_safe as the SAFE mode."""
    text = vehicle_header(FP_SCENARIO, "chief")
    assert "#define ORRERY_FAULT_PROTECTION 1" in text
    assert "#define ORRERY_FCS_SAFE_MODE_ID 1u" in text
    assert "MaxWheelSpeed, Float32, 150.0f" in text
    assert text.count("ORRERY_LC_WP(") == 10
    assert text.count("ORRERY_LC_WP_UNUSED") == fp.LC_MAX_WATCHPOINTS - 10
    assert text.count("ORRERY_LC_AP(") == 6
    assert text.count("ORRERY_LC_AP_UNUSED") == fp.LC_MAX_ACTIONPOINTS - 6
    for number in range(1, 7):
        assert f"#define ORRERY_SC_RTS{number}_BYTES {{" in text


def test_the_default_header_runs_no_fault_protection() -> None:
    """Without a scenario LC is off, SAFE selects no mode and every table slot is unused."""
    text = default_header()
    assert "#define ORRERY_FAULT_PROTECTION 0" in text
    assert "#define ORRERY_FCS_SAFE_MODE_ID 0u" in text
    assert "ORRERY_LC_WP(" not in text and "ORRERY_LC_AP(" not in text


def test_a_vehicle_without_onboard_control_has_no_safe_mode() -> None:
    """SAFE selects sun_safe only where the vehicle declares onboard control."""
    assert "#define ORRERY_FCS_SAFE_MODE_ID 0u" in vehicle_header(SCENARIOS / "chief.toml", "chief")


def test_the_cli_builds_table_files_for_a_ground_load(tmp_path: Path) -> None:
    """``build --set`` writes both LC table files with the overridden threshold."""
    out = tmp_path / "tables"
    argv = ["build", "--scenario", str(FP_SCENARIO), "--vehicle", "chief"]
    assert fp.main([*argv, "--set", "wheel_overspeed.threshold=200", "--out", str(out)]) == 0
    wdt = (out / "lc_def_wdt.tbl").read_bytes()
    assert wdt[-4928:].find(struct.pack("<f", 200.0)) == fp.WDT_ENTRY.size * 0 + 16
    assert (out / "lc_def_adt.tbl").stat().st_size > 14784


@pytest.mark.parametrize(
    ("c_name", "xml_name"),
    [
        ("ORRERY_LC_SAMPLE_AP_TOPICID", "LC_SAMPLE_AP_TOPICID"),
        ("ORRERY_SC_SEND_HK_TOPICID", "SC_SEND_HK_TOPICID"),
    ],
)
def test_the_c_topics_fcs_sends_on_match_the_eds(c_name: str, xml_name: str) -> None:
    """The LC sample and SC housekeeping topics fcs uses equal the EDS topic offsets."""
    header = (INC / "orrery_topicids.h").read_text(encoding="utf-8")
    xml = (MISSION_DEFS / "cfe-topicids.xml").read_text(encoding="utf-8")
    c_value = re.search(rf"#define {c_name}\s+(\d+)", header)
    xml_value = re.search(rf'name="{xml_name}"\s+value="[^"]*\+ (\d+)"', xml)
    assert c_value and xml_value and c_value.group(1) == xml_value.group(1)


def test_sc_is_built_with_the_rts_count_fault_protection_loads() -> None:
    """The SC interface override sizes SC for exactly SC_NUMBER_OF_RTS sequences."""
    header = REPO / "cfs_mission/mission/orrery_defs/config/sc_interface_cfg_values.h"
    found = re.search(r"#define ORRERY_SC_INTERFACE_NUMBER_OF_RTS\s+(\d+)", header.read_text())
    assert found is not None, f"{header} defines no RTS count"
    assert int(found.group(1)) == fp.SC_NUMBER_OF_RTS
