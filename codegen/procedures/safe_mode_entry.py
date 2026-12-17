"""Safe-mode entry: stop any burn, stop attitude control, and confirm both from telemetry.

Sends FCS_CMD BurnStopCmd when a burn is running, then DisableCmd, and waits for
FCS_HK_TLM MODE DISABLED and BURN_STATE IDLE. The vehicle then holds no torque and
fires no thruster until safe_mode_recovery enables control again.
"""

from openc3.script import cmd, tlm, wait_check  # ty: ignore[missing-module-member]

TARGET = "SAT_CHIEF"
TIMEOUT_S = 30.0


def say(msg: str) -> None:
    """Print one line to the Script Runner log."""
    print(f"[{TARGET}] {msg}", flush=True)


def main() -> None:
    """Stop the burn and the control loop, then check both stopped."""
    burn = tlm(f"{TARGET} FCS_HK_TLM BURN_STATE")
    say(f"FCS mode {tlm(f'{TARGET} FCS_HK_TLM MODE')}, burn {burn}")
    if burn == "BURNING":
        cmd(TARGET, "FCS_CMD", {"FUNCCODE": "BurnStopCmd"})
        wait_check(f"{TARGET} FCS_HK_TLM BURN_STATE == 'IDLE'", TIMEOUT_S)
        say("burn stopped")
    errors = tlm(f"{TARGET} FCS_HK_TLM COMMAND_ERROR_COUNTER")
    cmd(TARGET, "FCS_CMD", {"FUNCCODE": "DisableCmd"})
    wait_check(f"{TARGET} FCS_HK_TLM MODE == 'DISABLED'", TIMEOUT_S)
    wait_check(f"{TARGET} FCS_HK_TLM COMMAND_ERROR_COUNTER == {errors}", TIMEOUT_S)
    say("safe-mode entry complete: control DISABLED, no burn; recover with safe_mode_recovery")


main()
