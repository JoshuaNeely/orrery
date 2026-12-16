#!/usr/bin/env bash
# Build the local images orrery runs on; none are published to a registry.
#
#   scripts/image.sh cfs             build orrery-cfs:dev if it is not there
#   scripts/image.sh basilisk        build orrery-bsk:dev (the Basilisk engine)
#   scripts/image.sh render          build orrery-render:dev (scryer)
#   scripts/image.sh cfs --rebuild   build it again from the current Dockerfile
#   scripts/image.sh --list          show expected images and which are present
#
# Environment: CFS_IMAGE, BSK_IMAGE, RENDER_IMAGE, RUNTIME (docker|podman), NO_CACHE=1.
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUNTIME="${RUNTIME:-docker}"
CFS_IMAGE="${CFS_IMAGE:-orrery-cfs:dev}"
BSK_IMAGE="${BSK_IMAGE:-orrery-bsk:dev}"
RENDER_IMAGE="${RENDER_IMAGE:-orrery-render:dev}"
DOCKERFILE_DIR="$REPO/docker"

# Read a quoted key from scryer.lock, the only source of the scryer version.
scryer_pin() {
    local key=$1 lock="$REPO/scryer.lock"
    awk -F'"' -v key="$key" '$1 ~ "^"key"[[:space:]]*=" { print $2; exit }' "$lock"
}

die() {
    echo "image.sh: $*" >&2
    exit 1
}

present() {
    "$RUNTIME" image inspect "$1" >/dev/null 2>&1
}

describe() {
    local tag=$1 size created
    size=$("$RUNTIME" image inspect --format '{{.Size}}' "$tag" 2>/dev/null || echo "")
    created=$("$RUNTIME" image inspect --format '{{.Created}}' "$tag" 2>/dev/null || echo "")
    printf '%s  %s MB  built %s' "$tag" \
        "$(awk -v s="${size:-0}" 'BEGIN { printf "%.0f", s / 1048576 }')" "${created:0:19}"
}

# The build context is docker/, not the repo root, which would send the cFS checkout.
build() {
    local tag=$1 dockerfile=$2 label=$3 started=$SECONDS
    echo "building $label ($tag) from ${dockerfile#"$REPO"/}"
    "$RUNTIME" build ${NO_CACHE:+--no-cache} ${BUILD_ARGS[@]+"${BUILD_ARGS[@]}"} \
        -t "$tag" -f "$dockerfile" "$DOCKERFILE_DIR" ||
        die "image build failed: $dockerfile"
    echo "$label image ready in $((SECONDS - started))s"
}

list() {
    local line label tag dockerfile
    for line in "cfs|$CFS_IMAGE|cfs.Dockerfile" "basilisk|$BSK_IMAGE|basilisk.Dockerfile" \
        "render|$RENDER_IMAGE|render.Dockerfile"; do
        IFS='|' read -r label tag dockerfile <<<"$line"
        if present "$tag"; then
            printf '  %-8s %s\n' "$label" "$(describe "$tag")"
        else
            printf '  %-8s %s  MISSING - build it: scripts/image.sh %s\n' "$label" "$tag" "$label"
        fi
    done
}

REBUILD=0
TARGET=""
for arg in "$@"; do
    case "$arg" in
    --rebuild) REBUILD=1 ;;
    --list)
        echo "images this repository expects:"
        list
        exit 0
        ;;
    -h | --help)
        cat <<'EOF'
image.sh — build the images this repository builds and runs on.

  scripts/image.sh cfs             build orrery-cfs:dev if it is not there
  scripts/image.sh basilisk        build orrery-bsk:dev (the Basilisk engine)
  scripts/image.sh render          build orrery-render:dev (scryer, from scryer.lock)
  scripts/image.sh cfs --rebuild   build it again from the current Dockerfile
  scripts/image.sh --list          what the repository expects, and what is here

Environment: CFS_IMAGE, BSK_IMAGE, RENDER_IMAGE (tags), RUNTIME (docker|podman), NO_CACHE=1.
EOF
        exit 0
        ;;
    cfs | basilisk | render) TARGET=$arg ;;
    *) die "unknown argument '$arg' (cfs, basilisk, render, --rebuild, --list, --help)" ;;
    esac
done

[ -n "$TARGET" ] || TARGET=cfs
"$RUNTIME" info >/dev/null 2>&1 ||
    die "$RUNTIME is not answering - the images build inside $RUNTIME, start the daemon first"

BUILD_ARGS=()
case "$TARGET" in
    cfs) image=$CFS_IMAGE; dockerfile=cfs.Dockerfile; label="cfs mission" ;;
    basilisk) image=$BSK_IMAGE; dockerfile=basilisk.Dockerfile; label="basilisk engine" ;;
    render)
        image=$RENDER_IMAGE; dockerfile=render.Dockerfile; label="scene generator"
        scryer_rev="$(scryer_pin commit)"
        scryer_url="$(scryer_pin repository)"
        [ -n "$scryer_rev" ] || die "scryer.lock names no commit: the generator has no version to build"
        BUILD_ARGS=(--build-arg "SCRYER_URL=$scryer_url" --build-arg "SCRYER_REV=$scryer_rev")
        ;;
    *) die "no such image '$TARGET' (cfs, basilisk, render)" ;;
esac
if [ "$REBUILD" -eq 0 ] && present "$image"; then
    echo "$TARGET image already here: $(describe "$image")"
    echo "                      (--rebuild to build it again)"
    exit 0
fi
build "$image" "$DOCKERFILE_DIR/$dockerfile" "$label"
