"""A bskforge TOML simulation driven by the orrery lockstep loop.

``ForgeScenario`` flies one spacecraft; ``ForgeFleet`` flies N vehicles in one
Basilisk world, checked per vehicle on every frame.

    uv run python -m sim.forge_scenario --duration 60 --zmq --pace
    uv run python -m sim.forge_scenario --scenario sim/scenarios/pair_ops.toml --zmq
"""

from __future__ import annotations

import argparse
import math
import struct
import tempfile
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

import numpy as np
from Basilisk.architecture import messaging
from Basilisk.fswAlgorithms import horizonOpNav, limbFinding
from Basilisk.simulation import simpleNav
from Basilisk.utilities import macros
from bskforge import ScenarioRunner
from bskforge.build.context import DYN_PROCESS
from bskforge.schema.comm import site_antenna_tag

# Detumble gain and gyro error model, shared with the hand-built detumble scenario.
from sim.detumble_scenario import (
    CONVERGENCE_RATIO,
    GYRO_BIAS_RADS,
    GYRO_NOISE_SIGMA_RADS,
    KP_RADS,
)
from sim.eds_link import (
    BurnCommand,
    CamConfig,
    ControlModeCommand,
    encode_container,
    encode_equipment_manifest,
)
from sim.fleet import (
    add_link_args,
    resolve_endpoints,
    scenario_spacecraft,
    scenario_vehicles,
)
from sim.fleet_policy import load_fleet
from sim.lockstep import (
    ACK_TIMEOUT_S,
    LockStalled,
    LockstepChannel,
    LockstepDriver,
    Truth,
    bind_link,
    install_stop_handlers,
    trajectory_sha256,
    truth_bytes,
)
from sim.lockstep import CMD_ENDPOINT as _CMD_ENDPOINT  # noqa: F401 - re-export
from sim.lockstep import SENSOR_ENDPOINT as _SENSOR_ENDPOINT  # noqa: F401
from sim.lockstep import TRUTH_ENDPOINT as _TRUTH_ENDPOINT  # noqa: F401
from sim.parts import (
    declared_id_masks,
    declared_mask,
    declared_types_mask,
    frame_rows,
    id_rows,
    load_registry,
    mount_rule_violations,
    registry_digest,
)
from sim.pointing import pointing_wrap
from sim.thruster_alloc import allocate_on_times
from sim.viz_instruments import PlumeTracker, register_plumes
from sim.viz_record import apply_recording, write_manifest

#: Standard gravity for mdot = F / (Isp * g0), matching Basilisk's conversion.
_G0 = 9.80665

DEFAULT_SCENARIO = Path(__file__).parent / "scenarios" / "detumble_forge.toml"

# Registry rows by part name; the stream table reads its topics from here.
PART_ROWS = {p.name: p for p in load_registry()}

# Equipment rows in mask-bit order and their digest, both compiled into the FSW by
# codegen/emit_frames.py; a mismatched digest is reported at boot.
EQUIPMENT_ROWS = frame_rows(load_registry())
EQUIPMENT_HASH = registry_digest(load_registry())


# The celestial id this Basilisk's message stream assigns Earth (CAM).
OPNAV_PLANET_TARGET = 2


# Stream table, keyed by registry row: the presence predicate says whether this
# vehicle can feed the frame, the provider names the method that packs it.
STREAM_FACTS: dict[str, Callable[[ForgeBody], bool]] = {
    "sim_state": lambda b: b.has_sim_state,
    "sim_nav": lambda b: b.has_sim_nav,
    "sim_attitude": lambda b: b.has_sim_attitude,
    "sim_opnav": lambda b: b.has_sim_opnav,
    "sim_cam": lambda b: b.has_sim_cam,
    "sim_fuel": lambda b: b.has_sim_fuel,
    "sim_contact": lambda b: b.has_sim_contact,
    "sim_css": lambda b: b.has_sim_css,
    "sim_power": lambda b: b.has_sim_power,
    "sim_thermal": lambda b: b.has_sim_thermal,
    "sim_hinge": lambda b: b.has_sim_hinge,
    "sim_downlink": lambda b: b.has_sim_downlink,
    "sim_authority": lambda b: b.has_authority_table,
}
STREAM_PROVIDERS: dict[str, str] = {
    "onboard_state": "onboard_state_bytes",
    "nav_state": "nav_state_bytes",
    "attitude_state": "attitude_state_bytes",
    "opnav_state": "opnav_state_bytes",
    "cam_state": "cam_state_bytes",
    "fuel_state": "fuel_state_bytes",
    "contact_state": "contact_state_bytes",
    "css_state": "css_state_bytes",
    "power_state": "power_state_bytes",
    "thermal_state": "thermal_state_bytes",
    "hinge_state": "hinge_state_bytes",
    "downlink_state": "downlink_state_bytes",
    "authority_state": "authority_state_bytes",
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


# bskforge puts domain models on dynamicsTask at priority -1 and recorders at 100;
# 0 runs the effector ahead of the spacecraft.
EFFECTOR_TASK_PRIORITY = 0
DYNAMICS_TASK = "dynamicsTask"


class ForgeError(RuntimeError):
    """The scenario TOML asks for something the orrery lockstep simulation cannot build."""


def restore_effector_order(sim: Any, ext_ft: Any) -> None:  # noqa: ANN401 - SWIG types
    """Move an effector ahead of the spacecraft so the spacecraft reads this tick's output.

    Call after ``ScenarioRunner.build()`` and before ``InitializeSimulation``:
    Basilisk sorts models by priority only on insertion, so the effector is removed
    and re-inserted at ``EFFECTOR_TASK_PRIORITY``, leaving one registration.
    """
    for task in sim.TaskList:
        if task.Name == DYNAMICS_TASK:
            models = task.TaskData.TaskModels
            tag = ext_ft.ModelTag
            slots = [i for i, pair in enumerate(models) if pair.ModelPtr.ModelTag == tag]
            if not slots:
                raise ForgeError(f"{tag} is not on {DYNAMICS_TASK}")
            for i in reversed(slots):
                del models[i]
            task.TaskData.AddNewObject(ext_ft, EFFECTOR_TASK_PRIORITY)
            return
    raise ForgeError(f"no {DYNAMICS_TASK} in the built sim")


#: The bskforge FSW sections a scenario may run in Basilisk; any other belongs to cFS.
#: Except ``estimator``, each one commands an effector, which ``ForgeBody`` then
#: leaves to that algorithm instead of the cFS command.
SIM_FSW_SECTIONS = frozenset({"estimator", "guidance", "control", "allocation", "translation"})


#: Who commands an effector: the Basilisk FSW section (onboard) or the cFS command (ground).
AUTHORITY_ONBOARD = "onboard"
AUTHORITY_GROUND = "ground"

#: Handover-capable effectors: (arming FSW section, commanding module, output message).
#: Any other wiring reports ``unsupported``.
AUTHORITY_EFFECTORS = {
    "wheels": ("control", "allocation", "rwMotorTorqueOutMsg"),
    "nozzles": ("translation", "thruster_firing", "onTimeOutMsg"),
}

#: Handover frame control-mode number (fcs.xml enumeration) to the effector it owns.
MODE_GROUPS = {1: "wheels", 2: "nozzles"}

#: Handover frame FCS_CMD number: ENABLE returns the effector onboard, DISABLE to ground.
MODE_OWNERS = {1: AUTHORITY_ONBOARD, 2: AUTHORITY_GROUND}

#: Authority frame owner numbers; 0 means the vehicle has no such effector.
AUTHORITY_OWNER_NUMBERS = {AUTHORITY_ONBOARD: 1, AUTHORITY_GROUND: 2}


def _hill_error_m(station: Truth, other: Truth, hold_H: Iterable[float]) -> float:
    """Distance of ``other`` from ``hold_H`` in ``station``'s Hill frame (radial, along, normal)."""
    radial = np.asarray(station.r_bn_n, dtype=float)
    velocity = np.asarray(station.v_bn_n, dtype=float)
    radial = radial / np.linalg.norm(radial)
    normal = np.cross(radial, velocity)
    normal = normal / np.linalg.norm(normal)
    along = np.cross(normal, radial)
    delta = np.asarray(other.r_bn_n, dtype=float) - np.asarray(station.r_bn_n, dtype=float)
    offset_H = np.array([delta @ radial, delta @ along, delta @ normal])
    return float(np.linalg.norm(offset_H - np.asarray(hold_H, dtype=float)))


def _reject_fsw(sc_cfg: Any, scenario_path: str | Path) -> None:  # noqa: ANN401 - bskforge model
    """Refuse an FSW section outside ``SIM_FSW_SECTIONS``, or an empty ``[spacecraft.fsw]``."""
    if sc_cfg.fsw is None:
        return
    refused = sorted(set(sc_cfg.fsw.model_fields_set) - SIM_FSW_SECTIONS)
    if refused or not sc_cfg.fsw.model_fields_set:
        named = f"[spacecraft.fsw.{refused[0]}]" if refused else "[spacecraft.fsw]"
        raise ForgeError(
            f"{named} in {sc_cfg.name!r} ({scenario_path}): the "
            "control law lives in cFS fcs_app, not in the simulator; a simulation that "
            "flies its own controller must name one of "
            f"{', '.join(sorted(SIM_FSW_SECTIONS))} - otherwise delete it"
        )


def _resolve_control_period(
    config: Any,  # noqa: ANN401 - bskforge model
    override: float | None,
    scenario_path: str | Path,
) -> float:
    """Return the lockstep tick from ``[simulation.dt] fsw``; refuse a disagreeing override."""
    fsw_s = config.simulation.dt.fsw
    if override is not None and override != fsw_s:
        raise ForgeError(
            f"--control-period {override:g} s disagrees with [simulation.dt] "
            f"fsw = {fsw_s:g} s in {scenario_path}: the scenario owns the "
            "FSW tick - change the TOML, or pass a matching value"
        )
    return fsw_s


class ForgeBody:
    """One bskforge-built vehicle: commands in, sensor frames and truth out.

    A fleet builds one per ``[[spacecraft]]`` block in a shared Basilisk simulation.
    """

    def __init__(
        self,
        ctx: Any,  # noqa: ANN401 - bskforge SimContext (SWIG types inside)
        sc_cfg: Any,  # noqa: ANN401 - bskforge SpacecraftSection
        *,
        seed: int = 20261120,
        gyro_noise_sigma_rads: float = GYRO_NOISE_SIGMA_RADS,
        gyro_bias_rads: np.ndarray = GYRO_BIAS_RADS,
        control_period_s: float | None = None,
    ) -> None:
        """Fix effector order and subscribe to the vehicle's messages.

        The simulation must be built but not yet initialized.
        """
        bundle = ctx.bundles[sc_cfg.name]
        self.name = sc_cfg.name
        self.bundle = bundle
        # Installed hardware is read from the TOML, not from the stream providers,
        # so the equipment handshake can catch the two disagreeing.
        cams = [c for c in ctx.config.camera if c.parent == sc_cfg.name]
        tanks = any(getattr(e, "fuel_tank", None) is not None for e in sc_cfg.effectors)
        self.installed_types = (
            frozenset(str(sensor.type) for sensor in sc_cfg.sensors)
            | ({"camera"} if cams else frozenset())
            | ({"fuel_tank"} if tanks else frozenset())
            | ({"power"} if sc_cfg.power is not None else frozenset())
            # Thermal counts as installed only when it declares at least one gauge.
            | ({"thermal"} if sc_cfg.thermal is not None and sc_cfg.thermal.gauges else frozenset())
            | ({"hinge"} if sc_cfg.hinge else frozenset())
            | ({"reactionWheels"} if sc_cfg.reaction_wheels() is not None else frozenset())
        )
        # Instance ids per hardware type, so the handshake can name a stalled instance.
        self._instance_ids: dict[str, set[int]] = (
            {"camera": {int(c.camera_id) for c in cams}} if cams else {}
        )
        self._sim = ctx.sim

        restore_effector_order(ctx.sim, bundle.ext_ft)
        self._torque_msg = messaging.CmdTorqueBodyMsg()
        # This body is the only writer of cmdTorqueInMsg (standalone: internal rule; lockstep: fcs).
        bundle.ext_ft.cmdTorqueInMsg.subscribeTo(self._torque_msg)
        self._state_sub = bundle.sc.scStateOutMsg.addSubscriber()

        # The Basilisk FSW algorithms the scenario declared, if any.
        fsw = sc_cfg.fsw
        self._attitude_controller = fsw.control.type if fsw is not None and fsw.control else None
        self._hold_controller = (
            fsw.translation.type if fsw is not None and fsw.translation else None
        )
        self._torque_stats = {"refused_sim_controller": 0, "honoured": 0}
        # Owner of each installed effector; a declared FSW algorithm starts in charge, and a
        # mode command moves ownership at a tick boundary.
        self._authority = {
            group: AUTHORITY_ONBOARD if controller is not None else AUTHORITY_GROUND
            for group, controller, mounted in (
                ("wheels", self._attitude_controller, bundle.rw is not None),
                ("nozzles", self._hold_controller, bundle.thruster is not None),
            )
            if mounted
        }
        self._hold_band_m = (
            float(fsw.translation.outer_m) if fsw is not None and fsw.translation else None
        )
        # Per-effector command counts for the authority frame; asks = honoured + refused.
        self._authority_table: dict[str, dict[str, int]] = {
            group: {"asks": 0, "honoured": 0, "refused": 0} for group in self._authority
        }
        self._mode_stats: dict[str, int] = {
            "handovers": 0,
            "refused_no_hardware": 0,
            "refused_no_controller": 0,
            "refused_unsupported": 0,
            "refused_out_of_band": 0,
            "refused_same": 0,
            "refused_unknown_mode": 0,
        }
        # Hill-frame error accepted by the last station-keeping handover.
        self._offset_at_grant: float | None = None
        if self._attitude_controller is not None:
            print(
                f"{self.name}: wheels flown by [spacecraft.fsw.control] "
                f"{self._attitude_controller}; the bus torque answers the barrier and "
                "moves nothing"
            )
        if self._hold_controller is not None:
            print(
                f"{self.name}: nozzles flown by [spacecraft.fsw.translation] "
                f"{self._hold_controller}; ground burns are refused"
            )

        # With reaction wheels, torque goes through the wheel motors; otherwise as external
        # body torque. A declared attitude algorithm keeps rwMotorCmdInMsg, so the cFS
        # message is built but not subscribed.
        self._motor_msg = None
        self._wheel_sub = None
        self._num_wheels = 0
        if bundle.rw is not None:
            restore_effector_order(ctx.sim, bundle.rw.effector)
            self._motor_msg = messaging.ArrayMotorTorqueMsg()
            if self._attitude_controller is None:
                bundle.rw.effector.rwMotorCmdInMsg.subscribeTo(self._motor_msg)
            self._wheel_sub = bundle.rw.effector.rwSpeedOutMsg.addSubscriber()
            rw_cfg = sc_cfg.reaction_wheels()
            self._num_wheels = len(rw_cfg.wheels) if rw_cfg is not None else 0

        # Thrusters take THRArrayOnTimeCmdMsgPayload (on-time per thruster per period); this
        # body writes it from burn commands, using the factory's device geometry.
        self._burn_msg = None
        self._thruster_dirs: np.ndarray | None = None
        self._thruster_umax: np.ndarray | None = None
        # Plume recorder state (sim/viz_instruments.py); None until registration succeeds.
        self._plumes: PlumeTracker | None = None
        # Tank state, read each tick to refuse a burn when dry and scale it down when low.
        self._fuel_out = None
        self._fuel_per_ns_per_n: np.ndarray | None = None  # kg per N of thrust-sec, per device
        self._fuel_load0_kg = 0.0
        self._fuel_stats = {"starved": 0, "throttled": 0}
        # Lockstep control period; defaults to the TOML's fsw rate.
        self.control_period_s = (
            control_period_s
            if control_period_s is not None
            else float(ctx.config.simulation.dt.fsw)
        )
        # Burns actually applied to the simulation; the FSW's commanded totals are in fcs HK.
        self._burn_stats = {
            "applied": 0,
            "saturated": 0,
            "refused_undeclared": 0,
            "refused_hold_controller": 0,
            "refused_bad": 0,
            "impulse_applied_ns": 0.0,
            "last_burn_id": 0,
        }
        thruster = bundle.thruster
        if thruster is not None:
            restore_effector_order(ctx.sim, thruster.effector)
            self._burn_msg = messaging.THRArrayOnTimeCmdMsg()
            # A declared station-keeping algorithm keeps cmdsInMsg.
            if self._hold_controller is None:
                thruster.effector.cmdsInMsg.subscribeTo(self._burn_msg)
            devices = list(thruster.factory.thrusterList.values())
            self._thruster_dirs = np.array(
                [np.asarray(device.thrDir_B, dtype=float).ravel() for device in devices]
            )
            self._thruster_umax = np.array([float(device.MaxThrust) for device in devices])
            self._fuel_per_ns_per_n = np.array(
                [1.0 / (float(device.steadyIsp) * _G0) for device in devices]
            )
            if thruster.tank is not None:
                self._fuel_out = thruster.tank.fuelTankOutMsg
                self._fuel_load0_kg = float(thruster.tank_model.maxFuelMass)
            # The effector's per-nozzle messages are not written on the on-time path, so
            # orrery records plume duty itself from the allocation.
            self._plumes = register_plumes(
                ctx,
                self.name,
                thruster.effector,
                self._thruster_dirs.tolist(),
                self._thruster_umax.tolist(),
            )
            if self._plumes is not None:
                print(f"viz: {self.name} nozzle cluster registered with the recorder")

        # The onboard algorithm's output message per effector, read back from bskforge's
        # wiring; a missing entry makes a handover report "unsupported".
        self._controller_source: dict[str, Any] = {}
        for group, (_, role, output) in AUTHORITY_EFFECTORS.items():
            if self._authority.get(group) != AUTHORITY_ONBOARD:
                continue
            module = bundle.fsw.get(role)
            source = getattr(module, output, None) if module is not None else None
            inlet = self._effector_inlet(group)
            if source is not None and inlet is not None and inlet.isSubscribedTo(source):
                self._controller_source[group] = source

        # Ground-station access messages for this vehicle; empty means no contact frame.
        # Stations affect no physics, so trajectory digests do not depend on them.
        self._contact_pairs = [
            (station, msg)
            for (station, vehicle), msg in ctx.ground_access_msgs.items()
            if vehicle == self.name
        ]
        # Downlink budget per linked station: (LinkBudget, CNR floor, site antenna). Only the
        # derived margin goes on the wire; the budget applies no forces.
        self._contact_rf: dict[str, tuple[Any, float | None, Any]] = {}
        for station, _ in self._contact_pairs:
            budget = ctx.link_budgets.get((station, self.name))
            if budget is None:
                continue
            tie = next(tie for tie in sc_cfg.link if tie.station == station)
            site_antenna = ctx.modules_by_tag.get(site_antenna_tag(station))
            self._contact_rf[station] = (budget, tie.min_cnr_db, site_antenna)

        # Power modules by tag; bskforge builds one battery per [spacecraft.power], and no
        # battery means no power frame.
        self._power: dict[str, Any] | None = None
        battery = ctx.modules_by_tag.get(f"{self.name}_battery")
        if battery is not None:
            # Wheel loads are tagged _rwp0, _rwp1, ... with no gaps; there may be none.
            wheels = []
            index = 0
            while True:
                load = ctx.modules_by_tag.get(f"{self.name}_rwp{index}")
                if load is None:
                    break
                wheels.append(load)
                index += 1
            # Read through subscribers: an unconnected message cannot be read.
            self._power = {
                "battery_declared": battery,
                "battery": battery.batPowerOutMsg.addSubscriber(),
                "array": ctx.modules_by_tag[f"{self.name}_array"].nodePowerOutMsg.addSubscriber(),
                "hk": (
                    ctx.modules_by_tag[f"{self.name}_hk"].nodePowerOutMsg.addSubscriber()
                    if ctx.modules_by_tag.get(f"{self.name}_hk") is not None
                    else None
                ),
                "wheels": [load.nodePowerOutMsg.addSubscriber() for load in wheels],
            }

        # Declared thermal gauges by tag, in declaration order; node temperatures stay truth-only.
        section = self.bundle.config.thermal
        self._thermal = [
            ctx.modules_by_tag[f"{self.name}_{gauge.name}"].tempOutMsg.addSubscriber()
            for gauge in (section.gauges if section is not None else [])
        ]

        # Declared hinges by tag, in declaration order.
        self._hinge = [
            ctx.modules_by_tag[f"{self.name}_{joint.name}"].hingedRigidBodyOutMsg.addSubscriber()
            for joint in sc_cfg.hinge
        ]

        # Declared [[downlinks]] by tag, in declaration order; each report carries queue depth
        # and cumulative counters.
        self._downlinks = [
            ctx.modules_by_tag[f"{self.name}_{link.name}"].downlinkOutMsg.addSubscriber()
            for link in ctx.config.downlinks
            if link.parent == self.name
        ]

        # A declared IMU is the rate source (Basilisk's noise model and seed); without one,
        # the Python gyro error model applies.
        self._imu_sub = None
        imu = next((s for s in sc_cfg.sensors if s.type == "imuSensor"), None)
        if imu is not None:
            out_msg, _ = bundle.sensor_msgs[imu.name]
            self._imu_sub = out_msg.addSubscriber()

        # Enforce the registry's per-vehicle mount limits; gauges and hinges are counted
        # here because they are not sensor or effector blocks.
        gauge_count = len(sc_cfg.thermal.gauges) if sc_cfg.thermal is not None else 0
        violations = mount_rule_violations(
            [s.type for s in sc_cfg.sensors]
            + [e.type for e in sc_cfg.effectors]
            + ["thermal"] * gauge_count
            + ["hinge"] * len(sc_cfg.hinge)
        )
        if violations:
            raise ForgeError(f"{self.name}: {violations[0]}")

        # OnboardState sources; missing sensors leave their fields zero.
        self._st_sub = None
        self._css_subs: list[Any] = []
        self._mag_sub = None
        for sensor in sc_cfg.sensors:
            out_msg, _ = bundle.sensor_msgs[sensor.name]
            if sensor.type == "starTracker":
                self._st_sub = out_msg.addSubscriber()
            elif sensor.type == "coarseSunSensor":
                self._css_subs.append(out_msg.addSubscriber())
            elif sensor.type == "magnetometer":
                self._mag_sub = out_msg.addSubscriber()
        if self._num_wheels > 3:
            raise ForgeError(
                f"{self.name}: the OnboardState wire fixes three wheel axes, "
                f"this sim has {self._num_wheels}"
            )

        self._bias = np.asarray(gyro_bias_rads, dtype=float)
        self._noise_sigma = gyro_noise_sigma_rads
        self._rng = np.random.default_rng(seed)
        # No GPS receiver means no NAVSTATE frame.
        self._gps_sub = None
        gps = next((s for s in sc_cfg.sensors if s.type == "gpsReceiver"), None)
        if gps is not None:
            out_msg, _ = bundle.sensor_msgs[gps.name]
            self._gps_sub = out_msg.addSubscriber()

        # Optical-navigation chains (limbFinding -> horizonOpNav), one per camera in
        # ascending camera id, which is the CAMSTATE publish order.
        self._cameras: list[Any] = []
        # Capture times and newest limb record per camera; recorders are cleared on each publish.
        self._captures: dict[int, list[float]] = {}
        self._limb: dict[int, tuple[tuple[float, ...], int, int, int]] = {}
        self._cam_stats = {
            "applied": 0,
            "refused_id": 0,
            "refused_rate": 0,
            "refused_snap": 0,
            "pulses": 0,
        }
        # Image-store sender, attached by the lockstep loop.
        self._store_emit: Callable[[bytes], None] | None = None
        if cams:
            self._cameras = self._build_cameras(ctx, cams)

    def _attitude_source(
        self,
        ctx: Any,  # noqa: ANN401 - bskforge SimContext (SWIG types inside)
        suffix: str,
    ) -> tuple[Any, Any, str]:
        """Return (attitude message, created SimpleNav or None, label) for the camera estimator.

        Uses a declared ``estimator`` if present, otherwise a ``SimpleNav`` on truth state.
        """
        est = self.bundle.fsw.get("estimator")
        if est is not None:
            nav_msg = getattr(est, "navStateOutMsg", None) or getattr(est, "attOutMsg", None)
            if nav_msg is None:
                raise ForgeError(
                    f"{self.name}: the declared estimator {est.ModelTag!r} publishes "
                    "no attitude message a horizon can read"
                )
            return nav_msg, None, str(est.ModelTag)
        truth = simpleNav.SimpleNav()
        truth.ModelTag = f"{self.name}_opnavTruth{suffix}"
        truth.scStateInMsg.subscribeTo(self.bundle.sc.scStateOutMsg)
        ctx.register_tag(truth.ModelTag, truth)
        return truth.attOutMsg, truth, "sim truth"

    def _build_cameras(
        self,
        ctx: Any,  # noqa: ANN401 - bskforge SimContext (SWIG types inside)
        cams: list[Any],
    ) -> list[Any]:
        """Wire limbFinding -> horizonOpNav onto each camera, on a task at its render rate.

        Returns one ``(camera_id, camera module, horizon module, attitude message, knowledge
        recorder, image recorder, store)`` tuple per camera in ascending ``camera_id``;
        ``store`` is None for a nav-only camera. Only cameras after the first get a
        numeric suffix on their model tags, which keeps trajectory digests stable.

        Raises:
            ForgeError: bskforge built no module for a ``[[camera]]`` on this vehicle.
        """
        cameras: list[Any] = []
        for index, cam in enumerate(sorted(cams, key=lambda c: int(c.camera_id))):
            suffix = "" if index == 0 else str(int(cam.camera_id))
            cam_module = ctx.modules_by_tag.get(f"{cam.parent}_camera{cam.camera_id}")
            if cam_module is None:
                raise ForgeError(
                    f"{self.name}: the forge built no camera module "
                    f"'{cam.parent}_camera{cam.camera_id}' for this body"
                )
            limb = limbFinding.LimbFinding()
            limb.ModelTag = f"{self.name}_limbFinder{suffix}"
            horizon = horizonOpNav.horizonOpNav()
            horizon.ModelTag = f"{self.name}_horizonNav{suffix}"
            att_msg, truth, att_from = self._attitude_source(ctx, suffix)
            limb.imageInMsg.subscribeTo(cam_module.imageOutMsg)
            horizon.limbInMsg.subscribeTo(limb.opnavLimbOutMsg)
            horizon.cameraConfigInMsg.subscribeTo(cam_module.cameraConfigOutMsg)
            horizon.attInMsg.subscribeTo(att_msg)
            horizon.planetTarget = OPNAV_PLANET_TARGET
            task = f"{self.name}OpNavTask{suffix}"
            process = ctx.ensure_process(DYN_PROCESS, priority=3)
            process.addTask(ctx.sim.CreateNewTask(task, macros.sec2nano(cam.render_rate)))
            if truth is not None:
                ctx.sim.AddModelToTask(task, truth)
            ctx.sim.AddModelToTask(task, limb)
            ctx.sim.AddModelToTask(task, horizon)
            print(f"{self.name}: camera{cam.camera_id} estimates against {att_from}")
            # OpNavMsg_C has no addSubscriber, so read through a recorder placed after horizon.
            recorder = horizon.opNavOutMsg.recorder()
            ctx.sim.AddModelToTask(task, recorder)
            # Images completing within one task tick share a record, so Captured is a lower bound.
            image_recorder = cam_module.imageOutMsg.recorder()
            ctx.sim.AddModelToTask(task, image_recorder)
            # Image store: Basilisk's camera saveImages writes each capture as a PNG named
            # by capture time; a nav-only camera (record_rate = 0) writes none.
            store: dict[str, Any] | None = None
            record_rate = int(getattr(cam, "record_rate", 0))
            record_mode = str(getattr(cam, "record_mode", "cadence"))
            if record_rate > 0 or record_mode == "snap":
                store_dir = Path(tempfile.mkdtemp(prefix=f"cam_store_{cam.camera_id}_"))
                cam_module.saveImages = 1
                cam_module.saveDir = f"{store_dir}/"
                store = {
                    "mode": record_mode,
                    "rate": record_rate,
                    "dir": store_dir,
                    "sent": set(),
                    "count": 0,
                    # Captures already handled, and those whose PNG was not yet on disk.
                    "pumped": 0,
                    "pending": [],
                    # Pending snapshot triggers, delivered count, and shutter state to
                    # restore once the queue drains.
                    "snap": [],
                    "snaps": 0,
                    "steady_shutter": 1,
                }
                outlet = (
                    f"every {record_rate}th capture"
                    if record_mode == "cadence"
                    else "pulse deliveries only"
                )
                print(
                    f"{self.name}: camera{cam.camera_id} store outlet ON ({outlet} -> {store_dir})"
                )
            cameras.append(
                (
                    int(cam.camera_id),
                    cam_module,
                    horizon,
                    att_msg,
                    recorder,
                    image_recorder,
                    store,
                )
            )
        return cameras

    @property
    def has_sim_state(self) -> bool:
        """Whether this vehicle has any sensor or wheel the OnboardState frame reports."""
        return any(
            (
                self.bundle.rw is not None,
                self._st_sub is not None,
                self._css_subs,
                self._mag_sub is not None,
            )
        )

    @property
    def has_sim_nav(self) -> bool:
        """Whether this vehicle has the GPS receiver that feeds NAVSTATE."""
        return self._gps_sub is not None

    @property
    def has_sim_css(self) -> bool:
        """Whether this vehicle has coarse sun sensors that feed SUNASPECT."""
        return bool(self._css_subs)

    @property
    def has_sim_power(self) -> bool:
        """Whether the TOML declared ``[spacecraft.power]``, which feeds POWERSTATE."""
        return self._power is not None

    @property
    def has_sim_thermal(self) -> bool:
        """Whether the TOML declared thermal gauges, which feed THERMALSTATE."""
        return bool(self._thermal)

    @property
    def has_sim_hinge(self) -> bool:
        """Whether the TOML declared ``[[spacecraft.hinge]]`` entries, which feed HINGESTATE."""
        return bool(self._hinge)

    @property
    def has_sim_fuel(self) -> bool:
        """Whether the TOML declared a fuel tank, which feeds FUELSTATE."""
        return self._fuel_out is not None

    @property
    def has_sim_contact(self) -> bool:
        """Whether this vehicle references at least one ground station."""
        return bool(self._contact_pairs)

    @property
    def has_sim_downlink(self) -> bool:
        """Whether the TOML declared ``[[downlinks]]`` for this vehicle."""
        return bool(self._downlinks)

    @property
    def has_sim_attitude(self) -> bool:
        """Whether this vehicle has the star tracker that feeds ATTSTATE."""
        return self._st_sub is not None

    @property
    def has_sim_opnav(self) -> bool:
        """Whether this vehicle has rendered cameras that feed OPNAV."""
        return bool(self._cameras)

    def opnav_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``OpNavState`` from the lowest-numbered camera's horizon estimate."""
        assert self._cameras, "opnav_state_bytes without a rendered camera"
        camera_id, _, _, _, recorder, _, _ = self._cameras[0]
        if recorder.size():
            # Keep the newest entry and clear: a field read converts every recorded entry.
            self._limb[camera_id] = (
                tuple(float(v) for v in recorder.r_BN_B[-1]),
                int(recorder.planetID[-1]),
                int(bool(recorder.valid[-1])),
                int(bool(recorder.faultDetected[-1])),
            )
            recorder.clear()
        newest = self._limb.get(camera_id)
        if newest is None:
            # No estimate yet: report an invalid frame.
            newest = ((0.0, 0.0, 0.0), OPNAV_PLANET_TARGET, 0, 0)
        los, planet_id, valid, faulted = newest
        return encode_container(
            "BSK_LINK/OpNavState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "RBnB": los,
                "PlanetId": planet_id,
                "CameraId": int(camera_id),
                "Valid": valid,
                "FaultDetected": faulted,
            },
        )

    @property
    def has_sim_cam(self) -> bool:
        """Whether this vehicle has a commandable camera, which feeds CAMSTATE."""
        return bool(self._cameras)

    def cam_state_bytes(self, sim_time_s: float, frame: int) -> list[bytes]:
        """Pack one ``CamState`` per camera, in ascending camera id, from live module fields.

        ``Captured`` counts distinct image timeTags per estimator tick, so it is a lower bound.
        """
        assert self._cameras, "cam_state_bytes without a rendered camera"
        return [
            self._cam_state_bytes_one(camera, sim_time_s, frame)
            for camera in sorted(self._cameras, key=lambda e: e[0])
        ]

    def _drain_captures(
        self,
        camera_id: int,
        image_recorder: Any,  # noqa: ANN401 - swig recorder
    ) -> list[float]:
        """Append new capture times to this camera's list, clear the recorder, return the list."""
        log = self._captures.setdefault(camera_id, [])
        last = log[-1] if log else None
        for tag in image_recorder.timeTag:
            if tag <= 0:
                continue
            capture_s = tag / 1e9
            if capture_s != last:
                log.append(capture_s)
                last = capture_s
        image_recorder.clear()
        return log

    def _cam_state_bytes_one(
        self,
        camera: Any,  # noqa: ANN401 - camera tuple
        sim_time_s: float,
        frame: int,
    ) -> bytes:
        """Pack one camera's ``CamState``."""
        camera_id, module, _, _, _, image_recorder, _ = camera
        captures = self._drain_captures(camera_id, image_recorder)
        captured = len(captures)
        # Send stored PNGs before packing, so FramesRecorded includes this tick's sends.
        frames_recorded = self._pump_store(camera, captures)
        # Serve pending snapshot triggers from the same captures, counted in this frame.
        snapshots = self._pump_snap(camera, captures, sim_time_s)
        return encode_container(
            "BSK_LINK/CamState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "CameraId": int(camera_id),
                "Shutter": int(module.cameraIsOn),
                "RenderRateS": float(module.renderRate) / 1e9,
                "Captured": captured,
                "FramesRecorded": frames_recorded,
                "Snapshots": snapshots,
            },
        )

    def apply_cam_config(self, cfg: CamConfig) -> None:
        """Apply a camera config command; refusals are counted, not acknowledged.

        Refuses an unknown camera id and a render rate that is not positive (zero divides
        by zero in vizInterface).
        """
        assert self._cameras, "apply_cam_config without a rendered camera"
        cameras = {camera[0]: camera for camera in self._cameras}
        if cfg.camera_id not in cameras:
            self._cam_stats["refused_id"] += 1
            installed = ",".join(str(cam_id) for cam_id in sorted(cameras))
            print(
                f"[{self.name}] cam config refused: camera {cfg.camera_id} "
                f"not installed (vehicle has {installed})"
            )
            return
        camera_id, module, _, _, _, image_recorder, store = cameras[cfg.camera_id]
        if not math.isfinite(cfg.render_rate_s) or cfg.render_rate_s <= 0.0:
            self._cam_stats["refused_rate"] += 1
            print(f"[{self.name}] cam refused: rate {cfg.render_rate_s} must be > 0 (B1)")
            return
        module.cameraIsOn = 1 if cfg.shutter else 0
        module.renderRate = round(cfg.render_rate_s * 1e9)
        self._cam_stats["applied"] += 1
        print(
            f"[{self.name}] cam{camera_id}: shutter={'OPEN' if cfg.shutter else 'CLOSED'} "
            f"rate={cfg.render_rate_s:g}s (t={cfg.sim_time_s:.1f}s frame={cfg.frame})"
        )
        if store is not None:
            # Shutter state to restore after pending snapshots; every config carries it.
            store["steady_shutter"] = 1 if cfg.shutter else 0
        if cfg.pulse:
            self._arm_snap(camera_id, module, image_recorder, store)

    def _arm_snap(
        self,
        camera_id: int,
        module: Any,  # noqa: ANN401 - swig module handle
        image_recorder: Any,  # noqa: ANN401 - swig recorder
        store: dict | None,
    ) -> None:
        """Queue a snapshot trigger and open the shutter until the next capture is sent.

        Refused and counted when the camera has no image store.
        """
        if store is None or self._store_emit is None:
            self._cam_stats["refused_snap"] += 1
            print(
                f"[{self.name}] cam{camera_id}: snap refused: no store outlet "
                "on this camera (record_rate = 0)"
            )
            return
        baseline = len(self._drain_captures(camera_id, image_recorder))
        # Allow six render periods, at least eight seconds, for the capture to render.
        deadline = self.sim_time_s + max(6.0 * module.renderRate * 1e-9, 8.0)
        store["snap"].append({"baseline": baseline, "deadline_s": deadline})
        module.cameraIsOn = 1
        self._cam_stats["pulses"] += 1
        print(
            f"[{self.name}] cam{camera_id}: capture trigger armed (baseline={baseline}, "
            f"restore={'OPEN' if store['steady_shutter'] else 'CLOSED'}, due by t={deadline:.1f}s)"
        )

    # -- image store ------------------------------------------------------------
    #
    # Topic "IMG" on the sensor PUB, outside the EDS model: packed header plus a
    # chunk. Fire-and-forget, so a slow consumer never stalls a tick; a PNG not yet
    # on disk is retried next tick.

    IMG_TOPIC = b"IMG"
    IMG_HEADER = "<QQII"  # cam id, capture ordinal, part index, part total
    IMG_CHUNK_BYTES = 16384

    def attach_store_emitter(self, emit: Callable[[bytes], None]) -> None:
        """Set the function that sends one IMG payload."""
        self._store_emit = emit

    @property
    def store_active(self) -> bool:
        """True when any camera on this body has an image store (cadence or snapshot mode)."""
        return any(camera[6] is not None for camera in self._cameras)

    def _send_capture(
        self, camera_id: int, ordinal: int, t: float, store: dict, *, note: str = ""
    ) -> str:
        """Send one capture's PNG in chunks and return its status.

        ``sent``      sent by this call;
        ``standing``  already sent earlier;
        ``absent``    not on disk (or empty) yet; retry next tick.
        """
        name = f"{t:.6f}.png"  # camera.cpp: std::to_string(sim_s), 6 decimals
        if name in store["sent"]:
            return "standing"
        path = store["dir"] / name
        if not path.is_file():
            return "absent"
        data = path.read_bytes()
        if len(data) == 0:
            return "absent"
        parts = [
            data[i : i + self.IMG_CHUNK_BYTES] for i in range(0, len(data), self.IMG_CHUNK_BYTES)
        ]
        total = len(parts)
        for index, part in enumerate(parts):
            header = struct.pack(self.IMG_HEADER, camera_id, ordinal, index, total)
            emit = self._store_emit
            if emit is not None:
                emit(header + part)
        store["sent"].add(name)
        store["count"] += 1
        # The log names the source file so tests can match a stored image to its render.
        tally = f"{total} part(s), {len(data)} B"
        print(f"[{self.name}] store: capture {ordinal} [{name}] -> {tally}{note}")
        return "sent"

    def _pump_store(self, camera: Any, capture_times: list[float]) -> int:  # noqa: ANN401 - camera tuple
        """Send every ``record_rate``-th capture's PNG and return this camera's FramesRecorded.

        Snapshot-only stores send nothing here; their rate is 0.
        """
        camera_id, _, _, _, _, _, store = camera
        if store is None or self._store_emit is None:
            return 0
        if store["mode"] == "snap":
            return int(store["count"])
        rate = store["rate"]
        # Retry pending captures before newer ones, so sends stay in ordinal order.
        pending: list[tuple[int, float]] = store.setdefault("pending", [])
        for ordinal, t in list(pending):
            if self._send_capture(camera_id, ordinal, t, store) != "absent":
                pending.remove((ordinal, t))
        for ordinal in range(int(store.get("pumped", 0)) + 1, len(capture_times) + 1):
            if ordinal % rate:
                continue
            t = capture_times[ordinal - 1]
            if self._send_capture(camera_id, ordinal, t, store) == "absent":
                pending.append((ordinal, t))
        store["pumped"] = len(capture_times)
        return int(store["count"])

    def _pump_snap(
        self,
        camera: Any,  # noqa: ANN401 - camera tuple
        capture_times: list[float],
        sim_time_s: float,
    ) -> int:
        """Serve pending snapshot triggers with the first capture after each; return the total.

        A trigger past its deadline is dropped uncounted, so CamState.Snapshots falls
        below CAM_HK.SnapshotCmds.
        """
        camera_id, module, _, _, _, _, store = camera
        if store is None or self._store_emit is None:
            return 0
        queue = store["snap"]
        for ask in list(queue):
            if sim_time_s >= ask["deadline_s"]:
                queue.remove(ask)
                print(
                    f"[{self.name}] cam{camera_id}: snap deadline passed - pulse dropped, uncounted"
                )
                continue
            delivered = False
            first = ask["baseline"] + 1
            if first <= len(capture_times):
                # Only the first capture after the trigger satisfies it, even if the cadence
                # already sent it.
                status = self._send_capture(
                    camera_id, first, capture_times[first - 1], store, note=" (capture trigger)"
                )
                delivered = status != "absent"
            if delivered:
                queue.remove(ask)
                store["snaps"] += 1
        # Shutter stays open while triggers are pending, then returns to the commanded state.
        module.cameraIsOn = 1 if queue else store["steady_shutter"]
        return int(store["snaps"])

    @property
    def sim_time_s(self) -> float:
        """Current simulation time in seconds."""
        return self._sim.TotalSim.CurrentNanos * 1e-9

    def write_torque(self, torque: np.ndarray) -> None:
        """Write this tick's torque command; zero is written too, so nothing latches.

        Wheel motor torques are negated: a positive motor torque applies ``-gsHat*u`` to the
        body. This assumes axis-aligned wheels.
        """
        values = torque.astype(float).tolist()
        if self._authority.get("wheels") == AUTHORITY_ONBOARD:
            # An onboard algorithm owns the wheels; count the ignored command.
            self._torque_stats["refused_sim_controller"] += 1
        else:
            if self._motor_msg is not None:
                self._motor_msg.write(
                    messaging.ArrayMotorTorqueMsgPayload(motorTorque=[-v for v in values])
                )
            else:
                self._torque_msg.write(messaging.CmdTorqueBodyMsgPayload(torqueRequestBody=values))
            self._torque_stats["honoured"] += 1
        if self._cameras:
            # Feed each camera's horizonOpNav its attitude input once per tick.
            state = self._state_sub()
            payload = messaging.NavAttMsgPayload()
            payload.timeTag = self.sim_time_s
            payload.sigma_BN = np.asarray(state.sigma_BN, dtype=float).reshape(-1).tolist()
            payload.omega_BN_B = np.asarray(state.omega_BN_B, dtype=float).reshape(-1).tolist()
            for camera in self._cameras:
                camera[3].write(payload)

    def _fuel_remaining(self) -> float:
        """Return fuel mass remaining, or the declared load before the tank's first write.

        An unwritten message reads all zero; a written one always has maxFuelMass > 0.
        """
        msg = self._fuel_out.read()  # ty: ignore[missing-union-attribute] - set with the tank
        if float(msg.maxFuelMass) <= 0.0:
            return self._fuel_load0_kg
        return float(msg.fuelMass)

    def css_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``SunAspect`` from up to four sun-sensor cosines; a missing cell is NaN.

        NaN, not zero, because zero is a valid reading (sun perpendicular).
        """
        assert self._css_subs, "css_state_bytes without installed sun cells"
        cosines = [float("nan")] * 4
        for index, sub in enumerate(self._css_subs[:4]):
            cosines[index] = float(sub().OutputData)
        return encode_container(
            "BSK_LINK/SunAspect",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "Cell1Cosine": cosines[0],
                "Cell2Cosine": cosines[1],
                "Cell3Cosine": cosines[2],
                "Cell4Cosine": cosines[3],
            },
        )

    def power_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``PowerState`` from the power modules' own reports; loads are negative.

        Before the battery's first write its message reads all zero, so the level comes
        from the declared capacity and initial charge.
        """
        assert self._power is not None, "power_state_bytes without a installed sim"
        status = self._power["battery"]()
        capacity = float(status.storageCapacity)
        if capacity <= 0.0:
            declared = self._power["battery_declared"]
            level = float(declared.storedCharge_Init) / float(declared.storageCapacity)
            net = 0.0
        else:
            level = float(status.storageLevel) / capacity
            net = float(status.currentNetPower)
        array_w = float(self._power["array"]().netPower)
        hk = self._power["hk"]
        hk_w = 0.0 if hk is None else float(hk().netPower)
        wheels_w = sum(float(sub().netPower) for sub in self._power["wheels"])
        return encode_container(
            "BSK_LINK/PowerState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "BatteryLevelFrac": level,
                "NetPowerW": net,
                "ArrayW": array_w,
                "HousekeepingW": hk_w,
                "WheelsW": wheels_w,
            },
        )

    def thermal_state_bytes(self, sim_time_s: float, frame: int) -> list[bytes]:
        """Pack one ``ThermalState`` per gauge; ``GaugeId`` is the 1-based declaration index."""
        assert self._thermal, "thermal_state_bytes without a declared thermometer"
        return [
            encode_container(
                "BSK_LINK/ThermalState",
                {
                    "SimTimeS": float(sim_time_s),
                    "Frame": int(frame),
                    "GaugeId": index,
                    "Temp_C": float(sub().temperature),
                },
            )
            for index, sub in enumerate(self._thermal, start=1)
        ]

    def hinge_state_bytes(self, sim_time_s: float, frame: int) -> list[bytes]:
        """Pack one ``HingeState`` per hinge, in degrees; ``HingeId`` is the 1-based index."""
        assert self._hinge, "hinge_state_bytes without a declared joint"
        return [
            encode_container(
                "BSK_LINK/HingeState",
                {
                    "SimTimeS": float(sim_time_s),
                    "Frame": int(frame),
                    "HingeId": index,
                    "Angle_deg": math.degrees(float(sub().theta)),
                    "AngleRate_dps": math.degrees(float(sub().thetaDot)),
                },
            )
            for index, sub in enumerate(self._hinge, start=1)
        ]

    def downlink_state_bytes(self, sim_time_s: float, frame: int) -> list[bytes]:
        """Pack one ``DownlinkState`` per declared downlink from the module's own report.

        ``droppedDataRate`` is omitted because its unit depends on the removal policy.
        ``DownlinkId`` is the 1-based declaration index.
        """
        assert self._downlinks, "downlink_state_bytes without a declared downlink"
        frames: list[bytes] = []
        for index, sub in enumerate(self._downlinks, start=1):
            report = sub()
            frames.append(
                encode_container(
                    "BSK_LINK/DownlinkState",
                    {
                        "SimTimeS": float(sim_time_s),
                        "Frame": int(frame),
                        "DownlinkId": index,
                        "LinkActive": int(bool(report.linkActive)),
                        "RemovalPolicy": int(report.removalPolicy),
                        "BitRateRequestBps": float(report.bitRateRequest),
                        "DeliveredDataRateBps": float(report.deliveredDataRate),
                        "QueuedBits": float(report.availableDataBits),
                        "CumulativeDeliveredBits": float(report.cumulativeDeliveredBits),
                        "CumulativeRemovedBits": float(report.cumulativeRemovedBits),
                    },
                )
            )
        return frames

    def fuel_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``FuelState``; every field matches what ``truth()`` reports."""
        assert self._fuel_out is not None, "fuel_state_bytes without a installed tank"
        remaining = self._fuel_remaining()
        return encode_container(
            "BSK_LINK/FuelState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "FuelRemainingKg": remaining,
                "FuelSpentKg": max(self._fuel_load0_kg - remaining, 0.0),
                "TicksStarved": float(self._fuel_stats["starved"]),
                "TicksThrottled": float(self._fuel_stats["throttled"]),
            },
        )

    def contact_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``ContactState`` from the groundLocation and link-budget modules.

        Visible is true if any station has access; geometry and RF fields come from the
        highest-elevation station, with 0 for unmeasured RF (never NaN, so fields compare
        equal). DarkCode: 0 in contact, 1 below horizon, 2 below the declared CNR floor.
        """
        assert self._contact_pairs, "contact_state_bytes without a referenced station"
        results = [(station, msg.read()) for station, msg in self._contact_pairs]
        best_station, best = max(results, key=lambda pair: float(pair[1].elevation))
        visible = any(bool(v.hasAccess) for _, v in results)
        cnr_db = margin_db = rx_dbw = fspl_db = 0.0
        dark_code = 0 if visible else 1
        rf = self._contact_rf.get(best_station)
        if rf is not None:
            budget, floor, site_antenna = rf
            cnr = float(budget.getCNR2())
            if cnr > 0.0:  # Basilisk's sentinel: 0 (or NaN) = unmeasured
                cnr_db = 10.0 * math.log10(cnr)
                fspl = float(budget.getL_FSPL())
                fspl_db = fspl if math.isfinite(fspl) else 0.0
                if site_antenna is not None:
                    p_n = float(site_antenna.antennaOutMsg.read().P_N)
                    if p_n > 0.0:
                        rx_dbw = 10.0 * math.log10(p_n * cnr)
                if floor is not None:
                    margin_db = cnr_db - floor
                    if visible and margin_db < 0.0:
                        dark_code = 2
        return encode_container(
            "BSK_LINK/ContactState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "Visible": 1 if visible else 0,
                "BestElevationDeg": math.degrees(float(best.elevation)),
                "SlantRangeKm": float(best.slantRange) / 1000.0,
                "CnrDb": cnr_db,
                "MarginDb": margin_db,
                "RxPowerDbw": rx_dbw,
                "FsplDb": fspl_db,
                "DarkCode": dark_code,
            },
        )

    def apply_burn(self, cmd: BurnCommand) -> None:
        """Apply one tick of a burn command; with no fresh command the next tick does not thrust.

        Unreachable forces saturate rather than refuse; ``_burn_stats`` counts the force
        actually applied, not the force commanded.
        """
        if self._authority.get("nozzles") == AUTHORITY_ONBOARD:
            # An onboard station-keeping algorithm owns the thrusters.
            self._burn_stats["refused_hold_controller"] += 1
            return
        if self._burn_msg is None or self._thruster_dirs is None or self._thruster_umax is None:
            self._burn_stats["refused_undeclared"] += 1
            return
        force = float(cmd.force_n)
        axis = np.asarray(cmd.axis_b, dtype=float)
        norm = float(np.linalg.norm(axis))
        if not np.isfinite(force) or force <= 0.0 or not np.isfinite(norm) or norm < 1e-9:
            self._burn_stats["refused_bad"] += 1
            return
        alloc = allocate_on_times(
            self._thruster_dirs,
            self._thruster_umax,
            force / norm * axis,
            self.control_period_s,
        )
        if self._fuel_out is not None and self._fuel_per_ns_per_n is not None:
            # Fuel needed: each thruster fires at MaxThrust for its on-time, umax*on/(Isp*g0).
            remaining = self._fuel_remaining()
            demand = float(np.dot(self._thruster_umax * alloc.on_times_s, self._fuel_per_ns_per_n))
            if remaining <= 0.0 or demand > remaining:
                if remaining <= 0.0:
                    self._fuel_stats["starved"] += 1
                    return
                # Scale the force to the fuel remaining; cost is linear in on-time.
                ratio = remaining / demand
                alloc = allocate_on_times(
                    self._thruster_dirs,
                    self._thruster_umax,
                    force / norm * axis * ratio,
                    self.control_period_s,
                )
                demand = float(
                    np.dot(self._thruster_umax * alloc.on_times_s, self._fuel_per_ns_per_n)
                )
                if demand > remaining:  # allocation clipping can still overshoot
                    alloc = alloc.scaled(remaining / demand)
                self._fuel_stats["throttled"] += 1
        # The type stub exposes this name as a module; at runtime it is the class.
        payload = messaging.THRArrayOnTimeCmdMsgPayload()  # ty: ignore[not-callable]
        payload.OnTimeRequest = alloc.on_times_s.tolist()
        # The write time starts the firing window [t, t + on-time].
        self._burn_msg.write(payload, macros.sec2nano(self.sim_time_s))
        stats = self._burn_stats
        stats["applied"] += 1
        stats["impulse_applied_ns"] += (
            float(np.linalg.norm(alloc.achieved_force_B)) * self.control_period_s
        )
        if alloc.saturated:
            stats["saturated"] += 1
        stats["last_burn_id"] = int(cmd.burn_id)
        if self._plumes is not None:
            # Record this tick's thruster duty for the visualization (one write per tick).
            self._plumes.order(alloc.on_times_s.tolist(), self.control_period_s)

    @property
    def has_thrusters(self) -> bool:
        """True when this vehicle's TOML declares a thruster effector."""
        return self._burn_msg is not None

    @property
    def sim_controllers(self) -> dict[str, str]:
        """Map each effector to the declared Basilisk FSW algorithm that commands it."""
        controllers: dict[str, str] = {}
        if self._attitude_controller is not None:
            controllers["wheels"] = self._attitude_controller
        if self._hold_controller is not None:
            controllers["nozzles"] = self._hold_controller
        return controllers

    def _effector_inlet(self, group: str) -> Any:  # noqa: ANN401 - Basilisk message reader
        """Return the effector's command input message, which a handover re-points."""
        if group == "wheels":
            return self.bundle.rw.effector.rwMotorCmdInMsg if self.bundle.rw is not None else None
        thruster = self.bundle.thruster
        return thruster.effector.cmdsInMsg if thruster is not None else None

    def _repoint(self, group: str, to_controller: bool) -> None:
        """Subscribe one effector's command input to the onboard algorithm or the cFS command.

        The onboard algorithm keeps running either way, so a hand-back starts warm.
        """
        inlet = self._effector_inlet(group)
        assert inlet is not None  # the caller refused an unmounted effector
        inlet.subscribeTo(
            self._controller_source[group] if to_controller else self._driver_command(group)
        )

    def _driver_command(self, group: str) -> Any:  # noqa: ANN401 - Basilisk message
        """Return the message the cFS command writes for this effector."""
        return self._motor_msg if group == "wheels" else self._burn_msg

    def _zero_driver_command(self, group: str) -> None:
        """Zero the cFS command message so a handover to ground does not replay a stale command."""
        msg = self._driver_command(group)
        assert msg is not None  # the caller refused an effector the vehicle does not mount
        if group == "wheels":
            msg.write(messaging.ArrayMotorTorqueMsgPayload(motorTorque=[0.0, 0.0, 0.0]))
            return
        devices = self._thruster_umax
        assert devices is not None
        payload = messaging.THRArrayOnTimeCmdMsgPayload()  # ty: ignore[not-callable]
        payload.OnTimeRequest = [0.0] * len(devices)
        msg.write(payload, macros.sec2nano(self.sim_time_s))

    def request_authority(self, group: str, wanted: str, *, offset_m: float | None = None) -> str:
        """Hand one effector to the onboard algorithm or the ground; return the result string.

        A station-keeping handover to onboard requires ``offset_m`` within the declared
        ``outer_m`` band. Requesting the current owner returns ``same``. Every request is
        counted for the authority frame.
        """
        if group not in AUTHORITY_EFFECTORS:
            raise ForgeError(f"{self.name}: no effector group {group!r} to hand over")
        if wanted not in (AUTHORITY_ONBOARD, AUTHORITY_GROUND):
            raise ForgeError(
                f"{self.name}: authority {wanted!r} is neither "
                f"{AUTHORITY_ONBOARD!r} nor {AUTHORITY_GROUND!r}"
            )
        result = self._hand_over(group, wanted, offset_m)
        entry = self._authority_table.get(group)
        if entry is not None:
            entry["asks"] += 1
            entry["honoured" if result == "granted" else "refused"] += 1
        return result

    def _hand_over(self, group: str, wanted: str, offset_m: float | None) -> str:
        """Move one effector's command input and return the result; the caller counts it."""
        if self._driver_command(group) is None:
            self._mode_stats["refused_no_hardware"] += 1
            return "no_hardware"
        controller = self._attitude_controller if group == "wheels" else self._hold_controller
        if wanted == self._authority[group]:
            self._mode_stats["refused_same"] += 1
            return "same"
        if controller is None:
            self._mode_stats["refused_no_controller"] += 1
            return "no_controller"
        # Without a known onboard output message the handover cannot be wired either way.
        if group not in self._controller_source:
            self._mode_stats["refused_unsupported"] += 1
            return "unsupported"
        if (
            wanted == AUTHORITY_ONBOARD
            and group == "nozzles"
            and (self._hold_band_m is None or offset_m is None or offset_m > self._hold_band_m)
        ):
            self._mode_stats["refused_out_of_band"] += 1
            return "out_of_band"
        if wanted == AUTHORITY_GROUND:
            self._zero_driver_command(group)
        self._repoint(group, to_controller=wanted == AUTHORITY_ONBOARD)
        self._authority[group] = wanted
        self._mode_stats["handovers"] += 1
        if group == "nozzles":
            self._offset_at_grant = offset_m
        return "granted"

    def apply_mode_command(self, cmd: ControlModeCommand, offset_m: float | None = None) -> str:
        """Apply a ground control-mode command; return the result string.

        Mode 1 is pointing (wheels), mode 2 station keeping (thrusters); owner 1 is onboard,
        owner 2 ground. Unknown numbers are counted, not raised. ``offset_m`` is the
        fleet-measured station-keeping error; without it a station-keeping handover is refused.
        """
        group = MODE_GROUPS.get(int(cmd.mode))
        wanted = MODE_OWNERS.get(int(cmd.owner))
        if group is None or wanted is None:
            self._mode_stats["refused_unknown_mode"] += 1
            return "unknown_mode"
        return self.request_authority(group, wanted, offset_m=offset_m)

    @property
    def has_control_modes(self) -> bool:
        """True when the ground can move at least one of this vehicle's effectors."""
        return bool(self._controller_source)

    @property
    def has_authority_table(self) -> bool:
        """True when this vehicle has an effector that handovers apply to, even if refused."""
        return bool(self._authority_table)

    @property
    def authority_table(self) -> dict[str, dict[str, int]]:
        """Per-effector command counts reported in the authority frame."""
        return {group: dict(entry) for group, entry in self._authority_table.items()}

    def authority_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``AuthorityState``: owner and command counts per effector.

        An effector the vehicle lacks reports owner 0 and zero counts.
        """
        assert self._authority_table, "authority_state_bytes without a mounted effector"

        def books(group: str) -> dict[str, int]:
            return self._authority_table.get(
                group, dict.fromkeys(("asks", "honoured", "refused"), 0)
            )

        wheels, nozzles = books("wheels"), books("nozzles")
        stats = self._mode_stats
        return encode_container(
            "BSK_LINK/AuthorityState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "WheelsOwner": AUTHORITY_OWNER_NUMBERS.get(self._authority.get("wheels", ""), 0),
                "NozzlesOwner": AUTHORITY_OWNER_NUMBERS.get(self._authority.get("nozzles", ""), 0),
                "WheelsAsks": wheels["asks"],
                "WheelsHonoured": wheels["honoured"],
                "WheelsRefused": wheels["refused"],
                "NozzlesAsks": nozzles["asks"],
                "NozzlesHonoured": nozzles["honoured"],
                "NozzlesRefused": nozzles["refused"],
                "RefusedNoEffector": stats["refused_no_hardware"] + stats["refused_unknown_mode"],
            },
        )

    @property
    def authority(self) -> dict[str, str]:
        """Current owner of each effector."""
        return dict(self._authority)

    @property
    def mode_stats(self) -> dict[str, int | float | None]:
        """Handovers and refusals by cause, plus the error at the last station-keeping handover."""
        return {**self._mode_stats, "offset_m_at_grant": self._offset_at_grant}

    @property
    def torque_stats(self) -> dict[str, int]:
        """Torque commands applied, and those ignored while an onboard algorithm owns the wheels."""
        return dict(self._torque_stats)

    @property
    def burn_stats(self) -> dict[str, float]:
        """Burn counts, refusals included."""
        return dict(self._burn_stats)

    def truth(self) -> Truth:
        """Return the simulation's truth state, which never reaches the sensor feed."""
        if self._plumes is not None:
            # One plume write per tick: the recorder keeps one write per timestamp.
            self._plumes.pump(self.sim_time_s)
        payload = self._state_sub()
        stats = self._burn_stats
        fuel = self._fuel_stats
        if self._fuel_out is not None:
            remaining = self._fuel_remaining()
            fuel_remaining: float = remaining
            fuel_spent: float = max(self._fuel_load0_kg - remaining, 0.0)
        else:
            # No tank: masses are NaN; the starved/throttled counts are zero.
            fuel_remaining = float("nan")
            fuel_spent = float("nan")
        return Truth(
            sim_time_s=self.sim_time_s,
            r_bn_n=tuple(np.asarray(payload.r_BN_N, dtype=float).reshape(-1).tolist()),
            v_bn_n=tuple(np.asarray(payload.v_BN_N, dtype=float).reshape(-1).tolist()),
            sigma_bn=tuple(np.asarray(payload.sigma_BN, dtype=float).reshape(-1).tolist()),
            omega_bn_b=tuple(np.asarray(payload.omega_BN_B, dtype=float).reshape(-1).tolist()),
            burn_impulse_applied_ns=stats["impulse_applied_ns"],
            burn_ticks_applied=float(stats["applied"]),
            burn_ticks_saturated=float(stats["saturated"]),
            burn_id=float(stats["last_burn_id"]),
            fuel_remaining_kg=fuel_remaining,
            fuel_spent_kg=fuel_spent,
            fuel_ticks_starved=float(fuel["starved"]),
            fuel_ticks_throttled=float(fuel["throttled"]),
        )

    def gyro(self) -> np.ndarray:
        """Return the measured body rate.

        From the declared IMU if any; otherwise truth + fixed bias + white noise, with the
        same seed and draw order as ``DetumbleScenario``.
        """
        if self._imu_sub is not None:
            return np.asarray(self._imu_sub().AngVelPlatform, dtype=float).reshape(-1)
        truth = np.asarray(self.truth().omega_bn_b, dtype=float)
        return truth + self._bias + self._rng.normal(0.0, self._noise_sigma, 3)

    @property
    def wheel_speeds(self) -> np.ndarray | None:
        """Wheel speeds [rad/s], trimmed to the installed wheels, or None without wheels."""
        if self._wheel_sub is None:
            return None
        speeds = np.asarray(self._wheel_sub().wheelSpeeds, dtype=float).reshape(-1)
        return speeds[: self._num_wheels]

    def onboard_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``OnboardState``: wheel speeds, star-tracker quaternion, CSS cosines, field.

        Missing sensors leave their fields zero.
        """
        wheels = [0.0] * 3
        speeds = self.wheel_speeds
        if speeds is not None:
            wheels[: len(speeds)] = [float(v) for v in speeds]
        quat = [0.0] * 4
        if self._st_sub is not None:
            q = np.asarray(self._st_sub().qInrtl2Case, dtype=float).reshape(-1)
            quat[: len(q)] = [float(v) for v in q]
        css = [0.0] * 4
        for index, sub in enumerate(self._css_subs):
            css[index] = float(sub().OutputData)
        mag = [0.0] * 3
        if self._mag_sub is not None:
            field = np.asarray(self._mag_sub().tam_S, dtype=float).reshape(-1)
            mag[: len(field)] = [float(v) for v in field]
        return encode_container(
            "BSK_LINK/OnboardState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "WheelSpeeds": (wheels[0], wheels[1], wheels[2]),
                "StQuatBn": (quat[0], quat[1], quat[2], quat[3]),
                "CssCos": (css[0], css[1], css[2], css[3]),
                "MagB": (mag[0], mag[1], mag[2]),
            },
        )

    def rate_norm(self) -> float:
        """Current *true* rate norm [rad/s] from the dynamics, not the gyro."""
        return float(np.linalg.norm(np.asarray(self.truth().omega_bn_b, dtype=float)))

    def nav_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``NavState`` from the GPS receiver's output message."""
        assert self._gps_sub is not None, "nav_state_bytes without a installed receiver"
        msg = self._gps_sub()
        r_raw = np.asarray(msg.r_BN_N, dtype=float).ravel()
        v_raw = np.asarray(msg.v_BN_N, dtype=float).ravel()
        r_fix = (float(r_raw[0]), float(r_raw[1]), float(r_raw[2]))
        v_fix = (float(v_raw[0]), float(v_raw[1]), float(v_raw[2]))
        return encode_container(
            "BSK_LINK/NavState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "RBnN": r_fix,
                "VBnN": v_fix,
            },
        )

    def declared_equipment(self, override: dict[str, bool] | None = None) -> int:
        """Return this vehicle's installed-equipment bitmask.

        A row is set when the scenario declares any bskforge type it covers; contact is set
        by a ground-station reference. ``override`` forces rows on or off for acceptance tests.
        """
        return declared_mask(
            self.installed_types,
            override,
            EQUIPMENT_ROWS,
            claims=("contact",) if self.has_sim_contact else (),
        )

    def equipment_manifest_bytes(
        self,
        sim_time_s: float,
        frame: int,
        override: dict[str, bool] | None = None,
        digest: str | None = None,
        declare_ids: Mapping[str, Iterable[int]] | None = None,
    ) -> bytes:
        """Pack ``BSK_LINK/EquipmentManifest``: equipment bits, instance ids, and registry digest.

        ``override`` and ``declare_ids`` change only the bits and ids; the digest changes
        only when ``digest`` is given.
        """
        return bytes(
            encode_equipment_manifest(
                sim_time_s,
                frame,
                self.declared_equipment(override),
                digest or EQUIPMENT_HASH,
                declared_id_masks(self._instance_ids, declare_ids, EQUIPMENT_ROWS),
                declared_types=declared_types_mask(self.installed_types, EQUIPMENT_ROWS),
            )
        )

    def attitude_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``AttitudeState`` from the star tracker's quaternion (scalar first)."""
        assert self._st_sub is not None, "attitude_state_bytes without a installed star tracker"
        q_raw = np.asarray(self._st_sub().qInrtl2Case, dtype=float).ravel()
        quat = (float(q_raw[0]), float(q_raw[1]), float(q_raw[2]), float(q_raw[3]))
        return encode_container(
            "BSK_LINK/AttitudeState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "StqBn": quat,
            },
        )


class ForgeScenario:
    """A single bskforge-built spacecraft driven by the lockstep loop.

    Same interface as ``DetumbleScenario``, so ``SIM_MODULE`` can select either.
    """

    def __init__(
        self,
        scenario_path: str | Path = DEFAULT_SCENARIO,
        control_period_s: float | None = None,
        clock_offset_s: float = 0.0,
        seed: int = 20261120,
        gyro_noise_sigma_rads: float = GYRO_NOISE_SIGMA_RADS,
        gyro_bias_rads: np.ndarray = GYRO_BIAS_RADS,
        kp_rads: np.ndarray = KP_RADS,
        lockstep: bool = False,
        ack_timeout_s: float = ACK_TIMEOUT_S,
        ack_retry_s: float = 0.5,
        pace: float = 0.0,
        equipment_override: dict[str, bool] | None = None,
        equipment_digest: str | None = None,
        equipment_declare_ids: dict[str, set[int]] | None = None,
        viz_record: str | Path | None = None,
    ) -> None:
        """Load the TOML, build and initialize the simulation.

        Raises:
            FleetPolicyError: the TOML violates the fleet load policy.
            ForgeError: more than one spacecraft (use ``ForgeFleet``), a disallowed FSW
                section, or a ``--control-period`` that disagrees with ``[simulation.dt] fsw``.
        """
        config = load_fleet(scenario_path)
        if len(config.spacecraft) != 1:
            raise ForgeError(
                f"orrery sims carry exactly one spacecraft, "
                f"got {len(config.spacecraft)}; command a fleet with ForgeFleet"
            )
        sc_cfg = config.spacecraft[0]
        _reject_fsw(sc_cfg, scenario_path)
        control_period_s = _resolve_control_period(config, control_period_s, scenario_path)
        # Recording must be configured before the build reads the config.
        self.viz_recording: Path | None = (
            apply_recording(config, viz_record) if viz_record is not None else None
        )

        built = ScenarioRunner(config).build()
        ctx = built.context
        self.name = sc_cfg.name
        self.clock_offset_s = float(clock_offset_s)
        if self.clock_offset_s:
            print(
                f"clock origin: timecodes read from +{self.clock_offset_s:.0f} s - "
                "labels only; the world integrates from 0 and every dt is unchanged"
            )
        self.sim = ctx.sim
        self.body = ForgeBody(
            ctx,
            sc_cfg,
            seed=seed,
            gyro_noise_sigma_rads=gyro_noise_sigma_rads,
            gyro_bias_rads=gyro_bias_rads,
            control_period_s=control_period_s,
        )
        self.bundle = self.body.bundle

        # Build the loop before InitializeSimulation: no simulation step may run before
        # its first tick, or digests change and vizInterface divides by an unset renderRate.
        driver = LockstepDriver(
            ctx.sim,
            time_origin_s=self.clock_offset_s,
            control_period_s=control_period_s,
            gyro=self.body.gyro,
            apply_torque=self.body.write_torque,
            truth_provider=lambda: truth_bytes(self.body.truth()),
            kp=np.asarray(kp_rads, dtype=float),
            lockstep=lockstep,
            ack_timeout_s=ack_timeout_s,
            ack_retry_s=ack_retry_s,
            pace=pace,
            observers=sim_observers(self.body, lambda: (driver.sim_time_s, driver.frame)),
            truth_contact_provider=(
                lambda: self.body.contact_state_bytes(driver.sim_time_s, driver.frame)
            )
            if self.body.has_sim_contact
            else None,
            cam_sink=self.body.apply_cam_config if self.body.has_sim_cam else None,
            burn_sink=self.body.apply_burn if self.body.has_thrusters else None,
            mode_sink=self.body.apply_mode_command if self.body.has_control_modes else None,
            equipment_provider=equipment_provider(
                self.body,
                lambda: (driver.sim_time_s, driver.frame),
                equipment_override,
                equipment_digest,
                equipment_declare_ids,
            ),
        )
        self._driver = driver

        ctx.sim.InitializeSimulation()

    # ---- lockstep interface, shared with DetumbleScenario ----

    def attach_link(self, sockets: dict) -> None:
        """Publish every link frame (SENSOR/CMD/TRUTH) on the given bound sockets."""
        self._driver.attach_link(sockets)
        if self.body.store_active:
            # Images go out on the sensor PUB, which drops rather than blocks.
            self.body.attach_store_emitter(
                lambda payload: sockets["sensor"].send_multipart([ForgeBody.IMG_TOPIC, payload])
            )

    def flush_link(self) -> None:
        """Discard stale queue contents from a previous run before the first tick."""
        self._driver.flush_link()

    def close(self) -> None:
        """Release the link sockets (the ZMQ context is process-wide)."""
        self._driver.close()

    def control_tick(self) -> np.ndarray:
        """Run one measure -> publish -> barrier -> torque step."""
        return self._driver.control_tick()

    def run_to(self, sim_time_s: float) -> None:
        """Advance the dynamics to ``sim_time_s``, one control tick per period."""
        self._driver.run_to(sim_time_s)

    @property
    def driver(self) -> LockstepDriver:
        """The underlying lockstep driver."""
        return self._driver

    @property
    def frame(self) -> int:
        """Frame number of the most recent tick."""
        return self._driver.frame

    @property
    def sim_time_s(self) -> float:
        """Current simulation time in seconds."""
        return self._driver.sim_time_s

    @property
    def rate_history(self) -> list[tuple[float, float]]:
        """(sim_time_s, |omega_measured|) per tick, used for determinism digests."""
        return self._driver.rate_history

    @property
    def torque_history(self) -> list[tuple[float, np.ndarray]]:
        """(sim_time_s, applied torque) per tick."""
        return self._driver.torque_history

    @property
    def external_torque_history(self) -> list[tuple[float, np.ndarray | None]]:
        """(sim_time_s, fcs torque or None) per lockstep tick."""
        return self._driver.external_torque_history

    @property
    def stale_torques(self) -> int:
        """Count of torque replies for frames already passed."""
        return self._driver.stale_torques

    @property
    def sensor_retransmits(self) -> int:
        """Count of sensor frames re-sent while waiting for an ack."""
        return self._driver.sensor_retransmits

    @property
    def foreign_frames(self) -> int:
        """Count of replies for frames not yet sent."""
        return self._driver.foreign_frames

    @property
    def bad_frames(self) -> int:
        """Count of undecodable or malformed multipart frames."""
        return self._driver.bad_frames

    # ---- simulation side, delegated to ForgeBody ----

    def _write_torque(self, torque: np.ndarray) -> None:
        """Write this tick's torque command."""
        self.body.write_torque(torque)

    def truth(self) -> Truth:
        """Return the truth state."""
        return self.body.truth()

    def gyro(self) -> np.ndarray:
        """Return the measured body rate."""
        return self.body.gyro()

    @property
    def wheel_speeds(self) -> np.ndarray | None:
        """Wheel speeds [rad/s], or None without wheels."""
        return self.body.wheel_speeds

    def _onboard_state_bytes(self) -> bytes:
        """Pack one OnboardState frame for the current tick."""
        return self.body.onboard_state_bytes(self._driver.sim_time_s, self._driver.frame)

    def rate_norm(self) -> float:
        """Current *true* rate norm [rad/s] from the dynamics, not the gyro."""
        return self.body.rate_norm()


class ForgeFleet:
    """N spacecraft in one bskforge simulation, each with its own FSW link, on one clock.

    Each ``[[spacecraft]]`` block becomes a :class:`ForgeBody` with its own channel and
    sockets (ports from ``sim.fleet.ports`` by block index). A vehicle whose FSW stops
    acking raises ``LockStalled`` naming it.
    """

    def __init__(
        self,
        scenario_path: str | Path,
        control_period_s: float | None = None,
        clock_offset_s: float = 0.0,
        seed: int = 20261120,
        gyro_noise_sigma_rads: float = GYRO_NOISE_SIGMA_RADS,
        gyro_bias_rads: np.ndarray = GYRO_BIAS_RADS,
        kp_rads: np.ndarray = KP_RADS,
        lockstep: bool = False,
        ack_timeout_s: float = ACK_TIMEOUT_S,
        ack_retry_s: float = 0.5,
        pace: float = 0.0,
        port_base: int = 0,
        equipment_override: dict[str, bool] | None = None,
        equipment_digest: str | None = None,
        equipment_declare_ids: dict[str, set[int]] | None = None,
        viz_record: str | Path | None = None,
        pointing: tuple[str, str, float] | None = None,
    ) -> None:
        """Load the multi-vehicle TOML, build every body, initialize once.

        Raises:
            FleetPolicyError: the TOML violates the fleet load policy.
            ForgeError: an empty fleet, a disallowed FSW section, a ``--control-period``
                that disagrees with ``[simulation.dt] fsw``, or vehicle order differing
                between the raw TOML and the validated config.
        """
        config = load_fleet(scenario_path)
        if not config.spacecraft:
            raise ForgeError(f"{scenario_path}: a fleet needs at least one spacecraft")
        for sc_cfg in config.spacecraft:
            _reject_fsw(sc_cfg, scenario_path)
        control_period_s = _resolve_control_period(config, control_period_s, scenario_path)
        # Recording must be configured before the build reads the config.
        self.viz_recording: Path | None = (
            apply_recording(config, viz_record) if viz_record is not None else None
        )

        built = ScenarioRunner(config).build()
        ctx = built.context
        self.scenario_path = str(scenario_path)
        self.clock_offset_s = float(clock_offset_s)
        if self.clock_offset_s:
            print(
                f"clock origin: timecodes read from +{self.clock_offset_s:.0f} s - "
                "labels only; the world integrates from 0 and every dt is unchanged"
            )
        self.vehicles = scenario_vehicles(scenario_path, port_base=port_base)
        if [v.name for v in self.vehicles] != [sc.name for sc in config.spacecraft]:
            raise ForgeError(
                "derived vehicle order disagrees with the built config - "
                "the raw TOML and the validator must agree on block order"
            )
        self.bodies = [
            ForgeBody(
                ctx,
                sc_cfg,
                seed=seed + index,
                gyro_noise_sigma_rads=gyro_noise_sigma_rads,
                gyro_bias_rads=gyro_bias_rads,
                control_period_s=control_period_s,
            )
            for index, sc_cfg in enumerate(config.spacecraft)
        ]

        # Optional pointing controller for rendezvous: from ``engage_s`` (sim.rendezvous_ats) the
        # chaser's torque is replaced by target pointing.
        by_name = {body.name: body for body in self.bodies}
        if pointing is not None:
            chaser, target, engage_s = pointing
            if chaser not in by_name or target not in by_name:
                missing = sorted({chaser, target} - set(by_name))
                raise ForgeError(
                    f"--pointing names vehicles this fleet does not carry: {missing} "
                    f"(this world has {sorted(by_name)})"
                )
            if engage_s < 0.0:
                raise ForgeError(f"--pointing engage second is negative: {engage_s}")

        def _torque_sink_for(body: ForgeBody) -> Callable[[np.ndarray], None]:
            if pointing is None or body.name != pointing[0]:
                return body.write_torque
            return pointing_wrap(body.write_torque, body, by_name[pointing[1]], pointing[2])

        # Build the loop before InitializeSimulation (see ForgeScenario).
        driver = LockstepDriver(
            ctx.sim,
            time_origin_s=self.clock_offset_s,
            control_period_s=control_period_s,
            channels=[
                LockstepChannel(
                    name=body.name,
                    gyro=body.gyro,
                    apply_torque=_torque_sink_for(body),
                    truth_provider=(lambda b=body: truth_bytes(b.truth())),
                    kp=np.asarray(kp_rads, dtype=float),
                    observers=sim_observers(body, lambda: (driver.sim_time_s, driver.frame)),
                    truth_contact_provider=(
                        lambda b=body: b.contact_state_bytes(driver.sim_time_s, driver.frame)
                    )
                    if body.has_sim_contact
                    else None,
                    cam_sink=body.apply_cam_config if body.has_sim_cam else None,
                    burn_sink=body.apply_burn if body.has_thrusters else None,
                    mode_sink=self._mode_sink_for(body) if body.has_control_modes else None,
                    equipment_provider=equipment_provider(
                        body,
                        lambda: (driver.sim_time_s, driver.frame),
                        equipment_override,
                        equipment_digest,
                        equipment_declare_ids,
                    ),
                )
                for body in self.bodies
            ],
            lockstep=lockstep,
            ack_timeout_s=ack_timeout_s,
            ack_retry_s=ack_retry_s,
            pace=pace,
        )
        self._driver = driver

        ctx.sim.InitializeSimulation()

    # ---- lockstep interface -------------------------------------------------

    def attach_links(self, socket_sets: list[dict]) -> None:
        """Attach one socket set per vehicle, in vehicle order."""
        if len(socket_sets) != len(self.bodies):
            raise ForgeError(
                f"fleet has {len(self.bodies)} vehicles, got {len(socket_sets)} socket sets"
            )
        for index, sockets in enumerate(socket_sets):
            self._driver.attach_channel(index, sockets)
            body = self.bodies[index]
            if body.store_active:
                body.attach_store_emitter(
                    lambda payload, sock=sockets["sensor"]: sock.send_multipart(
                        [ForgeBody.IMG_TOPIC, payload]
                    )
                )

    def flush_link(self) -> None:
        """Discard stale queue contents (every channel) before the first tick."""
        self._driver.flush_link()

    def close(self) -> None:
        """Release every channel's link sockets."""
        self._driver.close()

    def run_to(self, sim_time_s: float) -> None:
        """Advance the shared simulation, one lockstep tick per control period."""
        self._driver.run_to(sim_time_s)

    def _hold_error_m(self, body: ForgeBody) -> float | None:
        """Station-keeping error of ``body`` in its target's Hill frame, or None if unmeasurable.

        None (no station-keeping algorithm, or target not in the fleet) refuses a handover.
        """
        fsw_cfg = body.bundle.config.fsw
        if fsw_cfg is None or fsw_cfg.translation is None:
            return None
        named = fsw_cfg.translation.target
        other = next((b for b in self.bodies if b.name == named), None)
        if other is None:
            return None
        return _hill_error_m(other.truth(), body.truth(), fsw_cfg.translation.hold_H)

    def _mode_sink_for(self, body: ForgeBody) -> Callable[[ControlModeCommand], str]:
        """Return the control-mode command handler for one vehicle, measuring its error on call."""

        def outlet(cmd: ControlModeCommand) -> str:
            return body.apply_mode_command(
                cmd,
                offset_m=self._hold_error_m(body)
                if MODE_GROUPS.get(int(cmd.mode)) == "nozzles"
                else None,
            )

        return outlet

    def request_authority(self, vehicle: str, group: str, wanted: str) -> str:
        """Hand one of a vehicle's effectors to its onboard algorithm or the ground, by name."""
        body = next((b for b in self.bodies if b.name == vehicle), None)
        if body is None:
            raise ForgeError(f"fleet has no vehicle {vehicle!r}")
        offset_m = self._hold_error_m(body) if group == "nozzles" else None
        return body.request_authority(group, wanted, offset_m=offset_m)

    @property
    def driver(self) -> LockstepDriver:
        """The underlying lockstep driver."""
        return self._driver

    @property
    def frame(self) -> int:
        """Frame number of the most recent tick, shared by every vehicle."""
        return self._driver.frame

    @property
    def sim_time_s(self) -> float:
        """Current simulation time in seconds."""
        return self._driver.sim_time_s

    @property
    def stale_torques(self) -> int:
        """Stale torque replies summed over vehicles."""
        return self._driver.stale_torques

    @property
    def sensor_retransmits(self) -> int:
        """Sensor re-sends summed over vehicles."""
        return self._driver.sensor_retransmits

    @property
    def foreign_frames(self) -> int:
        """Replies for unsent frames, summed over vehicles."""
        return self._driver.foreign_frames

    @property
    def bad_frames(self) -> int:
        """Malformed frames summed over vehicles."""
        return self._driver.bad_frames

    def rate_history(self, vehicle: str) -> list[tuple[float, float]]:
        """One vehicle's (sim_time_s, |omega|) per tick, used for its digest."""
        for ch in self._driver.channels:
            if ch.name == vehicle:
                return ch.rate_history
        raise KeyError(f"no vehicle {vehicle!r} in this fleet")

    def rate_norms(self) -> dict[str, float]:
        """True |omega| per vehicle right now."""
        return {body.name: body.rate_norm() for body in self.bodies}

    def wheel_speeds(self, vehicle: str) -> np.ndarray | None:
        """One vehicle's wheel speeds, or None if it has no wheels."""
        for body in self.bodies:
            if body.name == vehicle:
                return body.wheel_speeds
        raise KeyError(f"no vehicle {vehicle!r} in this fleet")


def main(argv: list[str] | None = None) -> int:
    """Run the bskforge-built scenario(s) and report whether they damped out."""
    ap = argparse.ArgumentParser(prog="forge_scenario", description=__doc__.splitlines()[0])
    ap.add_argument("--scenario", default=str(DEFAULT_SCENARIO), help="bskforge TOML path")
    ap.add_argument(
        "--duration",
        type=float,
        default=120.0,
        help="sim seconds to run; inf = perpetual (stop with Ctrl-C/SIGTERM at a boundary)",
    )
    ap.add_argument(
        "--control-period",
        type=float,
        default=None,
        help="override; must match the scenario's [simulation.dt] fsw (default: the TOML)",
    )
    ap.add_argument(
        "--port-base",
        type=int,
        default=0,
        help="fleet only: shift every derived port slot (two scenario fleets "
        "on one box; block ORDER and names are untouched)",
    )
    ap.add_argument(
        "--zmq",
        action="store_true",
        help="lockstep link: publish EDS frames, own the torque to fcs, check on step acks",
    )
    ap.add_argument(
        "--pace",
        nargs="?",
        type=float,
        const=1.0,
        default=0.0,
        metavar="RATE",
        help=(
            "align sim seconds to wall seconds (human watch mode; the check stays in force). "
            "An optional RATE runs the world at that many sim seconds per wall second: bare "
            "--pace means 1x, --pace 4 means four. Only sleeping is available, so a RATE above "
            "the sustained round-trip ceiling runs flat-out and says so in the pace line."
        ),
    )
    ap.add_argument("--ack-timeout", type=float, default=ACK_TIMEOUT_S, help="check timeout [s]")
    ap.add_argument(
        "--equipment-declare",
        action="append",
        default=[],
        metavar="PART",
        help="claim a part this vehicle does NOT declare (acceptance injection)",
    )
    ap.add_argument(
        "--equipment-hide",
        action="append",
        default=[],
        metavar="PART",
        help="conceal a part this vehicle DOES declare (acceptance injection)",
    )
    ap.add_argument(
        "--equipment-declare-id",
        action="append",
        default=[],
        metavar="ROW=ID",
        help="claim an instance id the vehicle does not carry (acceptance injection)",
    )
    ap.add_argument(
        "--equipment-digest",
        metavar="HEX8",
        help="claim this registry digest instead of the world's own (stale-firmware injection)",
    )
    add_link_args(ap)
    ap.add_argument(
        "--pointing",
        type=str,
        default=None,
        metavar="CHASER:TARGET[:ENGAGE_S]",
        help="fleet worlds only: steer CHASER's -Z boresight onto TARGET from ENGAGE_S "
        "onward (sim/pointing.py; the ground plan's pointing_engage_s is the single source)",
    )
    ap.add_argument(
        "--viz-record",
        type=Path,
        default=None,
        metavar="PATH",
        help="record the world's scene stream to PATH (.bin + .manifest.json sidecar);"
        " a recording world NEEDS the renderer on the socket - boot it first",
    )
    ap.add_argument(
        "--clock-offset",
        type=float,
        default=0.0,
        help="start the timecodes at this origin (labels only; physics integrates "
        "from 0). Fire monitor: ~2.59e6 makes a 30-day ATS tag ordinary",
    )
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    try:
        args.equipment_override, args.equipment_id_inject, args.equipment_digest = (
            resolve_equipment_knobs(
                args.equipment_declare,
                args.equipment_hide,
                args.equipment_digest,
                args.equipment_declare_id,
            )
        )
    except ValueError as exc:
        ap.error(str(exc))
    if args.viz_record is not None:
        # Printed before init, which blocks until the renderer connects.
        print(
            f"recording ordered: {args.viz_record} - the renderer on the viz socket"
            " is this mode's peer; boot it first (scripts/renderer.sh stage <scenario>,"
            " or scripts/fleet.sh up, which stages it)",
            flush=True,
        )

    # The store staging directory is reset by the FSW container at boot
    # (scripts/store_stage.sh), not here: resetting after boot erases its inventory.
    names = scenario_spacecraft(args.scenario)
    if args.pointing is not None:
        try:
            args.pointing_spec = _parse_pointing(args.pointing)
        except ValueError as exc:
            ap.error(str(exc))
        if len(names) == 1:
            ap.error("--pointing is a fleet option; a single vehicle has nothing to stare at")
    else:
        args.pointing_spec = None
    if len(names) > 1:
        return _main_fleet(args, names)
    if args.port_base:
        ap.error("--port-base is a fleet option; a single vehicle uses --instance")
    return _main_single(args)


def _parse_pointing(spec: str) -> tuple[str, str, float]:
    """Parse ``CHASER:TARGET[:ENGAGE_S]``; ENGAGE_S defaults to 0.0 (from the start)."""
    parts = spec.split(":")
    if len(parts) not in (2, 3) or not all(parts[:2]):
        raise ValueError(f"--pointing wants CHASER:TARGET[:ENGAGE_S], got {spec!r}")
    try:
        engage = float(parts[2]) if len(parts) == 3 else 0.0
    except ValueError as exc:
        raise ValueError(f"--pointing engage second is not a number: {parts[2]!r}") from exc
    return parts[0], parts[1], engage


def _pace_line(world: Any) -> None:  # noqa: ANN401 - ForgeScenario or ForgeFleet, duck-typed
    """Print the lockstep driver's pace report, if any."""
    driver = getattr(world, "driver", None)
    report = driver.pace_report() if driver is not None else None
    if report:
        print(report, flush=True)


def _stamp_recording(world: Any, args: argparse.Namespace, completed: bool) -> None:  # noqa: ANN401 - ForgeScenario or ForgeFleet, duck-typed
    """Write the recording's manifest after close; a stalled run gets ``completed=false``."""
    recording = getattr(world, "viz_recording", None)
    if recording is None:
        return
    duration = float(args.duration)
    side = write_manifest(
        recording, args.scenario, duration if math.isfinite(duration) else None, completed
    )
    if not args.quiet:
        print(f"recording = {recording} (+ {side.name})", flush=True)


def _main_fleet(args: argparse.Namespace, names: list[str]) -> int:
    """Run a multi-vehicle scenario with ports derived per spacecraft block."""
    if args.instance != 0 or args.sensor_endpoint or args.cmd_endpoint or args.truth_endpoint:
        ap_err = argparse.ArgumentParser(prog="forge_scenario", add_help=False)
        ap_err.error(
            "--instance/--*-endpoint apply to single-vehicle scenarios only; "
            f"a fleet derives every block from the scenario ({', '.join(names)})"
        )
    vehicles = scenario_vehicles(args.scenario, port_base=args.port_base)

    fleet = ForgeFleet(
        args.scenario,
        control_period_s=args.control_period,
        clock_offset_s=args.clock_offset,
        equipment_override=args.equipment_override or None,
        equipment_digest=args.equipment_digest,
        equipment_declare_ids=args.equipment_id_inject or None,
        lockstep=args.zmq,
        ack_timeout_s=args.ack_timeout,
        pace=args.pace,
        port_base=args.port_base,
        viz_record=args.viz_record,
        pointing=args.pointing_spec,
    )
    if args.zmq:
        socket_sets = [
            bind_link(
                v.ports.sensor_endpoint,
                v.ports.link_cmd_endpoint,
                v.ports.truth_endpoint,
                v.ports.echo_endpoint,
            )
            for v in vehicles
        ]
        fleet.attach_links(socket_sets)
        fleet.flush_link()

    start_rates = fleet.rate_norms()
    if not args.quiet:
        mode = "lockstep fleet" if args.zmq else "standalone fleet"
        print(f"scenario = {args.scenario}, world = {len(vehicles)} vehicles, {mode}")
        for v in vehicles:
            print(
                f"vehicle {v.name}: instance {v.instance} downlink :{v.ports.downlink}/"
                f":{v.ports.uplink} sensor={v.ports.sensor} link_cmd={v.ports.link_cmd} "
                f"truth={v.ports.truth} echo={v.ports.echo} target={v.cosmos_target}"
            )
        print(
            "initial |omega| = "
            + ", ".join(f"{n}={r:.6f}" for n, r in start_rates.items())
            + f", running {args.duration:.0f} s"
        )

    announce_equipment_injections(args, args.quiet)
    install_stop_handlers(fleet.driver)
    try:
        # run_to takes labeled time, so add the clock offset to the elapsed duration.
        fleet.run_to(args.clock_offset + args.duration)
    except LockStalled as exc:
        print(f"LOCKSTEP STALL: {exc}", flush=True)
        fleet.close()
        _stamp_recording(fleet, args, completed=False)
        return 2
    if fleet.driver.stop_requested and not args.quiet:
        print(f"perpetual: stopped on request at sim time {fleet.sim_time_s:.0f} s", flush=True)

    final_rates = fleet.rate_norms()
    fleet.close()
    _stamp_recording(fleet, args, completed=True)
    if not args.quiet:
        for name, start in start_rates.items():
            final = final_rates[name]
            ratio = final / start if start else 0.0
            print(f"final   |omega| {name} = {final:.6f} rad/s ({ratio:.3%} of initial)")
    for name in start_rates:
        print(f"{name} trajectory sha256 {trajectory_sha256(fleet.rate_history(name))}")
    # Debug aid: a `.rate-dump` file at the repo root prints the series each digest
    # hashes, so two runs can be diffed.
    if (Path(__file__).resolve().parent.parent / ".rate-dump").exists():
        for name in start_rates:
            for tick_time, rate in fleet.rate_history(name):
                print(f"RATESERIES {name} {tick_time:.6f} {rate!r}")
    _pace_line(fleet)
    if args.zmq:
        print(
            f"link: stale={fleet.stale_torques} foreign={fleet.foreign_frames} "
            f"bad={fleet.bad_frames} retransmits={fleet.sensor_retransmits} "
            "(stale/foreign/bad must be 0 in a healthy lockstep run)"
        )
    print("FLEET RUN OK", flush=True)
    return 0


def _main_single(args: argparse.Namespace) -> int:
    """Run a single-vehicle scenario."""
    block = resolve_endpoints(args)

    scenario = ForgeScenario(
        args.scenario,
        control_period_s=args.control_period,
        clock_offset_s=args.clock_offset,
        equipment_override=args.equipment_override or None,
        equipment_digest=args.equipment_digest,
        equipment_declare_ids=args.equipment_id_inject or None,
        lockstep=args.zmq,
        ack_timeout_s=args.ack_timeout,
        pace=args.pace,
        viz_record=args.viz_record,
    )
    if args.zmq:
        scenario.attach_link(
            bind_link(
                args.sensor_endpoint,
                args.cmd_endpoint,
                args.truth_endpoint,
                args.echo_endpoint,
            )
        )
        scenario.flush_link()

    start_rate = scenario.rate_norm()
    if not args.quiet:
        mode = "lockstep" if args.zmq else "standalone"
        print(f"sim = {args.scenario}, spacecraft = {scenario.name}, {mode}")
        print(
            f"ports: instance {args.instance} "
            f"sensor={block.sensor} cmd={block.link_cmd} truth={block.truth} echo={block.echo}"
        )
        print(f"initial |omega| = {start_rate:.6f} rad/s, running {args.duration:.0f} s")

    announce_equipment_injections(args, args.quiet)
    install_stop_handlers(scenario.driver)
    try:
        scenario.run_to(args.clock_offset + args.duration)
    except LockStalled as exc:
        print(f"LOCKSTEP STALL: {exc}", flush=True)
        scenario.close()
        _stamp_recording(scenario, args, completed=False)
        return 2
    if scenario.driver.stop_requested and not args.quiet:
        print(f"perpetual: stopped on request at sim time {scenario.sim_time_s:.0f} s", flush=True)

    final_rate = scenario.rate_norm()
    peak_torque = max(np.linalg.norm(t) for _, t in scenario.torque_history)
    scenario.close()
    _stamp_recording(scenario, args, completed=True)

    ratio = final_rate / start_rate if start_rate else 0.0
    if not args.quiet:
        print(f"final   |omega| = {final_rate:.6f} rad/s ({ratio:.3%} of initial)")
        print(f"ticks = {len(scenario.rate_history)}, peak torque = {peak_torque:.4f} N m")
        _pace_line(scenario)
        if scenario.wheel_speeds is not None:
            print(f"wheel speeds = {np.array2string(scenario.wheel_speeds, precision=1)} rad/s")
        if args.zmq:
            print(
                f"link: stale={scenario.stale_torques} foreign={scenario.foreign_frames} "
                f"bad={scenario.bad_frames} retransmits={scenario.sensor_retransmits} "
                "(stale/foreign/bad must be 0 in a healthy lockstep run)"
            )
    # Debug aid: see the `.rate-dump` note in _main_fleet.
    if (Path(__file__).resolve().parent.parent / ".rate-dump").exists():
        for tick_time, rate in scenario.rate_history:
            print(f"RATESERIES {scenario.name} {tick_time:.6f} {rate!r}")
    # Parsed by the parity and determinism checks; matches DetumbleScenario's output.
    print(f"trajectory sha256 {trajectory_sha256(scenario.rate_history)}")
    print("DETUMBLE OK" if ratio < CONVERGENCE_RATIO else "DETUMBLE FAILED", flush=True)
    return 0 if ratio < CONVERGENCE_RATIO else 1


if __name__ == "__main__":
    raise SystemExit(main())
