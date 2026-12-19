"""The recorder and payload sections, the tables they generate, and the uplinks that drive them."""

from __future__ import annotations

import struct
from collections.abc import Iterator
from pathlib import Path

import pytest

from codegen.emit_tables import render_hk_copy, render_payload, render_recorder, summary_rows
from sim import forge_scenario as fz
from sim.eds_link import PayloadCommand
from sim.faults import catalogue, check_fault
from sim.forge_scenario.payload import COLLECT, FREE, STOP
from sim.ground_commands import dispatched, payload_bytes
from sim.ground_commands import packets as command_packets
from sim.parts import equipment_bit
from sim.payload import PayloadError, mode_ids
from sim.payload import sections as payload_sections
from sim.recorder import Recorder, RecorderError, filters
from sim.recorder import sections as recorder_sections

REPO = Path(__file__).resolve().parents[1]
LESSON = REPO / "sim" / "scenarios" / "lesson_payload_ops.toml"


def _doc(**sections: object) -> dict[str, object]:
    craft = {
        "name": "chief",
        "fsw": {"modes": [{"name": "track"}, {"name": "point_a"}, {"name": "point_b"}]},
    }
    return {"spacecraft": [craft], **sections}


def _payload(*targets: tuple[str, str]) -> dict[str, object]:
    return {"chief": {"target": [{"name": n, "mode": m} for n, m in targets]}}


# --- the payload section ------------------------------------------------------------


def test_payload_targets_take_their_mode_ids_in_scenario_order() -> None:
    """Each target's pointing mode id is its 1-based place among the vehicle's modes."""
    doc = _doc(payload=_payload(("a", "point_a"), ("b", "point_b")))
    payload = payload_sections(doc)["chief"]
    assert mode_ids(doc, "chief", payload) == [2, 3]


def test_a_target_naming_an_undeclared_mode_is_refused() -> None:
    """A target's mode must be one of the vehicle's [[spacecraft.fsw.modes]]."""
    with pytest.raises(PayloadError, match="names mode 'point_z'"):
        payload_sections(_doc(payload=_payload(("a", "point_z"))))


def test_repeated_target_names_are_refused() -> None:
    """Two targets with one name would share a storage partition."""
    with pytest.raises(PayloadError, match="repeat"):
        payload_sections(_doc(payload=_payload(("a", "point_a"), ("a", "point_b"))))


def test_a_payload_for_an_unknown_vehicle_is_refused() -> None:
    """[payload.<vehicle>] must name a spacecraft of the scenario."""
    with pytest.raises(PayloadError, match="names no spacecraft"):
        payload_sections({"spacecraft": [{"name": "chief"}], "payload": {"deputy": {}}})


def test_the_payload_header_lists_target_names_in_slot_order() -> None:
    """ORRERY_PAYLOAD_TARGET_NAMES pads the unused slots with empty names."""
    payload = payload_sections(_doc(payload=_payload(("a", "point_a"))))["chief"]
    line = render_payload(payload)[1]
    assert line == '#define ORRERY_PAYLOAD_TARGET_NAMES {"a", "", "", "", "", "", "", ""}', line


# --- the recorder ---------------------------------------------------------------------


def _recorder(*files: dict[str, object]) -> Recorder:
    doc = {"spacecraft": [{"name": "chief"}], "recorder": {"chief": {"file": list(files)}}}
    return recorder_sections(doc)["chief"]


def test_recorder_filters_route_each_packet_to_every_file_that_names_it() -> None:
    """A packet two files record gets one filter row with two destinations."""
    recorder = _recorder(
        {"name": "hk", "packets": ["EPS_HK_TLM", "FCS_HK_TLM"], "every": 2},
        {"name": "power", "packets": ["EPS_HK_TLM"]},
    )
    rows = filters(recorder, {"EPS_HK_TLM": 0x08EB, "FCS_HK_TLM": 0x08CA})
    assert rows == [(0x08EB, [(0, 2), (1, 1)]), (0x08CA, [(0, 2)])], rows


def test_a_recorder_naming_an_unknown_packet_is_refused() -> None:
    """Every recorded packet must be mission telemetry."""
    recorder = _recorder({"name": "hk", "packets": ["NO_SUCH_TLM"]})
    with pytest.raises(RecorderError, match="no telemetry packet NO_SUCH_TLM"):
        filters(recorder, {"EPS_HK_TLM": 0x08EB})


def test_repeated_recorder_file_names_are_refused() -> None:
    """Two files with one basename would write the same DS file names."""
    with pytest.raises(RecorderError, match="repeats a file name"):
        _recorder({"name": "hk", "packets": ["A"]}, {"name": "hk", "packets": ["B"]})


def test_without_a_recorder_the_ds_tables_hold_nothing() -> None:
    """No [recorder.<vehicle>] defines neither DS file nor filter rows."""
    text = "\n".join(render_recorder(None))
    assert "ORRERY_DS_FILES" not in text and "ORRERY_DS_FILTERS" not in text, text


def test_a_recorder_file_becomes_a_ds_destination_and_its_filters() -> None:
    """The file's size and age limits and each packet's 1-in-N filter reach the header."""
    recorder = _recorder({"name": "hk", "packets": ["EPS_HK_TLM"], "every": 4, "max_age_s": 120})
    text = "\n".join(render_recorder(recorder))
    assert 'ORRERY_DS_FILE("hk", 16384u, 120u)' in text, text
    assert "{CFE_SB_MSGID_WRAP_VALUE(0x08EB), {ORRERY_DS_KEEP(0, 4)}}" in text, text


# --- the HK summary -----------------------------------------------------------------


def test_hk_copies_only_from_apps_the_vehicle_runs() -> None:
    """Summary rows whose source app is absent are left out of the copy table."""
    full = summary_rows({"eps", "payload", "ds", "fcs", "obc_hk", "hk"})
    lean = summary_rows({"fcs", "obc_hk", "hk"})
    assert len(lean) < len(full), (len(lean), len(full))
    assert all(source.split("_")[0] in ("FCS", "OBC") for _, source, _ in lean), lean
    count = next(line for line in render_hk_copy({"fcs", "obc_hk", "hk"}) if "COUNT" in line)
    assert count.endswith(f" {len(lean)}u"), count


# --- uplinks ----------------------------------------------------------------------------


def test_an_uplink_of_a_dispatched_command_packs_that_codes_payload() -> None:
    """CF_CMD fc 3 packs PlaybackDirCmd: class, keep, channel, priority, entity, two paths."""
    packet = dispatched(command_packets()["CF_CMD"], 3)
    args = {
        "cfdp_class": 1,
        "keep": 0,
        "chan_num": 0,
        "priority": 1,
        "dest_id": 23,
        "src_filename": "/cf/down/",
        "dst_filename": "rec/",
    }
    body = payload_bytes(packet, args)
    assert len(body) == 4 + 4 + 64 + 64, len(body)
    assert body[:8] == bytes([1, 0, 0, 1]) + struct.pack("<I", 23), body[:8]
    assert body[8:17] == b"/cf/down/" and body[17:72] == bytes(55)


def test_text_longer_than_its_field_is_refused() -> None:
    """A path that leaves no room for its terminating NUL does not fit."""
    packet = dispatched(command_packets()["CF_CMD"], 3)
    with pytest.raises(ValueError, match="holds 63 characters"):
        payload_bytes(packet, {"src_filename": "/" + "x" * 63})


# --- faults ---------------------------------------------------------------------------


def test_a_payload_vehicle_offers_instrument_and_storage_faults() -> None:
    """The catalogue gains instrument stuck_off and storage partition_fail."""
    doc = _doc(payload=_payload(("a", "point_a")))
    found = catalogue([{"name": "chief"}], None, payload_sections(doc))
    names = {c.name: c.kind for c in found["chief"].values()}
    assert names["instrument"] == "instrument" and names["storage"] == "storage", names
    fault = check_fault(
        {"vehicle": "chief", "component": "storage", "fault": "partition_fail", "value": 2},
        found,
    )
    assert fault["value"] == 2.0
    with pytest.raises(ValueError, match="names a partition"):
        check_fault(
            {"vehicle": "chief", "component": "storage", "fault": "partition_fail", "value": 0.5},
            found,
        )


def test_the_lesson_declares_three_targets_and_a_recorder() -> None:
    """lesson_payload_ops flies three targets, each with its own pointing mode."""
    import tomllib

    doc = tomllib.loads(LESSON.read_text(encoding="utf-8"))
    payload = payload_sections(doc)["chief"]
    assert [t.name for t in payload.target] == ["alpha", "bravo", "charlie"]
    assert mode_ids(doc, "chief", payload) == [2, 3, 4]
    assert recorder_sections(doc)["chief"].file[0].max_age_s == 120


# --- the world's instrument and storage ---------------------------------------------------


@pytest.fixture(scope="module")
def world() -> Iterator[fz.ForgeScenario]:
    """The payload lesson's vehicle, stepped without flight software."""
    scenario = fz.ForgeScenario(LESSON, lockstep=False)
    yield scenario
    scenario.close()


def test_a_payload_vehicle_takes_its_storage_from_bskforge(world: fz.ForgeScenario) -> None:
    """The payload's instrument and partitions are the vehicle's bskforge data section."""
    data = world.body.bundle.data
    assert list(data.devices) == ["payload"], list(data.devices)
    section = world.config.spacecraft[0].data
    assert section is not None, "expected the world to add the data section"
    partitions = section.partitions
    assert partitions == ["alpha", "bravo", "charlie"], partitions


def test_a_payload_and_a_data_section_on_one_vehicle_are_refused(tmp_path: Path) -> None:
    """[payload.<vehicle>] builds the storage, so [spacecraft.data] beside it is refused."""
    text = LESSON.read_text(encoding="utf-8")
    marker = "[[spacecraft]]\n"
    assert text.count(marker) == 1, "expected one vehicle in the lesson"
    head, tail = text.split(marker)
    first_table = tail.index("\n[")
    data = "\n[spacecraft.data]\ncapacity_bits = 1000.0\n"
    scenario = tmp_path / "both.toml"
    scenario.write_text(head + marker + tail[:first_table] + data + tail[first_table:])
    with pytest.raises(fz.ForgeError, match=r"drop its \[spacecraft\.data\]"):
        fz.ForgeScenario(scenario, lockstep=False)


def _payload_command(world: fz.ForgeScenario, action: int, target: int, bits: float = 0.0) -> None:
    world.body.apply_payload_command(
        PayloadCommand(world.sim_time_s, world.frame, action, target, bits)
    )


def test_the_instrument_fills_the_collected_targets_partition(world: fz.ForgeScenario) -> None:
    """Collecting bravo for 5 s stores 5 s of the instrument's rate in partition 2 only."""
    body = world.body
    world.run_to(world.sim_time_s + 2.0)
    _payload_command(world, COLLECT, 2)
    world.run_to(world.sim_time_s + 1.0)
    assert body.payload_facts()["collecting"] and body.payload_facts()["target"] == "bravo"
    start = body.partition_bits()
    world.run_to(world.sim_time_s + 5.0)
    _payload_command(world, STOP, 2)
    world.run_to(world.sim_time_s + 2.0)
    bits = body.partition_bits()
    assert bits[0] == 0.0 and bits[2] == 0.0, bits
    gained = bits[1] - start[1]
    assert 5 * 8000.0 <= gained <= 7 * 8000.0, f"expected about 5 s at 8 kbit/s, gained {gained}"
    assert not body.payload_facts()["collecting"]


def test_freeing_a_product_returns_its_storage(world: fz.ForgeScenario) -> None:
    """FREE removes the named bits from the target's partition."""
    body = world.body
    held = body.partition_bits()[1]
    assert held > 0.0, "no bravo data to free"
    _payload_command(world, FREE, 2, held)
    world.run_to(world.sim_time_s + 2.0)
    assert body.partition_bits()[1] == pytest.approx(0.0, abs=1.0)


def test_a_failed_partition_keeps_nothing(world: fz.ForgeScenario) -> None:
    """While partition_fail holds a partition, data written to it is lost every tick."""
    body = world.body
    body.inject_fault("storage", "partition_fail", 1.0)
    _payload_command(world, COLLECT, 1)
    world.run_to(world.sim_time_s + 4.0)
    assert body.partition_bits()[0] == 0.0, body.partition_bits()
    assert body.payload_facts()["failed_partition"] == 1
    body.clear_fault("storage", "partition_fail")
    _payload_command(world, STOP, 1)
    world.run_to(world.sim_time_s + 2.0)


def test_an_instrument_stuck_off_produces_nothing(world: fz.ForgeScenario) -> None:
    """A stuck_off instrument collects no data although the payload app commands it."""
    body = world.body
    body.inject_fault("instrument", "stuck_off")
    before = body.partition_bits()[2]
    _payload_command(world, COLLECT, 3)
    world.run_to(world.sim_time_s + 4.0)
    assert body.partition_bits()[2] == before and not body.payload_facts()["collecting"]
    body.clear_fault("instrument", "stuck_off")
    _payload_command(world, STOP, 3)
    world.run_to(world.sim_time_s + 2.0)


def test_a_payload_vehicle_declares_the_payload_stream(world: fz.ForgeScenario) -> None:
    """The equipment manifest claims the payload row it streams, so bsk_link accepts it."""
    bit = equipment_bit("payload")
    declared = world.body.declared_equipment()
    assert declared & bit, f"payload bit {bit:#x} missing from {declared:#x}"
