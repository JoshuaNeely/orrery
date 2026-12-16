"""Fleet load rule: hardware must be declared by type, not wired in by hand.

bskforge's ``[custom]`` section and a device's free-form ``params`` table add
hardware that has no registry row, equipment entry, generated identity or truth
check. :func:`load_fleet` is the only place this repository loads a manifest;
it uses bskforge's ``profile="audited"`` and, on refusal, says how to add the
device to bskforge's schema instead.
"""

from __future__ import annotations

from pathlib import Path

from bskforge.errors import AuditError
from bskforge.loader import load_scenario
from bskforge.profiles import AUDITED
from bskforge.schema.root import ScenarioConfig


class FleetPolicyError(RuntimeError):
    """Raised when a fleet file wires hardware in by hand."""


_COST = (
    "Why this is a rule and not a style rule: a part that is not a named schema "
    "type is not a part, it is wiring, and nothing downstream can see it. No "
    "registry row names it; the equipment manifest never declares it, so the boot "
    "handshake cannot report a channel it was never told about; no ground defs "
    "carry it; and the truth check has no exhibit that could judge its numbers."
)

_ROUTE = (
    "Route it the way gpsReceiver came: grow the type in the bskforge repo "
    "(schema entry and builder, with its own tests), then land "
    "a row here - registry/parts.toml, the container's byte contract, a provider, "
    "an exhibit (docs/adding_a_sensor.md has the commands in order). A "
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
        FleetPolicyError: the manifest wires hardware in by hand.
        ConfigError: any other problem, passed through from bskforge.
    """
    try:
        return load_scenario(path, profile=AUDITED)
    except AuditError as exc:
        raise FleetPolicyError(f"{exc}\n\n{_COST}\n\n{_ROUTE}") from exc
