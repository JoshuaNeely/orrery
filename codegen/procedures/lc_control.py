"""LC control: show, enable or disable fault-protection actionpoints, or reset LC counters.

Environment (Script Runner "Environment"):
  LC_ACTION   status (default), enable, disable or reset
  LC_RULE     a rule name from ACTIONPOINTS below, or "all" (default)

enable sets the actionpoints ACTIVE, disable sets them DISABLED; LC refuses a
change to an unused or permanently-off actionpoint, which shows as CMD_ERR_COUNT.
reset clears LC's command and RTS counters and the actionpoints' statistics.
tick_sch requests LC housekeeping every 4 s of sim time; the procedure sends
LC_SEND_HK before each read so it never reads a packet older than its command.
Thresholds live in the LC tables: sim/fault_protection.py builds new ones.
"""

import os

from openc3.script import cmd, tlm, wait_check  # ty: ignore[missing-module-member]

TARGET = "SAT_CHIEF"
# begin generated: per-vehicle CFDP route, tables, pointing modes, SAFE mode, actionpoints
ACTIONPOINTS: dict[str, dict] = {}
# end generated
TIMEOUT_S = 30.0
STATES = {"enable": ("ACTIVE", 1), "disable": ("DISABLED", 3)}


def say(msg: str) -> None:
    """Print one line to the Script Runner log."""
    print(f"[{TARGET}] {msg}", flush=True)


def lc_hk() -> None:
    """Request LC housekeeping and wait for the fresh packet."""
    count = int(tlm(f"{TARGET} LC_HK_TLM RECEIVED_COUNT"))
    cmd(TARGET, "LC_SEND_HK")
    wait_check(f"{TARGET} LC_HK_TLM RECEIVED_COUNT > {count}", TIMEOUT_S)


def status(names: list[str]) -> None:
    """Print LC's state and each named actionpoint's state and result."""
    lc_hk()
    lc = tlm(f"{TARGET} LC_HK_TLM CURRENT_LCSTATE")
    rts = tlm(f"{TARGET} LC_HK_TLM RTSEXEC_COUNT")
    say(f"LC state {lc} (1 ACTIVE, 2 PASSIVE, 3 DISABLED), RTSs started {rts}")
    for name in names:
        item = f"AP{ACTIONPOINTS[name]['number']}_{name.upper()}"
        state = tlm(f"{TARGET} LC_HK_TLM {item}_STATE")
        result = tlm(f"{TARGET} LC_HK_TLM {item}_RESULT")
        say(f"{name}: {state}, {result}")


def main() -> None:
    """Apply LC_ACTION to LC_RULE and report the result."""
    if not ACTIONPOINTS:
        raise RuntimeError("this vehicle runs no fault protection: its scenario has none")
    action = os.environ.get("LC_ACTION", "") or "status"
    rule = os.environ.get("LC_RULE", "") or "all"
    if rule != "all" and rule not in ACTIONPOINTS:
        raise RuntimeError(f"LC_RULE {rule!r} is not 'all' or one of {sorted(ACTIONPOINTS)}")
    names = sorted(ACTIONPOINTS) if rule == "all" else [rule]
    if action not in (*STATES, "reset", "status"):
        raise RuntimeError(f"LC_ACTION {action!r} is not status, enable, disable or reset")
    lc_hk()
    errors = int(tlm(f"{TARGET} LC_HK_TLM CMD_ERR_COUNT"))
    if action in STATES:
        label, value = STATES[action]
        for name in names:
            number = ACTIONPOINTS[name]["number"]
            cmd(TARGET, "LC_SET_AP_STATE", {"APNUMBER": number, "NEW_APSTATE": value})
        lc_hk()
        for name in names:
            item = f"AP{ACTIONPOINTS[name]['number']}_{name.upper()}_STATE"
            if tlm(f"{TARGET} LC_HK_TLM {item}") != label:
                raise RuntimeError(f"{name}: LC did not set {label}")
    elif action == "reset":
        cmd(TARGET, "LC_CMD", {"FUNCCODE": "ResetCountersCmd"})
        for name in names:
            cmd(TARGET, "LC_RESET_AP_STATS", {"APNUMBER": ACTIONPOINTS[name]["number"]})
        lc_hk()
        errors = 0  # ResetCountersCmd clears the error count too
    status(names)
    seen = int(tlm(f"{TARGET} LC_HK_TLM CMD_ERR_COUNT"))
    if seen != errors:
        raise RuntimeError(f"LC refused a command: CMD_ERR_COUNT {errors} -> {seen}")


main()
