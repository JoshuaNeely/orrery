#!/usr/bin/env bash
# Build demo-sat's flight image into build/exe/cpu1 (core-cpu1, cf/), then pin and zip the pack.
#   ./build.sh            build in the orrery firmware image (has libzmq headers)
#   ./build.sh --host     build with this computer's compiler; ZMQ_INCLUDE_DIR names zmq.h's dir
# CFS names a cFS checkout; without one the image's pinned core builds it (--host needs one).
# IMAGE is the build image; APP_IMAGE runs `python -m packs` when the repo has no .venv.
# Each step's output streams here and is kept in build/*.log.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"
IMAGE="${IMAGE:-orrery-firmware:dev}"
APP_IMAGE="${APP_IMAGE:-orrery-app:dev}"
IMAGE_CFS=/opt/orrery/cfs_mission/cFS
# cFE compiles the build date, host and user into core-cpu1; fixed, one source gives one sha256.
BUILD_ID=(BUILDDATE="${BUILDDATE:-197001010000}" HOSTNAME=orrery-build USER=orrery-build)

if [[ -n "${CFS:-}" ]]; then
    CFS="$(cd "$CFS" && pwd -P)"
elif [[ -d "$REPO/cfs_mission/cFS/cfe" ]]; then
    CFS="$(cd "$REPO/cfs_mission/cFS" && pwd -P)"
else
    CFS=""
fi

build() {
    local cfs="$1" pack="$2" kit="$3"
    local out="$pack/build"
    local cflags=""
    if [[ -n "${ZMQ_INCLUDE_DIR:-}" ]]; then
        cflags="-I$ZMQ_INCLUDE_DIR"
    fi
    rm -rf "$out"
    mkdir -p "$out"
    echo "==> configuring against $cfs (log: build/configure.log)"
    CFS_APP_PATH="$pack/fsw/apps:$kit/cfs:$cfs/apps" ORRERY_PACKKIT="$kit" CFLAGS="$cflags" \
        cmake -S "$cfs/cfe" -B "$out/cmake" \
        -DMISSIONCONFIG=demo_sat \
        -DMISSION_DEFS="$pack/fsw/defs" \
        -DSIMULATION=native \
        -DENABLE_UNIT_TESTS=FALSE \
        -DCFE_EDS_ENABLED=false \
        -DCMAKE_BUILD_TYPE=debug \
        -DCMAKE_INSTALL_PREFIX=/exe 2>&1 | tee "$out/configure.log"
    echo "==> compiling (log: build/build.log)"
    ORRERY_PACKKIT="$kit" cmake --build "$out/cmake" --target mission-all -j"$(nproc)" 2>&1 \
        | tee "$out/build.log"
    echo "==> installing into build/exe (log: build/install.log)"
    DESTDIR="$out" cmake --build "$out/cmake" --target mission-install 2>&1 | tee "$out/install.log"
    install -m 0755 "$pack/fsw/defs/container-start" "$out/exe/cpu1/container-start"
    echo "built $out/exe/cpu1"
}

# Run `python -m packs` from the repo root: the repo's .venv, PYTHON, or the app image.
packs() {
    local python="${PYTHON:-$REPO/.venv/bin/python}"
    if [[ -x "$python" ]]; then
        (cd "$REPO" && "$python" -m packs "$@")
    else
        docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$REPO:/work" -w /work \
            --entrypoint python "$APP_IMAGE" -m packs "$@"
    fi
}

# The flight image: exe/ with fixed owners and times, so one build gives one sha256.
package() {
    echo "==> packing flight/fsw.tar.gz"
    mkdir -p "$HERE/flight"
    tar --sort=name --owner=0 --group=0 --numeric-owner --mtime=@0 \
        -C "$HERE/build" -cf - exe | gzip -n >"$HERE/flight/fsw.tar.gz"
    echo "==> pinning and zipping the pack"
    packs pin "${HERE#"$REPO"/}"
    packs zip "${HERE#"$REPO"/}" -o "${HERE#"$REPO"/}/build/demo-sat.zip"
}

if [[ "${1:-}" == "--host" ]]; then
    if [[ -z "$CFS" ]]; then
        echo "build.sh: --host needs a cFS checkout: run scripts/fetch_cfs.sh or set CFS" >&2
        exit 1
    fi
    env "${BUILD_ID[@]}" bash -c "set -euo pipefail; $(declare -f build); build $(printf '%q %q %q' "$CFS" "$HERE" "$REPO/packkit")"
else
    # A local cFS checkout mounts over the image's core, so both build from the same paths.
    args=(-v "$REPO:/work")
    for each in "${BUILD_ID[@]}"; do
        args+=(-e "$each")
    done
    if [[ -n "$CFS" ]]; then
        args+=(-v "$CFS:$IMAGE_CFS:ro")
    fi
    echo "==> building the flight image in $IMAGE"
    docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp "${args[@]}" -w /work "$IMAGE" \
        bash -c "set -euo pipefail; $(declare -f build); build $IMAGE_CFS /work/examples/packs/demo-sat /work/packkit"
fi
package
