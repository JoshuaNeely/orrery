#!/usr/bin/env bash
# Bring up COSMOS CE (the ~/Projects/cosmos/openc3.sh flow) and install the
# default orrery plugin and the CFDP engines. Idempotent.
#
#   COSMOS_HOME=~/Projects/cosmos  openc3 checkout (has openc3.sh + .env)
#   OPENC3_API_PASSWORD            api password, default: orrery-dev
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COSMOS_HOME="${COSMOS_HOME:-$HOME/Projects/cosmos}"
export OPENC3_API_PASSWORD="${OPENC3_API_PASSWORD:-orrery-dev}"

# Clone or verify the checkout pinned in cosmos.lock.
bash "$REPO/scripts/get_cosmos.sh" || exit 1

run_cli() {
    # openc3.sh cli wants a TTY; `script -qc` fakes one from non-tty contexts
    ( cd "$REPO" && script -qc "$COSMOS_HOME/openc3.sh cli $*" /dev/null )
}

echo "--- starting COSMOS CE stack ---"
( cd "$COSMOS_HOME" && ./openc3.sh run )

echo "--- waiting for bootstrap (init container) ---"
# openc3.sh run recreates the init container, so the ~2 min gem-seed bootstrap
# runs again on every call.
booted=0
for i in $(seq 1 90); do
    # Capture first: grep -q on a pipe trips SIGPIPE under pipefail.
    ILOGS="$(docker logs cosmos-openc3-cosmos-init-1 2>&1 || true)"
    if grep -q "all done" <<<"$ILOGS"; then
        booted=1
        break
    fi
    [ $((i % 6)) -eq 0 ] && echo "  still bootstrapping ($((i * 5))s)..."
    sleep 5
done
if [ "$booted" -ne 1 ]; then
    echo "init never reported 'all done' — log tail:" >&2
    docker logs cosmos-openc3-cosmos-init-1 2>&1 | tail -10 >&2
    exit 1
fi

echo "--- API password + plugin gem ---"
# setpassword only seeds the initial password; a station already bootstrapped
# keeps its key until re-bootstrapped, so export OPENC3_API_PASSWORD to match.
run_cli setpassword >/dev/null 2>&1 || true

# The default plugin is the one control installs for pair_ops; a run of another
# scenario replaces it (sim/cosmos_ground.py). Its gem version carries a digest of
# the generated files, so a changed plugin always installs as a new version.
( cd "$REPO" && uv run python -m sim.cosmos_ground prepare sim/scenarios/pair_ops.toml ) || {
    echo "cosmos_stack: COSMOS did not install or serve the default plugin (output above)" >&2
    exit 1
}

echo "COSMOS stack up, orrery plugin loaded and SERVING"
