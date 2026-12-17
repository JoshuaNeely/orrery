"""Momentum unload: dump wheel momentum through the magnetorquers and confirm it.

Sends FCS_CMD UnloadStartCmd, the command the momentum_high fault-protection RTS sends,
and waits for FCS_HK_TLM UNLOAD_STATE UNLOADING, then for UNLOADS_COMPLETED to move:
FCS stops once the wheel momentum is within FCS.Momentum UnloadStopNms of
UnloadTargetNms. FCS refuses the start while UnloadEnable is 0 (load it with
fcs_table_load) or during DETUMBLE. UNLOAD_STOP=1 stops a running unload instead.

Environment (Script Runner "Environment"):
  UNLOAD_TIMEOUT_S  wall seconds to wait for the unload to complete (default 900)
  UNLOAD_STOP       1 sends UnloadStopCmd and returns
"""

import os

from openc3.script import cmd, tlm, wait_check  # ty: ignore[missing-module-member]

TARGET = "SAT_CHIEF"
# begin generated: per-vehicle CFDP route, tables, pointing modes, SAFE mode, actionpoints
ACTIONPOINTS: dict[str, dict] = {}
# end generated
TIMEOUT_S = 30.0


def say(msg: str) -> None:
    """Print one line to the Script Runner log."""
    print(f"[{TARGET}] {msg}", flush=True)


def main() -> None:
    """Start an unload, or stop one, and check FCS reports it."""
    limit_s = float(os.environ.get("UNLOAD_TIMEOUT_S", "900"))
    state = tlm(f"{TARGET} FCS_HK_TLM UNLOAD_STATE")
    momentum = tlm(f"{TARGET} FCS_HK_TLM WHEEL_MOMENTUM_NMS")
    say(f"unload {state}, wheel momentum {momentum:.4f} N m s")
    if os.environ.get("UNLOAD_STOP") == "1":
        cmd(TARGET, "FCS_CMD", {"FUNCCODE": "UnloadStopCmd"})
        wait_check(f"{TARGET} FCS_HK_TLM UNLOAD_STATE == 'IDLE'", TIMEOUT_S)
        say("unload stopped")
        return
    done = tlm(f"{TARGET} FCS_HK_TLM UNLOADS_COMPLETED")
    if state != "UNLOADING":
        errors = tlm(f"{TARGET} FCS_HK_TLM COMMAND_ERROR_COUNTER")
        cmd(TARGET, "FCS_CMD", {"FUNCCODE": "UnloadStartCmd"})
        wait_check(f"{TARGET} FCS_HK_TLM COMMAND_ERROR_COUNTER == {errors}", TIMEOUT_S)
        wait_check(f"{TARGET} FCS_HK_TLM UNLOAD_STATE == 'UNLOADING'", TIMEOUT_S)
        say("unloading: the magnetorquers torque against the wheel momentum")
    wait_check(f"{TARGET} FCS_HK_TLM UNLOADS_COMPLETED > {done}", limit_s)
    momentum = tlm(f"{TARGET} FCS_HK_TLM WHEEL_MOMENTUM_NMS")
    say(f"unload complete: wheel momentum {momentum:.4f} N m s")
    rule = ACTIONPOINTS.get("momentum_high")
    if rule is not None and rule["enabled"]:
        say(f"FCS re-armed actionpoint {rule['number']} (momentum_high)")


main()
