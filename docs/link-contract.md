# The link contract

The link contract is what passes between orrery's Basilisk world and a
spacecraft's flight software each step. orrery's `bsk_link` app speaks it; any
other flight image that speaks it flies in lockstep with the world, which is
what a [mission pack](mission-packs.md) relies on. This page is version 1.

## Transport

ZeroMQ over TCP, two sockets per spacecraft. The world binds both; the flight
image connects.

| Socket | World | Flight image | Carries |
| --- | --- | --- | --- |
| sensor | PUB | SUB | world to flight: one step's frames |
| cmd | PULL | PUSH | flight to world: commands and the step acknowledgement |

The flight image reads the endpoints from `ORRERY_ZMQ_SENSOR_ENDPOINT` and
`ORRERY_ZMQ_CMD_ENDPOINT`. Spacecraft N's sensor port is 5580+20N and its cmd
port 5581+20N.

Every message is two ZeroMQ frames: an ASCII topic, then the body. Bodies are
little-endian and packed with no implicit padding; the formats below are Python
`struct` strings.

## A step

1. The world sends `EQUIPMENT`, then `SENSOR` for step N, then the part frames
   the scenario declares, then `STEP` for a flight image that asks for it, all
   on the sensor socket.
2. The flight image runs its step on `SENSOR`, or on `STEP` when it needs the
   part frames first, sends any commands for step N, then sends `ACK` for step
   N on the cmd socket.
3. The world applies step N's commands and integrates to step N+1 only after
   `ACK` for step N arrives.

Rules:

- Step numbers start at 1 and rise by one. A lower number than the last one
  seen means the world restarted; the flight image starts over.
- Until `ACK` for step N arrives the world re-sends `SENSOR` for step N every
  0.5 s of wall time. The flight image answers a repeat of a step it already
  acknowledged with the same `ACK`, without rerunning the step, and sends
  nothing for a repeat of a step it has not finished.
- The world stops the run when no `ACK` for step N arrives within 10 s of wall
  time, or when an `ACK` names a later step.
- A command or `ACK` for an earlier step is counted and dropped.
- `SimTimeS` in `SENSOR` is the flight image's clock for the step. Flight
  computation takes no simulated time.
- A topic the flight image does not use is ignored: subscribe only to the
  topics needed.

## World to flight

**`SENSOR`**, `<d3dQ`, 40 bytes: the step.

| Field | Type | Meaning |
| --- | --- | --- |
| `SimTimeS` | float64 | simulation time [s] |
| `OmegaBnB` | float64[3] | gyro body rate [rad/s] |
| `Frame` | uint64 | step number |

**`EQUIPMENT`**, `<dQII4IQ`, 48 bytes: the equipment the scenario declares.
orrery's `bsk_link` checks it against its build; another flight image may
ignore it.

| Field | Type | Meaning |
| --- | --- | --- |
| `SimTimeS` | float64 | simulation time [s] |
| `Frame` | uint64 | step number |
| `DeclaredBits` | uint32 | declared parts, a bit per row of the generated frame table |
| `RegistryHash` | uint32 | digest of `registry/parts.toml` the world started with |
| `DeclaredIds0..3` | uint32[4] | declared instance ids per id-carrying row |
| `DeclaredTypes` | uint64 | declared hardware types |

**`STEP`**, `<dQ`, 16 bytes: every frame of step N is sent. Sent only to a
flight image that runs on the link contract alone (a pack); orrery's own
`bsk_link` runs on `SENSOR`.

| Field | Type | Meaning |
| --- | --- | --- |
| `SimTimeS` | float64 | simulation time [s] |
| `Frame` | uint64 | step number |

**`DEVFAULTS`**, `<dQI4x` then 32 entries of `<I4xd`, 536 bytes: every placed
device's fault for step N, sent before `STEP` to a flight image whose pack places
devices ([pack devices](pack-devices.md)). Sent each step, so a fault holds across
a flight computer reset.

| Field | Type | Meaning |
| --- | --- | --- |
| `SimTimeS` | float64 | simulation time [s] |
| `Frame` | uint64 | step number |
| `Count` | uint32 | entries filled, in mapping order |
| padding | 4 bytes | zero |
| `Fault` | uint32 | per entry: 0 none, 1 silent, 2 stuck, 3 corrupt, 4 dropout, 5 latency |
| padding | 4 bytes | zero |
| `Value` | float64 | per entry: corrupt's probability per byte, dropout's per transaction, latency's steps (1 to 64); 0 otherwise |

**Part frames.** Each declared part sends its own frame after `SENSOR`, on the
topic its `registry/parts.toml` row names (`zmq_topic`): wheels and instruments,
GNSS, star tracker, sun sensors, power, thermal, hinges, contact, the link
state. Their layouts are the containers of the same names in
`cfs_mission/mission/orrery_defs/eds/bsk_link.xml`, packed in entry order.

## Flight to world

**`ACK`**, `<dQB3xI`, 24 bytes: step N is done.

| Field | Type | Meaning |
| --- | --- | --- |
| `SimTimeS` | float64 | `SimTimeS` of the acknowledged step [s] |
| `Frame` | uint64 | the acknowledged step number |
| `Mode` | uint8 | `fcs` mode: 0 disabled, 1 enabled, 2 safe, 3 detumble; 255 from a flight image without `fcs` |
| padding | 3 bytes | zero |
| `TorquesIssued` | uint32 | torque commands sent so far; diagnostic only |

**`CMD`**, `<d3dQ`, 40 bytes: a body torque for step N, sent before its `ACK`.
The world spreads it across the reaction wheels. A step with no `CMD` commands
no torque.

| Field | Type | Meaning |
| --- | --- | --- |
| `SimTimeS` | float64 | simulation time [s] |
| `TorqueSumB` | float64[3] | body torque [N m] |
| `Frame` | uint64 | step number |

**`ACTUATORS`**, `<dQIIII8d16d8d`, 288 bytes: one command per actuator for
step N, sent before its `ACK`. A group whose flag is clear is not commanded.
Wheel torques and rod dipoles hold for the coming step; thruster on-times start
at step N's time and are clipped to the step.

| Field | Type | Meaning |
| --- | --- | --- |
| `SimTimeS` | float64 | simulation time [s] |
| `Frame` | uint64 | step number |
| `Flags` | uint32 | groups commanded: 1 wheels, 2 thrusters, 4 rods |
| `WheelCount` | uint32 | wheel values filled, scenario order |
| `ThrusterCount` | uint32 | thruster values filled, scenario order |
| `RodCount` | uint32 | rod values filled, scenario order |
| `WheelTorque` | float64[8] | motor torque per wheel [N m], Basilisk's sign: the body takes `-gsHat*u` |
| `ThrusterOnTime` | float64[16] | on-time per thruster [s] |
| `RodDipole` | float64[8] | dipole per torque rod [A m^2] |

A group's count must equal the vehicle's actuators of that kind, or the group
is refused and counted. An actuator a Basilisk algorithm of the scenario flies
refuses commands from the flight image.

**`DEVTRACE`**, `<QI4x` then records, sent before step N's `ACK` when its devices
carried traffic: the step, the records the flight image could not hold, padding,
then each transaction since the last `DEVTRACE`. A record is `<QBBHI`, 16 bytes,
followed by its data:

| Field | Type | Meaning |
| --- | --- | --- |
| `Step` | uint64 | the step open when the transaction happened |
| `Device` | uint8 | the device, in mapping order |
| `Kind` | uint8 | 1 serial from the driver, 2 serial to it, 3 I2C transfer, 4 I2C not acknowledged, 5 CAN from a driver, 6 CAN from the device; bit 7 set when a fault dropped or altered it |
| `Length` | uint16 | data bytes that follow |
| `Id` | uint32 | CAN: the identifier; I2C: the address, with the bytes written in bits 16-31 |

An I2C record's data is the bytes written, then the bytes read.

**`HELLO`**, `<II32s`, 40 bytes, sent once when the flight image connects: the
contract version it speaks, a zero word, and its name, NUL-padded ASCII. The
world stops the run when the version is not the one it runs.

**`WATCHDOG`**, `<III`, 12 bytes, optional, sent before an `ACK`: the flight
computer's hardware watchdog as enabled, timeout [ms] and services since boot.
The world expires a watchdog left unserviced past its timeout. A flight image
that never sends it has no watchdog modelled.

orrery's own build also sends `CAM`, `BURN`, `MODE`, `POINT`, `DIPOLE`, `PDU`,
`PAYLOAD` and `MODULE_CMD`, laid out as the containers of those names in
`bsk_link.xml`. Each is applied once, at the step it arrives in.

## Versions

A new topic keeps the version. Any other change to a layout or a rule is a new
version. A pack declares the version its flight image speaks (`contract` in
`pack.toml`), and orrery refuses a pack whose version it does not run.
