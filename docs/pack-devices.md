# Pack devices

A pack's driver apps read and command their hardware through Linux devices: a
serial port, an I2C bus, a CAN interface. In orrery those devices are answered
by device models, small C libraries the pack provides, fed with the world's
values each step. The driver apps run unmodified: they open the same paths and
make the same calls they make on the vehicle.

[`examples/packs/demo-sat`](../examples/packs/demo-sat) flies this way: its
`demo_io` app reads a rate gyro over I2C, commands three wheel controllers over
CAN and reads a star tracker on a serial line.

## How it works

`packkit/devices` builds the device host, `orrery_devices.so`, into the flight
image. When the link map places devices, the flight computer's start script
preloads it into the core. At load it reads the map's device lines, loads each
device's model library and routes the driver calls made on a device's path to
that model; every other call reaches the C library untouched.

| Bus | The driver | The host |
|---|---|---|
| `serial` | `open`s the path, sets the line with termios, `read`s and `write`s | opens a pseudo-terminal for the path; bytes written go to the model, bytes the model sends are read |
| `i2c` | `open`s `/dev/i2c-N`, sets `I2C_SLAVE`, then `read`/`write`, `I2C_RDWR` or `I2C_SMBUS` | answers each transfer from the model at that address; an address with no device does not acknowledge (`ENXIO`) |
| `can` | opens a raw CAN socket, names the interface with `SIOCGIFINDEX` or `if_nametoindex`, sets filters, `bind`s | gives a socket on the bus: frames sent reach every model on it and the other sockets, frames a model sends reach every socket whose filters take them |

Each step the link app gives the models the world's values they read, before it
wakes the pack's apps. A device that closes the step holds the step open until
its model has written every output; the link app then sends the outputs with
the step's commands and acknowledges it. A step that waits more than two
seconds on a device logs which one.

The host calls models synchronously under one lock, from the driver's call or
the link app's step, so a replayed run makes the same device traffic. Serial
bytes cross a pseudo-terminal, which delivers them a few microseconds after the
write, as a line would.

## `mapping.toml`

```toml
[[device]]
name = "gyro"                      # lowercase, digits and '_'
bus = "i2c"                        # serial, i2c or can
path = "/dev/i2c-1"                # serial, i2c: the path opened; can: the interface, e.g. can0
address = 0x68                     # i2c only
library = "devices/my_models.so"   # in the flight image, below exe/cpu1
model = "my_gyro"                  # the name the library's lookup answers
closes_step = false                # true: the step waits for every output
config = { lsb = 1e-4 }            # one-word values the model reads

  [[device.input]]                 # a world value the model reads each step
  name = "rate_x"
  source = "SENSOR.OmegaBnB[0]"    # a source as in an ingress field
  scale = 1.0
  bias = 0.0

  [[device.output]]                # a value the model commands
  name = "torque_0"
  target = "wheel[0]"              # a target as in an egress field
```

A device output and an egress field cannot fill the same slot. Two devices
cannot share a serial path or an I2C address; a CAN interface carries any
number. orrery refuses a pack whose image lacks `exe/cpu1/orrery_devices.so` or
a model library a device names.

The compiled map carries four more directives, after the others:

```
device <index> <name> <serial|i2c|can> <path> <address> <closes 0|1> <library> <model>
dcfg <device> <key> <value>
din <index> <device> <name> <topic> <src_offset> <src_type> <scale> <bias> [<inst_offset> <inst_type> <instance>]
dout <index> <device> <name> <wheel|thruster|rod|torque> <slot> <scale> <bias>
```

## Writing a model

A model library includes `packkit/devices/orrery_device.h` and exports
`orrery_device_lookup`, which returns a model by the name `mapping.toml` gives:

```c
#include "orrery_device.h"

static void *Create(const orrery_device_host *host, orrery_device *dev)
{
    /* Look up inputs and outputs by name once; NULL refuses the device. */
}

static int OnI2c(void *self, const uint8_t *wr, size_t nwr, uint8_t *rd, size_t nrd)
{
    /* A write then a read with a repeated start; return -1 for no acknowledge. */
}

static const orrery_device_model Gyro = {
    .abi = ORRERY_DEVICE_ABI, .create = Create, .on_i2c = OnI2c, .destroy = free,
};

const orrery_device_model *orrery_device_lookup(const char *name)
{
    return strcmp(name, "my_gyro") == 0 ? &Gyro : NULL;
}
```

`on_step` runs when a step opens, after the inputs hold its values: a model that
streams, such as a star tracker or a wheel controller's speed report, sends its
data there. `on_bytes` takes serial bytes and `on_can` CAN frames. The host
gives a model its config, its inputs and outputs by name, the step's time and
number, and `send`, `send_can` and `log`. A model never blocks and needs no
locking of its own.

Build the libraries with the mission, from a CPU's `install_custom.cmake`:

```cmake
include(${ORRERY_PACKKIT}/devices/orrery_devices.cmake)
orrery_device_models(my_models ${MISSION_DEFS}/../devices/my_models.c)
```

This builds `orrery_devices.so` and `devices/my_models.so` into the CPU's
directory.

## Limits

- Drivers that reach a device through stdio (`fopen`, `fprintf`) are not
  routed; the host sees the `open`, `read`, `write` and `ioctl` calls a driver
  makes itself.
- A socket that enables FD frames sends and receives them, and models receive
  them; `send_can` sends classic frames of up to eight bytes.
- SPI, GPIO and other buses have no route.
