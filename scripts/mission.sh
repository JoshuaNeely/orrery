#!/usr/bin/env bash
# Fly the end-to-end mission check on sim/scenarios/camera_downlink.toml.
#
# Starts COSMOS if needed, flies the scenario through the control service
# (`docker compose up -d` first), runs sim/mission.py (which holds every check),
# then stops the run.
#
#    bash scripts/mission.sh                         run every feature, then stop the run
#    bash scripts/mission.sh --only "command check"   run matching features (repeatable)
#    bash scripts/mission.sh --keep-going            leave the run flying afterwards
#
# ORRERY_CFDP_GROUND_ENTITY sets the ground CFDP entity id; otherwise it is read
# from the COSMOS CFDP plugin instance (ORRERY_CFDP_INSTANCE). The world runs unpaced.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
RUNTIME="${RUNTIME:-docker}"
SCENARIO="sim/scenarios/camera_downlink.toml"
BUCKET="${BUCKET:-cosmos-openc3-buckets-1}"
BUCKET_DIR="/data/config/DEFAULT/targets_modified/CFDP/tmp"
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
control() { uv run python -m control "$@"; }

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
# A running spacecraft carries state (enabled controller, full store) the first checks read.
control down >/dev/null

echo "=== flying $SCENARIO (unpaced, until stopped) ==="
control up "$SCENARIO" --unpaced --until-stopped | tail -3

cleanup() {
    [ "$KEEP" -eq 1 ] && return 0
    control down >/dev/null 2>&1 || true
}
trap cleanup EXIT

ARGS=(--slot 0 --runtime "$RUNTIME" --out "$OUT")
[ ${#ONLY[@]} -gt 0 ] && ARGS+=(--only "$(IFS=,; echo "${ONLY[*]}")")
rc=0
uv run python -m sim.mission "${ARGS[@]}" || rc=$?

# Remove only this run's files (mission_* prefix) from the shared bucket folder.
"$RUNTIME" exec "$BUCKET" sh -c "rm -f $BUCKET_DIR/mission_*" >/dev/null 2>&1 || true
exit "$rc"
