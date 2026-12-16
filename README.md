# orrery

orrery is a build-your-own-satellite simulator. You describe spacecraft in a
TOML scenario file; orrery flies them with NASA cFS flight software in closed
loop against a Basilisk physics simulation, with OpenC3 COSMOS as the ground
station and scryer rendering what the cameras see.

Each spacecraft runs its own flight-software container with its own ground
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

scripts/fleet.sh up sim/scenarios/pair_ops.toml       # build if needed, launch 2 spacecraft
scripts/fleet.sh status sim/scenarios/pair_ops.toml   # containers, world log, last flight record
scripts/fleet.sh run sim/scenarios/pair_ops.toml      # launch, fly the duration, save results, stop
scripts/fleet.sh down                                 # stop; the world prints its trajectory digest
```

Optional ground station:

```bash
scripts/cosmos_stack.sh    # fetch COSMOS at the cosmos.lock pin, start it, load the
                           # orrery plugin; then open http://localhost:2900
```

## How a launch works

`scripts/fleet.sh` is the entry point. It derives ports from the scenario,
writes each spacecraft's startup table and app list, starts `compose.yml`, and
waits until each spacecraft logs that it booted its own startup table on its
own ports. Two init services run first:

1. **`mission`** builds `orrery-cfs:dev`, fetches the cFS core pinned by
   `cfs_mission/cfs.lock`, builds each spacecraft's firmware
   (`cfs_mission/mission/build-<vehicle>`) from the app list its scenario
   implies, and stamps it with a hash of its sources. Unchanged builds are
   reused, and earlier builds are cached by stamp, so returning to a
   scenario swaps its firmware back in instead of compiling
   (`scripts/firmware_cache.sh`).
2. **`sync`** builds the Basilisk image, installs `uv.lock` into the engine
   volume, and builds the EdsLib Python binding.

A scenario with `[[camera]]` also starts **`render`**: scryer, built into
`orrery-render:dev` at the commit `scryer.lock` pins, and staged by
`scripts/renderer.sh`. It renders headless with Mesa's software rasterizer, so
no GPU is required. `RENDER_GPU=dri` or `RENDER_GPU=nvidia` passes a host GPU to
the container, and `RENDERER=scryer-host` runs a local scryer build instead.

`fleet.sh run` (or `fleet.sh wait` for a fleet started elsewhere) copies the
world log, camera frames and a flight record to `state/flights/<stem>-<utc>/`
before teardown, because the frames live inside the world container.

Running `docker compose up` directly needs the host ids exported, and skips the
checks `fleet.sh` performs:

```bash
export ORRERY_UID="$(id -u)" ORRERY_GID="$(id -g)"
```

`scripts/mission_build.sh` builds the flight software on its own.

## Features

Every feature below is covered by `bash scripts/verify.sh`: offline tests, the
build, and an end-to-end mission (`scripts/mission.sh`, about five minutes).

- **Fleets from one file.** Each `[[spacecraft]]` block gets its own container,
  ports and COSMOS targets. Names not in `compose.yml` get generated services.
  `DURATION=inf` runs until `down`, which stops at a tick boundary and prints
  the digest.
- **Closed-loop flight software.** Attitude control with a supervisor that
  detects faults, rejects invalid commands and recovers. Burn requests are
  validated before they reach the simulation. Stored command sequences (NASA's
  unmodified `sc` app) run onboard on the simulation clock with whole-second
  time tags; the ground builds the tables against the EDS dictionary, the
  spacecraft rejects malformed ones, and entries already in the past are skipped.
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
  digest unchanged. Launches refuse firmware whose provenance stamp does not
  match the tree.

## Data paths and ports

**Truth never passes through cFS.** Simulation truth goes world → truth
gateway (`sim/truth_gateway.py`) → COSMOS target `TRUTH_<vehicle>`. Spacecraft
knowledge goes noisy sensors → `bsk_link` → cFS bus → flight software →
`gs_tcp` → COSMOS target `SAT_<vehicle>`. The telemetry socket is outbound only:
inbound bytes are counted, refused and logged. See
[docs/data_provenance.md](docs/data_provenance.md).

**Ground contact.** A spacecraft that references a `[[ground_station]]` has its
link gated by that station's horizon, and, with a `[[spacecraft.link]]`, by
Basilisk's `LinkBudget` margin. Out of contact, `gs_tcp` sends no telemetry and
refuses uplink, and the flight software is not told. The truth stream keeps
reporting contact state. `scripts/fleet.sh link-contact <vehicle|all>
<enforce|force-link>` bypasses contact with a flag file re-read about once a
second; `fleet.sh down` removes it, and COSMOS shows it as `LINK_STATE_TLM` on
the truth target. A spacecraft with no station is always in contact. The
horizon cycle is not covered by a live check, only by offline tests.

**Downlink traffic.** `[[downlinks]]` queues data on a station link and drains
it only while the station is in view. `BSK_LINK/DownlinkState` reports the
request, delivered rate, queued bits and cumulative counters. The flight
software sees neither the queue nor the contact state.
`sim/scenarios/downlink_probe.toml` tests this offline.

Ports for the first spacecraft (`chief`); block *N* adds `2N` to the ground
ports and `20N` to the link ports (`sim/fleet.py`).

| Port | Side | What |
| --- | --- | --- |
| `5050` | TCP (cFS → ground) | `gs_tcp` telemetry; inbound bytes refused; silent out of contact |
| `5051` | TCP (ground → cFS) | `gs_tcp` commands; refused out of contact |
| `5580` | ZMQ PUB (sim → cFS) | sensor frames (EDS-encoded, biased and noisy) |
| `5581` | ZMQ PULL (cFS → sim) | effector commands into the simulation (`bsk_link`): wheel torques, burns |
| `5590` | ZMQ PUB (sim → ground) | truth state → truth gateway → `TRUTH_<vehicle>` |
| `5591` | ZMQ PUB (sim) | echo of the applied torque, frame-matched |
| `5150` | TCP (ground) | truth gateway server: telemetry only, inbound refused; carries state, contact state and link state; silent out of contact |
| `5556` | TCP (sim ↔ renderer) | vizInterface scene socket: scryer binds, the world connects and receives rendered camera views |
| `2900` | HTTP | COSMOS web UI and JSON-RPC API |

```mermaid
flowchart LR
  WORLD["world: one Basilisk process,<br/>all spacecraft, one clock"]
  VEH["spacecraft: cFS flight software<br/>+ bsk_link"]
  REND["scryer renderer"]
  GW["truth gateway"]
  subgraph GS["COSMOS ground station"]
    SAT["SAT_&lt;vehicle&gt;<br/>what the spacecraft knows"]
    TRT["TRUTH_&lt;vehicle&gt;<br/>simulation truth"]
  end
  WORLD -- "sensors :5580, biased + noisy" --> VEH
  WORLD -- "scene state :5556" --> REND
  WORLD -- "truth :5590" --> GW -- ":5150, COSMOS connects" --> TRT
  VEH -- "telemetry :5050" --> SAT
  SAT -. "commands :5051" .-> VEH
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
| `attitude control` | no torque before enable, torque after; gains inferred from 24 frames |
| `command check` | accepted commands, both rejection modes, a resync, then an obeyed command |
| `commanded imaging` | trigger pulses and recorded frames; both counters moved |
| `store inventory` | the manifest's file count matches the spacecraft's counters |
| `file downlink` | one frame downlinked: size, `txn_stat=0`, and a hash taken onboard before the request |
| `scheduled actions` | an ATS uploaded, loaded, validated, activated and run, applying a gain the ground never commanded |
| `comms recovery` | link cut and restored; the next request succeeds without a restart |
| `scope` | declared equipment versus what the console names and the link carries |
| `reboot recovery` | a new boot stamp, counted commands, camera answering again |

Order matters: attitude runs before the command check because the command
check's `FCS_ENABLE` is what produces torque. The world runs unpaced
(`ORRERY_PACE_ARG=`) because every criterion is in simulation time. The check
always tears down any running fleet first.

## Fleet state

orrery keeps working files in `state/` (gitignored): pid files, logs,
generated compose overlays, renderer records and the mission report. Containers
see it as `/state`. `fleet.sh down` removes per-run files; `STATE_DIR=<path>`
moves it.

**Each spacecraft boots with an empty onboard store.** `/cf/img` and its
manifest live in the host build tree and survive `down`, so
`scripts/store_stage.sh` empties them before boot. Both `fleet.sh up` and each
spacecraft's `container-start` call it, so containers started outside `up` are
covered. To keep a seeded store, run `FRESH_STORE=0 fleet.sh up <scenario>`; this
writes `cf/KEEP_STORE` for that scenario only, and `fleet.sh down` removes it.
`scripts/store_stage.sh status` shows what a boot would find.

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
| `sim/` | Basilisk simulation and lockstep loop: `forge_scenario/` builds the world from `scenarios/*.toml`, `lockstep.py` is the tick barrier and contact link, `truth_gateway.py` serves truth per spacecraft |
| `sim/scenarios/` | example scenarios: `pair_ops.toml` (two spacecraft), `chief.toml` (one), `burn.toml`, `fuel.toml`, `hohmann.toml` (thrust and fuel), and more |
| `cfs_mission/` | cFS mission: orrery apps (`fcs`, `bsk_link`, `gs_tcp`, …), mission defs, and config for unmodified upstream apps (`sc`, `cf`, `sch_lab`); the cFS core is fetched to `cfs.lock`'s pin |
| `registry/` | `parts.toml` (parts: byte layout, identity, required app, acceptance check) and `apps.toml` (apps cFE can start) |
| `codegen/` | generators for COSMOS definitions, the ICD workbook, C tables, startup tables, app lists and compose overlays |
| `edslink/` | the mission EDS compiled to an EdsLib runtime database and Python binding |
| `cosmos_plugin/` | the COSMOS plugin: `SAT_<vehicle>` and `TRUTH_<vehicle>` targets, screens, interfaces |
| `scripts/` | `fleet.sh` (entry point), `cosmos_stack.sh`, `mission.sh` (end-to-end check), `verify.sh` (all checks) |
| `docs/` | [your first mission](docs/your_first_mission.md), [adding a scenario](docs/adding_a_scenario.md), [adding a sensor](docs/adding_a_sensor.md), [adding a spacecraft](docs/adding_a_spacecraft.md), [what the scenario decides](docs/what_the_scenario_rules.md), [data provenance](docs/data_provenance.md), and `ICD.xlsx` (generated interface control document) |
| `tests/` | offline tests: units, wire formats, codegen idempotence, trajectory baselines |
| `docker/` | image recipes for cFS, Basilisk and scryer, built by the init services or `scripts/image.sh` |
