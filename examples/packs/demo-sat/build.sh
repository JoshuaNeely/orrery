#!/usr/bin/env bash
# Build demo-sat's flight image into build/exe/cpu1 (core-cpu1, cf/).
#   ./build.sh            build in the orrery firmware image (has libzmq headers)
#   ./build.sh --host     build with this computer's compiler; ZMQ_INCLUDE_DIR names zmq.h's dir
# CFS names the cFS bundle (default: the repo's cfs_mission/cFS); IMAGE the build image.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"
CFS="${CFS:-$REPO/cfs_mission/cFS}"
IMAGE="${IMAGE:-orrery-firmware:dev}"
CFS="$(cd "$CFS" && pwd -P)"

build() {
    local cfs="$1" pack="$2" kit="$3"
    local out="$pack/build"
    local cflags=""
    if [[ -n "${ZMQ_INCLUDE_DIR:-}" ]]; then
        cflags="-I$ZMQ_INCLUDE_DIR"
    fi
    rm -rf "$out"
    mkdir -p "$out"
    CFS_APP_PATH="$pack/fsw/apps:$kit/cfs:$cfs/apps" ORRERY_PACKKIT="$kit" CFLAGS="$cflags" \
        cmake -S "$cfs/cfe" -B "$out/cmake" \
        -DMISSIONCONFIG=demo_sat \
        -DMISSION_DEFS="$pack/fsw/defs" \
        -DSIMULATION=native \
        -DENABLE_UNIT_TESTS=FALSE \
        -DCFE_EDS_ENABLED=false \
        -DCMAKE_BUILD_TYPE=debug \
        -DCMAKE_INSTALL_PREFIX=/exe >"$out/configure.log"
    ORRERY_PACKKIT="$kit" cmake --build "$out/cmake" --target mission-all -j"$(nproc)" >"$out/build.log"
    DESTDIR="$out" cmake --build "$out/cmake" --target mission-install >"$out/install.log"
    install -m 0755 "$pack/fsw/defs/container-start" "$out/exe/cpu1/container-start"
    echo "built $out/exe/cpu1"
}

# The flight image: exe/ with fixed owners and times, so one build gives one sha256.
package() {
    mkdir -p "$HERE/flight"
    tar --sort=name --owner=0 --group=0 --numeric-owner --mtime=@0 \
        -C "$HERE/build" -cf - exe | gzip -n >"$HERE/flight/fsw.tar.gz"
    (cd "$REPO" && "${PYTHON:-$REPO/.venv/bin/python}" -m packs pin "$HERE" \
        && "${PYTHON:-$REPO/.venv/bin/python}" -m packs zip "$HERE" -o "$HERE/build/demo-sat.zip")
}

if [[ "${1:-}" == "--host" ]]; then
    build "$CFS" "$HERE" "$REPO/packkit"
else
    # The cFS bundle mounts at /cfs, so a symlinked checkout resolves inside the container.
    docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp \
        -v "$REPO:/work" -v "$CFS:/cfs:ro" -w /work "$IMAGE" \
        bash -c "$(declare -f build); build /cfs /work/examples/packs/demo-sat /work/packkit"
fi
package
