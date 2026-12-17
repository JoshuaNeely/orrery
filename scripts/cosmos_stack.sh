#!/usr/bin/env bash
# Bring up COSMOS CE (the ~/Projects/cosmos/openc3.sh flow) and install the
# orrery plugin gem. Idempotent; re-run after regenerating cmd/tlm defs to
# pick up new packet layouts.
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

# Always unload then load: a same-version load skips plugin.txt reprocessing.
# Bump GEM_VERSION whenever plugin.txt or the generated defs change.
GEM_VERSION=0.1.53
rm -f "$REPO/cosmos_plugin"/openc3-cosmos-orrery-*.gem \
      # an old gem here would be bundled into the new one
docker run --rm -v "$REPO/cosmos_plugin:/p" --user "$(id -u):$(id -g)" ruby:3.4-slim \
    sh -c "cd /p && VERSION=$GEM_VERSION gem build openc3-cosmos-orrery.gemspec \
           --output=/p/openc3-cosmos-orrery-$GEM_VERSION.gem" >/dev/null

# `openc3.sh cli` mounts cwd ($REPO) as /openc3/local. Unload by the names the
# registry lists; unloading an unknown name is a silent no-op.
for ENTRY in $(run_cli list DEFAULT 2>/dev/null \
        | grep -oE 'openc3-cosmos-orrery-[^ ]+\.gem__[0-9]+' || true); do
    echo "--- unloading $ENTRY ---"
    run_cli unload "$ENTRY" DEFAULT >/dev/null 2>&1 || true
done
LOAD_OUT="$(run_cli load "/openc3/local/cosmos_plugin/openc3-cosmos-orrery-$GEM_VERSION.gem" DEFAULT 2>&1)"
LOAD_OUT="${LOAD_OUT//$'\r'/}"
printf '%s\n' "$LOAD_OUT" | grep -vE '^ ?\{|Container' | tail -2
# After a forced unload, "No version change detected" means the plugin registry
# disagrees with storage; that station must not be reported up.
if grep -q "No version change detected" <<<"$LOAD_OUT"; then
    echo "cosmos_stack: load right after a forced unload said 'No version change detected' - the plugin registry does not match storage; refusing to call that healthy" >&2
    exit 1
fi
# `script -qc` masks the child's exit code, so check the output: a top-level
# Ruby backtrace means the load crashed and the station still serves the old gem.
if grep -qE "in '<main>'" <<<"$LOAD_OUT"; then
    echo "cosmos_stack: plugin load CRASHED (backtrace in output) - the station is still serving the previous gem; re-run this script, and if it repeats, read the trace" >&2
    exit 1
fi

echo "--- tripwire: the registry must SERVE the defs, not merely list them ---"
# Poll until get_target_names includes SAT_CHIEF: target extraction is asynchronous.
SERVED=0
for i in $(seq 1 36); do
    if ( cd "$REPO" && uv run python -c \
            'import sys; from sim.cosmos_api import login, rpc; sys.exit(0 if "SAT_CHIEF" in rpc(login(), "get_target_names") else 1)' ) \
            >/dev/null 2>&1; then
        SERVED=1
        break
    fi
    [ $((i % 6)) -eq 0 ] && echo "  SAT_CHIEF not serving yet ($((i * 5))s)..."
    sleep 5
done
if [ "$SERVED" -ne 1 ]; then
    echo "cosmos_stack: the station lists the gem but serves no SAT_CHIEF - a half-installed registry." >&2
    echo "  It must not be trusted to fly: unload the entry 'cli list' actually names and load again." >&2
    exit 1
fi

echo "COSMOS stack up, orrery plugin loaded and SERVING"
