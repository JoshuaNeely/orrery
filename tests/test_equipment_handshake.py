"""The boot equipment handshake between the simulation and flight software.

The scenario declares installed equipment, the flight binary carries a registry digest,
and the bus streams what decoded. These tests cover the shared bit order, the digest's
inputs, and the override options.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from sim.eds_link import available
from sim.forge_scenario import resolve_equipment_knobs
from sim.lockstep import OBSERVER_TOPICS, TOPIC_EQUIPMENT
from sim.parts import (
    REPO,
    equipment_bit,
    frame_rows,
    load_registry,
    registry_digest,
)

FRAMES_H = REPO / "cfs_mission" / "mission" / "orrery_defs" / "inc" / "orrery_frames.h"
BSK_LINK_EDS = REPO / "cfs_mission" / "mission" / "orrery_defs" / "eds" / "bsk_link.xml"
TOPICIDS_XML = REPO / "cfs_mission" / "mission" / "orrery_defs" / "eds" / "cfe-topicids.xml"
PLUGIN = REPO / "cosmos_plugin"

ROWS = frame_rows(load_registry())
NAMES = [row.name for row in ROWS]


def _write_registry(tmp_path: Path, text: str) -> list:
    path = tmp_path / "parts.toml"
    path.write_text(text)
    return load_registry(path)


def _registry_text(changed: str, value: str) -> str:
    """Return registry/parts.toml with the first ``changed`` replaced by ``value``."""
    text = (REPO / "registry" / "parts.toml").read_text()
    assert text.count(changed) >= 1, changed
    return text.replace(changed, value, 1)


def test_bit_order_is_the_generated_table_order() -> None:
    """orrery_frames.h lists topics in registry order, so bit indices agree in Python and C."""
    table = FRAMES_H.read_text()
    c_topics = re.findall(r'^\s+\{ "([A-Z]+)", "BSK_LINK/', table, flags=re.MULTILINE)
    assert c_topics == [row.zmq_topic for row in ROWS]


def test_baked_digest_matches_the_catalog_the_world_loads() -> None:
    """The digest in orrery_frames.h equals the registry's digest; re-run ``emit_frames`` if not."""
    baked = re.search(
        r"#define BSK_LINK_EQUIPMENT_REGISTRY_HASH 0x([0-9a-f]{8})u", FRAMES_H.read_text()
    )
    assert baked is not None, "no baked registry digest in orrery_frames.h"
    assert baked.group(1) == registry_digest(load_registry())


def test_digest_moves_with_wire_semantics_only(tmp_path: Path) -> None:
    """The registry digest ignores display text and changes with any wire-format field."""
    base = load_registry()
    base_text = (REPO / "registry" / "parts.toml").read_text()
    assert registry_digest(base) == registry_digest(_write_registry(tmp_path, base_text))

    display_only = base_text.replace(
        'display = "GNSS receiver (orbital knowledge)"',
        'display = "GNSS, renamed by a poet"',
        1,
    )
    assert display_only != base_text
    assert registry_digest(_write_registry(tmp_path, display_only)) == registry_digest(base)

    # instance_field does not affect frame layout, so it is not a digest input.
    id_field = base_text.replace('instance_field = "CameraId"', 'instance_field = "CameraIdV2"', 1)
    assert id_field != base_text
    assert registry_digest(_write_registry(tmp_path, id_field)) == registry_digest(base)

    for label, changed in (
        ("topic", _registry_text('zmq_topic = "NAVSTATE"', 'zmq_topic = "NAVSTATE2"')),
        (
            "container",
            _registry_text(
                'eds_container = "BSK_LINK/NavState"', 'eds_container = "BSK_LINK/NavStateV2"'
            ),
        ),
        ("size", _registry_text("container_bytes = 64", "container_bytes = 72")),
        ("evs event", _registry_text("evs_info_id = 15", "evs_info_id = 19")),
        # The hardware type list sets the type mask's bit order.
        (
            "presence types",
            _registry_text(
                '"coarseSunSensor", "magnetometer"]',
                '"coarseSunSensor", "magnetometer", "dustDetector"]',
            ),
        ),
    ):
        assert registry_digest(_write_registry(tmp_path, changed)) != registry_digest(base), label


def test_declared_mask_reads_the_manifest_not_the_wire() -> None:
    """A row's bit is set when the TOML declares any bskforge type the row covers."""
    from sim.parts import declared_mask

    rows = ROWS
    by_name = {row.name: row for row in rows}

    def bit(name: str) -> int:
        return 1 << NAMES.index(name)

    assert declared_mask(["gpsReceiver"], None, rows) == bit("gnss")
    # A star tracker feeds both the onboard bundle and the attitude frame.
    assert declared_mask(["starTracker"], None, rows) == bit("onboard") | bit("attitude")
    # Coarse sun sensors likewise feed the onboard bundle and the sunaspect frame.
    assert declared_mask(["coarseSunSensor"], None, rows) == bit("onboard") | bit("sunaspect")
    wheels_and_nav = declared_mask(["reactionWheels", "gpsReceiver"], None, rows)
    assert wheels_and_nav == bit("onboard") | bit("gnss")
    assert declared_mask([], None, rows) == 0
    # A type no row covers sets no bit.
    assert declared_mask(["someDeviceNobodyImplemented"], None, rows) == 0

    # The onboard bundle covers the devices whose readings it carries; IMU data is in SENSOR.
    assert by_name["onboard"].bskforge_types == (
        "reactionWheels",
        "starTracker",
        "coarseSunSensor",
        "magnetometer",
    )
    assert declared_mask(["imuSensor"], None, rows) == 0


def test_infrastructure_rows_are_assigned_directly_never_by_type() -> None:
    """The transponder row is set only by a direct claim (a station reference), never by type.

    An override takes precedence, and a claim naming an unknown row is ignored.
    """
    from sim.parts import declared_mask

    rows = ROWS

    def bit(name: str) -> int:
        return 1 << NAMES.index(name)

    every_type = sorted({t for row in rows for t in row.bskforge_types})
    assert declared_mask(every_type, None, rows) & bit("transponder") == 0
    assert declared_mask([], None, rows, claims=["transponder"]) == bit("transponder")
    assert declared_mask(["gpsReceiver"], None, rows, claims=["transponder"]) == (
        bit("gnss") | bit("transponder")
    )
    assert declared_mask([], {"transponder": False}, rows, claims=["transponder"]) == 0
    assert declared_mask([], None, rows, claims=["no_such_row"]) == 0


def test_injections_misreport_bits_and_never_the_digest() -> None:
    """`resolve_equipment_knobs` validates bit, instance-id and digest overrides independently."""
    override, id_inject, digest = resolve_equipment_knobs(["attitude"], ["gnss"], "deadbeef", [])
    assert override == {"attitude": True, "gnss": False}
    assert id_inject == {}
    assert digest == "deadbeef"

    # Instance ids apply only to rows with ids, within the mask width.
    assert resolve_equipment_knobs([], [], None, ["camstate=2"])[1] == {"camstate": {2}}
    with pytest.raises(ValueError, match="pick one per part"):
        resolve_equipment_knobs(["attitude"], ["attitude"], None, [])
    with pytest.raises(ValueError, match="no such registered part"):
        resolve_equipment_knobs(["fluxCapacitor"], [], None, [])
    with pytest.raises(ValueError, match="wants ROW=ID"):
        resolve_equipment_knobs([], [], None, ["attitude=2"])
    with pytest.raises(ValueError, match="does not fit"):
        resolve_equipment_knobs([], [], None, ["camstate=33"])
    with pytest.raises(ValueError, match="8 hex digits"):
        resolve_equipment_knobs([], [], "not-hex", [])
    assert resolve_equipment_knobs([], [], "0x0", [])[2] == "00000000"


def test_handshake_never_reaches_the_ground() -> None:
    """EquipmentManifest has no TopicId and appears in no COSMOS definition."""
    eds = BSK_LINK_EDS.read_text()
    assert 'ContainerDataType name="EquipmentManifest"' in eds
    block = eds.split('ContainerDataType name="EquipmentManifest"', 1)[1]
    block = block.split("</ContainerDataType>", 1)[0]
    for field in ("SimTimeS", "Frame", "DeclaredBits", "RegistryHash", "DeclaredTypes"):
        assert f'name="{field}"' in block
    for slot in range(4):
        assert f'name="DeclaredIds{slot}"' in block

    assert "EquipmentManifest" not in TOPICIDS_XML.read_text()
    leaked = [
        path
        for path in PLUGIN.rglob("*")
        if path.is_file() and "EquipmentManifest" in path.read_text(errors="ignore")
    ]
    assert leaked == [], f"handshake leaked into the ground defs: {leaked}"


@pytest.mark.skipif(not available(), reason="EdsLib database not built")
def test_the_handshake_round_trips_through_the_mission_schema() -> None:
    """EquipmentManifest round-trips through the EDS codec without truncating any field."""
    from sim.eds_link import decode_equipment_manifest, encode_equipment_manifest

    packed = bytes(encode_equipment_manifest(12.5, 7, 0b101, "f0b0bfb6", [0b1, 0, 0, 0], 0x2A))
    assert len(packed) == 48
    frame = decode_equipment_manifest(packed)
    assert frame.sim_time_s == 12.5
    assert frame.frame == 7
    assert frame.declared_bits == 0b101
    assert frame.registry_hash == "f0b0bfb6"
    assert frame.declared_ids == (0b1, 0, 0, 0)
    # DeclaredTypes is 64-bit.
    assert frame.declared_types == 0x2A
    wide = decode_equipment_manifest(
        bytes(encode_equipment_manifest(1.0, 2, 0, "f0b0bfb6", [], 1 << 40))
    )
    assert wide.declared_types == 1 << 40

    # One camera: slot 0 (camstate) carries id 1.
    honest = decode_equipment_manifest(
        bytes(encode_equipment_manifest(1.0, 2, 0b1, "f0b0bfb6", [0b1]))
    )
    assert honest.declared_ids == (0b1, 0, 0, 0)
    with pytest.raises(ValueError, match="4 slots"):
        encode_equipment_manifest(1.0, 2, 0, "f0b0bfb6", [1, 2, 3, 4, 5])


def test_the_handshake_is_not_a_part() -> None:
    """EQUIPMENT is a control topic, not a registry observer topic."""
    assert TOPIC_EQUIPMENT == b"EQUIPMENT"
    assert TOPIC_EQUIPMENT.decode() not in OBSERVER_TOPICS
    assert all(row.zmq_topic != TOPIC_EQUIPMENT.decode() for row in ROWS)


def test_the_equipment_report_is_bus_internal_like_the_barrier_ack() -> None:
    """``BSK_LINK/EquipmentState`` is a bus packet for ``obc_hk``, absent from downlink and defs."""
    from codegen.eds2cosmos import TLM_EXCLUSIONS

    eds = BSK_LINK_EDS.read_text()
    assert 'ContainerDataType name="EquipmentState"' in eds
    assert 'Interface name="EQUIPMENT_STATE_TLM"' in eds
    assert "BSK_LINK_EQUIPMENT_STATE_TLM_TOPICID" in TOPICIDS_XML.read_text()
    assert "BSK_LINK_EQUIPMENT_STATE_TLM" in TLM_EXCLUSIONS
    leaked = [
        path
        for path in PLUGIN.rglob("*")
        if path.is_file() and "EquipmentState" in path.read_text(errors="ignore")
    ]
    assert leaked == [], f"equipment report leaked into the ground defs: {leaked}"


def test_the_equipment_report_crosses_only_on_change() -> None:
    """bsk_link publishes EquipmentState only on change, never per frame, and obc_hk mirrors it.

    A periodic publish can land inside the physics tick and change trajectory digests.
    """
    src = REPO / "cfs_mission/mission/apps/bsk_link/fsw/src"
    bsk = "".join(path.read_text() for path in sorted(src.glob("*.c")))
    assert "BSK_Link_AnnounceEquipmentState();" in bsk
    assert "REANNOUNCE" not in bsk, "a cadence returned: cadence is collision"
    frame_wake = bsk.split("BSK_Link_PublishSensorFrame();")[1].split("}")[0]
    assert "AnnounceEquipmentState(" not in frame_wake, (
        "the equipment report rode the tick: digests will move"
    )
    hk_dir = REPO / "cfs_mission/mission/apps/obc_hk/fsw/src"
    assert "BSK_LINK_EQUIPMENT_STATE_TLM_MID" in (hk_dir / "obc_hk_app.c").read_text()
    assert "orrery_equipment_types.h" in (hk_dir / "obc_hk_app.h").read_text()


@pytest.mark.parametrize("scenario", ["chief", "burn", "pair_ops"])
def test_every_streamed_row_is_declared(scenario: str, tmp_path: Path) -> None:
    """Each row a vehicle streams is set in the equipment mask it declares."""
    from sim.forge_scenario import STREAM_FACTS, ForgeFleet

    # no_display = true makes InitializeSimulation wait for a Vizard handshake.
    text = (REPO / "sim" / "scenarios" / f"{scenario}.toml").read_text()
    path = tmp_path / f"{scenario}.toml"
    path.write_text(text.replace("no_display = true\n", ""))
    world = ForgeFleet(path, lockstep=False)
    for body in world.bodies:
        declared = body.declared_equipment()
        for row in ROWS:
            if STREAM_FACTS[row.presence](body):
                assert declared & equipment_bit(row.name), (
                    f"{scenario}/{body.name}: streams {row.name!r} but declares "
                    f"mask {declared:#x} without it"
                )
