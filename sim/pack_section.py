"""A scenario's ``[pack]`` section: the mission pack each named spacecraft flies.

    [pack]
    chief = "demo-sat@1.0.0"

A spacecraft named here boots the pack's flight image in place of orrery's build, and the
world sends it the link contract's STEP marker.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from services.pack_files import PACK_REF

SECTION = "pack"
REF = re.compile(f"^{PACK_REF}$")


class PackSectionError(ValueError):
    """A ``[pack]`` section that names something other than spacecraft and pack references."""


def sections(doc: Mapping[str, Any]) -> dict[str, str]:
    """Return spacecraft name to ``name@version``, refusing an unknown spacecraft or bad ref."""
    raw = doc.get(SECTION, {})
    if not isinstance(raw, dict):
        raise PackSectionError("[pack] maps spacecraft names to name@version")
    names = {str(s.get("name")) for s in doc.get("spacecraft", []) if isinstance(s, dict)}
    found: dict[str, str] = {}
    for vehicle, ref in raw.items():
        if vehicle not in names:
            raise PackSectionError(f"[pack] names {vehicle!r}, which is not a [[spacecraft]]")
        if not isinstance(ref, str) or not REF.match(ref):
            raise PackSectionError(f"[pack] {vehicle} = {ref!r} is not a pack name@version")
        found[vehicle] = ref
    return found


def load(path: str | Path) -> dict[str, str]:
    """Return the ``[pack]`` section of the scenario at ``path``, its bases merged in."""
    from sim.scenario_events import load_document

    return sections(load_document(path))
