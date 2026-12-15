#!/usr/bin/env bash
# The planes the acceptance ladder boots, built here and graded here.
#
# `mission_build.sh` builds ONE bird's plane (ORRERY_VEHICLE) and stamps it, and
# `fleet.sh up` compiles nothing that already matches the tree. So this is the
# rung that pays the compile: it lands each bird's own build list and recorder
# header - cmake refuses to configure without the fragment, and bsk_link
# includes the header - builds the plane, and asks the guard whether the result
# came from this tree. Both files are stamp inputs, so each plane is stamped
# against the world its live gate will land.
#
# chief's list is identical in both worlds the ladder flies, so one chief plane
# answers for both; deputy carries no camera, which makes its plane a genuinely
# different binary rather than a copy under another name. The all-parts build
# with no vehicle named is not a fleet face and is not built here.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

# "<scenario> <vehicle>", one line per binary a live gate boots: the `mission`
# gate flies chief, the `planes` gate flies both halves of the twin.
PLANES=(
    "sim/scenarios/camera_downlink.toml chief"
    "sim/scenarios/twin_cam.toml deputy"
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
