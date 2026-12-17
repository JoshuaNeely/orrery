"""The stream table: which sensor frames a vehicle publishes, and the method that packs each."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from sim.forge_scenario.equipment import PART_ROWS

if TYPE_CHECKING:
    from sim.forge_scenario.body import ForgeBody

# Stream table, keyed by registry row: the presence predicate says whether this
# vehicle can feed the frame, the provider names the method that packs it.
STREAM_FACTS: dict[str, Callable[[ForgeBody], bool]] = {
    "sim_state": lambda b: b.has_sim_state,
    "sim_nav": lambda b: b.has_sim_nav,
    "sim_attitude": lambda b: b.has_sim_attitude,
    "sim_opnav": lambda b: b.has_sim_opnav,
    "sim_cam": lambda b: b.has_sim_cam,
    "sim_fuel": lambda b: b.has_sim_fuel,
    "sim_transponder": lambda b: b.has_sim_transponder,
    "sim_css": lambda b: b.has_sim_css,
    "sim_power": lambda b: b.has_sim_power,
    "sim_thermal": lambda b: b.has_sim_thermal,
    "sim_hinge": lambda b: b.has_sim_hinge,
    "sim_downlink": lambda b: b.has_sim_downlink,
    "sim_authority": lambda b: b.has_authority_table,
    "sim_guidance": lambda b: b.has_sim_guidance,
    "sim_torquers": lambda b: b.has_torquers,
    "sim_pdu": lambda b: b.has_pdu,
    "sim_payload": lambda b: b.has_payload,
    "sim_module_telemetry": lambda b: b.has_module_telemetry,
}
STREAM_PROVIDERS: dict[str, str] = {
    "onboard_state": "onboard_state_bytes",
    "nav_state": "nav_state_bytes",
    "attitude_state": "attitude_state_bytes",
    "opnav_state": "opnav_state_bytes",
    "cam_state": "cam_state_bytes",
    "fuel_state": "fuel_state_bytes",
    "transponder_state": "transponder_state_bytes",
    "css_state": "css_state_bytes",
    "power_state": "power_state_bytes",
    "thermal_state": "thermal_state_bytes",
    "hinge_state": "hinge_state_bytes",
    "downlink_state": "downlink_state_bytes",
    "authority_state": "authority_state_bytes",
    "guidance_state": "guidance_state_bytes",
    "torquer_state": "torquer_state_bytes",
    "pdu_state": "pdu_state_bytes",
    "payload_state": "payload_state_bytes",
    "module_telemetry": "module_telemetry_bytes",
}

# Refuse at import a streamed registry row whose predicate or provider is not in the table.
for _row in sorted(PART_ROWS.values(), key=lambda p: p.name):
    if not _row.stream_slot:
        continue
    if _row.presence not in STREAM_FACTS or _row.provider not in STREAM_PROVIDERS:
        _missing = "presence fact" if _row.presence not in STREAM_FACTS else "provider"
        raise RuntimeError(
            f"registry part {_row.name!r} streams slot {_row.stream_slot} but names a "
            f"{_missing} this driver does not know ({_row.presence!r} / {_row.provider!r}): "
            "land it in STREAM_FACTS/STREAM_PROVIDERS, or un-stream the row"
        )
del _row


def sim_observers(
    body: ForgeBody, clock: Callable[[], tuple[float, int]]
) -> dict[str, Callable[[], bytes | list[bytes]]]:
    """Map each streamed topic this vehicle can feed to its packer, in slot order.

    Publish order is slot order: the trajectory digest hashes the stream.
    """
    observers: dict[str, Callable[[], bytes | list[bytes]]] = {}
    for row in sorted(
        (p for p in PART_ROWS.values() if p.stream_slot), key=lambda p: p.stream_slot
    ):
        if not STREAM_FACTS[row.presence](body):
            continue
        pack = getattr(body, STREAM_PROVIDERS[row.provider])
        observers[row.zmq_topic] = lambda pack=pack: pack(*clock())
    return observers
