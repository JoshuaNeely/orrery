"""Fleet load rule: every device setting must be declared in bskforge's schema.

A device's free-form ``params`` table sets Basilisk attributes that have no
registry row, equipment entry, generated identity or truth check.
:func:`load_fleet` is the only place this repository loads a manifest; it uses
bskforge's ``profile="audited"`` and, on refusal, says how to add the setting
to bskforge's schema instead.
"""

from __future__ import annotations

from pathlib import Path

from bskforge.errors import AuditError
from bskforge.loader import load_scenario
from bskforge.profiles import AUDITED
from bskforge.schema.root import ScenarioConfig


class FleetPolicyError(RuntimeError):
    """Raised when a fleet file sets raw Basilisk attributes."""


_COST = (
    "Why this is a rule and not a style rule: a setting the schema does not name "
    "is invisible to everything downstream. No "
    "registry row names it; the equipment manifest never declares it, so the boot "
    "handshake cannot report a channel it was never told about; no ground defs "
    "carry it; and the truth check has no check that could judge its numbers."
)

_ROUTE = (
    "Route it the way gpsReceiver came: grow the type in the bskforge repo "
    "(schema entry and builder, with its own tests), then land "
    "a row here - registry/parts.toml, the container's byte contract, a provider, "
    "an check (docs/adding_a_sensor.md has the commands in order). A "
    "demonstration of the capability belongs upstream as an example; the fleet is "
    "the thing being audited."
)


def load_fleet(path: str | Path) -> ScenarioConfig:
    """Load a fleet manifest through bskforge's audited profile.

    ``tests/test_fleet_policy.py`` fails if ``sim/`` calls ``load_scenario`` directly.

    Args:
        path: the fleet or scenario TOML.

    Returns:
        The validated config.

    Raises:
        FleetPolicyError: the manifest sets raw Basilisk attributes.
        ConfigError: any other problem, passed through from bskforge.
    """
    try:
        return load_scenario(path, profile=AUDITED)
    except AuditError as exc:
        raise FleetPolicyError(f"{exc}\n\n{_COST}\n\n{_ROUTE}") from exc
