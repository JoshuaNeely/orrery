# packkit

What a mission adds to its own cFS build to fly in orrery. Nothing here
depends on orrery's EDS or apps; it uses public cFE and OSAL calls only.

- `cfs/orrery_link`: a cFS app that speaks the
  [link contract](../docs/link-contract.md). It builds the mission's own
  messages from the world's frames each step, wakes the mission's apps, and
  returns their actuator commands. `orrery_link.map` drives it
  ([pack mapping](../docs/pack-mapping.md)).
- `cfs/orrery_time`: makes cFE TIME read the world's simulation time, so MET
  moves only when a step runs.
- `devices`: the device host, which answers the mission's driver apps on
  serial, I2C and CAN from device models the mission writes against
  `orrery_device.h` ([pack devices](../docs/pack-devices.md)).

[`examples/packs/demo-sat`](../examples/packs/demo-sat) is a stock cFS
mission built this way.

## Adding the kit to a mission

1. Put `packkit/cfs` on the app search path and add the app:

   ```sh
   export CFS_APP_PATH=/path/to/packkit/cfs   # before the first cmake configure
   ```

   ```cmake
   # targets.cmake
   list(APPEND MISSION_GLOBAL_APPLIST orrery_link)
   SET(cpu1_FILELIST cfe_es_startup.scr orrery_link.map)
   ```

2. Start it first, ahead of the apps it wakes:

   ```
   CFE_APP, orrery_link, ORRERY_LINK_Main, ORRERY_LINK, 40, 32768, 0x0, 0;
   ```

3. Follow the world's time (optional; without it onboard time is the host
   clock and orrery_link says so once at start):

   ```cmake
   # <MISSION_DEFS>/cpu1/install_custom.cmake
   include(/path/to/packkit/cfs/orrery_time/orrery_time.cmake)
   ```

4. Write `mapping.toml`. orrery compiles it into the image's
   `cf/orrery_link.map` when the pack is installed; to run the image outside
   orrery, compile it yourself and install it from the mission defs:

   ```sh
   python -m packs map mapping.toml > defs/orrery_link.map
   ```

5. Simulate hardware (optional): include `devices/orrery_devices.cmake` from
   the CPU's `install_custom.cmake`, build the mission's models with
   `orrery_device_models()`, and place them with `[[device]]` in
   `mapping.toml`.

6. Build with libzmq's headers available (`libzmq3-dev`, or the
   `orrery-firmware` image) and link against `libzmq.so.5`.

## What the link app needs at run time

| | |
|---|---|
| `ORRERY_ZMQ_SENSOR_ENDPOINT` | the world's PUB socket (default `tcp://127.0.0.1:5580`) |
| `ORRERY_ZMQ_CMD_ENDPOINT` | the world's PULL socket (default `tcp://127.0.0.1:5581`) |
| `ORRERY_VEHICLE` | the name sent in `HELLO` (default `orrery_link`) |
| `ORRERY_LINK_MAP` | the map path (default `/cf/orrery_link.map`) |

A map it cannot parse stops the app at start with an event naming the line.
The link app's pipe is 32 deep. OSAL's permissive mode
(`OSAL_CONFIG_DEBUG_PERMISSIVE_MODE` in the native osconfig, as orrery's
flight computers expect) opens it without privileges; without that mode the
container needs `fs.mqueue.msg_max` of 32 or more.

## Step rules

A step opens on `STEP` (or, if that was lost, on the world's repeated
`SENSOR`). The link app sends every mapped message, then every wakeup due
(`(N-1-offset) % every == 0`), and waits for the map's `end` message. That
message closes the step: `CMD` if a torque slot was written, `ACTUATORS` if a
wheel, thruster or rod was, then `ACK`. A repeat of an acked step gets the
same `ACK`; a lower step number means the world restarted.
