#!/usr/bin/env bash
# Build and check the vehicle firmware the live acceptance checks boot.
#
# For each entry: write the vehicle's app list and store header, build with
# scripts/mission_build.sh, then scripts/firmware.sh check. chief's app list is the
# same in both scenarios, so one chief build serves both.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

# "<scenario> <vehicle>": `mission` flies chief, `planes` flies chief and deputy.
PLANES=(
    "sim/scenarios/camera_downlink.toml chief"
    "sim/scenarios/pair_cam.toml deputy"
)

for spec in "${PLANES[@]}"; do
    scenario="${spec%% *}"
    bird="${spec##* }"
    echo "[plane] $bird: build list and recorder sizes from $scenario"
    uv run python -m codegen.emit_applist --scenario "$scenario" --vehicle "$bird"
    uv run python -m codegen.emit_store --scenario "$scenario"
    ORRERY_VEHICLE="$bird" bash "$REPO/scripts/mission_build.sh"
    ORRERY_VEHICLE="$bird" bash "$REPO/scripts/firmware.sh" check
done
