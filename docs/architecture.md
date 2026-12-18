# Architecture: services and runs

orrery deploys as a fixed set of long-running services. Flying a scenario
starts processes inside those services; it never creates, builds or removes a
container. The same set runs under Docker Compose (`compose.yml`) or as
Kubernetes workloads applied once, and nothing in orrery needs access to the
Docker or Kubernetes API.

```
              console (UI) ──┐  python -m control ┐
                             ▼                   ▼
                      ┌────────────── control ──────────────┐
                      │ runs: plan → firmware → boot → fly  │
                      └──┬──────────┬──────────┬──────────┬─┘
                 HTTP    │          │          │          │
              ┌──────────▼─┐ ┌──────▼─────┐ ┌──▼───────┐ ┌▼───────────────┐ ┌────────┐
              │ firmware   │ │ fsw-0..N   │ │ link     │ │ world          │ │ render │
              │ builder    │ │ cFS cores  │ │ ground   │ │ Basilisk +     │ │ scryer │
              │ + store    │ │ (K slots)  │ │ link     │ │ truth gateways │ │        │
              └────────────┘ └────────────┘ └──────────┘ └────────────────┘ └────────┘

     COSMOS ── ground ports ──▶ link ── radio ports ──▶ fsw-<i> (gs_tcp)
                                 ▲
                       world ────┘ access result, every tick
```

## Services

| Service | Image | Role |
| --- | --- | --- |
| `control` | `orrery-app` | Owns runs. Plans a scenario, requests firmware, places spacecraft on flight slots, starts and watches every process of the run, stops it and keeps its record. |
| `console` | `orrery-app` | Web UI and scenario editing; calls `control` for everything that flies. |
| `firmware` | `orrery-firmware` | Builds a spacecraft's flight software from generated inputs and serves the result by provenance stamp. |
| `fsw-<i>` | `orrery-fsw` | A flight computer. Hosts up to `ORRERY_FSW_SLOTS` cFS cores, each in its own workspace. |
| `world` | `orrery-app` | Runs the Basilisk world for a run, and one truth gateway per spacecraft. |
| `link` | `orrery-app` | Runs one ground link emulator per spacecraft (`sim/link_emulator.py`): the space link between COSMOS and the spacecraft's `gs_tcp`, open or closed per tick from the world's access result and the instructor's link mode. |
| `render` | `orrery-render` | Runs scryer for runs with cameras; restarted per run. |

Every service except `console` and `control` runs an agent (`services/`): a
small stdlib HTTP server that starts, supervises and stops that service's
processes and reports their state and logs. Agents hold no run history;
`control` does. All images build from `docker/` with `docker compose build`. Every
service image carries the EdsLib library compiled from the mission EDS, so an EDS change
needs the full `docker compose build`, not only the firmware image.

## Flight slots

A slot hosts one spacecraft. Slots are numbered across all flight computers:
`fsw-<i>` owns slots `i*K … i*K+K-1`, where `K` is its `ORRERY_FSW_SLOTS`.
Spacecraft *n* of a scenario flies in slot *n*, so its ground ports are the ones
`sim/fleet.py` assigns to instance *n*, and the flight computer that owns slot
*n* publishes them. One container per spacecraft is `K=1`; one container for
every spacecraft is a single `fsw-0` with `K` at the fleet size. cFS cores share
a container safely: OSAL names message queues by process id, and the PSP keys
shared memory off files in the core's working directory, and each core's ports,
CFDP included, are its own. The default deployment offers 24 slots, 12 on each of
`fsw-0` and `fsw-1`.

A scenario with more spacecraft than there are slots is refused before anything
starts. One run flies at a time per deployment.

## Flight software

The `firmware` service owns the cFS source, the pinned cFS core and every build
tree. A request names a spacecraft and carries its generated inputs (app list
and store sizes, from the scenario). The service computes the provenance stamp
(`scripts/firmware.sh`), builds only when its store has no build with that stamp,
and answers with the stamp. Builds run one at a time and are incremental.

The store holds installed flight software only (`exe/`, about 7 MB), never a tree
that has flown. A flight slot downloads `GET /firmware/<stamp>.tar.gz`, unpacks it
into a fresh workspace, adds the spacecraft's startup table and starts the core.
A new workspace per run is what empties the onboard store between flights.

### Tuning FCS with tables

FCS reads its configuration from three cFE tables: `FCS.Gains` (`Kp`),
`FCS.Limits` (`WheelLimit`, `SensorStallBeats`, `OnboardMaxAge`,
`BurnMaxForceN`, `BurnMaxDurationS`, and the slew bounds `SlewDoneDeg`,
`SlewDoneRateDps`, `SlewTimeoutS`, `SlewRearmDeg`) and `FCS.Momentum` (see
Momentum management). Each build carries default images computed
from the scenario (`python -m sim.fsw_tables defaults --scenario S --vehicle V`
prints them), and they are inputs to the provenance stamp. To change a value in
flight:

1. Write the fields to change in TOML, e.g. `[FCS.Limits]` and
   `WheelLimit = 400.0`, then `python -m sim.fsw_tables build retune.toml --out
   out/`. The build refuses any value the flight validator would refuse.
2. Upload: `python -m sim.cf_put --put out/fcs_limits.tbl /cf/fcs_limits_new.tbl`.
3. In COSMOS send `CFE_TBL_LOAD` with that path, then `CFE_TBL_VALIDATE`
   (`ACTIVE_TABLE_FLAG` 0 for the loaded image, `TABLE_NAME` `FCS.Limits`). A
   refusal names the field and value (`FCS.Limits rejected: WheelLimit = ...`);
   clear it with `CFE_TBL_ABORT_LOAD`.
4. `CFE_TBL_ACTIVATE`. FCS reports `FCS.Limits in force from frame N` and
   `FCS_HK_TLM` shows the new `LIMITS_CRC` and `LIMITS_UPDATES`.
5. To read back the active values, send `CFE_TBL_DUMP` (`ACTIVE_TABLE_FLAG` 1)
   to a `/cf` path, downlink it with `FCS_CFDP_DOWN`, and run
   `python -m sim.fsw_tables show FILE`.

A processor reset reloads the default images.

### Pointing modes and authority

Two commands decide how the wheels move. `FCS_SET_CONTROL_MODE` decides who
drives them: the onboard controller (`ENABLE`) or FCS rate damping from the
ground (`DISABLE`). `FCS_SET_POINTING` decides which reference the onboard
controller follows: one of the scenario's `[[spacecraft.fsw.modes]]`, numbered
1..N in file order, with its runtime parameters in the `Params` slots
(`sim/pointing_modes.py`). A mode can change while the ground holds the wheels;
it takes effect when the controller gets them back.

A vehicle carries up to `BSK_LINK_MAX_WHEELS` wheels (`registry/parts.toml`, six),
with any spin axes; `OnboardState`, `FCS_HK_TLM` and `OBC_HK_TLM` carry that many
wheel slots and a `WheelCount`. FCS rate damping commands a body torque, which the
world spreads over the spin axes with the minimum-norm allocation
`u = -Gsᵀ(Gs Gsᵀ)⁻¹ T`. `lesson_wheel_failure_pyramid` flies four canted wheels.

FCS checks the mode id, the parameter count and each value against the
vehicle's catalogue, which the build generates into `orrery_tables.h` and the
provenance stamp covers. An accepted request is staged (`pointing staged`), sent
to the world on the next frame and applied at that tick boundary (`pointing mode
N (name) in force`). `BSK_LINK_GUIDANCE_STATE_TLM` reports the active mode,
attitude and rate error, and whether the controller is engaged; while it is,
FCS reports `slew complete` inside `SlewDoneDeg` and `SlewDoneRateDps`, and
`pointing not converging` after `SlewTimeoutS` outside them. A completed slew
holds until the attitude error passes `SlewDoneDeg + SlewRearmDeg` or a new
mode is in force, so drift across the tolerance reports it once. `FCS_HK_TLM`
carries `POINTING_MODE`, `POINTING_STATE` and the accepted and refused counts.

### Momentum management

A vehicle with an `mtb` effector carries up to `BSK_LINK_MAX_TORQUERS` magnetorquer
rods (six). The world writes the rods' command every tick from whoever owns them: a
Basilisk law the scenario declares (`[spacecraft.fsw.momentum_management]`
`mtbMomentumManagementSimple`, or a `dipoleMapping` allocation) or FCS's
`BSK_LINK_DIPOLE_COMMAND_TLM` for that tick, zero without one. Each rod is then
faulted (`fail`, `stuck`) and clamped to its `max_dipole`;
`BSK_LINK_TORQUER_STATE_TLM` reports the applied dipoles, the clamped and faulted
rods and the owner. `FCS_SET_CONTROL_MODE` control mode 3 (`MOMENTUM`) hands the
rods over like the wheels and nozzles. Thruster momentum dumping
(`thrMomentumDumping`) is refused: the nozzles belong to FCS burns and
station-keeping.

FCS runs two laws on the rods, both from the magnetometer reading in the onboard
state, with the rod steering and the wheel and magnetometer geometry generated into
`orrery_tables.h`:

- `DETUMBLE` (`FCS_CMD DetumbleCmd`): B-dot, dipole = `-BdotGain · dB/dt`, scaled
  down together so no rod exceeds its rating. Entering it hands the wheels (and
  rods flown by a Basilisk law) to the ground, so the wheels hold zero torque.
  Once the gyro rate stays under `DetumbleExitRateDps` for `DetumbleExitFrames`
  frames FCS enters SAFE, which returns the wheels to `sun_safe` where declared.
- Wheel unloading (`UnloadStartCmd`, `UnloadStopCmd`): dipole
  `m = B × τ / |B|²` with `τ = -UnloadGain · (h - UnloadTargetNms)`, where `h` is
  the wheel momentum from the wheel speeds; onboard control holds the attitude
  while the wheels shed momentum. It stops within `UnloadStopNms` of the target.
  FCS refuses to start while `UnloadEnable` is 0 or in DETUMBLE.

`FCS.Momentum` holds the gains and thresholds. The build's defaults saturate the
weakest rod at a field rate of 30 µT at 1 deg/s and stop unloading within a tenth
of one wheel's momentum capacity. `FCS_HK_TLM` carries `BODY_RATE_DPS`,
`WHEEL_MOMENTUM_NMS`, `UNLOAD_STATE`, the last `DIPOLE_CMD` and the entry and
unload counts; the `detumble` and `momentum_unload` procedures drive both laws
from COSMOS.

### Fault protection

FCS keeps only the checks that must act on the frame that shows the fault: the
wheel trip at `WheelLimit` (no torque on that frame) and the stall watchdog,
which counts housekeeping beats without a sensor frame. Every other check is an
LC rule. A scenario's `[fault_protection.<vehicle>]` table turns the rules in
`registry/fault_protection.toml` on for that vehicle and may override a rule's
`threshold`, `persistence` or `enabled`; the defaults are wheel overspeed,
pointing not converging, sensor stale, and command loss, high body rate and high
wheel momentum (the last three off). Such a vehicle also runs NASA LC: its
watchpoint and actionpoint tables and SC's six RTSs are generated into
`orrery_tables.h` and covered by the provenance stamp.

Each frame FCS publishes `FCS_MON_TLM` and asks LC to sample every actionpoint
against it. A failing actionpoint starts RTS 3 (RTS 4 for command loss), which
sends `FCS_CMD SafeCmd`; `high_rate` starts RTS 5 (`DetumbleCmd`) and
`momentum_high` RTS 6 (`UnloadStartCmd`). RTS 1 (power-on) and RTS 2 (processor
reset) enable RTS 3 to 6 and set LC active. `momentum_high` watches the wheel
momentum against half of one wheel's capacity while unloading could start, and
FCS re-arms it whenever unloading ends, so it fires once per unload. SAFE stops
FCS torque; on a vehicle with a `sun_safe` mode and onboard control it also
hands the wheels to the controller in `sun_safe`, and FCS's startup event says
which of the two SAFE does. The
ground ends SAFE with `FCS_SET_POINTING` (SAFE becomes DISABLED and onboard
control keeps the wheels) or, without a safe mode, `EnableCmd`; a fired
actionpoint is PASSIVE until the ground re-arms it.

`python -m sim.fault_protection show --scenario S --vehicle V` lists a vehicle's
actionpoints; `build ... --set RULE.KEY=VALUE` writes LC table images for a
ground load (`LC.LC_WDT`, `LC.LC_ADT`) through the cFE table steps above.

### Power and thermal

A scenario's `[pdu.<vehicle>]` puts the vehicle's loads on named switches of a
simulated power distribution unit (`sim/pdu.py`): the flight computer
(`housekeeping`), `wheels`, `torquers`, `camera`, `transponder`, `heater` and
plain `load` switches, each but the first two kinds carrying a
`[[spacecraft.power.loads.devices]]` draw. An open switch stops the draw and the
function: unpowered wheels take no torque and spin down, torquers apply no
dipole, the camera takes no frames, an unpowered transponder leaves the link dark
(`NO TRANSPONDER`), and a heater stops warming its thermal node. The world
publishes `BSK_LINK_PDU_STATE_TLM` every frame and applies switch commands at
tick boundaries: a command stamped with frame F lands at the boundary after
frame F + 1, so the same decisions replay on the same ticks. When the battery is
empty and the bus draws more than the array gives, the undervoltage cutoff opens
every non-essential switch; it releases at `cutoff_release` charge.

The vehicle then runs two apps. `eps` owns the PDU: it sends the ground's
`EPS_SWITCH` commands (an essential switch needs `ARM` first; the flight
computer's switch never opens), sheds loads in `EPS.Shed` priority order when the
charge stays below a switch's threshold, closes them above its restore
threshold, and reports the bus in `EPS_HK_TLM`. A switch the cutoff opened joins the shed
set while shedding is on, so its restore threshold closes it. With shedding off it waits for
a ground command unless `EPS.Shed` `CutoffRestore` (the scenario's `cutoff_restore`,
default off) is set: autonomous recovery after an undervoltage event is a per-mission
choice, and the default leaves it to the ground. Load shedding belongs to `eps`, not LC:
it is a table-driven power rule, and one owner means a shed load cannot
be closed by a thermostat behind its back. `thermal` runs one thermostat per
`THERMAL.Setpoints` heater on the zone's gauge and asks `eps` to switch it;
`eps` refuses to close a heater it holds shed. The `load_shed`, `power_up` and
`heater_control` procedures drive both from COSMOS, and the instructor can
degrade the solar array or stick a switch open or closed.

### Recorder, payload and downlink

A scenario's `[recorder.<vehicle>]` runs NASA DS and FM. Each `[[...file]]` becomes
a DS destination that records its named packets (one in `every`) into `/cf/rec/`
and closes the file at `max_bytes` or `max_age_s` into `/cf/down/`; the DS
destination and filter tables are generated per vehicle. FM lists, deletes and
reports free space. NASA HK builds `OBC_SUMMARY_TLM` from copy tables generated
from `registry/summary.toml`, keeping only fields of apps the vehicle runs.

After a pass the `playback` procedure sends `DS_CMD` CLOSE_ALL and
`CF_PLAYBACK_DIR` for `/cf/down/` with class 2; the link service keeps each
delivered file under `downlink/<vehicle>/` in the flight record, and
`python -m sim.playback` (or `control recorded`) decodes them so the debrief
shows telemetry from out of contact at its onboard time.

`[payload.<vehicle>]` flies an imager: a Basilisk `simpleInstrument` writing a
`partitionedStorageUnit` with one partition per target, powered through a PDU
switch of kind `payload`. The `payload` app collects on `PAYLOAD_COLLECT` only
while FCS holds the target's pointing mode with a valid reference and an attitude
error within `max_error_deg`, and stops on pointing lost, a silent instrument,
full storage, power lost, `max_collect_s` or `PAYLOAD_CMD` STOP. Each collection
becomes `/cf/products/<target>_<n>.img`; once CF has delivered and deleted the
file the app frees its bits. The instructor can fail a storage partition
(`partition_fail`) or stick the instrument off (`stuck_off`).

CF's class 2 timers ride out a short outage: ACK and NAK every 5 s up to 12
times, and a 120 s inactivity limit (`orrery_defs/tables/cf_def_config.c`).
The timers count CF wake-ups at 10 Hz of host time, so a run paced at 1 gives
them 60 s of outage; an unpaced run shortens that by its speed-up.

## Networking

Services find each other by name (`world`, `link`, `render`, `fsw-0`, …). The world binds
each spacecraft's simulation link; a slot's core connects to `tcp://world:<port>`.

The `link` service publishes every slot's ground ports (downlink 5050+2n, uplink
5051+2n, CFDP 5060 for slot 0 and 5300+n for the rest) to the host, where COSMOS's
`SAT_<NAME>_INT` and `CFDP_<NAME>_INT` interfaces dial them. Each emulator dials its spacecraft's `gs_tcp` on the radio ports
(5400+2n, 5401+2n) and `cf_tcp` on 5500+n of the flight computer that hosts the slot,
which publishes no ports. It reads the world's access result
from the truth channel (`tcp://world:5590+20n`) once per tick and publishes its own
state (`5592+20n`), which the truth gateway relays as `LINK_STATE_TLM`. A frame is
judged when it is complete, by the state of the newest tick the emulator has read;
out of contact it is dropped, never queued. The emulator is the ground station: it puts
the vehicle's ground command count on every command it sends, whichever ground client
wrote it, so COSMOS, procedures and scenario uplinks share one count per vehicle. Ground
clients send commands unnumbered. A command dropped out of contact still spends its count,
so the spacecraft refuses the next one until the ground resyncs: `GS_TCP_RESYNC` from any
client, or `python -m control resync <vehicle>` (a `resync` inject or `[[events]]` action),
which has the station send `GS_TCP_RESYNC` itself at the next tick. CFDP PDUs cross the same way, so a file
transfer stalls during an outage and CF's own retransmission finishes it afterwards. `python -m control contact <vehicle>
<mode>` sets the link mode (`enforce`, `force-link`, `outage`, `uplink-loss`,
`downlink-loss`) in the world, which sends each emulator a `LINK_ORDER` (mode,
paused) on the truth channel ahead of every access row; the mode takes effect at
the next tick and is logged with it. While the run is paused the emulator stops
reading the ground's uplink and CFDP sockets, so commands sent meanwhile wait in
the socket and cross in order on resume.

A station link's `rate_steps` caps the downlink at the rate of the highest step
whose margin over `min_cnr_db` holds. The emulator earns bits at that rate each
tick and sends what they cover: telemetry beyond a 32 KiB transmitter buffer is
dropped, CFDP PDUs wait in the queue, and the queue is dropped at loss of
signal. `LINK_STATE_TLM` reports the rate, queued bytes, dropped frames and
utilisation, and `gs_tcp`'s `GS_TCP.Filter` table, loadable from the ground,
sends each telemetry packet one in N or not at all.

Every frame and PDU that passes is in flight for the one-way delay: the light time
over the slant range to the best station, which the world puts in each access row
(`LightTimeS`), or the instructor's override. When a whole frame leaves its sender
the emulator stamps it to arrive at that tick's sim time plus the delay, never
before the frame ahead of it in its direction, and releases it on the first tick
whose sim time reaches it; frames already in flight arrive whatever the link does
meanwhile. The downlink order is open check, transmitter buffer, then flight. A
pause freezes frames in flight and the pace scales them, since only ticks release
them. `LINK_STATE_TLM` reports the delay, the frames in flight each way and the
next uplink arrival; at the start of a tick that reaches an uplink arrival the
world orders the release, waits for the emulator to confirm it and gives `gs_tcp`
a second, so the command lands on the same frame in every run. Scenario uplinks,
COSMOS and procedures share the queue; the truth stream is never delayed. `python
-m control delay <vehicle> --fixed <s> | --scale <k>` (a `delay` inject or
`[[events]]` action; neither option restores the light time, `--scale 0` turns the
delay off) overrides it from the next tick, and the console's space-link panel shows
the delay in force. CF's and the COSMOS CFDP engine's ACK, NAK and inactivity timers
grow by twice the longest round trip the scenario's orbits allow
(`sim/light_time.py`), which makes the round trip a firmware input. The link log
names each command's send and arrival times.

## A run

1. **Plan.** `control` validates the scenario, refuses it if it needs more slots
   than exist, and derives each spacecraft's app list, store sizes, startup table
   and ports.
2. **Firmware.** `control` requests each spacecraft's build from `firmware`.
3. **Boot.** `control` starts `render` (cameras only), then the run's link
   emulators, then `world`, then every spacecraft's core in its slot, and waits
   until each core reports its scenario startup table.
4. **Fly.** `control` watches every process. A process that exits early fails the
   run. `python -m control pause`, `resume` and `pace <rate|unpaced>` (and
   `POST /api/runs/<id>/pause`, `/resume`, `/pace`) reach the world through its
   run-control socket (`sim/run_control.py`) and apply at the next tick boundary.
   A paused world withholds the next tick, so every flight computer waits on the
   barrier; the hold counts toward neither the ack timeout nor the pace. Pace
   never changes what a tick computes, so the trajectory digest is unchanged.
   Each applied command is written to the world log and to `events.jsonl` in
   the flight record with its tick. Between frames cFE's clock runs on the
   flight computer's own clock; the next frame sets it back to simulation time.
5. **Instruct.** `python -m control inject <vehicle> <component> <fault> [value]`,
   `clear`, `note` and `contact` (and `POST /api/runs/<id>/inject` with the
   command as the body) reach the same socket. Components take the scenario's
   names (`rw1`, `thr1`, `imu`, `st`, `css1`, `mag`, `gnss`, `battery`, `fsw`);
   `GET /api/runs/<id>/components` lists them with their faults, and an unknown
   target is refused naming the valid ones. Wheel, CSS, magnetometer and battery
   faults use Basilisk's own fault states; sensor bias, noise and dropout on the
   IMU, star tracker and GNSS apply where orrery packs the sensor frame; a stuck
   thruster overrides the burn the flight software commands. `fsw app_kill`
   sends `SIM_FAULT` to the spacecraft's `bsk_link`, which deletes the app
   through cFE ES; `fsw reset` makes `control` restart the slot. A scenario's
   `[[events]]` (`sim/scenario_events.py`) schedule the same commands at a
   simulated time or on a condition, and apply at the start of the boundary,
   before live commands; `events.jsonl` marks each with `source` `scenario` or
   `instructor`, and `GET /api/runs/<id>/timeline` returns it with the events
   that have not fired. An `uplink` event names a command packet and, in
   `args`, its payload fields by EDS name (state names allowed); a `pointing`
   event sends `FCS_SET_POINTING` for a mode by name with its `params`. bskforge
   never sees `[[events]]` or `[[objectives]]`: a scenario lists them in
   `external_sections`, and orrery removes them before validating the rest.
6. **Finish.** The world ends at its duration, or at its next tick after a stop.
   `control` stops the rest, collects logs, frames and the world's report into
   a flight record, `flights/<scenario>-<time>/` in its volume, and returns
   every agent to idle. The record holds `samples.jsonl` (`sim/samples.py`:
   each spacecraft's truth, the FCS mode from its step ack and the pointing mode
   and error, every tick) and
   each spacecraft's flight software and link logs under `onboard/` and
   `link/`. `control` grades the record against the scenario's
   `[[objectives]]` (`sim/objectives.py`, `sim/grading.py`) and writes the
   grade into `report.json` beside the run status; the grade reads only the
   record, so the same record always gets the same grade.

## Data

`control`'s volume holds runs, flight records and frames. The world records a
flight track (`sim/track.py`) from Basilisk message recorders on the dynamics
task, one row for every dynamics step: each spacecraft's inertial state and
attitude, the Earth's orientation, the Sun and, when the ephemeris has it, the
Moon. Its header names the spacecraft, ground stations and cameras with their
body-frame boresights; ground access is written each time it changes. Control
copies the track from the world as the run flies and keeps it in the flight
record. Visualize asks control for exact rows around the time it shows, and
for trails as reduced paths: the recorded steps a line needs so that every
step lies within half a pixel of it. Agents return
logs, reports and frames over HTTP, so no two services share a volume. The
firmware store and build trees are `firmware`'s own volume. `console` reads
scenarios from its own volume and everything about runs from `control`.

Every image carries orrery's code and bskforge at its pinned tag. `compose.dev.yml`
mounts this checkout and the sibling `../bskforge` over them for local development;
`compose.gpu.yml` gives `render` the host GPU.

## Ground tools

`control` passes slot requests through to the flight computers
(`/api/slots/<n>`, `/log`, `/sha256`, `/restart`), so ground-side checks such as
`scripts/mission.sh` read a spacecraft's log and onboard files, and power-cycle
its core, without access to any container. A restart keeps the slot's
workspace, so the onboard store and the CDS survive it.

### Limits and procedures

COSMOS limits are generated, never written by hand. `registry/limits.toml` holds
every rule: state colours for enumerated items (FCS `MODE` `SAFE` is red) and
numeric bounds `[red_low, yellow_low, yellow_high, red_high]` for the rest. A
rule with a `scale` follows the scenario where physics sets the limit: wheel
speeds are fractions of the slowest wheel's `max_speed` (red is where FCS trips to
SAFE) and fuel is a fraction of the loaded `fuel_mass`; a vehicle that declares
neither takes the rule's `default`. Error and refusal counters go yellow at their
first count. On a vehicle with fault protection, LC housekeeping gains an
`AP<n>_<RULE>_STATE` and `_RESULT` item per rule, coloured by the registry's
`[actionpoint]` table; no timer requests LC housekeeping, so send `LC_SEND_HK`
to refresh it.

`codegen/emit_plugin.py` writes the colours into the STATE lines of
`<target>_tlm_def.txt` and the bounds into `<target>_tlm_limits.txt` beside it, one
per vehicle, from the scenario being flown. To change a limit, edit the registry row
(or the scenario) and fly: the run installs the changed plugin.

The same generation writes each vehicle's Script Runner procedures into
`targets/<target>/procedures/` from the templates in `codegen/procedures/`:
`safe_mode_entry`, `safe_mode_recovery`, `wheel_check`, `contact_pass` (run at
AOS: resyncs the ground command count, proves a NOOP, lists out-of-limits items)
`fcs_table_load` (builds, uploads, loads, validates and activates an FCS table;
`FCS_TABLE` and `FCS_TABLE_VALUES` in the script environment pick the table and
fields), `set_pointing` (sends a mode by name; `POINTING_MODE`,
`POINTING_PARAMS` and `POINTING_WAIT_S` in the environment), `detumble` (enters
DETUMBLE and waits for SAFE) and `momentum_unload` (starts an unload and waits
for it to complete; `UNLOAD_STOP=1` stops one). `safe_mode_entry`
sends `SafeCmd`; `safe_mode_recovery` ends SAFE and re-arms every fired
actionpoint whose condition has cleared. `lc_control` shows, enables or disables
actionpoints (`LC_ACTION`, `LC_RULE`) or resets LC's counters. `python -m sim.run_procedure SAT_CHIEF contact_pass` runs one without
the browser.

### COSMOS follows the scenario

COSMOS serves the targets of the scenario that flies. While the firmware builds, `control`
generates that scenario's plugin (`sim/cosmos_ground.py`, `codegen/emit_plugin.py`):
`SAT_<NAME>` and `TRUTH_<NAME>` per spacecraft, named after the vehicle, with its limits,
procedures and screens, and one `CFDP_<NAME>` engine, target and interface per spacecraft
in OpenC3's CFDP plugin, each dialling the vehicle's CFDP ground port on `link`. The gem
version ends in a digest of the generated files: if COSMOS already serves that gem, the
step only lists plugins; otherwise it replaces the orrery and CFDP plugins, about 50 s for
both on a two-spacecraft scenario and 66 s for twenty spacecraft, whose 60 targets and 20
engines add about 2 GB to COSMOS's operator. Replacing a plugin empties its targets'
current values. When the plugin is reused, every item of the run's targets still out of
limits from an earlier flight has its limits disabled and enabled again, which clears its
state until its packet next arrives; the values themselves stay until then and COSMOS
shows them as stale. CF numbers its transactions from 1 at every boot, so each engine
accepts a reused transaction id as a new transaction, and the step cancels every transaction
an engine holds open from an earlier flight. The run record's `cosmos` field (`state`
`ready`, `failed`, `absent` or `off`) and the `cosmos` log lines report the result.
COSMOS is never required: when it
does not answer the run flies without it, and boot waits for it at most 300 s. `control`
finds COSMOS at `OPENC3_URL`; `compose.cosmos.yml` points it at the COSMOS that
`scripts/cosmos_stack.sh` starts, whose gateway listens on the host's loopback only.

Generated plugins, rather than one target per slot with limits pushed through the API,
because a trainee reads `SAT_SPARROW`, not `SLOT_3`, in every tool, and because
procedures, screens and table layouts differ per vehicle; a slot-generic plugin would
still need per-run procedures. Installing at plan time keeps the deployment fixed: COSMOS
is reached over its HTTP API like any ground client and no container changes.
`cosmos_plugin/` holds the plugin for `pair_ops`, which `scripts/cosmos_stack.sh` installs
and `scripts/regen_defs.sh` rewrites from the EDS; the CFDP plugin gem is OpenC3's
(`ORRERY_CFDP_GEM`, default `cosmos_plugin/openc3-cosmos-cfdp-0.1.0.gem`), and without it
COSMOS has no CFDP route. No image carries the gem: `compose.cosmos.yml` mounts the
directory that holds it (`ORRERY_CFDP_GEM_DIR`, default `cosmos_plugin/`) into `control`.

## Kubernetes

Each service maps to a Deployment and a Service; the flight computers map to a
StatefulSet, whose pod ordinal is the `fsw-<i>` index (`ORRERY_FSW_INDEX` falls
back to the hostname's ordinal). The ground ports are the `link` Service's.
No volume is shared between pods.
