"""Safe-mode recovery: return FCS from SAFE or DISABLED to ENABLED, once the trip cause is gone.

FCS refuses ENABLE in SAFE while a wheel is at FCS.Limits WheelLimit, so the
procedure checks every wheel against WHEEL_LIMIT first and stops with the
options when one is still there. It then sends FCS_CMD EnableCmd and checks the
mode stays ENABLED for HOLD_S seconds.
"""

from openc3.script import cmd, tlm, wait, wait_check  # ty: ignore[missing-module-member]

TARGET = "SAT_CHIEF"
TIMEOUT_S = 30.0
HOLD_S = 10.0


def say(msg: str) -> None:
    """Print one line to the Script Runner log."""
    print(f"[{TARGET}] {msg}", flush=True)


def main() -> None:
    """Check the trip cause is clear, enable control and watch it hold."""
    mode = tlm(f"{TARGET} FCS_HK_TLM MODE")
    say(f"FCS mode {mode}")
    if mode == "ENABLED":
        say("control already ENABLED: nothing to recover")
        return
    limit = float(tlm(f"{TARGET} FCS_HK_TLM WHEEL_LIMIT"))
    wheels = int(tlm(f"{TARGET} FCS_HK_TLM WHEEL_COUNT"))
    speeds = [float(tlm(f"{TARGET} FCS_HK_TLM WHEEL_SPEEDS_{i}")) for i in range(wheels)]
    say("wheels " + ", ".join(f"{s:+.1f}" for s in speeds) + f" rad/s, trip at {limit:.1f}")
    worst = max(range(wheels), key=lambda i: abs(speeds[i]), default=0)
    if speeds and abs(speeds[worst]) >= limit:
        raise RuntimeError(
            f"wheel {worst} at {speeds[worst]:+.1f} rad/s is still at the trip point {limit:.1f}: "
            "FCS would refuse ENABLE. Raise FCS.Limits WheelLimit with fcs_table_load "
            "(no higher than the red limit on WHEEL_SPEEDS) or wait for the wheel to slow"
        )
    errors = tlm(f"{TARGET} FCS_HK_TLM COMMAND_ERROR_COUNTER")
    cmd(TARGET, "FCS_CMD", {"FUNCCODE": "EnableCmd"})
    wait_check(f"{TARGET} FCS_HK_TLM MODE == 'ENABLED'", TIMEOUT_S)
    wait_check(f"{TARGET} FCS_HK_TLM COMMAND_ERROR_COUNTER == {errors}", TIMEOUT_S)
    wait(HOLD_S)
    wait_check(f"{TARGET} FCS_HK_TLM MODE == 'ENABLED'", 1.0)
    say(f"recovered: FCS ENABLED and held for {HOLD_S:g} s")


main()
