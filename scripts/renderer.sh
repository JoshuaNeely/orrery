#!/usr/bin/env bash
# Start and stop the scryer renderer for scenarios with [[camera]].
#
#   scripts/renderer.sh stage <scenario.toml> [stem]
#   scripts/renderer.sh down  [stem]
#
# Backends: the orrery-render:dev container (default, pinned by scryer.lock) or a
# host build (RENDERER_BACKEND=host). Rules:
# - scryer binds the scene socket; readiness is read from `ss -tln`, never by
#   connecting, because a probe connection breaks the world's first request.
# - an existing listener on the port is refused.
# - both backends write $STATE_DIR/fleet_<stem>_renderer.json (binary hash,
#   commit, device) for the flight manifest, and `down` removes it.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE_DIR="${STATE_DIR:-$REPO/state}"
# Host backend: a scryer checkout beside orrery unless SCRYER_HOME or SCRYER_BIN says otherwise.
SCRYER_HOME="${SCRYER_HOME:-$REPO/../scryer}"
SCRYER_BIN="${SCRYER_BIN:-$SCRYER_HOME/target/release/scryer}"
SCRYER_ASSETS="${SCRYER_ASSETS:-$SCRYER_HOME/assets}"
# container (default) or host; fleet.sh sets host for RENDERER=scryer-host.
BACKEND="${RENDERER_BACKEND:-container}"
PORT="${CHIEF_VIZ:-5556}"
# Extra scryer flags, word-split.
SCRYER_EXTRA="${SCRYER_ARGS:-}"

listening() { ss -tln | grep -qE ":$PORT([[:space:]]|$)"; }

refuse() {
    echo "renderer.sh: $*" >&2
    exit 2
}

# Build the host binary if cargo and the source are present; otherwise print how.
resolve_binary() {
    [ -x "$SCRYER_BIN" ] && return 0
    if [ "${SCRYER_BUILD:-1}" = 1 ] && [ -f "$SCRYER_HOME/Cargo.toml" ] &&
            command -v cargo >/dev/null 2>&1; then
        echo "--- building the scene generator (release) in $SCRYER_HOME ---"
        (cd "$SCRYER_HOME" && cargo build --release -p scryer) >/dev/null ||
            refuse "the scene generator would not build in $SCRYER_HOME"
    fi
    [ -x "$SCRYER_BIN" ] || refuse "$SCRYER_BIN is not an executable:
             cargo build --release -p scryer in $SCRYER_HOME,
             or point SCRYER_BIN at a generator that is built"
}

# Set SCRYER_SHA, SCRYER_COMMIT and SCRYER_VERSION for the host binary, or `unknown`.
# Do not call inside `$( )`: it sets globals.
gather_identity() {
    SCRYER_SHA="$(sha256sum "$SCRYER_BIN" 2>/dev/null | cut -d' ' -f1 || echo unknown)"
    SCRYER_COMMIT="unknown"
    [ -d "$SCRYER_HOME/.git" ] &&
        SCRYER_COMMIT="$(cd "$SCRYER_HOME" && git rev-parse HEAD 2>/dev/null || echo unknown)"
    SCRYER_VERSION="unknown"
    [ -f "$SCRYER_HOME/Cargo.toml" ] &&
        SCRYER_VERSION="$(sed -n 's/^version = "\([^"]*\)".*/\1/p' "$SCRYER_HOME/Cargo.toml" | head -1)"
    [ -n "$SCRYER_VERSION" ] || SCRYER_VERSION="unknown"
}

# ---- container backend (default) ---------------------------------------------
COMPOSE="${COMPOSE:-docker compose -f $REPO/compose.yml -p orrery}"
# compose requires the host ids even when this runs without fleet.sh.
export ORRERY_UID="${ORRERY_UID:-$(id -u)}" ORRERY_GID="${ORRERY_GID:-$(id -g)}"
RENDER_IMAGE="${RENDER_IMAGE:-orrery-render:dev}"

# Set RENDER_DEVICE and RENDER_OVERLAY from RENDER_GPU; refuse hardware that is absent.
choose_device() {
    RENDER_OVERLAY=""
    case "${RENDER_GPU:-}" in
    "") RENDER_DEVICE="lavapipe (software)" ;;
    nvidia)
        docker info --format '{{join (keys .Runtimes) " "}}' 2>/dev/null | grep -qw nvidia ||
            refuse "RENDER_GPU=nvidia needs the NVIDIA Container Toolkit on this host: install it, or unset RENDER_GPU and render on the software device"
        RENDER_DEVICE="host GPU via the nvidia runtime"
        RENDER_OVERLAY="$REPO/docker/render-nvidia.yml"
        ;;
    dri)
        [ -e /dev/dri ] ||
            refuse "RENDER_GPU=dri and this host has no /dev/dri: unset RENDER_GPU and render on the software device"
        RENDER_DEVICE="host GPU via /dev/dri"
        RENDER_OVERLAY="$REPO/docker/render-dri.yml"
        ;;
    *) refuse "RENDER_GPU='${RENDER_GPU:-}' names no device path (nvidia, dri, or unset for software)" ;;
    esac
}

# Set SCRYER_SHA, SCRYER_COMMIT and SCRYER_VERSION from the image id, labels and VERSION file.
image_identity() {
    SCRYER_SHA="$(docker image inspect --format '{{.Id}}' "$RENDER_IMAGE" 2>/dev/null |
        sed 's/^sha256://' || echo unknown)"
    SCRYER_COMMIT="$(docker image inspect --format \
        '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$RENDER_IMAGE" 2>/dev/null || true)"
    [ -n "$SCRYER_COMMIT" ] || SCRYER_COMMIT="unknown"
    SCRYER_VERSION="$(docker run --rm --entrypoint cat "$RENDER_IMAGE" /opt/scryer/VERSION 2>/dev/null |
        sed -n 's/^version=//p' | head -1)"
    [ -n "$SCRYER_VERSION" ] || SCRYER_VERSION="unknown"
}

# Write a compose overlay carrying SCRYER_ARGS as the render `command`.
# A shell wrapper would intercept SIGTERM; arguments with quotes are refused.
args_overlay() {
    local where="$1" arg
    case "$SCRYER_EXTRA" in
    *[![:print:]]*) refuse "SCRYER_ARGS carries a control character: the render overlay cannot carry it" ;;
    esac
    for arg in $SCRYER_EXTRA; do
        case "$arg" in
        *'"'* | *"'"*) refuse "SCRYER_ARGS carries a quote ('$arg'): the render overlay cannot carry it" ;;
        esac
    done
    mkdir -p "$(dirname "$where")"
    {
        echo 'services:'
        echo '  render:'
        echo '    command:'
        printf '      - "--bind"\n      - "tcp://127.0.0.1:%s"\n' "$PORT"
        printf '      - "--assets"\n      - "/opt/scryer/assets"\n'
        for arg in $SCRYER_EXTRA; do printf '      - "%s"\n' "$arg"; done
    } >"$where"
}

container_stage() {
    local record="$1" overlay=()
    if listening; then
        [ "$(docker ps --filter name=^orrery-render$ --format '{{.Names}}' 2>/dev/null)" =
            "orrery-render" ] ||
            refuse "tcp/$PORT already has a listener that is not this fleet's render container - clear it before flying cameras"
        echo "--- renderer already staged (orrery-render on tcp/$PORT) ---"
        return 0
    fi
    choose_device
    bash "$REPO/scripts/image.sh" render >/dev/null ||
        refuse "the scene generator image would not build (scripts/image.sh render)"
    image_identity
    # compose mounts $ORRERY_STATE as /state, where the world reads the record
    export ORRERY_STATE="$STATE_DIR"
    if [ -n "$SCRYER_EXTRA" ]; then
        local cmd_overlay="$STATE_DIR/compose/${stem}.render.yml"
        args_overlay "$cmd_overlay"
        overlay+=(-f "$cmd_overlay")
    fi
    [ -n "$RENDER_OVERLAY" ] && overlay+=(-f "$RENDER_OVERLAY")
    # shellcheck disable=SC2086  # the overlay array may be empty
    $COMPOSE ${overlay[@]+"${overlay[@]}"} up -d render >/dev/null 2>&1 ||
        refuse "the render container would not start: $COMPOSE up -d render"
    # Wait for the bind; on failure show the container's log.
    for ((t = 0; t < 60; ++t)); do
        listening && break
        sleep 0.5
    done
    if ! listening; then
        $COMPOSE ${overlay[@]+"${overlay[@]}"} logs --tail 8 render 2>&1 |
            sed -n 's/^/  render| /p' >&2 || true
        $COMPOSE ${overlay[@]+"${overlay[@]}"} stop render >/dev/null 2>&1 || true
        refuse "the render container bound nothing on tcp/$PORT in 30 s (its log above) - the image carries Mesa's software rasterizer, so a device failure here is a broken image or a refused socket, not a missing GPU"
    fi
    printf '{"name":"scryer","version":"%s","binary":"%s","sha256":"%s","commit":"%s","port":%s,"backend":"container","device":"%s","staged_utc":"%s"}\n' \
        "$SCRYER_VERSION" "image:$RENDER_IMAGE" "$SCRYER_SHA" "$SCRYER_COMMIT" \
        "$PORT" "$RENDER_DEVICE" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$record"
    echo "--- renderer staged: orrery-render on tcp/$PORT, image sha256 ${SCRYER_SHA:0:16}" \
        "commit ${SCRYER_COMMIT:0:12} version $SCRYER_VERSION, device $RENDER_DEVICE ---"
}

container_down() {
    # Records are cleared even when no container runtime is installed.
    if command -v "${COMPOSE%% *}" >/dev/null 2>&1; then
        $COMPOSE stop render >/dev/null 2>&1 || true
        $COMPOSE rm -f render >/dev/null 2>&1 || true
    fi
    # Remove container records only; host records go with their pidfiles.
    local where
    for where in "$STATE_DIR"/fleet_*_renderer.json; do
        if [ -f "$where" ] && grep -q '"backend":"container"' "$where"; then
            rm -f "$where"
        fi
    done
}

action="${1:-}"
# The stem keys the pidfile, log and record: argument 3 for `stage`, 2 for `down`.
stem="orrery"
case "$action" in
stage) stem="${3:-orrery}" ;;
down) stem="${2:-orrery}" ;;
esac
pidfile="$STATE_DIR/fleet_${stem}_renderer.pid"
vlog="$STATE_DIR/fleet_${stem}_renderer.log"
record="$STATE_DIR/fleet_${stem}_renderer.json"

case "$action" in
    stage)
        scenario="${2:?usage: scripts/renderer.sh stage <scenario.toml> [stem]}"
        grep -qE '^[[:space:]]*\[\[camera\]\]' "$scenario" ||
            refuse "$(basename "$scenario") carries no [[camera]] - nothing to stage"
        if [ "$BACKEND" = container ]; then
            container_stage "$record"
            exit 0
        fi
        if [ -f "$pidfile" ] && kill -0 "$(cat "$pidfile")" 2>/dev/null; then
            echo "--- renderer already staged (pid $(cat "$pidfile") on tcp/$PORT) ---"
            exit 0
        fi
        resolve_binary
        gather_identity
        [ -d "$SCRYER_ASSETS" ] ||
            echo "renderer.sh: no asset directory at $SCRYER_ASSETS - bodies draw with the generator's own placeholders" >&2
        if listening; then
            refuse "tcp/$PORT already has a listener - sweep the squatting renderer before flying cameras"
        fi
        mkdir -p "$STATE_DIR"
        # setsid keeps a caller's SIGINT from killing the renderer mid-flight.
        # shellcheck disable=SC2086  # SCRYER_EXTRA is word-split on purpose
        setsid "$SCRYER_BIN" --bind "tcp://127.0.0.1:$PORT" \
            --assets "$SCRYER_ASSETS" $SCRYER_EXTRA >"$vlog" 2>&1 </dev/null &
        pid=$!
        echo "$pid" >"$pidfile"
        printf '{"name":"scryer","version":"%s","binary":"%s","sha256":"%s","commit":"%s","port":%s,"pid":%s,"staged_utc":"%s"}\n' \
            "$SCRYER_VERSION" "$SCRYER_BIN" "$SCRYER_SHA" "$SCRYER_COMMIT" \
            "$PORT" "$pid" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$record"
        # Wait for the bind; on failure show the renderer's log.
        for ((t = 0; t < 60; ++t)); do
            listening && break
            kill -0 "$pid" 2>/dev/null || break
            sleep 0.5
        done
        if ! listening; then
            tail -4 "$vlog" | sed 's/^/    /' >&2 || true
            kill "$pid" >/dev/null 2>&1 || true
            rm -f "$pidfile" "$record"
            refuse "the generator bound nothing on tcp/$PORT in 30 s (log: $vlog) - it needs a Vulkan device; a machine without a GPU wants the software driver, e.g. VK_ICD_FILENAMES pointing at lavapipe"
        fi
        echo "--- renderer staged: scryer pid $pid on tcp/$PORT, sha256 ${SCRYER_SHA:0:16}" \
            "commit ${SCRYER_COMMIT:0:12} version $SCRYER_VERSION (log: $vlog) ---"
        ;;
    down)
        # Stops every stem's renderer and removes its record.
        container_down
        shopt -s nullglob
        for file in "${pidfile}" "$STATE_DIR"/fleet_*_renderer.pid; do
            [ -f "$file" ] || continue
            pid="$(cat "$file")"
            kill "$pid" >/dev/null 2>&1 || true
            for _ in $(seq 1 10); do
                kill -0 "$pid" 2>/dev/null || break
                sleep 0.5
            done
            kill -9 "$pid" >/dev/null 2>&1 || true
            rm -f "$file" "${file%.pid}.json"
        done
        shopt -u nullglob
        ;;
    *)
        echo "usage: scripts/renderer.sh stage <scenario.toml> [stem]" >&2
        echo "       scripts/renderer.sh down  [stem]" >&2
        exit 2
        ;;
esac
