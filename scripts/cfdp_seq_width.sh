#!/usr/bin/env bash
# Check that every ground CFDP engine uses 2-byte transaction ids, and warn when an
# engine's transaction counter nears that field's capacity.
#
#   scripts/cfdp_seq_width.sh [--check]   exit 1 on a narrow engine or an overflow
#
# The width is an OPTION in the CFDP plugin.txt that control generates
# (codegen/emit_plugin.py); a fresh run or scripts/cosmos_stack.sh reinstalls it.
# Environment: ORRERY_API_CONTAINER, ORRERY_REDIS_CONTAINER.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WANT=1 # 1 => 2-byte sequence numbers on the wire

ENGINES="$(cd "$REPO" && uv run python -m sim.cosmos_ground cfdp)" && narrow=0 || narrow=1
printf '%s\n' "$ENGINES" | sed 's/^/  /'
if [ "$narrow" -ne 0 ]; then
    echo "  a CFDP engine is missing or lacks 2-byte transaction ids:" \
         "run scripts/cosmos_stack.sh or fly a scenario to reinstall the engines" >&2
fi
MS="$(printf '%s\n' "$ENGINES" | awk '{print $1}')"

# The transaction counter only grows; check it still fits the field.
API="${ORRERY_API_CONTAINER:-cosmos-openc3-cosmos-cmd-tlm-api-1}"
BUCKET_REDIS="${ORRERY_REDIS_CONTAINER:-cosmos-openc3-redis-1}"
# redis-cli ships in the redis container, not the API image; the password comes from the API's env.
REDIS_PW="$(docker exec "$API" printenv OPENC3_REDIS_PASSWORD 2>/dev/null | tr -d '\r')"
capacity=$((1 << (8 * (WANT + 1))))
over=0
for ms in $MS; do
    seq=""
    if [ -n "$REDIS_PW" ]; then
        seq="$(docker exec "$BUCKET_REDIS" redis-cli --user openc3 --pass "$REDIS_PW" \
            --no-auth-warning GET "cfdp/$ms/transaction_seq_num" 2>/dev/null | tr -d '\r')" || seq=""
    fi
    if [ -z "$seq" ] || ! [ "$seq" -eq "$seq" ] 2>/dev/null; then
        echo "  $ms: no transaction counter yet"
        continue
    fi
    if [ "$seq" -ge "$capacity" ]; then
        over=1
        echo "  $ms: counter at $seq and the field carries $capacity ids - ids are being truncated." >&2
    elif [ $((seq * 2)) -ge "$capacity" ]; then
        echo "  $ms: counter at $seq, past half the field's $capacity ids"
    else
        echo "  $ms: counter at $seq of $capacity - ids fit"
    fi
done

if [ "$narrow" -eq 0 ] && [ "$over" -eq 0 ]; then
    echo "CFDP SEQUENCE WIDTH OK ($WANT => 2-byte ids on every engine)"
    exit 0
fi
exit 1
