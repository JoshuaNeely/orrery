"""Collect: point at a ground target, collect over it and stop.

Environment (Script Runner "Environment"):
  COLLECT_TARGET   a target name from PAYLOAD_TARGETS below (required)
  COLLECT_SECONDS  seconds to collect before STOP (default 30); 0 leaves the stop to the
                   payload app's MaxCollectS
  COLLECT_SLEW_S   seconds to wait for PAYLOAD_HK_TLM POINTED after the mode change
                   (default 120)

The procedure sends FCS_SET_POINTING for the target's mode, waits until the payload app
reports the boresight on the target, then sends PAYLOAD_COLLECT. The payload app refuses
a collection while not pointed, unpowered, with storage full or with the target's
partition failed, and stops one when the pointing is lost: a refusal fails the procedure.
"""

import os

from openc3.script import cmd, tlm, wait, wait_check  # ty: ignore[missing-module-member]

TARGET = "SAT_CHIEF"
# begin generated: per-vehicle CFDP route, tables, pointing modes, payload targets
PAYLOAD_TARGETS: dict[str, dict] = {}
MODES: dict[str, dict] = {}
# end generated
TIMEOUT_S = 30.0
HK = "PAYLOAD_HK_TLM"


def say(msg: str) -> None:
    """Print one line to the Script Runner log."""
    print(f"[{TARGET}] {msg}", flush=True)


def point(mode: str) -> None:
    """Send FCS_SET_POINTING for ``mode`` and wait for FCS to report it."""
    args = {"MODE_ID": MODES[mode]["id"], "PARAM_COUNT": 0}
    cmd(TARGET, "FCS_SET_POINTING", args)
    wait_check(f"{TARGET} FCS_HK_TLM POINTING_MODE == {MODES[mode]['id']}", TIMEOUT_S)
    say(f"{mode} in force")


def main() -> None:
    """Point, collect for COLLECT_SECONDS and report the product."""
    if not PAYLOAD_TARGETS:
        raise RuntimeError("this vehicle has no payload: its scenario declares no [payload]")
    name = os.environ.get("COLLECT_TARGET", "")
    if name not in PAYLOAD_TARGETS:
        raise RuntimeError(f"COLLECT_TARGET {name!r} is not one of {sorted(PAYLOAD_TARGETS)}")
    target = PAYLOAD_TARGETS[name]
    seconds = float(os.environ.get("COLLECT_SECONDS", "30") or 0)
    slew_s = float(os.environ.get("COLLECT_SLEW_S", "120") or 120)
    point(target["mode"])
    wait_check(f"{TARGET} {HK} POINTED == 1", slew_s)
    say(f"on {name} at {tlm(f'{TARGET} {HK} ATT_ERROR_DEG'):.2f} deg")
    refused = int(tlm(f"{TARGET} {HK} COLLECTS_REFUSED"))
    written = int(tlm(f"{TARGET} {HK} PRODUCTS_WRITTEN"))
    cmd(TARGET, "PAYLOAD_COLLECT", {"TARGET": target["slot"]})
    wait(2.0)
    if int(tlm(f"{TARGET} {HK} COLLECTS_REFUSED")) > refused:
        raise RuntimeError(f"the payload app refused COLLECT {name}: read the PAYLOAD events")
    wait_check(f"{TARGET} {HK} STATE == 'COLLECTING'", TIMEOUT_S)
    say(f"collecting over {name}")
    if seconds > 0:
        wait(seconds)
        cmd(TARGET, "PAYLOAD_CMD", {"FUNCCODE": 2})
    wait_check(f"{TARGET} {HK} STATE == 'IDLE'", TIMEOUT_S + seconds)
    wait_check(f"{TARGET} {HK} PRODUCTS_WRITTEN > {written}", TIMEOUT_S)
    say(
        f"product over {name}: {tlm(f'{TARGET} {HK} LAST_PRODUCT_BITS'):.0f} bit, storage "
        f"{tlm(f'{TARGET} {HK} STORAGE_FILL_PERCENT'):.1f} % full, "
        f"{tlm(f'{TARGET} {HK} PRODUCTS_PENDING')} products waiting"
    )


main()
