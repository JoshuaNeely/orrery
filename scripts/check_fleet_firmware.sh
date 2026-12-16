#!/usr/bin/env bash
# Check that each spacecraft in a two-spacecraft scenario flies firmware built for it.
#
# Flies the scenario through the control service, then reads from each flight slot
# the apps its firmware carries, the firmware stamp it booted and the startup table it
# booted on, and compares them with control's plan for this tree.
#
#   scripts/check_fleet_firmware.sh                               # pair_cam: chief has a camera
#   FIRMWARE_CHECK_SCENARIO=... scripts/check_fleet_firmware.sh   # any two-spacecraft scenario
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
SCENARIO="${FIRMWARE_CHECK_SCENARIO:-sim/scenarios/pair_cam.toml}"
# The app present on WITH and absent on WITHOUT.
export CHECK_APP="${FIRMWARE_CHECK_APP:-cam}"
export WITH="${FIRMWARE_CHECK_WITH:-chief}"
export WITHOUT="${FIRMWARE_CHECK_WITHOUT:-deputy}"
export SCENARIO

control() { uv run python -m control "$@"; }
cleanup() { control down >/dev/null 2>&1 || true; }
trap cleanup EXIT

control down >/dev/null || exit 1
control up "$SCENARIO" --until-stopped | tail -3 || exit 1

uv run python - <<'EOF'
import os
import sys
from pathlib import Path

from control.cli import Client

client = Client(os.environ.get("ORRERY_CONTROL_URL", "http://localhost:8400"))
scenario = Path(os.environ["SCENARIO"])
app, with_, without = os.environ["CHECK_APP"], os.environ["WITH"], os.environ["WITHOUT"]
plan = client.call(
    "POST",
    "/api/plan",
    {"scenario_id": str(scenario), "stem": scenario.stem, "text": scenario.read_text("utf-8")},
)
planned = {v["name"]: v for v in plan["vehicles"]}
failed = False


def check(ok: bool, subject: str, seen: str) -> None:
    global failed
    print(f"[ok]   {subject}: {seen}" if ok else f"[FAIL] {subject}: {seen}", flush=True)
    failed |= not ok


slots = {}
for name in (with_, without):
    slot = client.call("GET", f"/api/slots/{planned[name]['slot']}")
    slots[name] = slot
    log = "\n".join(client.call("GET", f"/api/slots/{slot['slot']}/log")["lines"])
    want = planned[name]["firmware"]["stamp"]
    check(slot["vehicle"] == name, f"slot {slot['slot']} flies {name}", str(slot["vehicle"]))
    check(slot["stamp"] == want, f"{name} booted the firmware planned for it", (slot["stamp"] or "")[:12])
    check(
        f"startup table: scenario table ({name})" in log,
        f"{name} booted on its own startup table",
        "found" if f"scenario table ({name})" in log else "no such line in its log",
    )
check(app in slots[with_]["apps"], f"{with_}'s firmware carries {app}", " ".join(slots[with_]["apps"]))
check(
    app not in slots[without]["apps"],
    f"{without}'s firmware carries no {app}",
    " ".join(slots[without]["apps"]),
)
check(
    slots[with_]["stamp"] != slots[without]["stamp"],
    "the two spacecraft booted two different builds",
    f"{(slots[with_]['stamp'] or '')[:12]} against {(slots[without]['stamp'] or '')[:12]}",
)
verdict = "at least one check disagreed with the plan" if failed else "each spacecraft flew its own firmware"
print(f"[fleet-firmware] {scenario}: {verdict}")
sys.exit(1 if failed else 0)
EOF
