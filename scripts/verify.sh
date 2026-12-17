#!/usr/bin/env bash
# Run the acceptance checks in order: offline, build, live.
#
#   scripts/verify.sh                      all tiers
#   scripts/verify.sh --tier offline       tests, lint, format, types (~10 s)
#   scripts/verify.sh --tier build         cFS pin, EDS database, firmware service builds
#   scripts/verify.sh --tier live          smoke.sh, mission.sh and check_fleet_firmware.sh
#
# The build and live tiers need the services running: docker compose up -d.
#   scripts/verify.sh --list               print the plan
#   scripts/verify.sh --only mission       run checks whose name matches (comma-separated)
#   --keep-going   continue past failures   --allow-dirty   run live checks on a dirty tree
#   --no-restore   leave a run that was flying stopped afterwards
#
# Tiers are cumulative. Logs go to $STATE_DIR/checks/<UTC stamp>/, one per check.
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

TIER=live
KEEP_GOING=0
LIST_ONLY=0
ALLOW_DIRTY=0
NO_RESTORE=0
ONLY=""
CHECK_TIMEOUT="${CHECK_TIMEOUT:-3600}"

# A check killed by `timeout` must not lose buffered output.
export PYTHONUNBUFFERED=1
STATE_DIR="${STATE_DIR:-$REPO/state}"
LOG_DIR="${CHECK_LOG_DIR:-$STATE_DIR/checks/$(date -u +%Y%m%d-%H%M%SZ)}"
PERPETUAL="${PERPETUAL_SCENARIO:-sim/scenarios/pair_ops.toml}"

# tier | check | what it proves | command | tag
CHECKS=(
    "offline|pytest|mirrors, registry, policy, equipment handshake|uv run pytest -q|"
    "offline|ruff|no lint debt|uv run ruff check .|"
    "offline|format|generated and hand-written surfaces are formatted|uv run ruff format --check .|"
    "offline|types|no untyped drift in the harness|uv run ty check .|"
    "build|cfs-pin|the core on disk IS the pinned core: right commit, pristine, complete|bash scripts/fetch_cfs.sh --verify|"
    "build|edslink|EDS database + binding: each container's REAL size, checked against struct.pack|bash edslink/build.sh all|"
    "build|mission-build|the firmware service builds what the live checks fly from its source; chief's list is the whole shipped inventory|uv run python -m control build camera_downlink pair_cam|"
    "live|smoke|chief and pair_ops boot every app, match equipment and end ok unpaced; the wheel-failure lesson passes its grade|bash scripts/smoke.sh|"
    "live|mission|one satellite, ten features, one report: identity, the loop, the command check, imaging, the store, a file down, the sequence, comms, scope, reboot|bash scripts/mission.sh|"
    "live|fleet-firmware|two spacecraft boot two binaries: each slot's own apps, stamp and startup table, read from the slot that flies it|bash scripts/check_fleet_firmware.sh|"
)

declare -A TIER_RANK=([offline]=1 [build]=2 [live]=3)

usage() {
    # prints the header comment
    awk 'NR>1 && /^#/ {sub(/^# ?/, ""); print; next} NR>1 {exit}' "${BASH_SOURCE[0]}"
}

# Each check runs in a child shell (`bash -c`), so it must be a script or argv,
# never a function or unexported variable defined here.

while [ $# -gt 0 ]; do
    case "$1" in
        --tier) TIER="${2:?--tier wants offline, build, live, or all}"; shift 2 ;;
        --keep-going) KEEP_GOING=1; shift ;;
        --list) LIST_ONLY=1; shift ;;
        --allow-dirty) ALLOW_DIRTY=1; shift ;;
        --no-restore) NO_RESTORE=1; shift ;;
        --only) ONLY="${2:?--only wants a name fragment}"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "verify.sh: unknown option $1 (try --help)" >&2; exit 2 ;;
    esac
done

[ "$TIER" = all ] && TIER=live
if [ -z "${TIER_RANK[$TIER]:-}" ]; then
    echo "verify.sh: no such tier '$TIER' (offline, build, live, all)" >&2
    exit 2
fi
WANTED_TIER="${TIER_RANK[$TIER]}"
# --only searches every tier.
if [ -n "$ONLY" ] && [ "$WANTED_TIER" -lt "${TIER_RANK[live]}" ]; then
    WANTED_TIER="${TIER_RANK[live]}"
fi

# --- plan -------------------------------------------------------------------
# `--only` takes comma-separated name fragments; `*` is a wildcard.
wanted_by_name() {
    local name="$1" frag
    [ -z "$ONLY" ] && return 0
    local IFS=','
    for frag in $ONLY; do
        frag="${frag// /}"
        [ -n "$frag" ] || continue
        # shellcheck disable=SC2254  # the fragment is a pattern
        [[ "$name" == *"${frag//\*/*}"* ]] && return 0
    done
    return 1
}

selected() {
    local entry tier name proves cmd tag rank
    for entry in "${CHECKS[@]}"; do
        IFS='|' read -r tier name proves cmd tag <<<"$entry"
        rank="${TIER_RANK[$tier]}"
        [ "$rank" -le "$WANTED_TIER" ] || continue
        wanted_by_name "$name" || continue
        printf '%s\n' "$tier|$name|$proves|$cmd|$tag"
    done
}

if [ "$LIST_ONLY" -eq 1 ]; then
    echo "tiers up to: $TIER    logs: $LOG_DIR"
    while IFS='|' read -r tier name proves cmd tag; do
        printf '  [%-7s] %-14s %s\n' "$tier" "$name" "$proves"
        if [ -n "$tag" ]; then
            printf '  %17s (COSMOS is probed with one JSON-RPC call before this runs)\n' ""
        fi
        printf '  %17s $ %s\n' "" "$cmd"
    done < <(selected)
    exit 0
fi

# --- preflight --------------------------------------------------------------
# One run at a time, since runs share the services. The lock is held on fd 9, so a
# killed run releases it. VERIFY_LOCK overrides the path (tests run nested).
LOCK="${VERIFY_LOCK:-$STATE_DIR/verify.lock}"
if ! command -v flock >/dev/null 2>&1; then
    echo "verify.sh: no flock(1) on this host, and an unenforced lock is not a lock." >&2
    echo "          Install util-linux, or run one sequence by hand." >&2
    exit 2
fi
mkdir -p "$STATE_DIR"
exec 9>"$LOCK"
if ! flock -n 9; then
    holder="$(cat "$LOCK" 2>/dev/null || true)"
    echo "verify.sh: another sequence holds $LOCK (pid ${holder:-unnamed})," >&2
    echo "          and two sequences fight over one set of services: wait for that pid, or stop it." >&2
    exit 2
fi
printf '%s\n' "$$" >&9

mkdir -p "$LOG_DIR"
RESULTS=()
FAILURES=0
SKIPPED=0
BLOCKED=0
RAN=0
BUILD_BROKEN=""
SWEPT=0
FLEET_AT_START=0
STOPPED_AT=""

# 1 when control has a run flying, else 0.
active_runs() {
    uv run python -m control status 2>/dev/null </dev/null | grep -c '^active run:' || true
}

# Ground checks need the orrery targets loaded, not just a COSMOS that answers.
cosmos_answers() {
    GROUND_WHY="$(uv run python -c 'import sys

try:
    from sim.cosmos_api import login, rpc

    targets = set(rpc(login(), "get_target_names"))
except Exception as exc:  # noqa: BLE001 - "not ready" has many shapes, one message
    sys.exit(f"COSMOS did not answer: {type(exc).__name__}: {str(exc).splitlines()[0]}")

missing = sorted({"SAT_CHIEF", "TRUTH_CHIEF"} - targets)
if missing:
    sys.exit(f"loaded targets lack {missing} - the orrery gem is not loaded")
' </dev/null 2>&1)"
    [ -z "$GROUND_WHY" ]
}

restore_fleet() {
    local code=$?
    if [ "$SWEPT" -eq 1 ] && [ "$NO_RESTORE" -eq 0 ] && [ "$FLEET_AT_START" -gt 0 ]; then
        echo "--- restoring the standing run ($PERPETUAL, until stopped) ---"
        uv run python -m control up "$PERPETUAL" --until-stopped </dev/null \
            >"$STATE_DIR/checks_restore.log" 2>&1 || {
            echo "verify.sh: RESTORE FAILED - see $STATE_DIR/checks_restore.log" >&2
            echo "          nothing is flying until this succeeds; re-run:" >&2
            echo "          uv run python -m control up $PERPETUAL --until-stopped" >&2
        }
    fi
    if [ -n "$STOPPED_AT" ]; then
        echo "verify.sh: stopped at '$STOPPED_AT'; the rest of the sequence did not run"
    fi
    echo "logs: $LOG_DIR"
    exit "$code"
}
trap restore_fleet EXIT

echo "=== orrery checks: tiers up to $TIER, logs $LOG_DIR ==="

if [ "$WANTED_TIER" -ge 3 ]; then
    FLEET_AT_START="$(active_runs)"
    if [ "$FLEET_AT_START" -gt 0 ] && [ "$KEEP_GOING" -eq 0 ]; then
        echo "note: a run is flying; it will be stopped, and $PERPETUAL flown again afterwards"
    fi
    if [ -n "$(git status --porcelain)" ] && [ "$ALLOW_DIRTY" -eq 0 ]; then
        echo "verify.sh: the tree is DIRTY, and live checks record 'git status' as their report."
        echo "          Commit or stash first, or pass --allow-dirty to fly anyway"
        echo "          (that voids the report those checks are collecting)."
        git status --porcelain | sed 's/^/            /'
        STOPPED_AT="dirty tree"
        exit 1
    fi
    if ! uv run python -m control status >/dev/null 2>&1 </dev/null; then
        echo "verify.sh: the control service is not answering: docker compose up -d" >&2
        STOPPED_AT="no control service"
        exit 1
    fi
fi

TIMEOUT_BIN=""
command -v timeout >/dev/null 2>&1 && TIMEOUT_BIN="timeout ${CHECK_TIMEOUT}s"

# Prints one line when a check starts and one when it ends.
run_check() {
    local tier=$1 name=$2 proves=$3 cmd=$4 log="$LOG_DIR/$1-$2.log"
    local start rc dur status
    printf '%-7s %-13s running    %s\n' "$tier" "$name" "$proves"
    start=$SECONDS
    # shellcheck disable=SC2086  # TIMEOUT_BIN is split on purpose
    # No stdin: the caller's `while read` loop feeds the plan through it.
    $TIMEOUT_BIN bash -c "$cmd" </dev/null >"$log" 2>&1
    rc=$?
    dur=$((SECONDS - start))
    if [ "$rc" -eq 0 ]; then
        status=PASS
    elif [ "$rc" -eq 124 ]; then
        status="TIMEOUT (${CHECK_TIMEOUT}s)"
    else
        status="FAIL (rc=$rc)"
    fi
    printf '        %-13s %-14s %ss\n' "" "$status" "$dur"
    [ "$status" = PASS ] || printf '                 log: %s\n' "$log"
    RESULTS+=("$status|$name")
    [ "$status" = PASS ] && return 0
    return 1
}

GROUND_OK=""
while IFS='|' read -r tier name proves cmd tag; do
    [ -n "$tier" ] || continue

    # Live checks need the build tier, even under --keep-going; report them
    # BLOCKED before the teardown so a broken build leaves the run flying.
    if [ "$tier" = live ] && [ -n "$BUILD_BROKEN" ]; then
        printf '%-7s %-13s %-14s  the build tier did not pass (%s)\n' \
            "$tier" "$name" "BLOCKED" "$BUILD_BROKEN"
        RESULTS+=("BLOCKED|$name")
        BLOCKED=$((BLOCKED + 1))
        continue
    fi

    RAN=$((RAN + 1))

    if [ "$tier" = live ] && [ "$SWEPT" -eq 0 ]; then
        echo "--- stopping any run (digest checks must anchor against nothing) ---"
        uv run python -m control down </dev/null >"$LOG_DIR/sweep.log" 2>&1 || true
        SWEPT=1
    fi

    if [ "$tag" = ground ]; then
        if [ -z "$GROUND_OK" ]; then
            if cosmos_answers; then
                GROUND_OK=1
            else
                GROUND_OK=0
            fi
        fi
        if [ "$GROUND_OK" = 0 ]; then
            printf '%-7s %-13s %-14s  %s\n' "$tier" "$name" "INCOMPLETE" \
                "${GROUND_WHY:-COSMOS JSON-RPC did not answer}" | cut -c1-150
            echo "                 fix: bash scripts/cosmos_stack.sh   (loads the current gem)"
            RESULTS+=("INCOMPLETE|$name")
            SKIPPED=$((SKIPPED + 1))
            [ "$KEEP_GOING" -eq 1 ] && continue
            STOPPED_AT="$name (COSMOS not loaded)"
            exit 1
        fi
    fi

    if ! run_check "$tier" "$name" "$proves" "$cmd"; then
        if [ "$tier" = build ]; then
            BUILD_BROKEN="$name"
        fi
        if [ "$KEEP_GOING" -eq 1 ]; then
            FAILURES=$((FAILURES + 1))
            continue
        fi
        FAILURES=$((FAILURES + 1))
        STOPPED_AT="$name"
        break
    fi
done < <(selected | tee "$LOG_DIR/check-plan.txt")

# Fail if fewer checks ran than were planned.
PLANNED=$(grep -c . "$LOG_DIR/check-plan.txt" 2>/dev/null || echo 0)
if [ "$PLANNED" -ne "$RAN" ]; then
    if [ -n "$STOPPED_AT" ]; then
        echo "verify.sh: the sequence STOPPED at '$STOPPED_AT' with the plan short -"
        echo "           plan had $PLANNED, $RAN ran, $((PLANNED - RAN)) checks never flew."
    else
        echo "verify.sh: the runner lost checks UNDECLARED - plan had $PLANNED, $RAN ran."
        echo "           planned:"
        cut -d'|' -f2 "$LOG_DIR/check-plan.txt" | sed 's/^/             /'
    fi
    echo "           the result above is INCOMPLETE, not green."
    exit 1
fi

# --- result ----------------------------------------------------------------
echo
echo "=== result ==="
for result in "${RESULTS[@]}"; do
    printf '  %-14s %s\n' "${result%%|*}" "${result#*|}"
done
if [ "$BLOCKED" -gt 0 ]; then
    echo "BLOCKED: $BLOCKED check(s) never ran - the build tier failed ($BUILD_BROKEN)"
    echo "         Fix the build; the services were left as they were."
    exit 1
fi
if [ "$SKIPPED" -gt 0 ]; then
    echo "INCOMPLETE: $SKIPPED check(s) could not run - that is not a green run"
    exit 1
fi
if [ "$FAILURES" -gt 0 ]; then
    echo "FAILED: $FAILURES of $RAN check(s) did not pass"
    exit 1
fi
echo "ALL $RAN CHECKS PASS - tiers up to $TIER"
