# Adding a scenario

New to scenarios? Start with [your first mission](your_first_mission.md). This
page is the full reference.

A scenario file defines a mission: one simulation, its spacecraft, and the
hardware each carries. Because the flight software is built and booted from the
same file, it also decides which apps exist on each spacecraft. If this page
disagrees with the tooling, the tooling is right and this page needs fixing.

## 1. Start from the closest example

Copy the nearest file in `sim/scenarios/` and edit it:

| Scenario | Contents |
| --- | --- |
| `chief.toml` | one spacecraft with wheels and sensors, no camera |
| `pair_ops.toml` | two spacecraft in one simulation, with different hardware |
| `camera_ops.toml` | a `[[camera]]` block and the part that brings it |
| `camera_downlink.toml` | a camera plus an onboard store the ground can request files from; the scenario `scripts/mission.sh` flies |
| `lunar_pair.toml` | two spacecraft on a bound relative orbit, with SPICE-placed Earth, Moon and Sun |
| `lunar_speed.toml` | `lunar_pair` without imagery, for measuring simulation speed |
| `thermal_probe.toml` | one spacecraft, one panel and one thermometer passing into shadow; the smallest SPICE scenario |
| `downlink_probe.toml` | one spacecraft, one ground site and one queue (2e6 bits over a 47 s pass); the only scenario with `[[downlinks]]` |

Every scenario starts with `[simulation]` (duration and time steps), `[world]`
and `[environment]`, then one `[[spacecraft]]` block per spacecraft. No file
declares ports or ground identities.

New scenarios also need to:

- **Place bodies from the ephemeris.** Set `[world.spice] enabled = true`, an
  `epoch`, and the `[[world.gravities]]` that apply, so shadows, insolation and
  third-body forces are real. `tests/test_world_policy.py` enforces this and
  lists the exceptions.
- **Run in seconds.** Keep the duration to what the scenario needs to show
  (`thermal_probe` crosses a terminator in 180 s) so its tests stay cheap.

## 2. Names are the only identity you write

- The **block name** is the ground identity: `name = "chief"` gives COSMOS
  targets `SAT_CHIEF` and `TRUTH_CHIEF` and the startup table
  `cfe_es_startup.chief.scr`. Names must be unique.
- The **block position** sets ports: block 0 uses telemetry `5050`, uplink
  `5051` and sensor `5580`; block *N* uses `5050+2N` (skipping `5060`) and
  `5580+20N` (`sim/fleet.py`). Reordering blocks reassigns ports.
- The **file stem** names the run for `status` and `down`.

## 3. Mount hardware per spacecraft

A device is a `[[spacecraft.sensors]]` or `[[spacecraft.effectors]]` block whose
`type` is a row in `registry/parts.toml` and whose `name` names the instance:

```toml
[[spacecraft.sensors]]
type = "starTracker"     # a registered part
name = "st"              # this spacecraft's instance of it
```

Each spacecraft has its own hardware list. A part allows one mount per
spacecraft unless its registry row raises the limit (sun sensors allow four,
because the housekeeping packet has four slots); exceeding the limit is an
error at simulation build.

A spacecraft starts the baseline apps plus the payload apps its parts need (the
registry row names them; a `[[camera]]` block with `parent = "<vehicle>"` brings
the camera app). Apps it does not need are not compiled into its firmware
([what the scenario decides](what_the_scenario_rules.md)).

Removing a mount removes its app from that spacecraft's startup table, its
firmware and its COSMOS dictionary. Limits:

- Baseline apps (`tick_sch`, `bsk_link` and others) are on every spacecraft,
  and core packets are never removed from the dictionary.
- An app is removed only when the last part that needs it is removed: four sun
  sensors share one app.
- The physics frames between the simulation and the flight software stay
  defined; only the app and its traffic go.

Removing an app that another app `requires` is an error before anything is
compiled.

### Telemetry from a module added by class

A Basilisk module the scenario adds with `[[spacecraft.modules]]` or `[[modules]]`
reaches the ground when a `[[telemetry.<vehicle>]]` set names one of its output
messages (list `"telemetry"` in `external_sections`):

```toml
[[telemetry.chief]]
name = "nav_att"                 # COSMOS packet SAT_CHIEF MODULE_NAV_ATT
module = "nav"                   # the module's name in [[spacecraft.modules]]
message = "attOutMsg"
fields = ["omega_BN_B"]          # empty: every numeric field of the payload
units = { omega_BN_B = "rad/s" }
limits = { omega_BN_B = [-0.05, -0.02, 0.02, 0.05] }
```

Each set travels as one `BSK_LINK/ModuleTelemetry` frame per tick (at most 32
values, 8 sets per spacecraft). The firmware does not change with the sets;
the scenario's COSMOS plugin names the values, `samples.jsonl` keeps them under
`modules`, the debrief plots them, and objectives grade them with
`quantity = "module_value"` and `item = "nav_att.omega_BN_B"` (an array without
an index is its norm). `sim/scenarios/module_telemetry.toml` flies one.

## 4. Fly it

With the services up (`docker compose up -d`), fly from the console at
<http://localhost:8470>, or from a terminal:

```bash
uv run python -m control plan sim/scenarios/my_mission.toml   # slots, ports, apps, firmware
uv run python -m control run sim/scenarios/my_mission.toml    # build, boot, fly, record, stop
uv run python -m control up sim/scenarios/my_mission.toml --until-stopped
uv run python -m control down                                 # stop; the world prints its digests
```

`run --duration 300` flies 300 s instead of the file's duration. Every run ends
with a flight record (`python -m control flights`): the world log, the report
and the camera frames.

A run, in order:

1. plans each spacecraft: its flight slot and ports, its app list (failing if a
   part needs an app the spacecraft cannot run) and its startup table;
2. asks the firmware service for each spacecraft's build, which compiles only
   what its store does not already hold;
3. boots the renderer if there are cameras, the world, then each core on its
   own build, startup table and ports;
4. waits for each spacecraft to log that it booted its own startup table.

Builds are keyed by a stamp over the flight-software source and the
generated inputs: the app list, the startup-table choice and the store header,
which carries the scenario's `[[store]]` rows and file name. A spacecraft name
used by several scenarios often needs different firmware in each; each
variant is built once and kept, so returning to a scenario compiles nothing.
`scripts/check_fleet_firmware.sh` checks that each slot flies its own build.

## 5. Acceptance

At least one record must come from outside the scenario file. Listen to the
raw telemetry with `sim/ground_probe.py`:

```python
from sim.ground_probe import GroundClient

client = GroundClient()  # 127.0.0.1:5050 / 5051
```

A scenario is accepted when its frames arrive on the raw telemetry stream
(housekeeping and every mounted part's frame), apps it did not declare stay
silent, the trajectory digests printed at `down` match their baselines, and
`scripts/firmware.sh check` passes. The `scope` stage of `scripts/mission.sh`
checks exactly this for `camera_downlink.toml`.

## 6. The files you configure

| File | Edit it when | One entry is |
| --- | --- | --- |
| `sim/scenarios/*.toml` | defining a mission | one simulation, its spacecraft and their hardware |
| `registry/parts.toml` | adding a device type | the part's Basilisk type, message ids, the app it needs, and its acceptance check ([adding a sensor](adding_a_sensor.md)) |
| `registry/apps.toml` | adding an onboard app | the app's boot entry, whether it is baseline or payload, the EDS packages it owns, and what it requires |

Other changes: a new spacecraft name needs only its scenario block
([adding a spacecraft](adding_a_spacecraft.md)); a new part's message formats
go in the EDS files in `cfs_mission/mission/orrery_defs/eds/`; a new app is C
source under `cfs_mission/mission/apps/`; `cfs_mission/cfs.lock` pins the cFS
core, which is never modified.

The registries never name a scenario and scenarios never name a registry; the
generators combine them.
