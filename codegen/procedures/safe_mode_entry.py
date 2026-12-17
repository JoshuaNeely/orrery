"""Safe-mode entry: stop any burn, command FCS SAFE, and confirm it from telemetry.

Sends FCS_CMD BurnStopCmd when a burn is running, then SafeCmd, the command the
fault-protection RTSs send, and waits for FCS_HK_TLM MODE SAFE and BURN_STATE IDLE.
With a SAFE_MODE below, SAFE hands the wheels to onboard control in that mode, and
the procedure waits for POINTING_MODE to name it; otherwise SAFE holds no torque.
safe_mode_recovery ends SAFE.
"""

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
    """Stop the burn, command SAFE, then check both took effect."""
    burn = tlm(f"{TARGET} FCS_HK_TLM BURN_STATE")
    mode = tlm(f"{TARGET} FCS_HK_TLM MODE")
    say(f"FCS mode {mode}, burn {burn}")
    if burn == "BURNING":
        cmd(TARGET, "FCS_CMD", {"FUNCCODE": "BurnStopCmd"})
        wait_check(f"{TARGET} FCS_HK_TLM BURN_STATE == 'IDLE'", TIMEOUT_S)
        say("burn stopped")
    if mode != "SAFE":
        errors = tlm(f"{TARGET} FCS_HK_TLM COMMAND_ERROR_COUNTER")
        cmd(TARGET, "FCS_CMD", {"FUNCCODE": "SafeCmd"})
        wait_check(f"{TARGET} FCS_HK_TLM MODE == 'SAFE'", TIMEOUT_S)
        wait_check(f"{TARGET} FCS_HK_TLM COMMAND_ERROR_COUNTER == {errors}", TIMEOUT_S)
    if SAFE_MODE is None:
        say("safe-mode entry complete: SAFE, no torque, no burn; recover with safe_mode_recovery")
        return
    wait_check(f"{TARGET} FCS_HK_TLM POINTING_MODE == {MODES[SAFE_MODE]['id']}", TIMEOUT_S)
    say(
        f"safe-mode entry complete: SAFE, onboard control in {SAFE_MODE}, no burn;"
        " recover with safe_mode_recovery"
    )


main()
