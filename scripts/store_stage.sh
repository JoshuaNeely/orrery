#!/usr/bin/env bash
# Empty the onboard file store (cf/img and its manifest) before a vehicle boots.
#
# The store lives in the host build tree and outlives `down`, so a new flight
# would otherwise inherit old frames. Called by `scripts/fleet.sh up` and by
# orrery_defs/cpu1/container-start just before the core starts.
# FRESH_STORE=0 keeps the store: it writes cf/KEEP_STORE holding the scenario
# stem, and only a boot of that scenario honours it.
#
#   scripts/store_stage.sh sweep [--who NAME] [--scenario <path|stem>] [--stage <dir>]
#   scripts/store_stage.sh status [--stage <dir>]
#   scripts/store_stage.sh cam-temp sweep|status [...]
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STAGE_DEFAULT="$REPO/cfs_mission/mission/build/exe/cpu1/cf"
SWEPT=(img manifest.txt manifest.part)   # the frames and their manifest
MARKER=KEEP_STORE                        # written for FRESH_STORE=0
FRESH_ENV=FRESH_STORE
# The rest of /cf (startup tables, apps, tables) belongs to the build and is kept.

die() {
    echo "store_stage: $*" >&2
    exit 1
}

stem_of() { # scenario path or bare stem -> stem
    local raw="${1##*/}"
    printf '%s' "${raw%.toml}"
}

sweep() {
    local who="store_stage" scenario="" stage="$STAGE_DEFAULT"
    while [ $# -gt 0 ]; do
        case "$1" in
            --who) who="$2"; shift 2 ;;
            --scenario) scenario="$2"; shift 2 ;;
            --stage) stage="$2"; shift 2 ;;
            *) die "unknown argument for 'sweep': $1" ;;
        esac
    done

    local want="${!FRESH_ENV:-}"
    case "$want" in
        "" | 0 | 1) ;;
        *) die "$FRESH_ENV must be 1 (wipe, the default) or 0 (named override); got '$want'" ;;
    esac
    [ -d "$stage" ] || return 0 # no build, nothing to sweep

    if [ "$want" = "0" ]; then
        # The stem, not a path, so host and container paths match.
        local named
        named="$(stem_of "${scenario:-}")"
        [ -e "$stage/$MARKER" ] || printf '%s\n' "${named:-unscoped}" >"$stage/$MARKER"
        echo "[$who] $FRESH_ENV=0: keeping the seeded store stage (inheritance is the thing under test)"
        return 0
    fi

    if [ -e "$stage/$MARKER" ]; then
        local seeded_for seeded_for_show
        seeded_for="$(head -n1 "$stage/$MARKER" 2>/dev/null | tr -d '[:space:]')"
        seeded_for_show="${seeded_for:-unscoped}"
        if [ -n "${scenario:-}" ] && [ "$seeded_for" = "$(stem_of "$scenario")" ]; then
            # Not consumed here: every vehicle in the fleet must see it.
            echo "[$who] $MARKER names this scenario ($seeded_for_show): keeping the seeded store stage"
            return 0
        fi
        rm -f "$stage/$MARKER"
        echo "[$who] stale $MARKER for '$seeded_for_show': this boot is '${scenario:-unnamed}' -> '$(stem_of "${scenario:-}")', so the store is swept anyway"
    fi

    local removed=() name
    for name in "${SWEPT[@]}"; do
        [ -e "$stage/$name" ] || continue
        removed+=("$name")
        if [ -d "$stage/$name" ]; then
            rm -rf "$stage/$name"
        else
            rm -f "$stage/$name"
        fi
    done
    if [ ${#removed[@]} -gt 0 ]; then
        echo "[$who] store stage swept: a fresh spacecraft boots with nothing to stage (${removed[*]})"
    fi
}

status() {
    local stage="$STAGE_DEFAULT"
    while [ $# -gt 0 ]; do
        case "$1" in
            --stage) stage="$2"; shift 2 ;;
            *) die "unknown argument for 'status': $1" ;;
        esac
    done
    [ -d "$stage" ] || {
        echo "no stage at $stage"
        return 0
    }
    local files=0
    if [ -d "$stage/img" ]; then
        files="$(find "$stage/img" -type f | wc -l | tr -d ' ')"
    fi
    printf 'stage=%s files=%s manifest=%s marker=%s\n' \
        "$stage" "$files" \
        "$([ -e "$stage/manifest.txt" ] && echo yes || echo no)" \
        "$([ -e "$stage/$MARKER" ] && head -n1 "$stage/$MARKER" | tr -d '[:space:]' || echo none)"
}

# Host temp dirs written per recording camera (sim/forge_scenario/camera.py); a world that
# dies before writing its flight record leaves them behind.
CAM_TEMP_GLOB="cam_store_*"
CAM_TEMP_GRACE_S=120

cam_temp_sweep() {
    local who="store_stage" grace="$CAM_TEMP_GRACE_S" root="${TMPDIR:-/tmp}"
    while [ $# -gt 0 ]; do
        case "$1" in
            --who) who="$2"; shift 2 ;;
            --grace) grace="$2"; shift 2 ;;
            --root) root="$2"; shift 2 ;;
            *) die "unknown argument for 'cam-temp sweep': $1" ;;
        esac
    done
    # A live world touches its dir with every frame, so the grace window spares it.
    # Use `--grace 0` only when no world is running.
    local found=0 bytes=0 dir
    while IFS= read -r dir; do
        [ -n "$dir" ] || continue
        found=$((found + 1))
        rm -rf "$dir"
    done < <(
        if [ "$grace" -gt 0 ]; then
            find "$root" -maxdepth 1 -type d -name "$CAM_TEMP_GLOB" \
                "-mmin" "+$(((grace + 59) / 60))" 2>/dev/null
        else
            find "$root" -maxdepth 1 -type d -name "$CAM_TEMP_GLOB" 2>/dev/null
        fi
    )
    if [ "$found" -gt 0 ]; then
        bytes="$(du -sh "$root" 2>/dev/null | cut -f1)"
        echo "[$who] camera store temp swept: $found dir(s) older than ${grace}s, $root now $bytes"
    fi
}

cam_temp_status() {
    local root="${TMPDIR:-/tmp}"
    while [ $# -gt 0 ]; do
        case "$1" in
            --root) root="$2"; shift 2 ;;
            *) die "unknown argument for 'cam-temp status': $1" ;;
        esac
    done
    local dirs=0 files=0
    dirs="$(find "$root" -maxdepth 1 -type d -name "$CAM_TEMP_GLOB" 2>/dev/null | wc -l | tr -d ' ')"
    files="$(find "$root" -maxdepth 2 -path "$root/$CAM_TEMP_GLOB/*" -type f 2>/dev/null | wc -l | tr -d ' ')"
    printf 'cam_temp root=%s dirs=%s files~%s\n' "$root" "$dirs" "$files"
}

case "${1:-}" in
    sweep) shift; sweep "$@" ;;
    cam-temp)
        shift
        case "${1:-status}" in
            sweep) shift; cam_temp_sweep "$@" ;;
            status) shift; cam_temp_status "$@" ;;
            *) die "cam-temp wants 'sweep' or 'status'" ;;
        esac
        ;;
    status)
        shift
        status "$@"
        ;;
    *)
        echo "usage: store_stage.sh sweep [--who NAME] [--scenario <path|stem>] [--stage <dir>]" >&2
        echo "       store_stage.sh cam-temp sweep [--who NAME] [--grace SECONDS] [--root DIR]" >&2
        echo "       store_stage.sh status [--stage <dir>]" >&2
        echo "       store_stage.sh cam-temp status [--root DIR]" >&2
        exit 2
        ;;
esac
