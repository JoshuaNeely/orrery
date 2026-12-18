# orrery

orrery is a build-your-own-satellite simulator. You describe spacecraft in a
TOML scenario file; orrery flies them with NASA cFS flight software in closed
loop against a Basilisk physics simulation, with OpenC3 COSMOS as the ground
station and scryer rendering what the cameras see.

Each spacecraft runs its own cFS core in a flight slot, with its own ground
link. One Basilisk process (the *world*) simulates every spacecraft and steps
only when every flight computer has acknowledged the tick (lockstep). Ports,
COSMOS targets, command and telemetry definitions, startup tables and
acceptance checks are all generated from the scenario and the registries, so
the simulation, the flight software and the ground station agree on what was
built.

## Quick start

Requirements: Linux or macOS with **Docker** and **[uv](https://docs.astral.sh/uv/)**.
The build fetches and pins cFS, COSMOS, Basilisk and scryer itself.
New to scenarios? Start with [docs/your_first_mission.md](docs/your_first_mission.md).

```bash
git clone https://github.com/stephen-ritter/orrery && cd orrery

docker compose build                       # build the images (once, and after source or EDS changes)
docker compose up -d                       # start the services
open http://localhost:8470                 # the console: edit, fly and watch scenarios

uv run python -m control run pair_ops      # or from a terminal: fly 2 spacecraft to the end
uv run python -m control up pair_ops --until-stopped   # fly until `control down`
uv run python -m control status            # services, flight slots, the active run
uv run python -m control down              # stop; the world prints its trajectory digest
```

The images carry everything a run needs: Basilisk, bskforge at the tag
`pyproject.toml` pins, the cFS core at `cfs_mission/cfs.lock`'s pin and the
console. A fresh machine needs only the two commands above; no sibling checkout,
editable install or `compose.dev.yml` is involved.

Optional ground station:

```bash
scripts/cosmos_stack.sh    # fetch COSMOS at the cosmos.lock pin, start it, load the
                           # orrery plugin; then open http://localhost:2900
docker compose -f compose.yml -f compose.cosmos.yml up -d   # let runs install their targets
```

COSMOS's CFDP route (file uplink and playback from COSMOS) needs OpenC3's
`openc3-cosmos-cfdp` plugin gem, version 0.1.0. It is under OpenC3's Evaluation
and Educational licence, so orrery neither commits it nor puts it in an image:
get it from OpenC3 and put `openc3-cosmos-cfdp-0.1.0.gem` in `cosmos_plugin/`, or
set `ORRERY_CFDP_GEM_DIR` to the directory that holds it; `compose.cosmos.yml`
mounts that directory into `control`. A `control` run on the host reads the file
named by `ORRERY_CFDP_GEM` instead. Without the gem runs fly with no CFDP from
COSMOS, and lessons that grade a downlinked file fail.

For development, `scripts/compose.sh` runs `docker compose` with every overlay a
workstation needs: `compose.dev.yml`, and `compose.cosmos.yml` whenever COSMOS's
network exists. Without `compose.cosmos.yml` control cannot reach COSMOS, so runs
neither install their targets nor update the CFDP engines.

```bash
scripts/compose.sh up -d   # docker compose -f compose.yml -f compose.dev.yml -f compose.cosmos.yml up -d
scripts/compose.sh build   # after flight-software or EDS changes
```

## How a launch works

`compose.yml` declares a fixed set of long-running services; nothing in it
changes per scenario, and no service starts containers. Flying a scenario
starts processes inside them ([docs/architecture.md](docs/architecture.md)):

| Service | Does |
| --- | --- |
| `control` | plans and runs each flight; the API the console and `python -m control` use |
| `console` | the web app: scenario editing and validation; forwards runs to `control` |
| `firmware` | builds each spacecraft's cFS firmware on request and keeps it by stamp |
| `fsw-<i>` | a flight computer: runs one cFS core per flight slot it owns |
| `world` | the Basilisk world and the truth gateways |
| `link` | one ground link emulator per spacecraft: the space link between COSMOS and `gs_tcp` and `cf_tcp`, on the ground ports |
| `render` | scryer, for scenarios with `[[camera]]` |

A run goes: **plan** (each spacecraft's slot, ports, app list, startup table
and the scenario's store header), **firmware** (the firmware service builds
what its store does not already hold, stamped by a hash of the flight-software
source plus those generated inputs), **boot** (renderer, link emulators, world,
then each core on its own build, startup table and ports), **fly**, and **finish** (the world
log, report and camera frames become a flight record in `control`'s volume).

Spacecraft *n* in block order flies in slot *n*. `fsw-<i>` owns slots
`i*K … i*K+K-1`, where `K` is its `ORRERY_FSW_SLOTS`; add flight computers or
slots in `compose.yml` to fly larger scenarios. The render service uses Mesa's
software rasterizer, so no GPU is required; `compose.gpu.yml` passes a host GPU.
`compose.dev.yml` runs this checkout's Python code in the services without a
rebuild.

`scripts/mission_build.sh` compiles the flight software in this checkout, using
the firmware image's toolchain.

## Features

Every feature below is covered by `bash scripts/verify.sh`: offline tests, the
build, a live smoke flight (`scripts/smoke.sh`: chief, pair_ops and a graded
lesson, unpaced, about two minutes) and an end-to-end mission
(`scripts/mission.sh`, about five minutes). GitHub Actions
(`.github/workflows/offline.yml`) runs only the offline tier and the console's
web checks; the live tiers need the Docker services, so run them on a
workstation with `scripts/verify.sh --only smoke` or the full sequence.

- **Fleets from one file.** Each `[[spacecraft]]` block gets its own flight
  slot, firmware, ports and COSMOS targets. A run until stopped ends at a tick
  boundary and prints the digest.
- **Closed-loop flight software.** Attitude control with a supervisor that
  detects faults, rejects invalid commands and recovers. Burn requests are
  validated before they reach the simulation. Stored command sequences (NASA's
  unmodified `sc` app) run onboard on the simulation clock with whole-second
  time tags; the ground builds the tables against the EDS dictionary, the
  spacecraft rejects malformed ones, and entries already in the past are skipped.
- **Tunable flight software.** FCS gains and supervisor limits are cFE tables
  with per-spacecraft defaults from the scenario; operators load, validate,
  activate and dump them from COSMOS (`docs/architecture.md`).
- **Fuel-limited thrust.** Thrusters are allocated per tick; a declared tank
  drains as they fire, and the simulation reduces or withholds thrust the
  remaining fuel cannot cover. The spacecraft has no fuel sensor; fuel is
  reported on the truth stream.
- **Orbital transfers.** Hohmann transfers are flown from the ground as the same
  burn commands an operator sends, and verified from the resulting orbit. The
  flight software executes primitives; the ground composes maneuvers.
- **Separate flight and truth telemetry.** Flight telemetry reports what the
  spacecraft commanded; the truth stream reports what the simulation applied.
- **Cameras.** scryer renders each camera's view; limb and horizon estimators
  turn pixels into planet vectors, so the bus carries knowledge, not images.
  Recorded images are downlinked byte-identical by name from the onboard
  store's manifest, and transfers resume after link interruptions.
- **Onboard knowledge versus truth.** Modelled GNSS and star tracker publish
  estimates (`NavState`, `AttitudeState`); checks require them to differ from
  truth at sensor scale and agree within the declared uncertainties.
- **Equipment handshake.** Every tick the flight software compares the
  scenario's declared equipment, its build-time registry and the data on the
  bus, and reports differences. A registry mismatch halts the mission.
- **Determinism.** Version pins fix inputs across sessions; frame-stamped
  commands remove arrival-time effects. Paired runs within a session must give
  identical trajectory digests (a hash of `(tick, |omega|)`, defined in
  `sim/lockstep.py`): two identical runs match, a contact run matches its plain
  counterpart, a scheduled run repeats itself, and camera traffic leaves the
  digest unchanged. Each core boots the build whose provenance stamp the
  firmware service computed for its inputs.

## Data paths and ports

**Truth never passes through cFS.** Simulation truth goes world → truth
gateway (`sim/truth_gateway.py`) → COSMOS target `TRUTH_<vehicle>`. Spacecraft
knowledge goes noisy sensors → `bsk_link` → cFS bus → flight software →
`gs_tcp` → link emulator → COSMOS target `SAT_<vehicle>`. The telemetry socket is outbound only:
inbound bytes are counted, refused and logged. See
[docs/data_provenance.md](docs/data_provenance.md).

**Ground contact.** The space link lives on the ground. COSMOS connects to the
`link` service, whose emulator for each spacecraft passes whole CCSDS frames to
and from that spacecraft's `gs_tcp` only while the link is open, and drops them
otherwise; nothing is queued. A spacecraft that references a `[[ground_station]]`
is in contact while that station's horizon, and with a `[[spacecraft.link]]`
Basilisk's `LinkBudget` margin, allow; the world sends that result every tick and
the emulator applies it at the tick. A spacecraft with no station is always in
contact. `python -m control contact <vehicle|all>
<enforce|force-link|outage|uplink-loss|downlink-loss>` sets the instructor mode,
applied by the world at the next tick; every run starts in `enforce`. The truth stream is
never gated: it carries the access result (`CONTACT_STATE_TLM`) and the
emulator's state (`LINK_STATE_TLM`) through every outage. The flight software
sees only its transponder (`BSK_LINK_TRANSPONDER_STATE_TLM`: carrier lock, a
noisy CNR estimate, receiver state), which loses lock under `outage` and
`uplink-loss` and locks under `force-link`, from the tick after the emulator
applies the mode.
Every frame that passes is in flight for the one-way light time to the best
station (`python -m control delay` overrides it), so a command lands on a later
tick than it was sent and the lunar lesson `lesson_lunar_delay` waits seconds
for each answer.

**Instructor faults and lessons.** `python -m control inject chief rw1 fail`
stops a reaction wheel at the run's next tick; `clear chief rw1` restores it.
Wheels, thrusters, the IMU, star tracker, sun sensors, magnetometer, GNSS
receiver, battery and flight software apps take faults, named as the scenario
names them (`python -m control components` lists them). A scenario's
`[[events]]` schedule the same commands at a time or on a condition, so a
lesson is a scenario file: `python -m control run lesson_wheel_failure`. Every
command is logged with its tick and its source in the flight record's
`events.jsonl`; `python -m control timeline` prints it.

| Command (`python -m control …`) | Does, from the active run's next tick |
| --- | --- |
| `pause`, `resume` | hold the world before its next tick; resume at that tick |
| `pace <rate\|unpaced>` | sim seconds per wall second; never changes the trajectory |
| `inject <vehicle> <component> <fault> [value]` | apply a fault; `components` lists what takes which |
| `clear <vehicle> <component> [fault]` | clear one fault, or every fault on the component |
| `contact <vehicle\|all> <mode>` | link mode: `enforce`, `force-link`, `outage`, `uplink-loss`, `downlink-loss` |
| `delay <vehicle> --fixed <s> \| --scale <k>` | override the one-way link delay; neither option restores the light time |
| `resync <vehicle>` | the ground station resyncs the vehicle's command count |
| `note <text>` | put an instructor note on the timeline |
| `plan <scenario>`, `build <scenario>` | where each spacecraft flies and whether its firmware is built; build it |
| `grade [flight]`, `recorded [flight]`, `timeline` | a flight's grade, its played-back recorder telemetry, its commands |

The console's run page has the time controls, faults, notes and link modes.
Lessons in `sim/scenarios/`: `lesson_wheel_failure`,
`lesson_wheel_failure_pyramid`, `lesson_detumble`, `momentum_unload`,
`momentum_unload_drag`, `lesson_power`, `power_link_drill`, `lesson_payload_ops`,
`module_telemetry`, `lesson_lunar_delay` and `fault_protection_overspeed`.

**Scenario sections orrery reads.** bskforge builds the physics from a
scenario; orrery owns the sections a scenario lists in `external_sections`:

| Section | What it adds |
| --- | --- |
| `[[events]]` | faults, link modes, delays, uplinks and pointing commands at a time or on a condition |
| `[[objectives]]` | what the trainee must achieve; the flight is graded against them |
| `[pdu.<vehicle>]` | power switches for the vehicle's loads ([architecture](docs/architecture.md#power-and-thermal)) |
| `[recorder.<vehicle>]`, `[payload.<vehicle>]` | onboard recording and an imager ([architecture](docs/architecture.md#recorder-payload-and-downlink)) |
| `[[telemetry.<vehicle>]]` | any Basilisk module's output as COSMOS telemetry ([adding a scenario](docs/adding_a_scenario.md#telemetry-from-a-module-added-by-class)) |
| `[fault_protection.<vehicle>]` | LC fault-protection rules ([architecture](docs/architecture.md#fault-protection)) |

Pointing modes are bskforge's `[[spacecraft.fsw.modes]]`
([architecture](docs/architecture.md#pointing-modes-and-authority)).

**Objectives and grading.** A scenario's `[[objectives]]` say what the trainee
must achieve: a quantity kept within a bound (`limit`), held under a threshold
for long enough (`hold`), or back under it soon enough after a named
`[[events]]` entry (`recover`), safe-mode entries, rejected ground commands and
files downlinked. Each has an id, a description, a spacecraft, and a weight or
`required = true`. After the run, control grades the flight record against
them and stores the grade in `report.json`; `python -m control grade [flight]`
prints it, `GET /api/flights/<name>/grade` returns it, and the console shows it
on the run and flight pages. The grade is separate from the run status, which
says only how the run ended. Grading reads only the record, so
`python -m control grade --regrade` or `python -m sim.grading <record dir>`
gives the same grade again.

**Debrief.** One timeline per flight, built from the record alone: commands,
faults, link modes, pauses and notes from `events.jsonl`; FCS mode changes,
safe-mode entries, LC actionpoints, RTS starts, slews, table loads and command
rejects from the onboard event log; the link opening and closing; each
objective where it was decided; and limit crossings of the sampled wheel
speed, battery and fuel against `registry/limits.toml`.
`GET /api/flights/<name>/timeline` returns it with the plotted series, and
`python -m sim.debrief <record dir>` prints it. In the console, the Debrief
button on a flight record opens it beside the Visualize globe: filter it by
spacecraft, category and severity, select an entry or click a plot to move the
globe and plots to that moment, and play back to follow the current entry.

**Downlink traffic.** `[[downlinks]]` queues data on a station link and drains
it only while the station is in view. `BSK_LINK/DownlinkState` reports the
request, delivered rate, queued bits and cumulative counters. The flight
software sees neither the queue nor the access result.
`sim/scenarios/downlink_probe.toml` tests this offline.

Ports for the spacecraft in slot 0; slot *N* adds `2N` to the ground ports and
`20N` to the link ports (`sim/fleet.py`). The ground ports (on the
`link` service) and truth ports are published on the host; the rest stay on the
services' network.

| Port | Side | What |
| --- | --- | --- |
| `5050` | TCP (cFS → ground) | telemetry from the link emulator; inbound bytes discarded; frames dropped while the downlink is closed |
| `5051` | TCP (ground → cFS) | commands to the link emulator; frames dropped while the uplink is closed |
| `5060` | TCP (ground ↔ cFS) | CFDP PDUs to and from the link emulator (slot *N*: `5300+N`); dropped in a closed direction |
| `5400` / `5401` | TCP (link ↔ cFS) | `gs_tcp` downlink and uplink on the flight computer, reached only by the link emulator |
| `5500` | TCP (link ↔ cFS) | `cf_tcp` on the flight computer (slot *N*: `5500+N`), reached only by the link emulator |
| `5592` | ZMQ PUB (link → ground) | link emulator state → truth gateway → `LINK_STATE_TLM` |
| `5580` | ZMQ PUB (sim → cFS) | sensor frames (EDS-encoded, biased and noisy) |
| `5581` | ZMQ PULL (cFS → sim) | effector commands into the simulation (`bsk_link`): wheel torques, burns |
| `5590` | ZMQ PUB (sim → ground) | truth state → truth gateway → `TRUTH_<vehicle>` |
| `5591` | ZMQ PUB (sim) | echo of the applied torque, frame-matched |
| `5150` | TCP (ground) | truth gateway server: telemetry only, inbound refused; carries state, contact state and link state; never gated |
| `5556` | TCP (sim ↔ renderer) | vizInterface scene socket: scryer binds, the world connects and receives rendered camera views |
| `2900` | HTTP | COSMOS web UI and JSON-RPC API |

```mermaid
flowchart LR
  WORLD["world: one Basilisk process,<br/>all spacecraft, one clock"]
  VEH["spacecraft: cFS flight software<br/>+ bsk_link"]
  REND["scryer renderer"]
  GW["truth gateway"]
  LINK["link emulator"]
  subgraph GS["COSMOS ground station"]
    SAT["SAT_&lt;vehicle&gt;<br/>what the spacecraft knows"]
    TRT["TRUTH_&lt;vehicle&gt;<br/>simulation truth"]
  end
  WORLD -- "sensors :5580, biased + noisy" --> VEH
  WORLD -- "scene state :5556" --> REND
  WORLD -- "truth :5590" --> GW -- ":5150, COSMOS connects" --> TRT
  VEH -- "telemetry :5400" --> LINK -- ":5050, in contact" --> SAT
  SAT -. "commands :5051" .-> LINK -. ":5401, in contact" .-> VEH
  WORLD -- "access, every tick" --> LINK
  VEH -- "effector commands :5581" --> WORLD
  REND -- "rendered camera views" --> WORLD
```

The world waits for an ack from every spacecraft each tick, so the whole fleet
advances together. The tick rate is the scenario's `[simulation.dt] fsw`, which
also sets Basilisk's flight-software task rate.

## The mission check

`bash scripts/mission.sh` flies one spacecraft on
`sim/scenarios/camera_downlink.toml` through every feature in one run, checks
each from what the spacecraft and ground actually reported, and writes one
report (`state/mission/bundle.json`). It takes about 4.5 minutes.

| Feature | Evidence |
| --- | --- |
| `boot identity` | boot markers, sensor frames on the link, camera housekeeping |
| `attitude control` | no torque before enable, torque after; an `FCS.Gains` table loaded from the ground changes the torque from the frame FCS names |
| `table management` | a bad `FCS.Limits` image refused naming its field, a dump that reads back the active gains, a lower `WheelLimit` that trips the loop |
| `command check` | accepted commands, both rejection modes, a resync, then an obeyed command |
| `commanded imaging` | trigger pulses and recorded frames; both counters moved |
| `store inventory` | the manifest's file count matches the spacecraft's counters |
| `file downlink` | one frame downlinked: size, `txn_stat=0`, and a hash taken onboard before the request |
| `scheduled actions` | an ATS uploaded, loaded, validated, activated and run, activating a gain table at its scheduled time |
| `comms recovery` | link cut and restored; the next request succeeds without a restart |
| `scope` | declared equipment versus what the console names and the link carries |
| `reboot recovery` | a new boot stamp, counted commands, camera answering again |

Order matters: attitude runs before the command check because the command
check's `FCS_ENABLE` is what produces torque. The world runs unpaced because
every criterion is in simulation time. The check always stops any active run
first.

## Run state

`control` keeps runs and flight records in its volume; `python -m control
flights` lists them and the console shows them. Every run starts each core on a
fresh copy of its firmware, so a spacecraft boots with an empty onboard store.
Locally, `state/` (gitignored) holds check logs and the mission report.

## Parts registry

The scenario lists each spacecraft's hardware; `registry/parts.toml` defines
what each part means in flight software and on the ground: link topic, EDS
container, MsgId, events and acceptance check. Adding a registered part is a
scenario edit; headers, frame tables, COSMOS definitions and checks are
generated, and the flight software needs no C changes.
[docs/adding_a_sensor.md](docs/adding_a_sensor.md) covers adding a new part
type.

## Layout

| Path | Contents |
| --- | --- |
| `sim/` | Basilisk simulation and lockstep loop: `forge_scenario/` builds the world from `scenarios/*.toml`, `lockstep.py` is the tick barrier, `truth_gateway.py` serves truth and `link_emulator.py` the space link per spacecraft |
| `sim/scenarios/` | example scenarios: `pair_ops.toml` (two spacecraft), `chief.toml` (one), `burn.toml`, `fuel.toml`, `hohmann.toml` (thrust and fuel), and more |
| `cfs_mission/` | cFS mission: orrery apps (`fcs`, `bsk_link`, `gs_tcp`, `tick_sch`, …), mission defs, and config for upstream apps (`sc`, `cf`, `lc`); the cFS core is fetched to `cfs.lock`'s pin |
| `registry/` | `parts.toml` (parts: byte layout, identity, required app, acceptance check) and `apps.toml` (apps cFE can start) |
| `codegen/` | generators for COSMOS definitions, the ICD workbook, C tables, startup tables, app lists and store headers |
| `edslink/` | the mission EDS compiled to an EdsLib runtime database and Python binding |
| `cosmos_plugin/` | the COSMOS plugin: `SAT_<vehicle>` and `TRUTH_<vehicle>` targets, screens, interfaces |
| `control/` | the control service and its terminal client (`python -m control`) |
| `services/` | the agents inside the firmware, flight-computer, world, link and render services |
| `console/` | the web console (FastAPI backend, Vue app in `console/web`) |
| `scripts/` | `cosmos_stack.sh`, `compose.sh` (docker compose with the workstation overlays), `smoke.sh` (live smoke flight), `mission.sh` (end-to-end check), `verify.sh` (all checks) |
| `docs/` | [architecture](docs/architecture.md), [your first mission](docs/your_first_mission.md), [adding a scenario](docs/adding_a_scenario.md), [adding a sensor](docs/adding_a_sensor.md), [adding a spacecraft](docs/adding_a_spacecraft.md), [what the scenario decides](docs/what_the_scenario_rules.md), [data provenance](docs/data_provenance.md), and `ICD.xlsx` (generated interface control document) |
| `tests/` | offline tests: units, wire formats, codegen idempotence, trajectory baselines |
| `docker/` | image recipes, built by `docker compose build` |
