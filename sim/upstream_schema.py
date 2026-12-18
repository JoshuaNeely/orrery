"""bskforge hardware block names that `registry/parts.toml` may reference.

Read from the bskforge schema so a row naming a removed type fails the parts
check. bskforge is imported lazily so `sim.parts` works without it.
"""

from __future__ import annotations

import types
from typing import Union, get_args, get_origin


def schema_hardware_blocks() -> set[str]:
    """Return hardware blocks nested in effectors, e.g. [spacecraft.effectors.fuel_tank].

    An optional field whose type is an effector-schema model counts; device lists do not.
    """
    from bskforge.schema import effectors as effector_schema
    from bskforge.schema.effectors import EffectorConfig

    blocks: set[str] = set()
    for variant in get_args(get_args(EffectorConfig)[0]):
        for name, member in variant.model_fields.items():
            if get_origin(member.annotation) not in (Union, types.UnionType):
                continue
            for arg in get_args(member.annotation):
                if getattr(arg, "__module__", "") == effector_schema.__name__ and hasattr(
                    arg, "model_fields"
                ):
                    blocks.add(name)
    return blocks


def schema_spacecraft_hardware_blocks() -> set[str]:
    """Return spacecraft-level hardware sections, e.g. ``[spacecraft.power]``.

    These are the parts-registry types that are also SpacecraftSection fields.
    """
    from bskforge.schema.spacecraft import SpacecraftSection

    from sim.parts import load_registry

    claims = {t for row in load_registry() for t in row.bskforge_types}
    return {name for name in claims if name in SpacecraftSection.model_fields}
