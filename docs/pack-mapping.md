# Pack mapping

`mapping.toml` says how a pack's flight software meets the
[link contract](link-contract.md): which of the pack's own software bus
messages the orrery link app builds from the world's frames each step, which of
the pack's messages it reads commands from, which message ends a step, and
which messages wake the pack's apps. orrery compiles it into `orrery_link.map`,
the table the link app reads at boot, so the link app carries no mission code.

## `mapping.toml`

```toml
contract = 1

[step]
end = 0x0899                 # the message that ends a step: its arrival sends ACK

[[wakeup]]                   # sent on the bus each step after the world's frames, in order
mid = 0x1899
kind = "cmd"                 # "cmd" (default) or "tlm": the header the link app puts on it
code = 1                     # command code, for kind = "cmd"
every = 1                    # every Nth step
offset = 0                   # first step: offset + 1

[[ingress]]                  # a pack message built from the world's frames each step
mid = 0x0898
kind = "tlm"                 # "tlm" or "cmd": the header the link app puts on it
size = 24                    # payload bytes after the header
code = 0                     # command code, for kind = "cmd"

  [[ingress.field]]
  source = "SENSOR.OmegaBnB[0]"
  offset = 0                 # byte offset in the payload
  type = "f32"
  scale = 1.0                # written value = source * scale + bias
  bias = 0.0

  [[ingress.field]]
  source = "THERMALSTATE.TempC"
  instance = 2               # multi-instance frames: the instance id to take
  offset = 4
  type = "f32"

[[egress]]                   # a pack message read for the world's commands
mid = 0x0899

  [[egress.field]]
  offset = 0
  type = "f32"
  target = "wheel[0]"        # wheel[i], thruster[i], rod[i], or torque[0..2]
  scale = 1.0
```

**Sources** are `TOPIC.Field` or `TOPIC.Field[i]`: `SENSOR` or a part frame's
topic, and a field of its container in
`cfs_mission/mission/orrery_defs/eds/bsk_link.xml`. A field of a part the
scenario does not declare reads zero. `STEP.SimTimeS` and `STEP.Frame` are the
step's time and number.

**Targets** fill the `ACTUATORS` frame (`wheel`, `thruster`, `rod`) or the
`CMD` body torque (`torque`). The group counts in `ACTUATORS` are one past the
highest index mapped, and must equal the vehicle's actuators of that kind.

**Types** are `u8 i8 u16 i16 u32 i32 u64 i64 f32 f64`, in the flight
computer's byte order. Offsets are bytes after the cFS header of the flight
software the link app is built into.

The step ends when the `end` message arrives after the step's wakeups. Its own
`egress` fields, if it has any, are read first.

`[[device]]` tables place simulated hardware for the pack's driver apps, with
the world values each reads and the slots it commands; a device can hold the
step open until it has written its outputs ([pack devices](pack-devices.md)).

## `orrery_link.map`

The compiled table: one directive per line, fields separated by spaces, `#`
starts a comment. Numbers are decimal; message IDs and offsets are integers,
scale and bias are C `strtod` numbers.

```
orrery-link-map 1
counts <wheels> <thrusters> <rods>
end <mid>
wake <mid> <tlm|cmd> <code> <every> <offset>
msg <index> <mid> <tlm|cmd> <size> <code>
in <index> <topic> <src_offset> <src_type> <dst_offset> <dst_type> <scale> <bias>
in <index> <topic> <src_offset> <src_type> <dst_offset> <dst_type> <scale> <bias> <inst_offset> <inst_type> <instance>
out <mid> <src_offset> <src_type> <wheel|thruster|rod|torque> <slot> <scale> <bias>
```

- `msg` declares ingress message `index`, counted from 0, in order.
- `in` copies one source value, at `src_offset` of a frame on `topic` (little
  endian, as the contract sends it), into message `index`. With the instance
  fields, only a frame whose instance field equals `instance` is copied.
- `out` copies one value of message `mid` into the commanded slot.
- A source on topic `STEP` reads the `STEP` frame.

The link app sends every `msg` once a step, after `STEP` and before the
wakeups, with each field as the last frame of its topic left it.
