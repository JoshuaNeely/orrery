"""Downlink products: send every payload product to the ground and free its storage.

Environment (Script Runner "Environment"):
  DOWNLINK_CLASS   CFDP class, 1 or 2 (default 2)
  DOWNLINK_WAIT_S  seconds to wait for every product to leave (default 300)

CF plays back /cf/products/ to the ground station and deletes each product it delivers;
the payload app sees the file gone and frees its data from storage. A class 2 transfer
completes across a short outage. A product left onboard after DOWNLINK_WAIT_S fails
the procedure: the pass may have ended.
"""

import os

from openc3.script import cmd, tlm, wait_check  # ty: ignore[missing-module-member]

TARGET = "SAT_CHIEF"
# begin generated: per-vehicle CFDP route, tables, pointing modes, payload targets
GROUND_ENTITY = 23
# end generated
HK = "PAYLOAD_HK_TLM"
TIMEOUT_S = 30.0


def say(msg: str) -> None:
    """Print one line to the Script Runner log."""
    print(f"[{TARGET}] {msg}", flush=True)


def payload_hk() -> None:
    """Request payload housekeeping and wait for the fresh packet."""
    frames = int(tlm(f"{TARGET} {HK} RECEIVED_COUNT"))
    cmd(TARGET, "PAYLOAD_SEND_HK")
    wait_check(f"{TARGET} {HK} RECEIVED_COUNT > {frames}", TIMEOUT_S)


def main() -> None:
    """Play back the products directory and wait until none is pending."""
    cfdp_class = int(os.environ.get("DOWNLINK_CLASS", "2") or 2)
    if cfdp_class not in (1, 2):
        raise RuntimeError(f"DOWNLINK_CLASS {cfdp_class} is not 1 or 2")
    wait_s = float(os.environ.get("DOWNLINK_WAIT_S", "300") or 300)
    payload_hk()
    pending = int(tlm(f"{TARGET} {HK} PRODUCTS_PENDING"))
    if pending == 0:
        say("no products waiting")
        return
    done = int(tlm(f"{TARGET} {HK} PRODUCTS_DOWNLINKED"))
    cmd(
        TARGET,
        "CF_PLAYBACK_DIR",
        {
            "CFDP_CLASS": cfdp_class - 1,
            "KEEP": 0,
            "CHAN_NUM": 0,
            "PRIORITY": 0,
            "DEST_ID": GROUND_ENTITY,
            "SRC_FILENAME": "/cf/products/",
            "DST_FILENAME": "products/",
        },
    )
    say(f"playing back {pending} products, class {cfdp_class}")
    wait_check(f"{TARGET} {HK} PRODUCTS_DOWNLINKED >= {done + pending}", wait_s)
    payload_hk()
    say(
        f"{tlm(f'{TARGET} {HK} PRODUCTS_DOWNLINKED')} products downlinked, storage "
        f"{tlm(f'{TARGET} {HK} STORAGE_FILL_PERCENT'):.1f} % full"
    )


main()
