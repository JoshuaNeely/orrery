#!/usr/bin/env bash
# Fly the end-to-end mission check on sim/scenarios/camera_downlink.toml.
#
# Starts COSMOS if needed, launches the fleet with scripts/fleet.sh, runs
# sim/mission.py (which holds every check), then takes the fleet down.
#
#    bash scripts/mission.sh                         run every feature, then stop the fleet
#    bash scripts/mission.sh --only "command check"   run matching features (repeatable)
#    bash scripts/mission.sh --keep-going            leave the fleet running afterwards
#
# ORRERY_CFDP_GROUND_ENTITY sets the ground CFDP entity id; otherwise it is read
# from the COSMOS CFDP plugin instance (ORRERY_CFDP_INSTANCE). The world runs unpaced.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
RUNTIME="${RUNTIME:-docker}"
SCENARIO="sim/scenarios/camera_downlink.toml"
SPACECRAFT="${SPACECRAFT:-orrery-chief}"
BUCKET="${BUCKET:-cosmos-openc3-buckets-1}"
BUCKET_DIR="/data/config/DEFAULT/targets_modified/CFDP/tmp"
SENSOR_PORT=5580
BOOT_TIMEOUT="${BOOT_TIMEOUT:-150}"
STATE_DIR="${STATE_DIR:-$REPO/state}"
OUT="${OUT:-$STATE_DIR/mission}"
ONLY=()
KEEP=0

while [ $# -gt 0 ]; do
    case "$1" in
        --only) ONLY+=("${2:?--only wants a feature-name fragment list}"); shift 2 ;;
        --keep-going) KEEP=1; shift ;;
        -h|--help) awk 'NR>1 && /^#/ {sub(/^# ?/, ""); print; next} NR>1 {exit}' "${BASH_SOURCE[0]}"; exit 0 ;;
        *) echo "mission.sh: unknown option $1 (try --help)" >&2; exit 2 ;;
    esac
done

mkdir -p "$OUT"

# The ground CFDP engine silently drops PDUs addressed to another entity id, so the
# id in use is always printed.
CFDP_INSTANCE="${ORRERY_CFDP_INSTANCE:-}"
ENTITY_FROM=""
if [ -z "$CFDP_INSTANCE" ]; then
    for guess in "$REPO/../cosmos/plugins/DEFAULT/openc3-cosmos-cfdp/plugin_instance.json" \
        "$REPO/../../cosmos/plugins/DEFAULT/openc3-cosmos-cfdp/plugin_instance.json"; do
        if [ -r "$guess" ]; then
            CFDP_INSTANCE="$guess"
            break
        fi
    done
fi
if [ -z "${ORRERY_CFDP_GROUND_ENTITY:-}" ] && [ -n "$CFDP_INSTANCE" ]; then
    if [ -r "$CFDP_INSTANCE" ]; then
        ORRERY_CFDP_GROUND_ENTITY="$(
            awk -F'"' '/source_entity_id/{want=1} want && /"value"/{print $4; exit}' "$CFDP_INSTANCE"
        )"
        if [ -n "$ORRERY_CFDP_GROUND_ENTITY" ]; then
            ENTITY_FROM="$CFDP_INSTANCE"
        else
            echo "mission.sh: $CFDP_INSTANCE names no source_entity_id value" >&2
        fi
    else
        echo "mission.sh: ORRERY_CFDP_INSTANCE names $CFDP_INSTANCE, which cannot be read" >&2
        exit 2
    fi
elif [ -n "${ORRERY_CFDP_GROUND_ENTITY:-}" ]; then
    ENTITY_FROM="ORRERY_CFDP_GROUND_ENTITY"
fi
if [ -n "$ENTITY_FROM" ]; then
    case "$ORRERY_CFDP_GROUND_ENTITY" in
        '' | *[!0-9]*)
            echo "mission.sh: the CFDP entity must be a number, got '$ORRERY_CFDP_GROUND_ENTITY'" >&2
            exit 2
            ;;
    esac
    export ORRERY_CFDP_GROUND_ENTITY
    echo "ground CFDP entity ${ORRERY_CFDP_GROUND_ENTITY} (from ${ENTITY_FROM})"
else
    echo "ground CFDP entity: the sim/mission.py default"
fi

# Refuse if something other than orrery's world holds the sensor port.
world_state="$("$RUNTIME" inspect -f '{{.State.Status}}' orrery-world 2>/dev/null || echo none)"
if ss -ltn 2>/dev/null | grep -q ":$SENSOR_PORT " && [ "$world_state" != "running" ]; then
    holder="$(ss -ltnp 2>/dev/null | awk -v p=":$SENSOR_PORT" '$4 ~ p"$" {print $NF}' | head -1)"
    echo "something already holds tcp://*:$SENSOR_PORT (${holder:-unknown}), and orrery's world is not running"
    echo "stop that process first: orrery's world cannot bind the physics socket while it lives"
    exit 1
fi

# Downlinked files land in COSMOS's bucket, so start COSMOS if it is down.
if ! "$RUNTIME" exec "$BUCKET" ls "$BUCKET_DIR" >/dev/null 2>&1; then
    echo "=== ground station down: raising it (its folder is where files land) ==="
    bash "$REPO/scripts/cosmos_stack.sh" up >/dev/null 2>&1 || {
        echo "the station would not come up: bash scripts/cosmos_stack.sh"
        exit 1
    }
fi

# The default CFDP transaction-id width wraps after 256 transfers (scripts/cfdp_seq_width.sh).
bash "$REPO/scripts/cfdp_seq_width.sh" --check || {
    echo "the station's transaction-id field is too narrow for a run: bash scripts/cfdp_seq_width.sh"
    exit 1
}

echo "=== a clean sky: the mission always flies a FRESH sim ==="
# A running vehicle carries state (enabled controller, full store) the first checks read.
bash "$REPO/scripts/fleet.sh" down >/dev/null 2>&1 || true

echo "=== raising the fleet: $SCENARIO ==="
DURATION=inf ORRERY_PACE_ARG= bash "$REPO/scripts/fleet.sh" up "$SCENARIO" 2>&1 | tail -3

WORLD=orrery-world
cleanup() {
    [ "$KEEP" -eq 1 ] && return 0
    bash "$REPO/scripts/fleet.sh" down >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "--- the world must be ALIVE, not merely started ---"
waited=0
while [ "$waited" -lt 60 ]; do
    state="$("$RUNTIME" inspect -f '{{.State.Status}}' "$WORLD" 2>/dev/null || echo missing)"
    [ "$state" = "running" ] && { echo "    world running after ${waited}s"; break; }
    sleep 1
    waited=$((waited + 1))
done
if [ "${state:-missing}" != "running" ]; then
    echo "the world is not running (state=${state}); its own words:"
    "$RUNTIME" logs --tail 12 "$WORLD" 2>&1 | cut -c1-120
    exit 1
fi

echo "--- waiting for $SPACECRAFT to boot (max ${BOOT_TIMEOUT}s) ---"
waited=0
while [ "$waited" -lt "$BOOT_TIMEOUT" ]; do
    logs="$("$RUNTIME" logs "$SPACECRAFT" 2>&1 || true)"
    if grep -q "gs_tcp downlink" <<<"$logs" \
        && grep -q "FCS App Initialized" <<<"$logs" && grep -q "CAM App Initialized" <<<"$logs"; then
        echo "    spacecraft up after ${waited}s"
        break
    fi
    if grep -qE "(GS_TCP|FCS|BSK_LINK|CAM).*(fail|DEAD)|Could not load file|ES Load Module Error" <<<"$logs"; then
        echo "the spacecraft failed to boot:"
        grep -E "GS_TCP|FCS|CAM |Could not load" <<<"$logs" | tail -12 | cut -c1-120
        exit 1
    fi
    sleep 1
    waited=$((waited + 1))
done

ARGS=(--container "$SPACECRAFT" --runtime "$RUNTIME" --out "$OUT")
[ ${#ONLY[@]} -gt 0 ] && ARGS+=(--only "$(IFS=,; echo "${ONLY[*]}")")
rc=0
uv run python -m sim.mission "${ARGS[@]}" || rc=$?

# Remove only this run's files (mission_* prefix) from the shared bucket folder.
"$RUNTIME" exec "$BUCKET" sh -c "rm -f $BUCKET_DIR/mission_*" >/dev/null 2>&1 || true
exit "$rc"
