# What the scenario decides

One scenario file defines one simulation. This page lists what a scenario
decides and how each decision is enforced. For procedures, see
[adding_a_sensor.md](adding_a_sensor.md) and
[adding_a_spacecraft.md](adding_a_spacecraft.md).

## What the scenario decides

| Area | What the scenario decides | How it is enforced |
| --- | --- | --- |
| Simulation | Which devices exist. Without `[[camera]]` there is no camera, no renderer and no OPNAV provider. | `sim/forge_scenario/` builds the Basilisk simulation from the file alone. |
| Sensor link | Which knowledge frames reach the flight software. | Rows in `registry/parts.toml` own topics; `LockstepChannel` refuses to stream a frame for a part the scenario did not mount. |
| Ground contact | Which ground stations a spacecraft talks to, and so when its link is up, and the light-time delay. | `[[ground_station]]` defines sites and `ground_stations = [...]` references them. The world computes visibility and light time every tick; the link service enforces them. With no station referenced, the link is always up. |
| Link budget | Whether a visible pass is usable: a link can declare a CNR floor. | `[[spacecraft.link]]` declares the floor and the spacecraft antenna. Basilisk's `LinkBudget` measures the link and the world publishes the reason it is down (LINK, BELOW HORIZON, BELOW MARGIN); the link service acts on that code, and `rate_steps` set the downlink rate by margin. |
| Message formats | The byte layout of every packet, flight and ground. | `codegen/eds2cosmos.py` generates COSMOS definitions and the `gs_tcp` MsgId table from the cFS EDS; `edslink` builds the simulator side from the same XML. EDS `<States>` become COSMOS state names such as `IN CONTACT`. |
| Startup | Which flight-software apps cFE starts. | `codegen/emit_startup.py` writes a startup table per spacecraft; `container-start` boots it and logs which table it used. |
| Ground dictionary | Which commands and packets COSMOS offers per spacecraft. | `codegen/eds2cosmos --scope-scenario` limits the dictionary to the apps that spacecraft starts. |
| Compiled apps | Which apps are compiled into each spacecraft's firmware. | `codegen/emit_applist` writes a build fragment per spacecraft; `targets.cmake` compiles exactly that list. |
| Firmware tables | Default FCS gains, limits and momentum settings, pointing modes, the downlink filter, the shed and heater tables, and LC and SC tables. | `codegen/emit_tables.py` writes `orrery_tables.h` per spacecraft; it is a provenance stamp input. |
| Power, recording, payload, fault protection | Whether `eps`, `thermal`, DS, FM, HK, `payload` and LC run. | `[pdu.<vehicle>]`, `[recorder.<vehicle>]`, `[payload.<vehicle>]` and `[fault_protection.<vehicle>]` turn on the apps whose `when` names them in `registry/apps.toml`. |
| Lessons | The instructor schedule and how the flight is graded. | `[[events]]` apply in the world at tick boundaries; `[[objectives]]` grade the flight record. |
| Acceptance checks | Which checks each part must pass. | Every `[[part]]` row names its check, and the checks read the row. |

Generators and checks read `registry/parts.toml`; `tests/test_parts.py`
checks every row against the topic tables, MsgIds, EVS ids and EDS containers.

## Startup tables

`codegen/emit_startup.py` derives `cfe_es_startup.<vehicle>.scr` from the
scenario's parts. A spacecraft without a camera does not start the camera app,
so a startup bug cannot hide behind an idle app with zero counters.

Baseline apps (`tick_sch`, `bsk_link`, `fcs`, `obc_hk`, `gs_tcp`, `cf_tcp`, `cf`
and `sc`) start on every spacecraft; `registry/apps.toml` marks them
`when = "baseline"`. The rest start when a part or a scenario section needs them.

## When a part needs its own app

Most parts need no flight-software logic. The star tracker is a Basilisk
device, a registry row, `bsk_link` as the generic consumer, generated formats
on both ends and a truth-versus-knowledge check. A part needs its own app when
something must be decided or owned onboard rather than carried:

1. **Commands that must be validated.** `cam` rejects a render rate of zero
   before the simulator divides by it. Commands with arguments need their own
   packet and interface.
2. **Commanded state the ground must be able to check.** `CAM_HK` (what the
   spacecraft commanded) is compared with `CamState` (what the simulation
   applied). A row-only part compares truth with knowledge instead.
3. **Onboard files.** Products requested by name (the store and its manifest)
   need an owner. This applies to any payload that produces files.
4. **Onboard decisions.** Logic that turns knowledge into action without the
   ground belongs in an app.

A second camera is not a new app (`CAMERA_ID` already handles instances), and a
payload that only needs downlink is not a new app (the store and file transfer
are generic).

A part row that needs an app says so with `fsw_apps = ["cam"]`.
`registry/apps.toml` lists every app cFE can start, with entry point, priority,
stack and `requires`. The startup generator rejects a row naming an unknown app
or an app whose `requires` are not met.

## How far the scenario reaches

1. **Startup**: each spacecraft boots its own generated startup table, and
   `container-start` logs which one. Without a vehicle table it boots the
   build's all-parts table, and the control service treats that as a failed boot. A
   hand-run `cfs_mission/build.sh` with no vehicle compiles the all-parts list.
2. **Ground dictionary**: `eds2cosmos --scope-scenario` drops commands for apps
   a spacecraft does not start. `CFE_*` commands always stay, as do frames on
   the generic consumer. The onboard schedule (`registry/schedule.toml`, built
   into each spacecraft's `tick_sch` table) keeps only rows for core and the
   apps that spacecraft starts, so leaving an app out never strands a scheduled
   message; `tests/test_schedule_table.py` checks this. Payload housekeeping is
   polled from the ground.
3. **Firmware**: the control service plans one app list per spacecraft and the
   firmware service builds one firmware per spacecraft. A spacecraft without a
   camera has no `cam` object. The app list and the store header are provenance
   stamp inputs, so each spacecraft boots the build stamped for its own inputs.
   `scripts/check_fleet_firmware.sh` checks this from the slot each one flies in.

## Clocks for scheduled commands

Three clocks:

- **World frame**: the simulation tick count.
- **Spacecraft MET**: the sim time of the newest frame. It does not move
  between frames or while a run is paused.
- **Wall time**: what a ground script waits on. The world runs unpaced, often
  many times faster than real time.

World frames and MET convert exactly; wall time converts to neither.

Periodic onboard work follows MET. `tick_sch` sends each request in
`registry/schedule.toml` when a sensor frame's sim time reaches its slot;
`bsk_link` sends SC's wakeup and `fcs` LC's actionpoint sample on every frame.
A paused world sends no frames, so housekeeping, FCS's sensor-stall watchdog,
LC persistence and SC sequences all stop with it.

CF's wakeup is the one host-clock row: CF's ACK, NAK and inactivity timers
count wakeups against the ground CFDP engine, which keeps wall time, so a file
transfer runs at wall pace whether the world is paused, paced or unpaced.
Host time also drives socket polling and software-bus receive timeouts in
`bsk_link`, `gs_tcp` and `cf_tcp`, ES's background task, EVS's flood squelch
(an app's event burst budget refills per host second) and the TCP connections
themselves. None of them moves MET.

Schedule on world frames, which the ground and the ATS share. Uploading and
activating an ATS table takes a variable number of frames, so stamp entries a
few frames ahead of the current frame. Run the sequence twice: the first pass
measures the upload delay (its entries are skipped with
`All ATS commands were skipped, ATS stopped`), the second is scheduled past it.
A table ACTIVATE that arrives late still commits; FCS names the frame it is in
force from (`FCS.Gains in force from frame N`), so read the frame rather than
assume it.

Measure against something that persists. A converged attitude loop drives the
rate to zero, so a gain check reads `FCS_HK_TLM.Kp` rather than estimating it
from torque over rate.

## Independent evidence

At least one record per acceptance run must not come from the scenario file.
A missing camera is shown by a port that receives no `CAM_HK`, by the boot log
naming the startup table, and by unchanged trajectory digests, not by reading
the TOML back.

`scripts/mission.sh` does this for the spacecraft side. Reading the result back
from the COSMOS dictionary is not checked.
