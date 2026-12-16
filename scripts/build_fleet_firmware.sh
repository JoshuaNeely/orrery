#!/usr/bin/env bash
# Build and check the vehicle firmware the live acceptance checks boot.
#
# For each entry: write the vehicle's app list and store header, build with
# scripts/mission_build.sh, then scripts/firmware.sh check. chief's app list is the
# same in both scenarios, so one chief build serves both.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

# "<scenario> <vehicle>": `mission` flies chief, `fleet-firmware` flies chief and deputy.
FIRMWARE_BUILDS=(
    "sim/scenarios/camera_downlink.toml chief"
    "sim/scenarios/pair_cam.toml deputy"
)

for spec in "${FIRMWARE_BUILDS[@]}"; do
    scenario="${spec%% *}"
    vehicle="${spec##* }"
    echo "[firmware] $vehicle: build list and recorder sizes from $scenario"
    uv run python -m codegen.emit_applist --scenario "$scenario" --vehicle "$vehicle"
    uv run python -m codegen.emit_store --scenario "$scenario"
    ORRERY_VEHICLE="$vehicle" bash "$REPO/scripts/mission_build.sh"
    ORRERY_VEHICLE="$vehicle" bash "$REPO/scripts/firmware.sh" check
done
