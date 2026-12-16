#!/usr/bin/env bash
# Keep every finished vehicle build, keyed by its provenance stamp, and put the one a
# scenario needs in place before launch.
#
#   scripts/firmware_cache.sh select <vehicle>   make build-<vehicle> the build this tree needs
#   scripts/firmware_cache.sh list               cached builds, newest first, with sizes
#
# A vehicle flies cfs_mission/mission/build-<vehicle>; its cmake tree records that path,
# so cached builds are moved back to it whole, never built elsewhere. Run select after
# codegen.emit_applist and codegen.emit_store, which land the stamp's generated inputs.
# ORRERY_FIRMWARE_CACHE_KEEP (default 8) bounds the cached builds per vehicle.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MISSION="$REPO/cfs_mission/mission"
CACHE="$MISSION/firmware-cache"
KEEP="${ORRERY_FIRMWARE_CACHE_KEEP:-8}"

die() {
    echo "firmware_cache.sh: $*" >&2
    exit 1
}

# The stamp of a finished build in $1, or nothing for a missing or partial one.
stamp_of() {
    [ -x "$1/exe/cpu1/core-cpu1" ] && [ -f "$1/orrery_firmware.sha" ] || return 0
    head -n1 "$1/orrery_firmware.sha"
}

# Delete all but the newest $KEEP cached builds of vehicle $1.
prune() {
    local dir
    [ -d "$CACHE/$1" ] || return 0
    while read -r dir; do
        rm -rf "${CACHE:?}/$1/$dir"
    done < <(ls -1t "$CACHE/$1" | tail -n +"$((KEEP + 1))")
}

select_build() {
    local vehicle="$1" dir want have
    [[ "$vehicle" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || die "'$vehicle' names no build"
    [[ "$KEEP" =~ ^[0-9]+$ ]] || die "ORRERY_FIRMWARE_CACHE_KEEP=$KEEP is not a count"
    dir="$MISSION/build-$vehicle"
    # cfs_mission/build.sh prep writes this marker too; it is a stamp input, so it must
    # exist before the stamp this launch needs can be computed.
    mkdir -p "$dir"
    printf 'mission_applist_%s.cmake\n' "$vehicle" >"$dir/orrery_applist_choice"
    want="$(ORRERY_VEHICLE="$vehicle" bash "$REPO/scripts/firmware.sh" hash)" ||
        die "cannot compute the stamp $vehicle needs"
    have="$(stamp_of "$dir")"
    if [ "$have" = "$want" ]; then
        echo "current ${want:0:12}"
        return 0
    fi
    mkdir -p "$CACHE/$vehicle"
    if [ "$(stamp_of "$CACHE/$vehicle/$want")" = "$want" ]; then
        if [ -n "$have" ]; then
            rm -rf "${CACHE:?}/$vehicle/$have"
            mv "$dir" "$CACHE/$vehicle/$have"
            touch "$CACHE/$vehicle/$have"
        else
            rm -rf "$dir"
        fi
        mv "$CACHE/$vehicle/$want" "$dir"
        echo "cached ${want:0:12}"
    else
        # Keep a copy of the finished build and rebuild incrementally in place.
        if [ -n "$have" ] && [ ! -d "$CACHE/$vehicle/$have" ]; then
            rm -rf "${CACHE:?}/$vehicle/.incoming"
            cp -a --reflink=auto "$dir" "$CACHE/$vehicle/.incoming"
            mv "$CACHE/$vehicle/.incoming" "$CACHE/$vehicle/$have"
            touch "$CACHE/$vehicle/$have"
        fi
        echo "build ${want:0:12}"
    fi
    prune "$vehicle"
}

list_builds() {
    local vehicle dir
    [ -d "$CACHE" ] || return 0
    for vehicle in "$CACHE"/*/; do
        [ -d "$vehicle" ] || continue
        vehicle="${vehicle%/}"
        while read -r dir; do
            [ -n "$dir" ] || continue
            printf '%s %s %s\n' "${vehicle##*/}" "${dir:0:12}" "$(du -sm "$vehicle/$dir" | cut -f1)MB"
        done < <(ls -1t "$vehicle")
    done
}

case "${1:-}" in
    select)
        [ $# -eq 2 ] || die "usage: firmware_cache.sh select <vehicle>"
        select_build "$2"
        ;;
    list)
        list_builds
        ;;
    *)
        die "usage: firmware_cache.sh select <vehicle> | list"
        ;;
esac
