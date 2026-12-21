"""Loader for registry/parts.toml, the table of parts and their wire identities.

Uses only ``tomllib`` so codegen and tests run without Basilisk. The registry defines a
part's wire meaning; bskforge's schema defines its physics type.
"""

from __future__ import annotations

import functools
import hashlib
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
REGISTRY = REPO / "registry" / "parts.toml"

# The per-frame-row equipment mask is a uint32.
EQUIPMENT_BIT_CAPACITY = 32

# Declared-id slots in BSK_LINK/EquipmentManifest, one per id row; each mask covers ids 1..32.
EQUIPMENT_ID_SLOT_CAPACITY = 4

# The per-hardware-type mask over ``equipment_type_list`` is a uint64; it sees instruments
# inside bundle rows that the row mask cannot.
EQUIPMENT_TYPE_CAPACITY = 64


@dataclass(frozen=True)
class Check:
    """A part's truth-vs-flight acceptance check."""

    kind: str  # "truth_pair"
    flight_packet: str
    truth_packet: str
    flight_pos: str
    truth_pos: str
    floor: float  # min error in sigmas; below it the flight value is a copy of truth
    ceiling: str  # "3sqrt3" | "declared": the max error bound
    epoch: str  # "strict": pairs must share an epoch
    flight_vel: str = ""  # empty when the part reports no rate
    truth_vel: str = ""
    # "vector3": position/velocity bounded by (pos_sigma, vel_sigma); "rotation_mrp":
    # flight quaternion (scalar-first) vs truth MRP, angle bounded by angle_sigma
    compare: str = "vector3"


@dataclass(frozen=True)
class Part:
    """One registry row: the part's physics type, wire identity and consumers."""

    name: str
    display: str
    kind: str  # "opinion" (one part, one frame) | "bundle" (multi-part frame)
    implemented: bool  # implemented end to end; rows may be registered before that
    bskforge_types: tuple[str, ...]
    bsk_output_msg: str
    zmq_topic: str
    eds_container: str
    container_bytes: int
    topic_offset: int
    topic_name: str
    mid_name: str
    evs_info: str
    evs_info_id: int
    evs_label: str
    consumer: str
    subscribers: tuple[str, ...] = ()
    declared: dict[str, str] = field(default_factory=dict)
    check: Check | None = None
    # FSW apps started on a vehicle that mounts this part (codegen/emit_startup.py)
    fsw_apps: tuple[str, ...] = ()
    # max mounts per vehicle for each named hardware type (absent = 1)
    instances: dict[str, int] = field(default_factory=dict)
    # array sizes the part's EDS reads as CFE_MISSION defines (codegen/emit_frames.py)
    wire_sizes: dict[str, int] = field(default_factory=dict)
    # container field holding the device instance id; empty for single-instance frames
    instance_field: str = ""
    # the part's data-store output, if it records files
    store: "StoreCapability | None" = None
    # Streaming: 1-based publish slot (unique, no gaps), the presence fact that says
    # whether the simulation can feed it, and the provider that packs the container.
    # Not part of the registry digest.
    stream_slot: int = 0
    presence: str = ""
    provider: str = ""


@dataclass(frozen=True)
class StoreCapability:
    """A part's data-store output.

    ``payload`` keys the store index; ``rate_block`` / ``rate_field`` locate the write
    rate in the scenario. A non-zero rate requires a matching ``[[store]]`` row.
    """

    payload: str
    rate_block: str
    rate_field: str


def _row_to_part(row: dict[str, Any]) -> Part:
    check_raw = row.get("check")
    check = Check(**check_raw) if check_raw else None
    types = row.get("bskforge_types")
    if types is None:
        types = (row["bskforge_type"],) if "bskforge_type" in row else ()
    return Part(
        name=row["name"],
        display=row["display"],
        kind=row.get("kind", "opinion"),
        implemented=bool(row.get("implemented", False)),
        bskforge_types=tuple(types),
        bsk_output_msg=row.get("bsk_output_msg", ""),
        zmq_topic=row["zmq_topic"],
        eds_container=row["eds_container"],
        container_bytes=int(row["container_bytes"]),
        topic_offset=int(row["topic_offset"]),
        topic_name=row["topic_name"],
        mid_name=row["mid_name"],
        evs_info=row.get("evs_info", ""),
        evs_info_id=int(row.get("evs_info_id", 0)),
        evs_label=row.get("evs_label", ""),
        consumer=row["consumer"],
        subscribers=tuple(row.get("subscribers", ())),
        declared=dict(row.get("declared", {})),
        check=check,
        fsw_apps=tuple(row.get("fsw_apps", ())),
        instances={str(t): int(n) for t, n in row.get("instances", {}).items()},
        wire_sizes={str(k): int(v) for k, v in row.get("wire_sizes", {}).items()},
        instance_field=str(row.get("instance_field", "")),
        store=StoreCapability(**row["store"]) if "store" in row else None,
        stream_slot=int(row.get("stream_slot", 0)),
        presence=str(row.get("presence", "")),
        provider=str(row.get("provider", "")),
    )


def load_registry(path: str | Path = REGISTRY) -> list[Part]:
    """Every row in file order, validated for internal consistency only."""
    with Path(path).open("rb") as fh:
        doc = tomllib.load(fh)
    parts = [_row_to_part(row) for row in doc.get("part", [])]
    names = [p.name for p in parts]
    if len(names) != len(set(names)):
        raise ValueError(f"duplicate part names in {path}: {names}")
    offsets = [p.topic_offset for p in parts]
    if len(offsets) != len(set(offsets)):
        raise ValueError(f"duplicate topic_offset in {path}: {offsets}")
    mids = [p.mid_name for p in parts]
    if len(mids) != len(set(mids)):
        raise ValueError(f"duplicate mid_name in {path}: {mids}")
    topics = [p.zmq_topic for p in parts]
    if len(topics) != len(set(topics)):
        raise ValueError(f"duplicate zmq_topic in {path}: {topics}")
    payloads = [p.store.payload for p in parts if p.store is not None]
    dupe_payloads = sorted({x for x in payloads if payloads.count(x) > 1})
    if dupe_payloads:
        raise ValueError(
            f"{path}: one recorder payload claimed by two parts: {dupe_payloads} - "
            "the store log keys rows by payload, so two owners is two truths"
        )
    _validate_mount_rules(parts, path)
    _validate_instance_fields(parts, path)
    _validate_stream_rule(parts, path)
    return parts


def _validate_stream_rule(parts: list[Part], path: str | Path) -> None:
    """Stream slots are 1..N with no gaps or duplicates, and come with presence and provider.

    The publish order is hashed into the digest log, so it is a wire contract.
    """
    streamed = [p for p in parts if p.stream_slot]
    if any(p.stream_slot < 0 for p in streamed):
        raise ValueError(f"{path}: stream_slot counts from one; a negative slot names nothing")
    slots = [p.stream_slot for p in streamed]
    dupes = sorted({s for s in slots if slots.count(s) > 1})
    if dupes:
        raise ValueError(f"{path}: two frames claim one publish slot: {dupes}")
    if sorted(slots) != list(range(1, len(slots) + 1)):
        raise ValueError(f"{path}: stream slots skip a number: {sorted(slots)}")
    for p in streamed:
        missing = [n for n, v in (("presence", p.presence), ("provider", p.provider)) if not v]
        if missing:
            raise ValueError(
                f"{p.name}: a streamed row names no {' and no '.join(missing)} - "
                f"the fact says whether a simulation can feed it, the provider packs it ({path})"
            )
    silent = sorted(p.name for p in parts if not p.stream_slot and (p.presence or p.provider))
    if silent:
        raise ValueError(
            f"{path}: presence/provider without a stream_slot is half a wire: {silent}"
        )


def _validate_instance_fields(parts: list[Part], path: str | Path) -> None:
    """instance_field only on implemented ``bsk_link`` rows; id rows and types fit the manifest."""
    for p in parts:
        if p.instance_field and not (p.implemented and p.consumer == "bsk_link"):
            raise ValueError(
                f"{p.name}: instance_field counts ids on a frame firmware never carries ({path})"
            )
    cap = EQUIPMENT_ID_SLOT_CAPACITY
    if len(id_rows(parts)) > cap:
        raise ValueError(f"{path}: id rows exceed the manifest's {cap} slots")
    types = equipment_type_list(parts)
    if len(types) > EQUIPMENT_TYPE_CAPACITY:
        raise ValueError(
            f"{path}: {len(types)} hardware types exceed the manifest's "
            f"{EQUIPMENT_TYPE_CAPACITY}-bit presence mask"
        )


def _validate_mount_rules(parts: list[Part], path: str | Path) -> None:
    """``instances`` may only limit the row's own types, and rows sharing a type must agree."""
    for p in parts:
        for t, limit in p.instances.items():
            if t not in p.bskforge_types:
                raise ValueError(
                    f"{p.name}: instances names {t}, which the row does not "
                    f"name as hardware ({path})"
                )
            if limit < 1:
                raise ValueError(
                    f"{p.name}: instances {t} = {limit}; a rule of zero is a "
                    f"refusal to carry the part"
                )
    raised: dict[str, list[tuple[str, int]]] = {}
    for p in parts:
        for t, limit in p.instances.items():
            raised.setdefault(t, []).append((p.name, limit))
    for t, claims in raised.items():
        # compare limits only, so rows with the same limit agree
        if len({limit for _, limit in claims}) > 1:
            raise ValueError(
                f"{t}: rows disagree on its mounts rule: "
                f"{', '.join(f'{name}={limit}' for name, limit in sorted(claims))} ({path})"
            )


def vehicle_mounted_types(doc: Mapping[str, Any], vehicle: str) -> set[str]:
    """Every bskforge type a vehicle mounts: sensor and effector types, plus "camera".

    "camera" is added for each [[camera]] whose parent is the vehicle.
    """
    mounted: set[str] = set()
    for spacecraft in doc.get("spacecraft", []):
        if str(spacecraft.get("name")) != vehicle:
            continue
        for section in ("sensors", "effectors"):
            for device in spacecraft.get(section, []):
                if "type" in device:
                    mounted.add(str(device["type"]))
    for camera in doc.get("camera", []):
        if str(camera.get("parent")) == vehicle:
            mounted.add("camera")
    return mounted


def registered_bskforge_types() -> set[str]:
    """Every bskforge type named in the registry."""
    return {t for part in load_registry() for t in part.bskforge_types}


def wire_sizes(parts: list[Part] | None = None) -> dict[str, int]:
    """Every registered wire array size, by its CFE_MISSION define name."""
    rows = load_registry() if parts is None else parts
    return {name: size for p in rows for name, size in p.wire_sizes.items()}


@functools.cache
def max_wheels() -> int:
    """Wheel slots in ``BSK_LINK/OnboardState``; read once, since the world packs it each tick."""
    return wire_sizes()["BSK_LINK_MAX_WHEELS"]


@functools.cache
def max_torquers() -> int:
    """Magnetorquer slots in ``BSK_LINK/DipoleCommand`` and ``BSK_LINK/TorquerState``; read once."""
    return wire_sizes()["BSK_LINK_MAX_TORQUERS"]


def mount_limits(parts: list[Part] | None = None) -> dict[str, int]:
    """Max mounts per vehicle for each registered type (1 unless ``instances`` says otherwise).

    Types no row names are absent and unlimited.
    """
    rows = load_registry() if parts is None else parts
    limits = {t: 1 for p in rows for t in p.bskforge_types}
    for p in rows:
        for t, limit in p.instances.items():
            limits[t] = limit
    return limits


def mount_rule_violations(mounts: Iterable[str], parts: list[Part] | None = None) -> list[str]:
    """One message per type mounted more often than its limit.

    ``mounts`` has one entry per sensor/effector block on the vehicle.
    """
    limits = mount_limits(parts)
    counts: dict[str, int] = {}
    for t in mounts:
        counts[t] = counts.get(t, 0) + 1
    return [
        f"{count} {t} mounts; the registry rule is {limits[t]} per vehicle"
        for t, count in counts.items()
        if t in limits and count > limits[t]
    ]


# --- installed equipment   -------------------------------------------
#
# The boot handshake compares a bitmask over ``frame_rows`` order and a digest of
# the rows' semantics: codegen bakes both into the flight binary and the simulation
# recomputes them, so a mismatch means one side is stale.


def frame_rows(parts: list[Part]) -> list[Part]:
    """Implemented rows consumed by ``bsk_link``, in registry order.

    A part's index here is its mask bit and its row in the generated C table.
    """
    return [p for p in parts if p.implemented and p.consumer == "bsk_link"]


def id_rows(parts: list[Part]) -> list[Part]:
    """Frame rows that carry an instance id; the k-th row owns manifest id slot k."""
    return [p for p in frame_rows(parts) if p.instance_field]


def equipment_type_list(parts: list[Part] | None = None) -> list[str]:
    """Sorted union of all rows' ``bskforge_types``; index i is bit i of the type mask.

    Adding a type shifts later bits, so the list is part of the registry digest.
    """
    rows = load_registry() if parts is None else parts
    return sorted({t for row in rows for t in row.bskforge_types})


def hk_equipment_entry(type_name: str) -> str:
    """The OBC HK entry name for a type's installed state.

    ``fuel_tank`` -> InstalledFuelTank, ``gpsReceiver`` -> InstalledGpsReceiver; ``obc.xml`` must
    list them in ``equipment_type_list`` order.
    """
    return "Installed" + "".join(word[:1].upper() + word[1:] for word in type_name.split("_"))


def declared_types_mask(
    bskforge_types: Iterable[str],
    rows: list[Part] | None = None,
) -> int:
    """Mask over ``equipment_type_list`` of the declared types; unregistered types are ignored."""
    order = equipment_type_list(rows)
    declared = set(bskforge_types)
    return sum(1 << bit for bit, name in enumerate(order) if name in declared)


@functools.cache
def _equipment_bit_names() -> tuple[str, ...]:
    """Frame row names of the committed registry, in equipment-mask bit order."""
    names = tuple(row.name for row in frame_rows(load_registry()))
    if len(names) > EQUIPMENT_BIT_CAPACITY:
        raise ValueError(
            f"{len(names)} frame rows exceed the {EQUIPMENT_BIT_CAPACITY}-bit equipment mask"
        )
    return names


def equipment_bit(name: str) -> int:
    """The part's bit in the equipment mask (``frame_rows`` order)."""
    names = _equipment_bit_names()
    if name not in names:
        raise ValueError(
            f"{name}: no equipment bit (a row must be implemented with consumer=bsk_link)"
        )
    return 1 << names.index(name)


def equipment_mask(names: Iterable[str]) -> int:
    """The equipment mask for a set of part names."""
    mask = 0
    for name in names:
        mask |= equipment_bit(name)
    return mask


def declared_mask(
    bskforge_types: Iterable[str],
    override: dict[str, bool] | None = None,
    rows: list[Part] | None = None,
    claims: Iterable[str] = (),
) -> int:
    """The equipment mask a vehicle declares.

    A row is declared when any of its bskforge types is mounted, or when ``claims``
    names it directly (rows with no bskforge type, such as contact). ``override``
    forces rows on or off to test mismatch detection.
    """
    declared_types = set(bskforge_types)
    direct_claims = set(claims)
    mask = 0
    for row in frame_rows(load_registry()) if rows is None else rows:
        claimed = bool(declared_types & set(row.bskforge_types)) or row.name in direct_claims
        if override and row.name in override:
            claimed = override[row.name]
        if claimed:
            mask |= equipment_bit(row.name)
    return mask


def declared_id_masks(
    claims: Mapping[str, Iterable[int]],
    inject: Mapping[str, Iterable[int]] | None = None,
    rows: list[Part] | None = None,
) -> list[int]:
    """One uint32 per id row of the instance ids this vehicle declares.

    ``claims`` maps a bskforge type to its mounted ids, or a row without bskforge types to
    its ids by row name; ``inject`` adds ids with no device, to test mismatch detection.
    Raises ValueError for ids outside 1..32.
    """
    table = frame_rows(load_registry()) if rows is None else rows
    ids = [r for r in table if r.instance_field]
    if inject:
        unknown = sorted(set(inject) - {r.name for r in ids})
        if unknown:
            raise ValueError(f"no id row(s): {unknown} (id rows: {sorted(r.name for r in ids)})")
    masks: list[int] = []
    for row in ids:
        claimed: set[int] = set()
        for t in row.bskforge_types or (row.name,):
            claimed.update(claims.get(t, ()))
        if inject and row.name in inject:
            claimed.update(inject[row.name])
        for value in sorted(claimed):
            if not 1 <= value <= 32:
                raise ValueError(f"{row.name}: instance id {value} does not fit the 1..32 mask")
        masks.append(sum(1 << (value - 1) for value in claimed))
    return masks


def registry_digest(parts: list[Part]) -> str:
    """8-hex-char digest of the frame rows' wire fields and the type list.

    Excludes ``display`` and other non-wire fields so cosmetic edits need no rebuild.
    Baked into ``orrery_frames.h`` and recomputed by the simulation at boot.
    """
    payload = "\n".join(
        (
            *(
                "|".join(
                    (
                        row.name,
                        row.zmq_topic,
                        row.eds_container,
                        str(row.container_bytes),
                        str(row.topic_offset),
                        row.mid_name,
                        str(row.evs_info_id),
                    )
                )
                for row in frame_rows(parts)
            ),
            # the type mask's bit order is part of the wire contract
            "types|" + ",".join(equipment_type_list(parts)),
        )
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:8]
