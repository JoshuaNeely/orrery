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
                      └──┬──────────┬───────────┬───────────┘
                 HTTP    │          │           │
              ┌──────────▼─┐ ┌──────▼─────┐ ┌───▼────────────┐ ┌────────┐
              │ firmware   │ │ fsw-0..N   │ │ world          │ │ render │
              │ builder    │ │ cFS cores  │ │ Basilisk +     │ │ scryer │
              │ + store    │ │ (K slots)  │ │ truth gateways │ │        │
              └────────────┘ └────────────┘ └────────────────┘ └────────┘
```

## Services

| Service | Image | Role |
| --- | --- | --- |
| `control` | `orrery-app` | Owns runs. Plans a scenario, requests firmware, places spacecraft on flight slots, starts and watches every process of the run, stops it and keeps its record. |
| `console` | `orrery-app` | Web UI and scenario editing; calls `control` for everything that flies. |
| `firmware` | `orrery-firmware` | Builds a spacecraft's flight software from generated inputs and serves the result by provenance stamp. |
| `fsw-<i>` | `orrery-fsw` | A flight computer. Hosts up to `ORRERY_FSW_SLOTS` cFS cores, each in its own workspace. |
| `world` | `orrery-app` | Runs the Basilisk world for a run, and one truth gateway per spacecraft. |
| `render` | `orrery-render` | Runs scryer for runs with cameras; restarted per run. |

Every service except `console` and `control` runs an agent (`services/`): a
small stdlib HTTP server that starts, supervises and stops that service's
processes and reports their state and logs. Agents hold no run history;
`control` does. All images build from `docker/` with `docker compose build`.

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

## Networking

Services find each other by name (`world`, `render`, `fsw-0`, …). The world binds
each spacecraft's simulation link; a slot's core connects to `tcp://world:<port>`.
Ground ports are published to the host, so COSMOS connects as it always has.

## A run

1. **Plan.** `control` validates the scenario, refuses it if it needs more slots
   than exist, and derives each spacecraft's app list, store sizes, startup table
   and ports.
2. **Firmware.** `control` requests each spacecraft's build from `firmware`.
3. **Boot.** `control` starts `render` (cameras only), then `world`, then every
   spacecraft's core in its slot, and waits until each core reports its scenario
   startup table.
4. **Fly.** `control` watches every process. A process that exits early fails the
   run.
5. **Finish.** The world ends at its duration, or at its next tick after a stop.
   `control` stops the rest, collects logs, frames and the world's report into
   a flight record, `flights/<scenario>-<time>/` in its volume, and returns
   every agent to idle.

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

Every image carries orrery's code. `compose.dev.yml` mounts this checkout over
it for local development; `compose.gpu.yml` gives `render` the host GPU.

## Ground tools

`control` passes slot requests through to the flight computers
(`/api/slots/<n>`, `/log`, `/sha256`, `/restart`), so ground-side checks such as
`scripts/mission.sh` read a spacecraft's log and onboard files, and power-cycle
its core, without access to any container. A restart keeps the slot's
workspace, so the onboard store and the CDS survive it.

## Kubernetes

Each service maps to a Deployment and a Service; the flight computers map to a
StatefulSet, whose pod ordinal is the `fsw-<i>` index (`ORRERY_FSW_INDEX` falls
back to the hostname's ordinal). Ground ports need a Service per slot range.
No volume is shared between pods.
