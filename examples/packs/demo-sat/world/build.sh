#!/usr/bin/env bash
# Build demo-sat's extension wheel into world/dist/ inside the orrery firmware image, whose
# Python and C library match the world's. Needs the network once, for the build requirements.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMAGE="${IMAGE:-orrery-firmware:dev}"

docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$HERE:/src" -w /tmp "$IMAGE" bash -c '
    set -euo pipefail
    python3 -m venv /tmp/venv
    /tmp/venv/bin/pip install --quiet build
    cp -r /src /tmp/ext && rm -rf /tmp/ext/dist /tmp/ext/build
    /tmp/venv/bin/python -m build --wheel --outdir /tmp/ext/dist /tmp/ext >/tmp/build.log 2>&1 \
        || { tail -40 /tmp/build.log; exit 1; }
    mkdir -p /src/dist && cp /tmp/ext/dist/*.whl /src/dist/
'
ls "$HERE"/dist/*.whl
