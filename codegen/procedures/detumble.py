"""Detumble: command FCS DETUMBLE and follow B-dot on the magnetorquers down to SAFE.

Sends FCS_CMD DetumbleCmd, the command the high_rate fault-protection RTS sends, unless
FCS is already in DETUMBLE, and waits for FCS_HK_TLM MODE DETUMBLE. FCS ends DETUMBLE
itself once BODY_RATE_DPS stays under FCS.Momentum DetumbleExitRateDps, entering SAFE;
with a SAFE_MODE below, onboard control then points in that mode.

Environment (Script Runner "Environment"):
  DETUMBLE_TIMEOUT_S  wall seconds to wait for SAFE (default 1800)
"""

import os

from openc3.script import cmd, tlm, wait_check  # ty: ignore[missing-module-member]

TARGET = "SAT_CHIEF"
# begin generated: per-vehicle CFDP route, tables, pointing modes, SAFE mode, actionpoints
SAFE_MODE = None
MODES: dict[str, dict] = {}
# end generated
TIMEOUT_S = 30.0


def say(msg: str) -> None:
    """Print one line to the Script Runner log."""
    print(f"[{TARGET}] {msg}", flush=True)


def main() -> None:
    """Enter DETUMBLE, then wait for FCS to end it in SAFE."""
    limit_s = float(os.environ.get("DETUMBLE_TIMEOUT_S", "1800"))
    mode = tlm(f"{TARGET} FCS_HK_TLM MODE")
    rate = tlm(f"{TARGET} FCS_HK_TLM BODY_RATE_DPS")
    say(f"FCS mode {mode}, body rate {rate:.3f} deg/s")
    if mode != "DETUMBLE":
        errors = tlm(f"{TARGET} FCS_HK_TLM COMMAND_ERROR_COUNTER")
        cmd(TARGET, "FCS_CMD", {"FUNCCODE": "DetumbleCmd"})
        wait_check(f"{TARGET} FCS_HK_TLM COMMAND_ERROR_COUNTER == {errors}", TIMEOUT_S)
        wait_check(f"{TARGET} FCS_HK_TLM MODE == 'DETUMBLE'", TIMEOUT_S)
        say("DETUMBLE: B-dot drives the magnetorquers, the wheels hold no torque")
    wait_check(f"{TARGET} FCS_HK_TLM MODE == 'SAFE'", limit_s)
    rate = tlm(f"{TARGET} FCS_HK_TLM BODY_RATE_DPS")
    say(f"detumble complete: body rate {rate:.3f} deg/s, FCS SAFE")
    if SAFE_MODE is None:
        say("no onboard pointing mode: recover with safe_mode_recovery")
        return
    wait_check(f"{TARGET} FCS_HK_TLM POINTING_MODE == {MODES[SAFE_MODE]['id']}", TIMEOUT_S)
    say(f"onboard control points in {SAFE_MODE}; recover with safe_mode_recovery")


main()
