#!/usr/bin/env bash
# Check that each vehicle in a two-vehicle fleet runs firmware built for it.
#
# Reads, from inside each container, whether the camera app was compiled, the
# provenance stamp, and the startup table used at boot. Reading from the host
# would miss a wrong mount.
#
#   scripts/planes_proof.sh                       # pair_cam: chief has a camera, deputy does not
#   PLANES_SCENARIO=... scripts/planes_proof.sh   # any two-vehicle scenario whose apps differ
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
RUNTIME="${RUNTIME:-docker}"
SCENARIO="${PLANES_SCENARIO:-sim/scenarios/pair_cam.toml}"
# The app present on WITH and absent on WITHOUT.
CHECK_APP="${FIRMWARE_CHECK_APP:-cam}"
WITH="${PLANES_WITH:-chief}"
WITHOUT="${PLANES_WITHOUT:-deputy}"
SO_PATH="/work/cfs_mission/mission/build/native/default_cpu1/apps/${CHECK_APP}/${CHECK_APP}.so"
STAMP_PATH="/work/cfs_mission/mission/build/orrery_firmware.sha"
FAILED=0

check() {
    # check <0-for-ok> <subject> <what was seen>
    if [ "$1" = 0 ]; then
        echo "[ok]   $2: $3"
    else
        echo "[FAIL] $2: $3" >&2
        FAILED=1
    fi
}

inside() { $RUNTIME exec "orrery-$1" bash -c "$2" >/dev/null 2>&1; }

read_inside() { $RUNTIME exec "orrery-$1" bash -c "$2" 2>/dev/null; }

cleanup() { bash "$REPO/scripts/fleet.sh" down >/dev/null 2>&1 || true; }
trap cleanup EXIT

bash "$REPO/scripts/fleet.sh" up "$SCENARIO" || exit 1

# 1. The camera app is compiled for one vehicle and not the other.
inside "$WITH" "test -e '$SO_PATH'"
check $? "orrery-$WITH flew a plane that compiled ${CHECK_APP}.so" "read through its own mount"
inside "$WITHOUT" "test -e '$SO_PATH'"
[ $? -ne 0 ]
check $? "orrery-$WITHOUT flew a plane that compiled NO ${CHECK_APP}.so" \
    "absent, as its bird never mounted the organ"

# 2. Each container's stamp matches this tree, and the two stamps differ.
stamp_with="$(read_inside "$WITH" "head -n1 '$STAMP_PATH'")"
stamp_without="$(read_inside "$WITHOUT" "head -n1 '$STAMP_PATH'")"
for pair in "$WITH:$stamp_with" "$WITHOUT:$stamp_without"; do
    bird="${pair%%:*}"
    seen="${pair#*:}"
    want="$(ORRERY_VEHICLE="$bird" bash "$REPO/scripts/firmware.sh" hash | tr -d '[:space:]')"
    if [ -n "$seen" ] && [ "$seen" = "$want" ]; then
        check 0 "orrery-$bird's stamp is this tree's" "${seen:0:12}"
    else
        check 1 "orrery-$bird's stamp is this tree's" \
            "saw '${seen:0:12}' (empty means no stamp), tree wants ${want:0:12}"
    fi
done
[ -n "$stamp_with" ] && [ "$stamp_with" != "$stamp_without" ]
check $? "the two craft booted two different builds" \
    "${stamp_with:0:12} against ${stamp_without:0:12}"

# 3. Each vehicle booted from its own scenario startup table.
for bird in "$WITH" "$WITHOUT"; do
    log="$($RUNTIME logs "orrery-$bird" 2>&1 || true)"
    if grep -q "startup table: scenario table ($bird)" <<<"$log"; then
        check 0 "orrery-$bird booted on its own wake list" "scenario table ($bird)"
    else
        check 1 "orrery-$bird booted on its own wake list" "no such line in its log"
    fi
done

if [ "$FAILED" = 0 ]; then
    echo "[planes] $SCENARIO: every craft flew the firmware cut for it, and every"
    echo "         witness was read inside the container that flew it"
else
    echo "[planes] $SCENARIO: at least one witness disagreed with the plan" >&2
fi
exit "$FAILED"
