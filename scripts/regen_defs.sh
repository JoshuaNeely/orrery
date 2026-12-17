#!/usr/bin/env bash
# Regenerate the COSMOS reference defs and the default plugin.
#
#   scripts/regen_defs.sh
#
# eds2cosmos writes the reference defs (SAT_CHIEF, TRUTH_CHIEF) from the EDS and
# gs_tcp's rs_mid_table.h; codegen/emit_plugin then writes the plugin for
# sim/scenarios/pair_ops.toml into cosmos_plugin/, every other target renamed from
# the reference. control generates the same plugin for whichever scenario flies.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

DEFAULT_SCENARIO=sim/scenarios/pair_ops.toml
EDS=(--cfs cfs_mission/cFS --mission-defs cfs_mission/mission/orrery_defs/eds)

echo "--- reference defs SAT_CHIEF and TRUTH_CHIEF ---"
uv run python -m codegen.eds2cosmos "${EDS[@]}" --target SAT_CHIEF \
    --out-cosmos cosmos_plugin/targets/SAT_CHIEF/cmd_tlm
uv run python -m codegen.eds2cosmos "${EDS[@]}" --emit-truth --target TRUTH_CHIEF \
    --out-cosmos cosmos_plugin/targets/TRUTH_CHIEF/cmd_tlm
uv run python -m codegen.eds2cosmos "${EDS[@]}" \
    --out-c cfs_mission/mission/apps/gs_tcp/fsw/src/rs_mid_table.h

echo "--- default plugin for $DEFAULT_SCENARIO ---"
uv run python -m codegen.emit_plugin --scenario "$DEFAULT_SCENARIO" --out cosmos_plugin

# A changed C table means the built firmware is stale.
if git -C "$REPO" status --short \
        cfs_mission/mission/apps/gs_tcp/fsw/src/rs_mid_table.h 2>/dev/null | grep -q .; then
    echo "NOTE: C tables changed on disk: rebuild the firmware image before flying:"
    echo "      docker compose build firmware && docker compose up -d firmware"
fi
