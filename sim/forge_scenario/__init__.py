"""A bskforge TOML simulation driven by the orrery lockstep loop.

``ForgeScenario`` flies one spacecraft; ``ForgeFleet`` flies N vehicles in one
Basilisk world, checked per vehicle on every frame.

    uv run python -m sim.forge_scenario --duration 60 --zmq --pace
    uv run python -m sim.forge_scenario --scenario sim/scenarios/pair_ops.toml --zmq
"""

from bskforge import ScenarioRunner

from sim.forge_scenario.body import ForgeBody
from sim.forge_scenario.camera import OPNAV_PLANET_TARGET
from sim.forge_scenario.cli import _parse_pointing as _parse_pointing
from sim.forge_scenario.cli import main
from sim.forge_scenario.common import (
    DEFAULT_SCENARIO,
    DYNAMICS_TASK,
    EFFECTOR_TASK_PRIORITY,
    ForgeError,
    restore_effector_order,
)
from sim.forge_scenario.effectors import (
    AUTHORITY_EFFECTORS,
    AUTHORITY_GROUND,
    AUTHORITY_ONBOARD,
    AUTHORITY_OWNER_NUMBERS,
    MODE_GROUPS,
    MODE_OWNERS,
)
from sim.forge_scenario.equipment import (
    EQUIPMENT_HASH,
    EQUIPMENT_ROWS,
    PART_ROWS,
    announce_equipment_injections,
    equipment_provider,
    resolve_equipment_knobs,
)
from sim.forge_scenario.streams import STREAM_FACTS, STREAM_PROVIDERS, sim_observers
from sim.forge_scenario.world import SIM_FSW_SECTIONS, ForgeFleet, ForgeScenario
from sim.forge_scenario.world import _resolve_control_period as _resolve_control_period
from sim.lockstep import bind_link, trajectory_sha256

__all__ = [
    "AUTHORITY_EFFECTORS",
    "AUTHORITY_GROUND",
    "AUTHORITY_ONBOARD",
    "AUTHORITY_OWNER_NUMBERS",
    "DEFAULT_SCENARIO",
    "DYNAMICS_TASK",
    "EFFECTOR_TASK_PRIORITY",
    "EQUIPMENT_HASH",
    "EQUIPMENT_ROWS",
    "MODE_GROUPS",
    "MODE_OWNERS",
    "OPNAV_PLANET_TARGET",
    "PART_ROWS",
    "SIM_FSW_SECTIONS",
    "STREAM_FACTS",
    "STREAM_PROVIDERS",
    "ForgeBody",
    "ForgeError",
    "ForgeFleet",
    "ForgeScenario",
    "ScenarioRunner",
    "announce_equipment_injections",
    "bind_link",
    "equipment_provider",
    "main",
    "resolve_equipment_knobs",
    "restore_effector_order",
    "sim_observers",
    "trajectory_sha256",
]
