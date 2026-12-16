"""The equipment manifest: registry rows, digest and the acceptance-injection flags."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING

from sim.parts import frame_rows, id_rows, load_registry, registry_digest

if TYPE_CHECKING:
    from sim.forge_scenario.body import ForgeBody

# Registry rows by part name; the stream table reads its topics from here.
PART_ROWS = {p.name: p for p in load_registry()}

# Equipment rows in mask-bit order and their digest, both compiled into the FSW by
# codegen/emit_frames.py; a mismatched digest is reported at boot.
EQUIPMENT_ROWS = frame_rows(load_registry())
EQUIPMENT_HASH = registry_digest(load_registry())


def resolve_equipment_knobs(
    declare: list[str], hide: list[str], digest: str | None, declare_ids: list[str]
) -> tuple[dict[str, bool], dict[str, set[int]], str | None]:
    """Validate the equipment-injection flags into (override map, id claims, digest or None).

    Raises ``ValueError`` before the simulation is built if any flag is malformed.
    """
    overlap = sorted(set(declare) & set(hide))
    if overlap:
        raise ValueError(
            f"--equipment-declare and --equipment-hide both name {overlap}: pick one per part"
        )
    override = {name: True for name in declare} | {name: False for name in hide}
    unknown = sorted(set(override) - {row.name for row in EQUIPMENT_ROWS})
    if unknown:
        rows = [row.name for row in EQUIPMENT_ROWS]
        raise ValueError(f"no such registered part(s): {unknown} (fit rows: {rows})")
    id_inject: dict[str, set[int]] = {}
    id_names = {row.name for row in id_rows(EQUIPMENT_ROWS)}
    for spec in declare_ids:
        name, sep, value = spec.partition("=")
        if not sep or not value.isdigit() or name not in id_names:
            raise ValueError(
                f"--equipment-declare-id wants ROW=ID for an id row {sorted(id_names)}, "
                f"got {spec!r}"
            )
        if not 1 <= int(value) <= 32:
            raise ValueError(
                f"--equipment-declare-id: instance id {value} does not fit the 1..32 mask"
            )
        id_inject.setdefault(name, set()).add(int(value))
    if digest is not None:
        try:
            digest = f"{int(digest, 16):08x}"
        except ValueError:
            raise ValueError(f"--equipment-digest must be 8 hex digits, got {digest!r}") from None
    return override, id_inject, digest


def announce_equipment_injections(args: argparse.Namespace, quiet: bool) -> None:
    """Print every deliberately wrong equipment-manifest field this run injects."""
    if quiet:
        return
    if getattr(args, "equipment_override", None):
        print(f"EQUIPMENT OVERRIDE (acceptance injection): {args.equipment_override}", flush=True)
    if getattr(args, "equipment_id_inject", None):
        print(
            "EQUIPMENT ID INJECTION (acceptance): manifest claims instances "
            f"{args.equipment_id_inject}",
            flush=True,
        )
    if getattr(args, "equipment_digest", None):
        print(
            f"EQUIPMENT DIGEST INJECTION (acceptance): world claims {args.equipment_digest}, "
            f"catalog says {EQUIPMENT_HASH}",
            flush=True,
        )


def equipment_provider(
    body: ForgeBody,
    clock: Callable[[], tuple[float, int]],
    override: dict[str, bool] | None = None,
    digest: str | None = None,
    declare_ids: Mapping[str, Iterable[int]] | None = None,
) -> Callable[[], bytes]:
    """Return the per-tick provider of this vehicle's equipment manifest.

    Published every tick: ZeroMQ drops messages sent before a subscriber connects,
    and a restarted FSW must pick the manifest up again.
    """
    return lambda: body.equipment_manifest_bytes(
        *clock(), override=override, digest=digest, declare_ids=declare_ids
    )
