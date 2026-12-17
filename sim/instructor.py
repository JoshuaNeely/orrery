"""The world's instructor commands: faults, clears, link modes, notes, uplinks and pointing.

Registered on the run-control channel (``sim/run_control.py``), so each applies at a tick
boundary and is logged with its tick, whether the instructor sent it or the scenario's
``[[events]]`` timeline did. Hardware faults change the world; an ``app_kill`` deletes a
cFS app through the vehicle's simulation link; a processor ``reset`` is logged here and
carried out by control, which owns the flight computers.
"""

from __future__ import annotations

import dataclasses
import math
import re
import socket
import struct
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import numpy as np

from sim.faults import (
    Catalogue,
    check_clear,
    check_fault,
    check_link,
    check_note,
    check_pointing,
    check_resync,
    check_uplink,
)
from sim.forge_scenario.common import ForgeError
from sim.pointing_modes import PointingError, by_name, set_pointing_payload
from sim.run_control import Refused, RunControl
from sim.scenario_events import ScenarioEvent, Timeline, check

if TYPE_CHECKING:
    from codegen.eds_model import Packet
    from sim.forge_scenario.body import ForgeBody
    from sim.lockstep import LockstepDriver

#: World-to-flight-software topic that deletes one cFS app (bsk_link).
TOPIC_SIM_FAULT = b"SIM_FAULT"
#: ``SIM_FAULT`` payload: the app name, NUL-padded to cFE's API name length.
SIM_FAULT_NAME_BYTES = 20
#: Wall time the world waits after a scripted uplink, so the command lands before the next tick.
UPLINK_SETTLE_S = 1.0
#: Simulated seconds between status lines for a spacecraft with active faults.
WATCH_S = 10.0


class GroundSession:
    """A scripted ground client on one spacecraft's uplink port; the station numbers its frames."""

    def __init__(self, host: str, port: int) -> None:
        """Dial nothing until the first command."""
        self.host = host
        self.port = port
        self.sock: socket.socket | None = None
        self.sent = 0

    def send(self, packet: bytes) -> int:
        """Send one unnumbered command frame; return how many this session has sent."""
        if self.sock is None:
            self.sock = socket.create_connection((self.host, self.port), timeout=5)
        self.sock.sendall(packet)
        self.sent += 1
        return self.sent

    def close(self) -> None:
        """Hang up."""
        if self.sock is not None:
            self.sock.close()
            self.sock = None


def _command(msgid: int, fc: int, payload: bytes = b"") -> bytes:
    from sim.ground_probe import build_cmd

    return build_cmd(msgid, fc, payload)


def _packets() -> dict[str, Packet]:
    """Return every mission command and telemetry packet by name."""
    from codegen.eds2cosmos import build_eds
    from sim.ground_probe import CFS, MISSION_DEFS

    return {p.name: p for p in build_eds(CFS, MISSION_DEFS).packets()}


def dispatched(packet: Packet, fc: int) -> Packet:
    """The packet with the payload its function code dispatches, e.g. CF_CMD fc 3."""
    names = {code: name for name, code in packet.function_codes.items()}
    leaves = packet.subtype_payloads.get(names.get(fc, ""), [])
    return dataclasses.replace(packet, items=[*packet.items, *leaves]) if leaves else packet


def payload_bytes(packet: Packet, args: dict[str, Any]) -> bytes:
    """Pack a command's payload from named fields; a list fills an array, unnamed fields are 0.

    Raises:
        Refused: A name the payload lacks, a state name the field lacks, or a value that
            does not fit.
    """
    from codegen.eds_model import Leaf

    out = bytearray()
    used: set[str] = set()
    for item in packet.items:
        if ".Payload." not in item.name:
            continue
        field = item.name.split(".Payload.", 1)[1]
        base, index = field, None
        array = re.match(r"^(.*)_(\d+)$", field)
        if array is not None and field not in args:
            base, index = array.group(1), int(array.group(2))
        value: Any = 0
        if field in args:
            value, used = args[field], used | {field}
        elif index is not None and isinstance(args.get(base), list):
            values = args[base]
            used |= {base}
            value = values[index] if index < len(values) else 0
        width = item.bits // 8
        if not isinstance(item, Leaf):
            out += bytes(width)
            continue
        if item.cbase == "string":
            text = value.encode() if isinstance(value, str) else b""
            if len(text) >= width:
                raise Refused(f"{packet.name} {field} holds {width - 1} characters, not {value!r}")
            out += text.ljust(width, b"\0")
            continue
        if isinstance(value, str):
            states = {name: number for number, name in item.states.items()}
            if value not in states:
                raise Refused(
                    f"{packet.name} {field} has no state {value!r}; states: {sorted(states)}"
                )
            value = states[value]
        order = ">" if item.big_endian else "<"
        try:
            if item.cbase == "float":
                out += struct.pack(order + {4: "f", 8: "d"}[width], float(value))
            else:
                out += int(value).to_bytes(
                    width, "big" if item.big_endian else "little", signed=item.cbase == "int"
                )
        except (OverflowError, ValueError, KeyError) as exc:
            raise Refused(f"{packet.name} {field} = {value!r} does not fit: {exc}") from exc
    unknown = sorted(set(args) - used)
    if unknown:
        fields = [i.name.split(".Payload.", 1)[1] for i in packet.items if ".Payload." in i.name]
        raise Refused(f"{packet.name} has no payload field {unknown[0]!r}; fields: {fields}")
    return bytes(out)


class Instructor:
    """Applies instructor commands to a world's spacecraft and runs its scenario timeline."""

    def __init__(
        self,
        bodies: list[ForgeBody],
        driver: LockstepDriver,
        events: list[ScenarioEvent],
        uplinks: dict[str, tuple[str, int]] | None = None,
    ) -> None:
        """Check ``events`` against ``bodies`` (channel order); refuse a scenario that misnames.

        ``uplinks`` maps a spacecraft to its ground uplink (host, port), for ``uplink``.
        """
        self.bodies = bodies
        self.driver = driver
        self.index = {body.name: i for i, body in enumerate(bodies)}
        self.found: Catalogue = {body.name: body.components for body in bodies}
        problems = check(events, self.found)
        for i, event in enumerate(events):
            if event.when is not None and event.when.vehicle in self.index:
                body = bodies[self.index[event.when.vehicle]]
                if self.measure(body.name, event.when.field) is None:
                    problems.append((i, f"{body.name} has no {event.when.field} to test"))
        if problems:
            raise ForgeError(
                "[[events]]: " + "; ".join(f"event {i + 1}: {message}" for i, message in problems)
            )
        self.timeline = Timeline(events)
        self.uplinks = uplinks or {}
        self.sessions: dict[str, GroundSession] = {}
        self._packets: dict[str, Packet] | None = None
        self._watch_next = 0.0

    def attach(self, control: RunControl) -> None:
        """Register the instructor commands and the timeline on ``control``."""
        handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "fault": self._fault,
            "clear": self._clear,
            "link": self._link,
            "resync": self._resync,
            "note": self._note,
            "uplink": self._uplink,
            "pointing": self._pointing,
        }
        for kind, handler in handlers.items():
            control.register(kind, handler)
        control.timeline = self.timeline
        control.measure = self.measure
        self.driver.tick_listeners.append(self._tick)

    def close(self) -> None:
        """Hang up every scripted ground session."""
        for session in self.sessions.values():
            session.close()

    # ---- conditions ------------------------------------------------------------------

    def measure(self, vehicle: str, field: str) -> float | None:
        """Return the quantity a timeline condition tests, or None when the vehicle lacks it."""
        body = self.bodies[self.index[vehicle]]
        if field == "rate_dps":
            return math.degrees(body.rate_norm())
        if field == "wheel_speed_rads":
            speeds = body.wheel_speeds
            return None if speeds is None else float(np.max(np.abs(speeds)))
        if field == "battery_fraction":
            return body.battery_fraction()
        if field == "fuel_kg":
            return body.fuel_remaining_kg()
        return None

    # ---- handlers --------------------------------------------------------------------

    def _fault(self, command: dict[str, Any]) -> dict[str, Any]:
        cmd = self._checked(check_fault, command)
        body = self.bodies[self.index[cmd["vehicle"]]]
        if cmd["component"] == "fsw":
            if cmd["fault"] == "reset":
                return {"route": "fsw"}
            self._kill_app(self.index[cmd["vehicle"]], cmd["app"])
            return {"route": "onboard"}
        result = body.inject_fault(cmd["component"], cmd["fault"], cmd.get("value"))
        return {k: v for k, v in result.items() if k not in ("vehicle", "component", "fault")}

    def _clear(self, command: dict[str, Any]) -> dict[str, Any]:
        cmd = self._checked(check_clear, command)
        body = self.bodies[self.index[cmd["vehicle"]]]
        result = body.clear_fault(cmd["component"], cmd.get("fault"))
        return {k: v for k, v in result.items() if k not in ("vehicle", "component")}

    def _link(self, command: dict[str, Any]) -> dict[str, Any]:
        cmd = self._checked(check_link, command)
        names = list(self.index) if cmd["vehicle"] == "all" else [cmd["vehicle"]]
        for name in names:
            self.driver.set_link_mode(self.index[name], cmd["mode"])
        return {"vehicles": names}

    def _resync(self, command: dict[str, Any]) -> dict[str, Any]:
        cmd = self._checked(check_resync, command)
        names = list(self.index) if cmd["vehicle"] == "all" else [cmd["vehicle"]]
        orders = {name: self.driver.request_resync(self.index[name]) for name in names}
        # The resync reaches the spacecraft before the next tick, as an uplink does.
        time.sleep(UPLINK_SETTLE_S)
        return {"vehicles": names, "resyncs": orders}

    def _note(self, command: dict[str, Any]) -> dict[str, Any]:
        self._checked(lambda c, _found: check_note(c), command)
        return {}

    def _uplink(self, command: dict[str, Any]) -> dict[str, Any]:
        cmd = self._checked(check_uplink, command)
        packet = self._packet(cmd["packet"])
        payload = payload_bytes(dispatched(packet, cmd["fc"]), cmd.get("args", {}))
        return self._send(cmd["vehicle"], packet.msgid, cmd["fc"], payload)

    def _pointing(self, command: dict[str, Any]) -> dict[str, Any]:
        cmd = self._checked(check_pointing, command)
        body = self.bodies[self.index[cmd["vehicle"]]]
        if not body.has_sim_guidance:
            raise Refused(f"{body.name} declares no [[spacecraft.fsw.modes]]")
        try:
            mode = by_name(body.pointing_catalogue, cmd["mode"])
            values = mode.pack(cmd.get("params", {}), [b.name for b in self.bodies])
        except PointingError as exc:
            raise Refused(f"{body.name}: {exc}") from exc
        packet = self._packet("FCS_SET_POINTING")
        sent = self._send(body.name, packet.msgid, 0, set_pointing_payload(mode.id, values))
        return {**sent, "mode_id": mode.id, "values": values}

    def _packet(self, name: str) -> Packet:
        if self._packets is None:
            self._packets = _packets()
        if name not in self._packets:
            raise Refused(f"the mission EDS has no command packet {name!r}")
        return self._packets[name]

    def _send(self, vehicle: str, msgid: int, fc: int, payload: bytes) -> dict[str, Any]:
        """Uplink one command through ``vehicle``'s ground station, which numbers it."""
        if vehicle not in self.uplinks:
            raise Refused(f"{vehicle} has no ground link in this world")
        session = self.sessions.get(vehicle)
        if session is None:
            session = self.sessions[vehicle] = GroundSession(*self.uplinks[vehicle])
        try:
            sent = session.send(_command(msgid, fc, payload))
        except OSError as exc:
            session.close()
            raise Refused(f"the ground link of {vehicle} refused the uplink: {exc}") from exc
        # The command reaches the spacecraft before the next tick, so the run repeats.
        time.sleep(UPLINK_SETTLE_S)
        return {"sent": sent}

    def _checked(
        self,
        checker: Callable[[dict[str, Any], Catalogue], dict[str, Any]],
        command: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            return checker(command, self.found)
        except ValueError as exc:
            raise Refused(str(exc)) from exc

    def _kill_app(self, index: int, app: str) -> None:
        """Ask the spacecraft's bsk_link to delete ``app``; cFE names it in capitals."""
        sockets = self.driver.channels[index].sockets
        if not sockets:
            raise Refused(f"{self.bodies[index].name} has no flight software link in this world")
        name = app.upper().encode("ascii")[:SIM_FAULT_NAME_BYTES].ljust(SIM_FAULT_NAME_BYTES, b"\0")
        sockets["sensor"].send_multipart([TOPIC_SIM_FAULT, name])

    # ---- every tick ------------------------------------------------------------------

    def _tick(self, sim_time_s: float) -> None:
        """Fire stuck thrusters and, every ``WATCH_S``, log each faulted spacecraft's state."""
        for body in self.bodies:
            body.fire_stuck_thrusters()
        if sim_time_s + 1e-9 < self._watch_next:
            return
        self._watch_next = sim_time_s + WATCH_S
        for body in self.bodies:
            active = body.active_faults
            if not active:
                continue
            faults = ", ".join(f"{c} {'+'.join(f)}" for c, f in sorted(active.items()))
            speeds = body.wheel_speeds
            wheels = (
                ""
                if speeds is None
                else " wheels [" + " ".join(f"{s:+.1f}" for s in speeds) + "] rad/s"
            )
            charge = body.battery_charge()
            battery = "" if charge is None else f" battery {charge[0]:.0f}/{charge[1]:.0f} J"
            fuel_kg = body.fuel_remaining_kg()
            fuel = "" if fuel_kg is None else f" fuel {fuel_kg * 1e3:.3f} g"
            print(
                f"fault watch t={sim_time_s:.1f} s {body.name}: {faults};"
                f" |omega| {body.rate_norm():.5f} rad/s{wheels}{battery}{fuel}",
                flush=True,
            )
