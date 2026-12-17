#!/usr/bin/env bash
# docker compose with the overlays a workstation needs: compose.dev.yml (this checkout's
# code in the services) and, when COSMOS's network exists, compose.cosmos.yml (control
# reaches the COSMOS that scripts/cosmos_stack.sh starts and installs each run's targets).
#
#   scripts/compose.sh up -d          start or update the services
#   scripts/compose.sh build          rebuild every image (EDS and flight-software changes)
#   ORRERY_DEV=0 scripts/compose.sh up -d     the images' own code, without compose.dev.yml
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

files=(-f compose.yml)
if [[ "${ORRERY_DEV:-1}" != 0 ]]; then
    files+=(-f compose.dev.yml)
fi
if docker network inspect cosmos_default >/dev/null 2>&1; then
    files+=(-f compose.cosmos.yml)
else
    echo "compose.sh: no cosmos_default network: runs fly without COSMOS" >&2
fi
exec docker compose "${files[@]}" "$@"
