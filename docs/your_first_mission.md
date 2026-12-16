# Your first mission

This page takes you from an empty file to a flying mission. You do not need
to know cFS or Basilisk; you need a text editor and one TOML file.

## What a scenario is

A scenario is one TOML file in `sim/scenarios/`. It says:

- **how long** the mission runs,
- **what environment** the spacecraft fly in (central body, Sun, magnetic field),
- **which spacecraft** exist and where each starts in orbit,
- **what hardware each one carries**: sensors and effectors.

Everything else is derived from that file: the COSMOS command and telemetry
definitions, the apps each flight computer boots, and which apps are compiled
into each spacecraft's flight software.

## What you need

Docker and [uv](https://docs.astral.sh/uv/). The first run fetches and builds
the pinned cFS, Basilisk and renderer (a few minutes, once). It also downloads
the ephemeris kernels `lunar_pair.toml` uses (about 114 MiB);
`uv run python -m sim.kernels --check` shows where they are and what is missing.

```bash
git clone https://github.com/stephen-ritter/orrery && cd orrery
```

## Run an example first

```bash
scripts/fleet.sh up sim/scenarios/pair_ops.toml       # build, launch, wait for both spacecraft to boot
scripts/fleet.sh status sim/scenarios/pair_ops.toml   # containers, the world's latest log line, the last flight record
scripts/fleet.sh down                                 # stop; the world logs its trajectory digest
```

To watch from a ground station, run `scripts/cosmos_stack.sh`. COSMOS starts
at http://localhost:2900 with targets `SAT_CHIEF` and `SAT_DEPUTY`.

## Copy the nearest example

| Start from | What it is |
| --- | --- |
| `chief.toml` | one spacecraft: wheels and sensors, no camera |
| `pair_ops.toml` | two spacecraft in one simulation, with different hardware |
| `camera_ops.toml` | a spacecraft with a camera |
| `camera_downlink.toml` | one spacecraft whose images are downlinked; the end-to-end mission scenario |
| `lunar_pair.toml` | two spacecraft on a bound relative orbit, with ephemeris-placed Moon and Sun |

```bash
cp sim/scenarios/chief.toml sim/scenarios/my_mission.toml
```

## Or write one from scratch

A new spacecraft needs only a scenario file with a name orrery has not used:

```toml
[simulation]
name = "my first spacecraft"
duration = 120.0

[simulation.dt]
dynamics = 0.1
fsw = 1.0

[world]
central_body = "earth"

[environment.magnetic_field]
type = "centered_dipole"

[[spacecraft]]
name = "wren"                      # a new name; nothing else needs editing

[spacecraft.hub]
mass = 150.0

[spacecraft.hub.inertia]
ixx = 320.0
iyy = 280.0
izz = 240.0

[spacecraft.orbit]
type = "rv"

[spacecraft.orbit.rv]
position = [7.0e6, 0.0, 0.0]       # m
velocity = [0.0, 7546.1, 0.0]      # m/s: circular orbit at 7000 km radius

# --- three reaction wheels: attitude control needs authority on every axis ---

[[spacecraft.effectors]]
type = "reactionWheels"
inertia = 0.05

[[spacecraft.effectors.wheels]]
direction_B = [1.0, 0.0, 0.0]
max_speed = 1200.0
max_torque = 0.2

[[spacecraft.effectors.wheels]]
direction_B = [0.0, 1.0, 0.0]
max_speed = 1200.0
max_torque = 0.2

[[spacecraft.effectors.wheels]]
direction_B = [0.0, 0.0, 1.0]
max_speed = 1200.0
max_torque = 0.2

# --- sensors -----------------------------------------------------------------

[[spacecraft.sensors]]
type = "imuSensor"
name = "imu"

[[spacecraft.sensors]]
type = "starTracker"
name = "st"

[[spacecraft.sensors]]
type = "magnetometer"
name = "mag"
```

Save it as `sim/scenarios/my_first_spacecraft.toml` and launch:

```bash
scripts/fleet.sh up sim/scenarios/my_first_spacecraft.toml
```

The launch output shows each step:

- `generated services: wren`: compose services were generated for the new name.
- `[firmware] building wren`: firmware is built for this spacecraft.
- `startup table: scenario table (wren)`: the flight software booted the app
  list derived from its hardware.
- `gs_tcp downlink :5050`: the ground link is open.

Use `fleet.sh status` while it flies and `fleet.sh down` when done.
`scripts/regen_defs.sh sim/scenarios/my_first_spacecraft.toml` writes the
COSMOS definitions for `SAT_WREN` and its equipment screen.

## The file, block by block

```toml
[simulation]
duration = 120.0        # seconds of simulated time

[world]                 # central body and Sun
[environment]           # magnetic field

[[spacecraft]]
name = "chief"          # the spacecraft's identity; see below

[spacecraft.hub]        # mass (kg) and inertia (kg·m²)
mass = 300.0

[spacecraft.orbit]      # initial position and velocity
type = "rv"
[spacecraft.orbit.rv]
position = [7.0e6, 0.0, 0.0]    # metres
velocity = [0.0, 7546.1, 0.0]   # metres per second, not km/s

[[spacecraft.sensors]]  # a sensor
type = "starTracker"    #   must be a type in registry/parts.toml
name = "st"             #   this instance's name

[[spacecraft.effectors]]  # an actuator
type = "reactionWheels"
inertia = 0.2
```

The other blocks in the examples (`[spacecraft.attitude.initial]`, noise
terms, wheel tables) are initial conditions and hardware detail.

**`name` drives everything downstream.** `name = "chief"` creates the COSMOS
targets `SAT_CHIEF` and `TRUTH_CHIEF` and the startup table
`cfe_es_startup.chief.scr`. Names must be unique within a file. **Block order**
assigns ports: the first block gets the default ports, the next block the next
set, so reorder blocks only on purpose.

## Common edits

1. **Change the duration**: `duration`.
2. **Rename a spacecraft**: change its `name`. A new name needs nothing else;
   `up` generates its services and builds its firmware. See
   [adding a spacecraft](adding_a_spacecraft.md).
3. **Remove a device**: delete its `[[spacecraft.sensors]]` or
   `[[spacecraft.effectors]]` block. Its telemetry, the app that serves it and
   that app's code all disappear from that spacecraft.
4. **Add a device**: copy a block of the type you want. The `type` must be a
   `bskforge_type` in `registry/parts.toml`. Each type has a per-spacecraft
   limit; exceeding it is an error that names the part and the limit.
5. **Add a spacecraft**: copy a whole `[[spacecraft]]` block and give it a new
   name. Spacecraft may carry different hardware; each reports only what it has.

## Fly it

```bash
scripts/fleet.sh up sim/scenarios/my_mission.toml
```

`up` derives each spacecraft's startup table and app list, refuses a device
that needs an app the spacecraft cannot run, builds and stamps the firmware,
launches, and waits until every spacecraft reports booting its own startup
table.

When the world ends it prints a trajectory digest, a hash of the simulated
attitude history. An unchanged scenario gives the same digest every run.

`scripts/fleet.sh run <scenario>` flies the full duration, saves the world log,
camera frames and a flight record under `state/flights/`, then stops the fleet.
The frames live inside the world container, so they are copied before the
teardown. `fleet.sh wait` does the save step for a fleet started elsewhere.

## Errors

| Message | Meaning |
| --- | --- |
| `ORRERY_VEHICLES names no vehicle` | compose was started without `scripts/fleet.sh`; use `scripts/fleet.sh up <scenario.toml>` |
| unknown device `type` | the type is not in `registry/parts.toml`; check the `bskforge_type` spelling |
| too many mounts of one type | the registry limits that part per spacecraft |
| a missing-dependency error at `up` | a device needs an app the spacecraft cannot run; the message names both |
| ports in use | another fleet is running; run `scripts/fleet.sh down` |
| the trajectory digest changed | the physics changed; see [data provenance](data_provenance.md) |

## Next

- [Adding a scenario](adding_a_scenario.md): ports, startup tables, app lists
  and acceptance checks.
- [Adding a spacecraft](adding_a_spacecraft.md): a new spacecraft name, end to end.
- [Adding a sensor](adding_a_sensor.md): a new device type.
- [What the scenario decides](what_the_scenario_rules.md): which facts come
  from the scenario and which from other files.
- [Data provenance](data_provenance.md): truth versus onboard knowledge, and
  what the digests mean.
