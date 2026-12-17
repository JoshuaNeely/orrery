#!/usr/bin/env bash
# Build the cFS mission in this checkout, inside the firmware service's image (its
# toolchain) as the host user, with the repo at /work.
#
#   scripts/mission_build.sh [prep|build|install|all|run]   (default: all)
#   ORRERY_VEHICLE=chief scripts/mission_build.sh all       (one vehicle's build)
#
# Needs the image (docker compose build firmware). Fetches the cFS core (scripts/fetch_cfs.sh), then
# runs cfs_mission/build.sh, which stamps firmware provenance. Container only:
# the cmake cache records /work. --user keeps the tree writable by the host user;
# fixed --hostname and USER keep cFE's compiled-in build identity reproducible.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUNTIME="${RUNTIME:-docker}"
CFS_IMAGE="${CFS_IMAGE:-orrery-firmware:dev}"
VERB="${1:-all}"

case "$VERB" in
    prep | build | install | all | run) ;;
    *)
        echo "usage: $0 [prep|build|install|all|run]" >&2
        exit 2
        ;;
esac

if ! "$RUNTIME" info >/dev/null 2>&1; then
    echo "mission_build: $RUNTIME is not answering - the mission builds only inside $CFS_IMAGE" >&2
    exit 1
fi

if ! "$RUNTIME" image inspect "$CFS_IMAGE" >/dev/null 2>&1; then
    echo "mission_build: no $CFS_IMAGE here: docker compose build firmware" >&2
    exit 1
fi

# bsk_link includes the generated store header; write the default one if absent.
[ -f "$REPO/cfs_mission/mission/orrery_defs/inc/orrery_store.h" ] ||
    (cd "$REPO" && uv run python -m codegen.emit_store >/dev/null)
# The default table images include the generated table defaults; same rule.
[ -f "$REPO/cfs_mission/mission/orrery_defs/inc/orrery_tables.h" ] ||
    (cd "$REPO" && uv run python -m codegen.emit_tables >/dev/null)

# ORRERY_VEHICLE=chief builds mission/build-chief; unset builds the all-parts mission/build.
RUN_ARGS=()
if [ -n "${ORRERY_VEHICLE:-}" ]; then
    if ! [[ "$ORRERY_VEHICLE" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
        echo "mission_build: ORRERY_VEHICLE=$ORRERY_VEHICLE names no build" \
            "(lowercase alphanumerics, - and _)" >&2
        exit 2
    fi
    RUN_ARGS=(-e "ORRERY_VEHICLE=$ORRERY_VEHICLE")
fi

exec "$RUNTIME" run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp \
    --hostname orrery-build -e USER=orrery-build \
    "${RUN_ARGS[@]}" \
    -v "$REPO":/work "$CFS_IMAGE" \
    bash -c 'set -euo pipefail
        cd /work
        scripts/fetch_cfs.sh
        # separate edslink build dir from the host one
        export EDSLINK_BUILD_DIR=/work/edslink/build-fsw
        cd cfs_mission
        exec ./build.sh "$1"' _ "$VERB"
