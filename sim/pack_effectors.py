"""Attach a mission pack's effector modules to their spacecraft's hub before the run starts.

A pack declares the classes its extensions provide (``[[world.effectors]]`` in ``pack.toml``);
the scenario places each with bskforge's ``[[spacecraft.modules]]``. Control passes the
declarations to the world as ``ORRERY_PACK_EFFECTORS``: spacecraft name to
``[[kind, module class], ...]``, kind ``dynamic`` or ``state``.
"""

from __future__ import annotations

import json
import os
from typing import Any

from bskforge.build.modules import module_tag

ENV = "ORRERY_PACK_EFFECTORS"


class PackEffectorError(ValueError):
    """Effector declarations the world cannot attach."""


def declared(environ: dict[str, str] | None = None) -> dict[str, dict[str, str]]:
    """Spacecraft name to {module class: kind}, from the environment."""
    raw = (environ if environ is not None else os.environ).get(ENV)
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError as exc:
        raise PackEffectorError(f"{ENV} is not JSON: {exc}") from exc
    found: dict[str, dict[str, str]] = {}
    for vehicle, pairs in value.items():
        for kind, module in pairs:
            if kind not in ("dynamic", "state"):
                raise PackEffectorError(
                    f"{vehicle}: effector kind {kind!r} is not dynamic or state"
                )
            found.setdefault(vehicle, {})[module] = kind
    return found


def attach(ctx: Any, config: Any, wanted: dict[str, dict[str, str]]) -> list[str]:  # noqa: ANN401 - bskforge context and config
    """Add each declared module to its spacecraft's hub; return one line per attachment."""
    lines: list[str] = []
    for craft in config.spacecraft:
        classes = wanted.get(craft.name, {})
        placed = set()
        for cfg in craft.modules:
            kind = classes.get(cfg.module)
            if kind is None:
                continue
            module = ctx.modules_by_tag[module_tag(craft.name, cfg)]
            hub = ctx.bundles[craft.name].sc
            if kind == "dynamic":
                hub.addDynamicEffector(module)
            else:
                hub.addStateEffector(module)
            placed.add(cfg.module)
            lines.append(f"{craft.name}: {cfg.name} ({cfg.module}) attached as a {kind} effector")
        for module in sorted(set(classes) - placed):
            lines.append(f"{craft.name}: its pack declares {module}, which no module places")
    return lines
