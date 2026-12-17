"""Parts registry: types exist in bskforge and implemented rows match their surfaces.

Surfaces checked: topic ids, MsgId headers, EVS ids, ZMQ topics, EDS container size, acceptance
packets and bus subscribers. Rows not yet implemented (`implemented = false`) are skipped.
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path
from typing import get_args, get_origin

import pytest

from sim.parts import (
    Part,
    declared_id_masks,
    id_rows,
    load_registry,
    mount_limits,
    mount_rule_violations,
)
from sim.upstream_schema import schema_hardware_blocks, schema_spacecraft_hardware_blocks

REPO = Path(__file__).resolve().parent.parent
MISSION_DEFS = REPO / "cfs_mission" / "mission" / "orrery_defs"
EDS_DIR = MISSION_DEFS / "eds"
APPS = REPO / "cfs_mission" / "mission" / "apps"

PARTS = load_registry()
LANDED = [p for p in PARTS if p.implemented]


def test_registry_loads_the_catalog() -> None:
    """The registry loads and the gnss row declares its truth-pair check."""
    names = {p.name for p in PARTS}
    assert {"gnss", "onboard", "attitude"} <= names
    gnss = next(p for p in PARTS if p.name == "gnss")
    assert gnss.check is not None and gnss.check.kind == "truth_pair"
    assert gnss.declared["pos_sigma"] == "pos_sigma_m"


def test_driver_topics_are_exactly_the_implemented_rows() -> None:
    """Lockstep observer topics equal the implemented bsk_link rows' topics."""
    from sim.lockstep import OBSERVER_TOPICS

    assert OBSERVER_TOPICS == {p.zmq_topic for p in LANDED if p.consumer == "bsk_link"}


def test_every_implemented_part_ships_its_check() -> None:
    """Every implemented row with a check appears in the truth checks and the pair's sigma map."""
    from sim.fleet import scenario_vehicles
    from sim.truth_checks import declared_sigmas, truth_pair_rows

    pair_ops = REPO / "sim/scenarios/pair_ops.toml"
    sigmas = declared_sigmas(pair_ops)
    promised = {p.name for p in PARTS if p.implemented and p.check is not None}
    assert {row.name for row in truth_pair_rows()} == promised
    pair_fleet = scenario_vehicles(pair_ops)
    assert set(sigmas) == {v.name for v in pair_fleet}
    for per_part in sigmas.values():
        assert per_part["gnss"] is not None


def test_identity_surfaces_are_the_registry_rendered() -> None:
    """Generated identity headers and the topicids XML region match what `emit_frames` renders.

    Regenerate with `uv run python -m codegen.emit_frames`.
    """
    from codegen.emit_frames import (
        OUT,
        OUT_MSGIDS,
        OUT_TOPICIDS,
        TOPICIDS_XML,
        emit_frames_header,
        emit_part_msgids,
        emit_part_topicids,
        render_topicids_xml,
    )

    parts = load_registry()
    assert OUT.read_text() == emit_frames_header(parts)
    assert OUT_TOPICIDS.read_text() == emit_part_topicids(parts)
    assert OUT_MSGIDS.read_text() == emit_part_msgids(parts)
    xml = TOPICIDS_XML.read_text()
    assert xml == render_topicids_xml(xml, parts)


def test_bskforge_types_exist_in_the_catalog() -> None:
    """Every `bskforge_type` exists in the schema.

    The catalog is the sensor and effector unions, root list sections such as ``[[camera]]``,
    and nested hardware blocks such as ``fuel_tank`` and ``power``.
    """
    from bskforge.schema.effectors import EffectorConfig
    from bskforge.schema.root import ScenarioConfig
    from bskforge.schema.sensors import SensorConfig

    catalog: set[str] = set()
    for union in (SensorConfig, EffectorConfig):
        for cls in get_args(get_args(union)[0]):  # Annotated[Union[...], discriminator]
            default = cls.model_fields["type"].default
            if isinstance(default, str):
                catalog.add(default)
    for name, field in ScenarioConfig.model_fields.items():
        if name != "spacecraft" and get_origin(field.annotation) is list:
            catalog.add(name)  # root list sections are modules; spacecraft is not hardware
    catalog |= schema_hardware_blocks()
    catalog |= schema_spacecraft_hardware_blocks()
    claimed = {t for p in PARTS for t in p.bskforge_types}
    assert claimed <= catalog, f"registry names types the schema lacks: {claimed - catalog}"


def test_topic_offsets_and_mids_are_unique_across_the_registry() -> None:
    """No two parts share a topic offset, MsgId name, ZMQ topic or EVS id."""
    assert len({p.topic_offset for p in PARTS}) == len(PARTS), (
        "two rows at one topic_offset would render two names onto ONE TopicId: "
        "identical MsgIds on the bus, and nothing downstream would notice"
    )
    assert len({p.mid_name for p in PARTS}) == len(PARTS)
    assert len({p.zmq_topic for p in PARTS}) == len(PARTS)
    events = [p.evs_info_id for p in PARTS if p.evs_info]
    assert len(set(events)) == len(events), (
        "an EVS id identifies WHICH part spoke: sharing one makes the operator's "
        "event log ambiguous, which is the one thing a boot-time audit must not be"
    )


def test_part_event_ids_are_not_shared_with_other_bsk_link_events() -> None:
    """Each part's EVS id is held by exactly one define in bsk_link_events.h."""
    events = (APPS / "bsk_link" / "fsw" / "src" / "bsk_link_events.h").read_text()
    defines = re.findall(r"#define (\w+_EID)\s+(\d+)", events)
    for part in PARTS:
        if not part.evs_info:
            continue
        holders = [name for name, value in defines if int(value) == part.evs_info_id]
        assert holders == [part.evs_info], (
            f"{part.name}: EVS id {part.evs_info_id} expected only on {part.evs_info}, "
            f"held by {holders}"
        )


@pytest.mark.parametrize("part", LANDED, ids=lambda p: p.name)
def test_identity_surfaces_agree(part: Part) -> None:
    """Each implemented part's topic id, MsgId and EVS id agree across XML and C headers."""
    topicids = (MISSION_DEFS / "eds" / "cfe-topicids.xml").read_text()
    m = re.search(rf'<Define name="{re.escape(part.topic_name)}"[^>]*value="([^"]+)"', topicids)
    assert m and m.group(1).endswith(f"+ {part.topic_offset}"), (
        f"{part.name}: {part.topic_name} not at base+{part.topic_offset} in cfe-topicids.xml"
    )

    msgids = (MISSION_DEFS / "inc" / "orrery_msgids.h").read_text()
    # Part MIDs are generated into a second header.
    msgids += (MISSION_DEFS / "inc" / "orrery_part_msgids.h").read_text()
    assert f"#define {part.mid_name}_MID" in msgids
    assert f"CFE_MISSION_{part.topic_name}" in msgids, (
        f"{part.name}: {part.mid_name}_MID does not derive from {part.topic_name}"
    )

    if part.evs_info:
        events = (APPS / "bsk_link" / "fsw" / "src" / "bsk_link_events.h").read_text()
        m = re.search(rf"#define {part.evs_info}\s+(\d+)", events)
        assert m and int(m.group(1)) == part.evs_info_id, f"{part.name}: EVS id drifted"


@pytest.mark.parametrize("part", LANDED, ids=lambda p: p.name)
def test_zmq_topic_lives_on_the_sensor_socket(part: Part) -> None:
    """Each implemented part's ZMQ topic is a lockstep observer topic."""
    from sim.lockstep import OBSERVER_TOPICS

    assert part.zmq_topic in OBSERVER_TOPICS


@pytest.mark.parametrize("part", LANDED, ids=lambda p: p.name)
def test_container_exists_and_has_the_declared_size(part: Part) -> None:
    """Each implemented part's EDS container exists with exactly `container_bytes` of payload."""
    from codegen.eds2cosmos import build_eds

    core = REPO / "cfs_mission/cFS"
    if not core.is_dir():
        pytest.skip("pinned cFS core not fetched here: scripts/fetch_cfs.sh")
    eds = build_eds(core, EDS_DIR)
    pkg, _, _ = part.eds_container.partition("/")
    items = eds.leaf(part.eds_container, pkg)
    bits = sum(i.bits for i in items)
    assert bits == part.container_bytes * 8, (
        f"{part.name}: {part.eds_container} is {bits // 8} B on the wire, registry says "
        f"{part.container_bytes} B"
    )


@pytest.mark.parametrize("part", [p for p in LANDED if p.check], ids=lambda p: p.name)
def test_check_packets_are_what_the_ground_reads(part: Part) -> None:
    """Each check's flight packet is an EDS interface and its truth packet is TRUTH_STATE_TLM."""
    assert part.check is not None
    interfaces = (EDS_DIR / "bsk_link.xml").read_text()
    iface = part.check.flight_packet.removeprefix("BSK_LINK_")
    assert f'Interface name="{iface}"' in interfaces, (
        f"{part.name}: {part.check.flight_packet} has no EDS interface - "
        "no COSMOS def, no downlink slot, the acceptance check would sample a "
        "packet that cannot exist"
    )
    assert part.check.truth_packet == "TRUTH_STATE_TLM"


@pytest.mark.parametrize("part", [p for p in LANDED if p.subscribers], ids=lambda p: p.name)
def test_bus_subscribers_actually_subscribe(part: Part) -> None:
    """Each declared bus subscriber's source references the part's MsgId."""
    for app in part.subscribers:
        src = APPS / app / "fsw" / "src"
        files = list(src.glob("*.c"))
        assert files, f"{part.name}: subscriber app {app} has no sources"
        assert any(part.mid_name in f.read_text() for f in files), (
            f"{part.name}: {app} never mentions {part.mid_name} - not a subscriber"
        )


# --- mount limits -------------------------------------------------------------

_MINIMAL_ROW = """\
schema_version = 1

[[part]]
name = "altimeter"
display = "radar altimeter"
bskforge_type = "radarAltimeter"
zmq_topic = "ALTSTATE"
eds_container = "BSK_LINK/AltitudeState"
container_bytes = 32
topic_offset = 209
topic_name = "BSK_LINK_ALTITUDE_STATE_TLM_TOPICID"
mid_name = "BSK_LINK_ALTITUDE_STATE_TLM"
consumer = "bsk_link"
"""


def _write_registry(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "parts.toml"
    path.write_text(body, encoding="utf-8")
    return path


def test_a_mounts_rule_may_only_legislate_for_hardware_the_row_names(tmp_path: Path) -> None:
    """An instance limit for a type the row does not name is rejected."""
    path = _write_registry(tmp_path, _MINIMAL_ROW + "[part.instances]\nmagnetometer = 1\n")
    with pytest.raises(ValueError, match="does not name"):
        load_registry(path)


def test_two_rows_naming_one_type_must_agree_on_its_rule(tmp_path: Path) -> None:
    """Two rows that set different instance limits for one type are rejected."""
    path = _write_registry(
        tmp_path,
        _MINIMAL_ROW.replace("radarAltimeter", "coarseSunSensor")
        + '[part.instances]\ncoarseSunSensor = 4\n\n[[part]]\nname = "b"\ndisplay = "b"\n'
        'bskforge_type = "coarseSunSensor"\nzmq_topic = "B"\neds_container = "B"\n'
        'container_bytes = 8\ntopic_offset = 210\ntopic_name = "TB"\nmid_name = "MB"\n'
        'consumer = "bsk_link"\n[part.instances]\ncoarseSunSensor = 2\n',
    )
    with pytest.raises(ValueError, match="disagree"):
        load_registry(path)


def test_the_rule_defaults_to_single_and_the_registry_raises_it() -> None:
    """Registered types default to one mount; registry rows can raise the limit."""
    limits = mount_limits()
    assert limits["coarseSunSensor"] == 4
    for t in ("starTracker", "magnetometer", "gpsReceiver", "reactionWheels", "camera"):
        assert limits[t] == 1, f"{t}: single is the rule until a row says otherwise"
    assert "imuSensor" not in limits, "the barrier's IMU is physics, not a wire part"


def test_mount_rule_violations_name_the_type_the_count_and_the_rule() -> None:
    """Mount violations name the type, the count and the limit."""
    assert mount_rule_violations(["starTracker", "starTracker"]) == [
        "2 starTracker mounts; the registry rule is 1 per vehicle"
    ]
    assert mount_rule_violations(["coarseSunSensor"] * 4) == []
    assert mount_rule_violations(["coarseSunSensor"] * 5) == [
        "5 coarseSunSensor mounts; the registry rule is 4 per vehicle"
    ]
    assert mount_rule_violations(["imuSensor", "imuSensor", "magnetometer"]) == []


# --- instance ids -------------------------------------------------------------


def test_instance_ids_are_counted_only_on_frames_that_reach_firmware(tmp_path: Path) -> None:
    """An `instance_field` on a row whose frame never reaches flight software is rejected."""
    path = _write_registry(tmp_path, _MINIMAL_ROW + 'instance_field = "CameraId"\n')
    with pytest.raises(ValueError, match="firmware never carries"):
        load_registry(path)


def test_only_id_rows_are_aimable() -> None:
    """Only rows with an instance id accept injected ids."""
    rows = load_registry()
    assert [row.name for row in id_rows(rows)] == ["camstate", "module_telemetry"]
    with pytest.raises(ValueError, match="no id row"):
        declared_id_masks({"camera": [1]}, {"attitude": [2]}, rows)


def test_declared_id_masks_claim_the_mounted_ids_and_the_injected() -> None:
    """Id masks include mounted and injected ids and reject ids that do not fit."""
    rows = load_registry()
    assert declared_id_masks({"camera": [1]}, None, rows) == [0b1, 0]
    assert declared_id_masks({"camera": [1, 2]}, None, rows) == [0b11, 0]
    assert declared_id_masks({"camera": [1]}, {"camstate": [3]}, rows) == [0b101, 0]
    assert declared_id_masks({}, None, rows) == [0, 0]
    with pytest.raises(ValueError, match="does not fit"):
        declared_id_masks({"camera": [33]}, None, rows)


@pytest.mark.parametrize("part", [p for p in LANDED if p.instance_field], ids=lambda p: p.name)
def test_instance_field_is_a_real_container_entry(part: Part) -> None:
    """Each `instance_field` is an entry in the part's EDS container."""
    from codegen.eds2cosmos import build_eds

    core = REPO / "cfs_mission/cFS"
    if not core.is_dir():
        pytest.skip("pinned cFS core not fetched here: scripts/fetch_cfs.sh")
    eds = build_eds(core, EDS_DIR)
    pkg, _, _ = part.eds_container.partition("/")
    names = {item.name.rpartition(".")[2] for item in eds.leaf(part.eds_container, pkg)}
    assert part.instance_field in names, (
        f"{part.name}: {part.instance_field} is not an entry of {part.eds_container}"
    )


# ---------------------------------------------------------------------------
# Equipment presence. The type mask's bit order is a wire format generated from
# the catalog; these tests pin it against literal transcriptions.


def test_presence_type_order_is_the_pinned_vocabulary() -> None:
    """The equipment type order is the sorted catalog listed here."""
    from sim.parts import equipment_type_list

    assert equipment_type_list(PARTS) == [
        "camera",
        "coarseSunSensor",
        "fuel_tank",
        "gpsReceiver",
        "hinge",
        "magnetometer",
        "power",
        "reactionWheels",
        "starTracker",
        "thermal",
    ]


def test_generated_presence_header_spells_every_type() -> None:
    """orrery_equipment_types.h defines each type's bit as transcribed here."""
    header = (MISSION_DEFS / "inc" / "orrery_equipment_types.h").read_text()
    expected = {
        "BSK_EQUIPMENT_TYPE_CAMERA": 0,
        "BSK_EQUIPMENT_TYPE_COARSE_SUN_SENSOR": 1,
        "BSK_EQUIPMENT_TYPE_FUEL_TANK": 2,
        "BSK_EQUIPMENT_TYPE_GPS_RECEIVER": 3,
        "BSK_EQUIPMENT_TYPE_HINGE": 4,
        "BSK_EQUIPMENT_TYPE_MAGNETOMETER": 5,
        "BSK_EQUIPMENT_TYPE_POWER": 6,
        "BSK_EQUIPMENT_TYPE_REACTION_WHEELS": 7,
        "BSK_EQUIPMENT_TYPE_STAR_TRACKER": 8,
        "BSK_EQUIPMENT_TYPE_THERMAL": 9,
        "BSK_LINK_EQUIPMENT_TYPE_COUNT": 10,
    }
    for macro, bit in expected.items():
        assert re.search(rf"#define {macro} {bit}\n", header), f"{macro} != {bit}"


def test_obc_hk_presence_entries_follow_the_type_list() -> None:
    """OBC HK has one presence byte per catalog type, in order, in both EDS and C."""
    from sim.parts import equipment_type_list, hk_equipment_entry

    expected = [hk_equipment_entry(t) for t in equipment_type_list()] + ["InstalledPad"]
    xml = (EDS_DIR / "obc.xml").read_text()
    assert re.findall(r'<Entry name="(Installed[A-Za-z0-9]+)"', xml) == expected
    mirror = (MISSION_DEFS / "inc" / "orrery_bus_msg.h").read_text()
    assert re.findall(r"\buint8\s+(Installed[A-Za-z0-9]+);", mirror) == expected


def test_declared_types_mask_is_catalog_order_and_blind_to_uncataloged_types() -> None:
    """The declared-types mask uses catalog order and ignores uncatalogued types."""
    from sim.parts import declared_types_mask, equipment_type_list

    order = equipment_type_list(PARTS)
    mask = declared_types_mask(["magnetometer", "camera", "simImu"], PARTS)
    assert mask == (1 << order.index("camera")) | (1 << order.index("magnetometer"))
    assert declared_types_mask([], PARTS) == 0


def test_two_rows_may_legislate_the_same_cap() -> None:
    """Two rows may set the same instance limit; only differing limits are rejected."""
    from sim.parts import _validate_mount_rules

    parts = load_registry()
    css = [p for p in parts if "coarseSunSensor" in p.instances]
    assert len(css) >= 2
    _validate_mount_rules(parts, REPO / "registry/parts.toml")

    squatter = dataclasses.replace(css[0], name="squatter", instances={"coarseSunSensor": 3})
    others = [p for p in parts if p.name != css[0].name]
    with pytest.raises(ValueError, match="disagree"):
        _validate_mount_rules([*others, squatter], Path("synthetic"))


def test_equipment_bit_reads_the_registry_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Repeated equipment_bit lookups do not reload the registry."""
    import sim.parts as parts

    parts.equipment_bit("gnss")
    calls: list[object] = []
    monkeypatch.setattr(parts, "load_registry", lambda *a: calls.append(a) or PARTS)
    for _ in range(3):
        parts.equipment_bit("gnss")
    assert calls == [], f"expected no registry reload, saw {len(calls)}"
