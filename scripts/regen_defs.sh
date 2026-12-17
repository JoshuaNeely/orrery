#!/usr/bin/env bash
# Regenerate COSMOS defs for a scenario's fleet.
#
#   scripts/regen_defs.sh [scenario.toml ...]   default: sim/scenarios/pair_ops.toml
#
# Each vehicle gets SAT_<NAME> and TRUTH_<NAME> defs under
# cosmos_plugin/targets/<TARGET>/cmd_tlm/, generated from the one EDS source.
# gs_tcp's rs_mid_table.h is written once, from SAT_CHIEF.
# Afterwards, bump GEM_VERSION in scripts/cosmos_stack.sh and reload the plugin.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

SCENARIOS=("${@:-sim/scenarios/pair_ops.toml}")
targets="$(uv run python - "${SCENARIOS[@]}" <<'EOF'
import sys

from sim.fleet import scenario_vehicles

seen = []
for path in sys.argv[1:]:
    for v in scenario_vehicles(path):
        for target in (v.cosmos_target, v.truth_target):
            if target not in seen:
                seen.append(target)
print(" ".join(seen))
EOF
)"

for pair in $targets; do
    case "$pair" in
        TRUTH_*)
            # truth targets get telemetry only, no commands
            echo "--- defs for COSMOS target $pair ---"
            uv run python -m codegen.eds2cosmos \
                --cfs cfs_mission/cFS \
                --mission-defs cfs_mission/mission/orrery_defs/eds \
                --emit-truth --target "$pair" \
                --out-cosmos "cosmos_plugin/targets/$pair/cmd_tlm"
            ;;
        *)
            echo "--- defs for COSMOS target $pair ---"
            uv run python -m codegen.eds2cosmos \
                --cfs cfs_mission/cFS \
                --mission-defs cfs_mission/mission/orrery_defs/eds \
                --target "$pair" \
                --out-cosmos "cosmos_plugin/targets/$pair/cmd_tlm"
            # the C table is written once, from SAT_CHIEF
            if [ "$pair" = "SAT_CHIEF" ]; then
                uv run python -m codegen.eds2cosmos \
                    --cfs cfs_mission/cFS \
                    --mission-defs cfs_mission/mission/orrery_defs/eds \
                    --out-c cfs_mission/mission/apps/gs_tcp/fsw/src/rs_mid_table.h
            fi
            ;;
    esac
done

# Generated equipment screens, limits and procedures, checked against the defs
# above; the last scenario naming a vehicle wins. Hand-written screens are untouched.
for path in "${SCENARIOS[@]}"; do
    echo "--- screens for $path ---"
    uv run python -m codegen.emit_screens --scenario "$path"
    echo "--- limits and procedures for $path ---"
    uv run python -m codegen.emit_limits --scenario "$path"
    uv run python -m codegen.emit_procedures --scenario "$path"
done

echo "regen complete: $targets"
# A changed C table means the built firmware is stale.
if git -C "$REPO" status --short \
        cfs_mission/mission/apps/gs_tcp/fsw/src/rs_mid_table.h 2>/dev/null | grep -q .; then
    echo "NOTE: C tables changed on disk: rebuild the firmware image before flying:"
    echo "      docker compose build firmware && docker compose up -d firmware"
fi
