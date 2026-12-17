# cfs_mission: the cFS mission

The NASA cFS core is fetched, not committed: `cfs.lock` pins it (tag `v7.0.1`)
and `scripts/fetch_cfs.sh` fetches it into `cfs_mission/cFS/` (gitignored).
The core stays unmodified; the mission lives in `mission/` and is added at
configure time:

- `-DMISSION_DEFS=<here>/mission/orrery_defs` (mission defs outside the cFS tree)
- `CFS_APP_PATH=<here>/mission/apps` (extra app search path; entries are the
  **parents** of app directories)

```bash
scripts/fetch_cfs.sh            # fetch the pinned core (idempotent)
scripts/fetch_cfs.sh --verify   # check the checkout against the pin
```

The firmware service (`services/firmware.py`) builds each spacecraft's
firmware for a run. To build in this checkout, use `scripts/mission_build.sh`, or
`./build.sh [prep|build|install|all|run]` inside `orrery-firmware:dev` with the
repo at `/work`, running as your host user.
`ORRERY_VEHICLE=<name>` builds into `mission/build-<name>/`; otherwise
`mission/build/`. The executable is `exe/cpu1/core-cpu1`, started by
`./container-start`; app modules and tables are installed to `exe/cpu1/cf/`.

| Path | Contents |
| --- | --- |
| `mission/orrery_defs/` | mission `targets.cmake` (app list) and startup-table hook |
| `mission/orrery_defs/eds/` | the EDS message definitions: topic defines and one package per mission app (`bsk_link.xml`, `fcs.xml`, `obc.xml`, `cam.xml`), the source for both flight decoding and ground definitions |
| `mission/apps/bsk_link/` | the Basilisk link: ZeroMQ plus the EdsLib database; decodes `BSK_LINK` frames by EDS name, moves them on and off the software bus, and runs the boot equipment handshake |
| `mission/apps/gs_tcp/` | the ground link: telemetry on `:5050` (every MsgId in the generated table, outbound only), commands on `:5051` |
| `mission/apps/fcs/` | flight control: rate damping, wheels and control modes; the ground commands ENABLE and DISABLE and loads the `FCS.Gains` and `FCS.Limits` tables |
| `mission/apps/obc_hk/` | onboard computer health and attitude telemetry |
| `mission/apps/sc/` | NASA's stored command app: ATS tables of time-tagged commands executed onboard. Its sample tables are removed at install, `bsk_link` sends its wakeup once per sensor frame, and the ground builds every table (`sim/ats_compose.py`) |

The build image is `docker/cfs.Dockerfile` (Linux native PSP).
