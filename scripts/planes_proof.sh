#!/usr/bin/env bash
# Two birds, two binaries, one world: the factory's claim, read from inside the
# containers that booted them.
#
# A per-vehicle build list is only a claim until a flight shows that the binary
# a craft actually ran was cut for THAT craft. So: raise the twin world, read
# each container's own plane through its own mount (the organ one bird carries
# and its twin does not, the provenance stamp each sees, the wake table each
# landed), and grade every claim where it is true rather than where it is
# convenient. Nothing is read from the host: a host-side witness would pass with
# the wrong directory mounted, which is the failure this bench exists to catch.
#
#   scripts/planes_proof.sh                       # twin_cam: chief with the eye, deputy without
#   PLANES_SCENARIO=... scripts/planes_proof.sh   # any world of two birds whose organs differ
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
RUNTIME="${RUNTIME:-docker}"
SCENARIO="${PLANES_SCENARIO:-sim/scenarios/twin_cam.toml}"
# The compiled organ this bench grades and the birds on either side of it.
# twin_cam mounts a camera on chief only; a world where that is not true proves
# nothing, and the first pair of witnesses says so rather than passing quietly.
EYE_APP="${PLANES_EYE_APP:-cam}"
WITH="${PLANES_WITH:-chief}"
WITHOUT="${PLANES_WITHOUT:-deputy}"
SO_PATH="/work/cfs_mission/mission/build/native/default_cpu1/apps/${EYE_APP}/${EYE_APP}.so"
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

# The world raises both craft and refuses any boot that cannot account for
# itself; every witness below reads what that refusal vouched for, from the
# other side of the container wall.
bash "$REPO/scripts/fleet.sh" up "$SCENARIO" || exit 1

# 1. The compile lists differ where the mounts do: the eye's object file is in
#    one plane and not the other, as each craft itself sees it.
inside "$WITH" "test -e '$SO_PATH'"
check $? "orrery-$WITH flew a plane that compiled ${EYE_APP}.so" "read through its own mount"
inside "$WITHOUT" "test -e '$SO_PATH'"
[ $? -ne 0 ]
check $? "orrery-$WITHOUT flew a plane that compiled NO ${EYE_APP}.so" \
    "absent, as its bird never mounted the organ"

# 2. Two builds, two provenances: each container reads its own stamp through its
#    own mount, and each equals what the guard computes for that bird here.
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

# 3. Each craft woke through its OWN scenario table - not the image fallback and
#    not its neighbour's: the boot sentence carries the vehicle name.
for bird in "$WITH" "$WITHOUT"; do
    log="$($RUNTIME logs "orrery-$bird" 2>&1 || true)"
    if grep -q "startup table: scenario door ($bird)" <<<"$log"; then
        check 0 "orrery-$bird booted on its own wake list" "scenario door ($bird)"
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
