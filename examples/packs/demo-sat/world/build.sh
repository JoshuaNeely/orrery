#!/usr/bin/env bash
# Build demo-sat's extension wheel into world/dist/ inside the orrery firmware image, whose
# Python and C library match the world's. Needs the network once, for the build requirements.
# The build's output streams here and is kept in world/dist/build.log.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMAGE="${IMAGE:-orrery-firmware:dev}"

echo "==> building the extension wheel in $IMAGE"
mkdir -p "$HERE/dist"
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$HERE:/src" -w /tmp "$IMAGE" bash -c '
    set -euo pipefail
    echo "==> installing the build tool"
    python3 -m venv /tmp/venv
    /tmp/venv/bin/pip install --progress-bar off build
    cp -r /src /tmp/ext && rm -rf /tmp/ext/dist /tmp/ext/build
    echo "==> building the wheel"
    /tmp/venv/bin/python -m build --wheel --outdir /tmp/ext/dist /tmp/ext
    cp /tmp/ext/dist/*.whl /src/dist/
' 2>&1 | tee "$HERE/dist/build.log"
echo "==> wheel"
ls "$HERE"/dist/*.whl
