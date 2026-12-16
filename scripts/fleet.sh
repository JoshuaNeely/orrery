#!/usr/bin/env bash
# Launch, wait for, stop and inspect the fleet a scenario file declares.
#
#   scripts/fleet.sh up <scenario.toml> [--port-base N]   launch (detached)
#   scripts/fleet.sh run <scenario.toml>                  launch, fly, save the flight record, stop
#   scripts/fleet.sh wait [scenario.toml]                 wait for the world to exit, save its record
#   scripts/fleet.sh down [scenario.toml]                 stop (default: all)
#   scripts/fleet.sh status [scenario.toml]               containers, world, last flight record
#   scripts/fleet.sh link-contact <vehicle|all> <enforce|force-link> [note]
#
# Ports come from sim/fleet.py; vehicles compose.yml does not name get a
# generated overlay (codegen/compose_fleet.py). DURATION=inf runs until `down`.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUNTIME="${RUNTIME:-docker}"
COMPOSE_BASE="${COMPOSE:-docker compose -f $REPO/compose.yml -p orrery}"
COMPOSE="$COMPOSE_BASE"
# Every subcommand needs the host ids: compose resolves each service's `user:` on load.
export ORRERY_UID="${ORRERY_UID:-$(id -u)}" ORRERY_GID="${ORRERY_GID:-$(id -g)}"
# Created before compose runs so the bind mount does not make it root-owned.
STATE_DIR="${STATE_DIR:-$REPO/state}"
mkdir -p "$STATE_DIR"
DURATION="${DURATION:-600}"
# Renderer for scenarios with [[camera]]: scryer (image), scryer-host (local
# build and GPU), or external with RENDERER_PID owning tcp/5556.
# SCRYER_BIN and SCRYER_ARGS configure a host build.
RENDERER="${RENDERER:-scryer}"
export SCRYER_BIN="${SCRYER_BIN:-}"
export SCRYER_ARGS="${SCRYER_ARGS:-}"
# Each vehicle flies its own build at cfs_mission/mission/build-<vehicle>; earlier
# builds wait in cfs_mission/mission/firmware-cache (scripts/firmware_cache.sh).
FLEET=()
STEM=""
cd "$REPO"

parse_args() {
    SCENARIO=""; PORT_BASE=0
    SCENARIO="${1:-}"; shift || true
    while [ $# -gt 0 ]; do
        case "$1" in
            --port-base) PORT_BASE="${2:?--port-base needs a number}"; shift 2 ;;
            *) echo "fleet.sh: unknown option $1" >&2; exit 2 ;;
        esac
    done
}

scenario_facts() {
    # FLEET lines: "name instance downlink uplink sensor link_cmd"
    mapfile -t FLEET < <(uv run python -c "
from sim.fleet import scenario_vehicles
for v in scenario_vehicles('$SCENARIO', port_base=$PORT_BASE):
    p = v.ports
    print(v.name, v.instance, p.downlink, p.uplink, p.sensor, p.link_cmd)
")
    [ "${#FLEET[@]}" -ge 1 ] || { echo "fleet.sh: $SCENARIO has no [[spacecraft]] blocks" >&2; exit 2; }
    STEM="$(basename "$SCENARIO" .toml)"

    local fact name instance downlink uplink sensor cmd var
    for fact in "${FLEET[@]}"; do
        read -r name instance downlink uplink sensor cmd <<<"$fact"
        var="$(tr '[:lower:]' '[:upper:]' <<<"$name")"
        export "${var}_TLM=$downlink" "${var}_UPLINK=$uplink" \
            "${var}_SENSOR=$sensor" "${var}_CMD=$cmd"
    done
    local _cure
    _cure="$(uv run python -m codegen.compose_fleet --scenario "$SCENARIO" 2>&1 >/dev/null)" || {
        # reserved name, illegal name or env collision; relay the module's message
        echo "fleet.sh: ${_cure#compose_fleet: }" >&2
        exit 2
    }

    # the scenario must be visible inside the world container
    local abs; abs="$(realpath "$SCENARIO")"
    case "$abs" in
        "$REPO"/*) export ORRERY_SCENARIO="/work/${abs#"$REPO"/}" ;;
        "$STATE_DIR"/*) export ORRERY_SCENARIO="/state/${abs#"$STATE_DIR"/}" ;;
        *) echo "fleet.sh: $SCENARIO is not under orrery's roots ($REPO, $STATE_DIR);" \
               " the world container cannot see it" >&2; exit 2 ;;
    esac
}

export_env() {
    export ORRERY_REPO="$REPO" ORRERY_STATE="$STATE_DIR" ORRERY_DURATION="$DURATION"
    # Contact flag files, one per vehicle and scenario stem, at container /work paths.
    local _fact _name _inst _b _u _s _c _var _names=""
    for _fact in "${FLEET[@]}"; do
        read -r _name _inst _b _u _s _c <<<"$_fact"
        _var="$(tr '[:lower:]' '[:upper:]' <<<"$_name")"
        export "${_var}_LINK_CONTACT_FILE=/work/state/sims/${STEM}/${_name}/link_contact"
        # compose mounts this build at the same container path for every vehicle
        export "ORRERY_BUILD_${_var}=$REPO/cfs_mission/mission/build-$_name"
        _names+="$_name "
    done
    # The mission init service builds exactly these and refuses an empty list.
    export ORRERY_VEHICLES="${_names% }"
    local _n _i _b _u sensor cmd extra=""
    if [ "${#FLEET[@]}" -eq 1 ]; then
        read -r _n _i _b _u sensor cmd <<<"${FLEET[0]}"
        [ "$_i" != 0 ] && extra="--instance $_i"
    elif [ "$PORT_BASE" != 0 ]; then
        extra="--port-base $PORT_BASE"
    fi
    # Target-tracking pointing is a world option (--pointing chaser:target:ENGAGE_S,
    # sim/pointing.py), selected by scenario stem because TOML does not declare it.
    case "$STEM" in
        lunar_pair) extra="$extra --pointing deputy:chief:0" ;;
    esac
    export ORRERY_SIM_EXTRA="$extra"
}

build_inventory() {
    # Report which vehicle builds are stale; sets COLD=1 when a build or the image is missing.
    # Call after emit_applist and emit_store: both are provenance stamp inputs.
    local _fact _v _todo="" _flown=""
    "$RUNTIME" image inspect orrery-cfs:dev >/dev/null 2>&1 || COLD=1
    for _fact in "${FLEET[@]}"; do
        _v="${_fact%% *}"
        if [ ! -x "cfs_mission/mission/build-$_v/exe/cpu1/container-start" ]; then
            _todo+=" $_v(never built)"
            COLD=1
        elif ORRERY_VEHICLE="$_v" bash "$REPO/scripts/firmware.sh" current >/dev/null 2>&1; then
            _flown+=" $_v"
        else
            _todo+=" $_v(tree moved since)"
        fi
    done
    if [ -n "$_todo" ]; then
        echo "[${STEM}] builds to build:${_todo}"
        [ -n "$_flown" ] && echo "                    fly as they are:${_flown}"
    else
        echo "[${STEM}] every build matches this tree:${_flown}"
    fi
    return 0
}

scenario_up() {
    scenario_facts
    export_env

    # Vehicles compose.yml does not name get a generated overlay of service pairs.
    local _overlay="$STATE_DIR/compose/${STEM}.fleet.yml" _strangers
    _strangers="$(uv run python -m codegen.compose_fleet --scenario "$SCENARIO" --write "$_overlay" 2>/dev/null)" || exit 2
    if [ -n "$_strangers" ]; then
        COMPOSE="$COMPOSE_BASE -f $_overlay"
        echo "[${STEM}] generated services: ${_strangers//$' '/, }"
    else
        COMPOSE="$COMPOSE_BASE"
    fi

    fleet_down

    # Checked after the teardown, since a running fleet itself listens on tcp/5556.
    if grep -qE '^[[:space:]]*\[\[camera\]\]' "$SCENARIO" 2>/dev/null; then
        case "$RENDERER" in
        scryer | scryer-host)
            # A listener left by a dead world would accept the new world and stall it.
            if ss -tln | grep -qE ':5556([[:space:]]|$)'; then
                echo "[$STEM] tcp/5556 already has a listener: clear the squatting renderer" >&2
                echo "        (scripts/renderer.sh down; pkill -x scryer for a host one; docker ps for a stray)" >&2
                return 1
            fi
            if [ "$RENDERER" = scryer-host ]; then
                echo "[$STEM] renderer=scryer-host: this machine's build, not the image"
                export RENDERER_BACKEND=host
            fi
            bash "$REPO/scripts/renderer.sh" stage "$SCENARIO" "$STEM" || return 1
            # Container path of the renderer record, stamped into the flight manifest.
            export ORRERY_RENDERER_RECORD="/state/fleet_${STEM}_renderer.json"
            ;;
        external)
            # The caller owns tcp/5556; RENDERER_PID must be a live process.
            if [ -z "${RENDERER_PID:-}" ] || ! kill -0 "$RENDERER_PID" 2>/dev/null; then
                echo "[$STEM] RENDERER=external needs RENDERER_PID: a live process owning tcp/5556" >&2
                return 1
            fi
            if ! ss -tln | grep -qE ':5556([[:space:]]|$)'; then
                echo "[$STEM] RENDERER=external: pid $RENDERER_PID is alive but nothing listens on tcp/5556" >&2
                return 1
            fi
            echo "[$STEM] renderer=external: tcp/5556 belongs to pid $RENDERER_PID; orrery stages none"
            ;;
        *)
            echo "[$STEM] RENDERER='$RENDERER' names no renderer orrery runs:" >&2
            echo "        the scene socket belongs to scryer, staged by" >&2
            echo "        scripts/renderer.sh - 'scryer' for the image build, 'scryer-host'" >&2
            echo "        for this machine's own. To fly some other generator against this" >&2
            echo "        world, say RENDERER=external RENDERER_PID=<pid> and own the port" >&2
            echo "        yourself." >&2
            return 1
            ;;
        esac
    fi

    # Wait for the previous world's sockets to close: a vehicle that connects to
    # a dying world stalls on the first tick.
    local port waited=0 fact _n _i _b _u
    for fact in "${FLEET[@]}"; do
        read -r _n _i _b _u port _ <<<"$fact"
        for port in "$port" "${_}"; do
            while ss -tln | grep -qE ":${port}([[:space:]]|$)"; do
                if [ "$waited" -ge 30 ]; then
                    echo "[$STEM] tcp/$port still held 30 s after down:" >&2
                    ss -tlnp | grep -E ":${port}([[:space:]]|$)" >&2 || true
                    echo "        kill the squatting process before flying" >&2
                    return 1
                fi
                sleep 1; waited=$((waited + 1))
            done
        done
    done

    # Equipment-manifest fault injection, forwarded to the world (sim/equipment_probe.py).
    local equipment_args="" part
    for part in ${EQUIPMENT_DECLARE:-}; do equipment_args+=" --equipment-declare $part"; done
    for part in ${EQUIPMENT_HIDE:-}; do equipment_args+=" --equipment-hide $part"; done
    [ -n "${EQUIPMENT_DECLARE_ID:-}" ] && equipment_args+=" --equipment-declare-id $EQUIPMENT_DECLARE_ID"
    [ -n "${EQUIPMENT_DIGEST:-}" ] && equipment_args+=" --equipment-digest $EQUIPMENT_DIGEST"
    [ -n "$equipment_args" ] && echo "[${STEM}] EQUIPMENT INJECTION declare='${EQUIPMENT_DECLARE:-}' hide='${EQUIPMENT_HIDE:-}' id='${EQUIPMENT_DECLARE_ID:-}' digest='${EQUIPMENT_DIGEST:-}'"
    export ORRERY_EQUIPMENT_ARGS="$equipment_args"

    # remove host logs left by pre-compose launches
    rm -f "$STATE_DIR"/fleet_*_truth.log "$STATE_DIR/fleet_${STEM}_sim.log"

    # Per-vehicle app list and store sizes; both are provenance stamp inputs.
    local _fact _v _picked
    for _fact in "${FLEET[@]}"; do
        _v="${_fact%% *}"
        uv run python -m codegen.emit_applist --scenario "$SCENARIO" \
            --vehicle "$_v" || return 1
    done
    uv run python -m codegen.emit_store --scenario "$SCENARIO" || return 1

    # Put each vehicle's cached build for these inputs in place, or keep the
    # current one for an incremental rebuild (scripts/firmware_cache.sh).
    for _fact in "${FLEET[@]}"; do
        _v="${_fact%% *}"
        _picked="$(bash scripts/firmware_cache.sh select "$_v")" || return 1
        case "$_picked" in
            cached*) echo "[${_v}] firmware: cached build ${_picked#cached } swapped in" ;;
        esac
    done

    # One cFE startup table per vehicle, written into that vehicle's build
    # (docs/what_the_scenario_rules.md); the boot wait below checks it was used.
    for _fact in "${FLEET[@]}"; do
        _v="${_fact%% *}"
        uv run python -m codegen.emit_startup --scenario "$SCENARIO" --vehicle "$_v" \
            --write "cfs_mission/mission/build-$_v/exe/cpu1/cf" || return 1
    done

    # Empty each vehicle's onboard store before boot (scripts/store_stage.sh).
    # FRESH_STORE=0 becomes cf/KEEP_STORE, which container-start honours.
    for _fact in "${FLEET[@]}"; do
        _v="${_fact%% *}"
        bash scripts/store_stage.sh sweep --who "fleet.sh up ${STEM} (build $_v)" \
            --scenario "$SCENARIO" --stage "cfs_mission/mission/build-$_v/exe/cpu1/cf" || return 1
    done
    # Remove host camera temp stores no live world owns.
    bash scripts/store_stage.sh cam-temp sweep --who "fleet.sh up ${STEM}" || true

    # On a cold machine the init services build images and firmware first.
    local wait_max=120
    COLD=0
    build_inventory
    if [ "$COLD" = 1 ]; then
        echo "[${STEM}] cold start: compose is building the images and the mission (once; minutes)"
        wait_max=2400
    fi
    # Boot vehicles one at a time: each copies its startup table over the shared
    # cf/cfe_es_startup.scr, and concurrent boots would race on that file.
    local -a wave0=("sync" "world")
    $COMPOSE up -d --remove-orphans "${wave0[@]}" >/dev/null

    local fact name instance downlink uplink _s _l
    for fact in "${FLEET[@]}"; do
        read -r name instance downlink uplink _s _l <<<"$fact"
        echo "--- [$name] instance $instance: downlink :$downlink uplink :$uplink ---"
        $COMPOSE up -d "$name" "truth-$name" >/dev/null
        local booted=0 _ spacecraft_log
        for _ in $(seq 1 "$wait_max"); do
            # Capture first: grep -q on a pipe trips SIGPIPE under pipefail.
            # Require the scenario startup table and gs_tcp on this vehicle's ports.
            spacecraft_log="$($RUNTIME logs "orrery-$name" 2>&1 || true)"
            if grep -q "startup table: scenario table" <<<"$spacecraft_log" &&
                    grep -q "gs_tcp downlink :$downlink uplink :$uplink" <<<"$spacecraft_log"; then
                booted=1
                break
            fi
            # fail fast with the last log lines if the container exited
            if [ "$($RUNTIME inspect -f '{{.State.Running}}' "orrery-$name" 2>/dev/null || true)" = "false" ]; then
                echo "[$name] container EXITED during boot (rc=$(
                    $RUNTIME inspect -f '{{.State.ExitCode}}' "orrery-$name" 2>/dev/null || echo '?'))," >&2
                echo "    its last lines:" >&2
                tail -3 <<<"$spacecraft_log" | sed 's/^/    /' >&2
                break
            fi
            sleep 1
        done
        if [ "$booted" -ne 1 ]; then
            echo "[$name] FAILED to boot on its own ports (see $RUNTIME logs orrery-$name);" \
                 "a 'build default' line there means the startup table never landed" >&2
            return 1
        fi
    done
    # Check each vehicle's firmware against its own provenance stamp and log the result.
    local _line
    for _fact in "${FLEET[@]}"; do
        _v="${_fact%% *}"
        if ! _line="$(ORRERY_VEHICLE="$_v" bash "$REPO/scripts/firmware.sh" check 2>&1)"; then
            printf '%s\n' "$_line" >&2
            return 1
        fi
        echo "[${_v}] ${_line}"
    done
    echo "[${STEM}] world up (${#FLEET[@]} vehicles, one world, one build each)"
    echo "         world:  $RUNTIME logs orrery-world"
}

legacy_pids_down() {
    # Stop host processes started by pre-compose launchers, by pidfile.
    local pidfile _
    for pidfile in "$STATE_DIR"/fleet_*_sim.pid "$STATE_DIR"/fleet_*_truth.pid; do
        [ -f "$pidfile" ] || continue
        kill "$(cat "$pidfile")" >/dev/null 2>&1 || true
        for _ in $(seq 1 15); do
            kill -0 "$(cat "$pidfile")" 2>/dev/null || break
            sleep 1
        done
        kill "$(cat "$pidfile")" >/dev/null 2>&1 || true
        rm -f "$pidfile"
    done
}

fleet_down() {
    legacy_pids_down
    # Stop the renderer before the containers so it never outlives its world.
    bash "$REPO/scripts/renderer.sh" down || true
    $COMPOSE down -t 35 --remove-orphans >/dev/null 2>&1 || true
    local name
    while read -r name; do
        [ -n "$name" ] || continue
        "$RUNTIME" rm -f "$name" >/dev/null 2>&1 || true
    done < <("$RUNTIME" ps -a --filter "name=orrery-" --format '{{.Names}}' 2>/dev/null || true)
    rm -f "$STATE_DIR"/fleet_*.compose.json 2>/dev/null || true
    # With no world running, every host camera temp store is orphaned.
    bash scripts/store_stage.sh cam-temp sweep --who "fleet.sh down ${STEM}" --grace 0 || true
    # Remove scenario app-list fragments and reset the store header to its default.
    if [ -n "$(ls cfs_mission/mission/orrery_defs/mission_applist*.cmake 2>/dev/null)" ]; then
        uv run python -m codegen.emit_applist --sweep-all >/dev/null || true
        # a plain cmake build still includes this header
        uv run python -m codegen.emit_store >/dev/null || true
    fi
    # Builds are kept for reuse; report their disk usage.
    local _build _builds="" _mb=0
    for _build in cfs_mission/mission/build-*/; do
        [ -d "$_build" ] || continue
        _build="${_build%/}"
        _builds+=" ${_build##*/build-}"
        _mb=$((_mb + $(du -sm "$_build" | cut -f1)))
    done
    if [ -n "$_builds" ]; then
        echo "[down] builds on disk:${_builds} (${_mb} MB) - a stale one rebuilds at"
        echo "         the next up; 'rm -rf cfs_mission/mission/build-<vehicle>' removes one"
    fi
    if [ -d cfs_mission/mission/firmware-cache ]; then
        local _cached
        _cached="$(find cfs_mission/mission/firmware-cache -mindepth 2 -maxdepth 2 -type d \
            ! -name '.*' | wc -l)"
        if [ "$_cached" -gt 0 ]; then
            echo "[down] cached builds: ${_cached} ($(du -sm cfs_mission/mission/firmware-cache |
                cut -f1) MB) - 'scripts/firmware_cache.sh list' names them"
        fi
    fi
    # Remove per-vehicle startup tables so a later boot cannot pick up a stale one.
    rm -f cfs_mission/mission/build*/exe/cpu1/cf/cfe_es_startup.*.scr 2>/dev/null || true
    # Remove contact bypass flags so the next run enforces contact.
    if [ -d "$REPO/state/sims" ]; then
        local swept
        swept="$(find "$REPO/state/sims" -name link_contact -type f 2>/dev/null || true)"
        if [ -n "$swept" ]; then
            find "$REPO/state/sims" -name link_contact -type f -delete
            echo "[down] swept link-contact flag files (the next sim enforces):" >&2
            printf '         %s\n' $swept >&2
        fi
    fi
    # Remove any FRESH_STORE=0 override.
    local _keep
    for _keep in cfs_mission/mission/build*/exe/cpu1/cf/KEEP_STORE; do
        [ -e "$_keep" ] || continue
        echo "[down] swept the store-seed override: $(head -n1 "$_keep" | tr -d '[:space:]')" >&2
        rm -f "$_keep"
    done
    [ -n "${SCENARIO:-}" ] && echo "[${STEM:-?}] down" || true
}

scenario_status() {
    scenario_facts
    local world="dead" fact name _x link flag
    world="$($RUNTIME ps --filter "name=orrery-world$" --format '{{.Status}}' 2>/dev/null || true)"
    [ -n "$world" ] || world="dead"
    echo "== $SCENARIO: ${#FLEET[@]} vehicles, world: $world =="
    for fact in "${FLEET[@]}"; do
        read -r name _x <<<"$fact"
        flag="$REPO/state/sims/$STEM/$name/link_contact"
        if [ -f "$flag" ]; then
            link="$(head -1 "$flag") ($(sed -n '2p' "$flag"))"
        else
            link="enforce (no flag)"
        fi
        printf '%-12s %-28s link: %s\n' "orrery-$name" \
            "$($RUNTIME ps --filter "name=orrery-$name$" --format '{{.Status}}' 2>/dev/null || true)" \
            "$link"
    done
    if [ "$world" != "dead" ]; then
        $RUNTIME logs --tail 1 orrery-world 2>&1 | sed 's/^/    /' || true
    fi
    flight_news
}

flight_news() {
    # Show the newest flight record for this scenario (named by finish time).
    local newest
    newest="$(ls -1d "$STATE_DIR"/flights/"${STEM}"-*/ 2>/dev/null | tail -1 || true)"
    [ -n "$newest" ] || { echo "    no report: this sim has never finished a flight here"; return 0; }
    uv run python -m sim.flight_report --show "${newest%/}" 2>/dev/null ||
        echo "    report unreadable: ${newest%/}"
}

scenario_from_world() {
    # Map the world container's ORRERY_SCENARIO back to a host path.
    local declared
    declared="$($RUNTIME inspect orrery-world --format '{{range .Config.Env}}{{println .}}{{end}}' \
        2>/dev/null | grep '^ORRERY_SCENARIO=' | head -1 || true)"
    declared="${declared#ORRERY_SCENARIO=}"
    case "$declared" in
        /work/*) SCENARIO="$REPO/${declared#/work/}" ;;
        /state/*) SCENARIO="$STATE_DIR/${declared#/state/}" ;;
        *)
            echo "fleet.sh wait: no flying world to name a simulation - say which scenario ended" >&2
            exit 2
            ;;
    esac
    [ -f "$SCENARIO" ] || { echo "fleet.sh wait: $SCENARIO is gone; the world flew without it" >&2; exit 2; }
}

scenario_wait() {
    # Wait for the world to exit, then copy its log, frames and record to
    # state/flights/ (sim/flight_report.py). Returns the world's exit code.
    local rc _fact _spacecraft=() flight_dir
    "$RUNTIME" ps -a --filter "name=orrery-world$" --format '{{.Names}}' 2>/dev/null |
        grep -qx orrery-world || {
        echo "fleet.sh wait: no orrery-world container - nothing flew, so nothing to wait for" >&2
        exit 2
    }
    echo "[${STEM}] waiting for the world (duration ${DURATION})"
    rc="$($RUNTIME wait orrery-world 2>/dev/null | tail -1 || true)"
    case "$rc" in
        '' | *[!0-9]*) rc=1 ;;  # no exit code means the container was lost
    esac
    flight_dir="$STATE_DIR/flights/${STEM}-$(date -u +%Y%m%dT%H%M%SZ)"
    for _fact in "${FLEET[@]}"; do _spacecraft+=(--spacecraft "orrery-${_fact%% *}"); done
    if ! uv run python -m sim.flight_report --runtime "$RUNTIME" --container orrery-world \
            --scenario "$SCENARIO" --out "$flight_dir" "${_spacecraft[@]}"; then
        echo "[${STEM}] report FAILED - the frame store dies with the container; grab it by hand" >&2
    fi
    echo "[${STEM}] evidence: $flight_dir"
    return "$rc"
}

scenario_run() {
    # up, wait for the world, save the flight record, down
    if [ "$DURATION" = inf ]; then
        echo "fleet.sh run: DURATION=inf never ends; fly it with up and stop it with down" >&2
        exit 2
    fi
    scenario_up
    local rc=0
    scenario_wait || rc=$?
    fleet_down
    return "$rc"
}

# Scenario stem of the running world, from ORRERY_SCENARIO or, for single-vehicle
# benches, from ORRERY_LINK_CONTACT_FILE (/work/state/sims/<stem>/<vehicle>/link_contact).
running_stem() {
    local line
    line="$($RUNTIME inspect orrery-world --format '{{range .Config.Env}}{{println .}}{{end}}' \
        2>/dev/null | grep '^ORRERY_SCENARIO=' | head -1 || true)"
    if [ -n "$line" ]; then
        basename "${line#ORRERY_SCENARIO=}" .toml
        return 0
    fi
    local name env
    for name in $("$RUNTIME" ps --filter "name=orrery-" --format '{{.Names}}' 2>/dev/null); do
        env="$($RUNTIME inspect "$name" --format '{{range .Config.Env}}{{println .}}{{end}}' \
            2>/dev/null | grep '^ORRERY_LINK_CONTACT_FILE=' | head -1 || true)"
        [ -n "$env" ] || continue
        basename "$(dirname "$(dirname "${env#ORRERY_LINK_CONTACT_FILE=}")")"
        return 0
    done
    return 1
}

# Names of the running vehicle containers, excluding shared and bench services.
running_vehicles() {
    local names
    names="$("$RUNTIME" ps --filter "name=orrery-" --format '{{.Names}}' 2>/dev/null |
        sed 's|^orrery-||' |
        grep -vE '^(world|mission|sync|truth-|viz|bench-)' || true)"
    if [ -n "$names" ]; then
        printf '%s\n' "$names"
        return 0
    fi
    local name env
    for name in $("$RUNTIME" ps --filter "name=orrery-" --format '{{.Names}}' 2>/dev/null); do
        env="$($RUNTIME inspect "$name" --format '{{range .Config.Env}}{{println .}}{{end}}' \
            2>/dev/null | grep '^ORRERY_LINK_CONTACT_FILE=' | head -1 || true)"
        [ -n "$env" ] || continue
        basename "$(dirname "${env#ORRERY_LINK_CONTACT_FILE=}")"
    done
}

# Write a contact flag file that gs_tcp re-reads about once a second.
# It is a file, not a command, because uplink is blocked out of contact; absent means enforce.
link_contact() {
    local target="${1:-}" state="${2:-}" note="${3:-}"
    [ -n "$target" ] && [ -n "$state" ] || {
        echo "usage: fleet.sh link-contact <vehicle|all> <enforce|force-link> [note]" >&2
        exit 2
    }
    case "$state" in enforce | force-link) ;; *)
        echo "fleet.sh link-contact: state must be enforce or force-link (got '$state')" >&2
        exit 2 ;;
    esac
    local stem
    stem="$(running_stem)" || {
        echo "fleet.sh link-contact: no running sim (orrery-world is not up);" >&2
        echo "                  the bypass is a live-fleet act by design" >&2
        exit 2
    }
    local names=() name
    if [ "$target" = all ]; then
        mapfile -t names < <(running_vehicles)
    else
        names=("$target")
    fi
    [ "${#names[@]}" -ge 1 ] || { echo "fleet.sh link-contact: no vehicles found" >&2; exit 2; }
    local who flag
    who="$(whoami)@$(hostname) $(date -Is)"
    for name in "${names[@]}"; do
        flag="$REPO/state/sims/$stem/$name/link_contact"
        mkdir -p "$(dirname "$flag")"
        {
            printf '%s\n' "$state"
            printf '%s\n' "$who"
            [ -n "$note" ] && printf 'note: %s\n' "$note"
            true
        } >"$flag"
        echo "[${stem}] LINK-CONTACT ${name} -> ${state} (${who})"
        echo "           ${flag}  - bridges re-read within ~1 s; truth rows keep telling the truth"
    done
}

command="${1:-}"; shift || true
case "$command" in
    up)
        [ $# -ge 1 ] || { echo "usage: fleet.sh up <scenario.toml> [--port-base N]" >&2; exit 2; }
        parse_args "$@"
        scenario_up
        ;;
    down)
        parse_args "$@"
        fleet_down
        ;;
    run)
        [ $# -ge 1 ] || { echo "usage: fleet.sh run <scenario.toml>" >&2; exit 2; }
        parse_args "$@"
        scenario_run
        ;;
    wait)
        if [ $# -ge 1 ]; then parse_args "$@"; else SCENARIO=""; fi
        [ -n "${SCENARIO:-}" ] || scenario_from_world
        scenario_facts
        scenario_wait
        ;;
    status)
        if [ $# -ge 1 ] && [ -n "${1:-}" ]; then
            parse_args "$@"
            scenario_status
        else
            mapfile -t names < <("$RUNTIME" ps -a --filter "name=orrery-" --format '{{.Names}}' |
                sed 's|^orrery-||')
            [ "${#names[@]}" -ge 1 ] || { echo "no missions"; exit 0; }
            for name in "${names[@]}"; do
                printf '%-18s %-28s\n' "orrery-$name" \
                    "$($RUNTIME ps --filter "name=orrery-$name$" --format '{{.Status}}' 2>/dev/null || true)"
            done
        fi
        ;;
    link-contact)
        link_contact "$@"
        ;;
    *)
        echo "usage: fleet.sh up|run <scenario.toml> [--port-base N] | wait|down|status [scenario.toml]" >&2
        echo "       or: fleet.sh link-contact <vehicle|all> <enforce|force-link> [note]" >&2
        exit 2
        ;;
esac
