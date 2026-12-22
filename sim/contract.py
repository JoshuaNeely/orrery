"""The link contract frames a flight image without orrery's EDS speaks (docs/link-contract.md).

Every layout is a packed little-endian ``struct`` format, so a peer needs no EdsLib.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

#: The contract version this world runs.
CONTRACT_VERSION = 1

#: World to flight, after every frame of a step: the step's frames are all sent.
TOPIC_STEP = b"STEP"
#: Flight to world, before the step's ``ACK``: one command per actuator.
TOPIC_ACTUATORS = b"ACTUATORS"
#: Flight to world, once at boot: the contract version the flight image speaks.
TOPIC_HELLO = b"HELLO"
#: World to flight, before ``STEP``: every placed device's fault (docs/pack-devices.md).
TOPIC_DEVFAULTS = b"DEVFAULTS"
#: Flight to world, before the step's ``ACK``: the device transactions since the last one.
TOPIC_DEVTRACE = b"DEVTRACE"

STEP_FMT = "<dQ"
HELLO_FMT = "<II32s"

#: Actuator slots the ``ACTUATORS`` frame carries.
MAX_WHEELS = 8
MAX_THRUSTERS = 16
MAX_RODS = 8
ACTUATORS_FMT = f"<dQIIII{MAX_WHEELS}d{MAX_THRUSTERS}d{MAX_RODS}d"

#: ``ACTUATORS`` flag bits: which groups the frame commands.
WHEELS = 1
THRUSTERS = 2
RODS = 4

#: Devices ``DEVFAULTS`` carries, and its layout: time, step, count, then one entry each.
MAX_DEVICES = 32
DEVFAULTS_HEAD = "<dQI4x"
DEVFAULT_ENTRY = "<I4xd"
DEVFAULTS_FMT = DEVFAULTS_HEAD + DEVFAULT_ENTRY[1:] * MAX_DEVICES
#: Device fault codes.
DEVICE_FAULTS = {"silent": 1, "stuck": 2, "corrupt": 3, "dropout": 4, "latency": 5}

#: One device takes one fault at a time: the first of these that is active.
DEVICE_PRECEDENCE = ("silent", "stuck", "dropout", "latency", "corrupt")

#: The most steps a ``latency`` fault holds a device's answers.
MAX_DEVICE_LATENCY = 64

#: ``DEVTRACE``: step and dropped records, then records of a head and ``length`` data bytes.
DEVTRACE_HEAD = "<QI4x"
DEVTRACE_RECORD = "<QBBHI"
#: Record kinds; ``TRACE_FAULTED`` marks one a fault dropped or altered.
TRACE_KINDS = {
    1: "serial_in",
    2: "serial_out",
    3: "i2c",
    4: "i2c_nak",
    5: "can_in",
    6: "can_out",
}
TRACE_FAULTED = 0x80


@dataclass(frozen=True)
class Actuators:
    """One step of per-actuator commands; a group whose flag is clear is not commanded."""

    sim_time_s: float
    frame: int
    wheel_torques_nm: tuple[float, ...] | None
    thruster_on_times_s: tuple[float, ...] | None
    rod_dipoles_am2: tuple[float, ...] | None


@dataclass(frozen=True)
class Hello:
    """A flight image's boot announcement."""

    version: int
    name: str


def pack_step(sim_time_s: float, frame: int) -> bytes:
    """Return a ``STEP`` body."""
    return struct.pack(STEP_FMT, sim_time_s, frame)


def pack_hello(version: int, name: str) -> bytes:
    """Return a ``HELLO`` body; ``name`` is cut to 32 bytes."""
    return struct.pack(HELLO_FMT, version, 0, name.encode("ascii", "replace")[:32])


def unpack_hello(body: bytes) -> Hello:
    """Decode a ``HELLO`` body; raises ValueError on a wrong size."""
    if len(body) != struct.calcsize(HELLO_FMT):
        raise ValueError(f"HELLO is {len(body)} B, not {struct.calcsize(HELLO_FMT)}")
    version, _, raw = struct.unpack(HELLO_FMT, body)
    return Hello(version, raw.split(b"\0", 1)[0].decode("ascii", "replace"))


def _slots(values: tuple[float, ...] | None, size: int, what: str) -> list[float]:
    """Pad one group to its slot count; refuse more values than slots."""
    got = list(values or ())
    if len(got) > size:
        raise ValueError(f"{len(got)} {what}; the frame carries {size}")
    return got + [0.0] * (size - len(got))


def pack_actuators(cmd: Actuators) -> bytes:
    """Return an ``ACTUATORS`` body."""
    flags = (
        (WHEELS if cmd.wheel_torques_nm is not None else 0)
        | (THRUSTERS if cmd.thruster_on_times_s is not None else 0)
        | (RODS if cmd.rod_dipoles_am2 is not None else 0)
    )
    return struct.pack(
        ACTUATORS_FMT,
        cmd.sim_time_s,
        cmd.frame,
        flags,
        len(cmd.wheel_torques_nm or ()),
        len(cmd.thruster_on_times_s or ()),
        len(cmd.rod_dipoles_am2 or ()),
        *_slots(cmd.wheel_torques_nm, MAX_WHEELS, "wheels"),
        *_slots(cmd.thruster_on_times_s, MAX_THRUSTERS, "thrusters"),
        *_slots(cmd.rod_dipoles_am2, MAX_RODS, "rods"),
    )


def unpack_actuators(body: bytes) -> Actuators:
    """Decode an ``ACTUATORS`` body; raises ValueError on a wrong size or count."""
    if len(body) != struct.calcsize(ACTUATORS_FMT):
        raise ValueError(f"ACTUATORS is {len(body)} B, not {struct.calcsize(ACTUATORS_FMT)}")
    fields = struct.unpack(ACTUATORS_FMT, body)
    sim_time_s, frame, flags, wheels, thrusters, rods = fields[:6]
    values = fields[6:]
    for count, size, what in (
        (wheels, MAX_WHEELS, "wheels"),
        (thrusters, MAX_THRUSTERS, "thrusters"),
        (rods, MAX_RODS, "rods"),
    ):
        if count > size:
            raise ValueError(f"ACTUATORS names {count} {what}; the frame carries {size}")
    wheel_values = values[:MAX_WHEELS]
    thruster_values = values[MAX_WHEELS : MAX_WHEELS + MAX_THRUSTERS]
    rod_values = values[MAX_WHEELS + MAX_THRUSTERS :]
    return Actuators(
        sim_time_s=sim_time_s,
        frame=frame,
        wheel_torques_nm=tuple(wheel_values[:wheels]) if flags & WHEELS else None,
        thruster_on_times_s=tuple(thruster_values[:thrusters]) if flags & THRUSTERS else None,
        rod_dipoles_am2=tuple(rod_values[:rods]) if flags & RODS else None,
    )


@dataclass(frozen=True)
class TraceRecord:
    """One device transaction: who, what, and its bytes as the driver saw them.

    ``ident`` is the CAN identifier, or the I2C address with the bytes written in bits 16-31;
    an I2C record's data holds the bytes written, then the bytes read.
    """

    step: int
    device: int
    kind: str
    faulted: bool
    ident: int
    data: bytes


def pack_device_faults(sim_time_s: float, frame: int, faults: list[tuple[int, float]]) -> bytes:
    """Return a ``DEVFAULTS`` body: one (code, value) per placed device, in mapping order."""
    if len(faults) > MAX_DEVICES:
        raise ValueError(f"{len(faults)} devices; the frame carries {MAX_DEVICES}")
    entries = [*faults, *[(0, 0.0)] * (MAX_DEVICES - len(faults))]
    return struct.pack(
        DEVFAULTS_FMT, sim_time_s, frame, len(faults), *[v for e in entries for v in e]
    )


def unpack_device_trace(body: bytes) -> tuple[int, int, list[TraceRecord]]:
    """Decode a ``DEVTRACE`` body into (step, dropped, records); raises ValueError if malformed."""
    head = struct.calcsize(DEVTRACE_HEAD)
    record = struct.calcsize(DEVTRACE_RECORD)
    if len(body) < head:
        raise ValueError(f"DEVTRACE is {len(body)} B, shorter than its {head} B head")
    step, dropped = struct.unpack_from(DEVTRACE_HEAD, body)
    records: list[TraceRecord] = []
    at = head
    while at < len(body):
        if at + record > len(body):
            raise ValueError(f"DEVTRACE ends inside a record head at byte {at}")
        rec_step, device, kind, length, ident = struct.unpack_from(DEVTRACE_RECORD, body, at)
        at += record
        if at + length > len(body):
            raise ValueError(f"DEVTRACE record at byte {at - record} runs past the frame")
        name = TRACE_KINDS.get(kind & ~TRACE_FAULTED)
        if name is None:
            raise ValueError(f"DEVTRACE record kind {kind} is not one this world knows")
        records.append(
            TraceRecord(
                rec_step, device, name, bool(kind & TRACE_FAULTED), ident, body[at : at + length]
            )
        )
        at += length
    return step, dropped, records
