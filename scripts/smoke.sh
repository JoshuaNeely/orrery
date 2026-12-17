#!/usr/bin/env bash
# The live smoke flight: chief, pair_ops and the wheel-failure lesson, unpaced.
# Each must end with run status ok and EQUIPMENT MATCHED onboard; the lesson must pass
# its grade. Needs the services (docker compose up -d) and no run flying.
#
#   scripts/smoke.sh                  every flight (about two minutes once firmware is built)
#   scripts/smoke.sh --only chief     one flight: chief, pair_ops or lesson
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
exec uv run python -m control.smoke "$@"
