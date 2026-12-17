"""Load shed: report the bus, open one load, or turn onboard load shedding on or off.

Environment (Script Runner "Environment"):
  PDU_ACTION  status (default), shed, enable or disable
  PDU_SWITCH  the switch shed opens, a name from SWITCHES below

shed opens the switch through EPS_SWITCH; an essential switch is armed first and
opened within the EPS.Shed ArmTimeoutS, and the flight computer's switch never opens.
enable and disable turn eps's onboard shedding on or off; with it on, eps opens loads
in EPS.Shed priority order below their state-of-charge thresholds and may close a
load the ground closed again if the charge is still low.
"""

import os

from openc3.script import cmd, tlm, wait_check  # ty: ignore[missing-module-member]

TARGET = "SAT_CHIEF"
# begin generated: per-vehicle CFDP route, tables, pointing modes, SAFE mode, actionpoints
SWITCHES: dict[str, dict] = {}
# end generated
TIMEOUT_S = 30.0
HK = "EPS_HK_TLM"


def say(msg: str) -> None:
    """Print one line to the Script Runner log."""
    print(f"[{TARGET}] {msg}", flush=True)


def eps_hk() -> None:
    """Request EPS housekeeping and wait for the fresh packet."""
    frames = int(tlm(f"{TARGET} {HK} RECEIVED_COUNT"))
    cmd(TARGET, "EPS_SEND_HK")
    wait_check(f"{TARGET} {HK} RECEIVED_COUNT > {frames}", TIMEOUT_S)


def status() -> None:
    """Print the bus and every switch's state and current."""
    eps_hk()
    soc = tlm(f"{TARGET} {HK} SOC_PERCENT")
    volts = tlm(f"{TARGET} {HK} BUS_VOLTAGE_V")
    net = tlm(f"{TARGET} {HK} NET_POWER_W")
    say(
        f"charge {soc:.1f} %, bus {volts:.2f} V, net {net:+.1f} W, "
        f"{tlm(f'{TARGET} {HK} UNDERVOLTAGE')}, shedding {tlm(f'{TARGET} {HK} SHED_ENABLE')}, "
        f"{tlm(f'{TARGET} {HK} SHED_EVENTS')} sheds"
    )
    for name, switch in SWITCHES.items():
        slot = switch["slot"]
        state = tlm(f"{TARGET} {HK} SWITCH{slot}_STATE")
        amps = tlm(f"{TARGET} {HK} SWITCH_CURRENT_A_{slot - 1}")
        say(f"  {slot} {name:<12} {switch['kind']:<12} {state:<8} {amps:.3f} A")


def shed(name: str) -> None:
    """Open one switch, arming it first when it is essential."""
    switch = SWITCHES[name]
    slot = switch["slot"]
    if switch["kind"] == "housekeeping":
        raise RuntimeError(f"{name} feeds the flight computer and never opens")
    errors = int(tlm(f"{TARGET} {HK} COMMAND_ERROR_COUNTER"))
    if switch["essential"]:
        say(f"{name} is essential: arming")
        cmd(TARGET, "EPS_SWITCH", {"SWITCH": slot, "ACTION": "ARM"})
    cmd(TARGET, "EPS_SWITCH", {"SWITCH": slot, "ACTION": "OFF"})
    wait_check(f"{TARGET} {HK} SWITCH{slot}_STATE != 'ON'", TIMEOUT_S)
    eps_hk()
    seen = int(tlm(f"{TARGET} {HK} COMMAND_ERROR_COUNTER"))
    if seen != errors:
        raise RuntimeError(f"eps refused a command: COMMAND_ERROR_COUNTER {errors} -> {seen}")
    say(f"{name} open")


def main() -> None:
    """Apply PDU_ACTION and report the bus."""
    if not SWITCHES:
        raise RuntimeError("this vehicle has no PDU: its scenario declares no [pdu] section")
    action = os.environ.get("PDU_ACTION", "") or "status"
    if action == "shed":
        name = os.environ.get("PDU_SWITCH", "")
        if name not in SWITCHES:
            raise RuntimeError(f"PDU_SWITCH {name!r} is not one of {sorted(SWITCHES)}")
        shed(name)
    elif action in ("enable", "disable"):
        code = "ShedEnableCmd" if action == "enable" else "ShedDisableCmd"
        cmd(TARGET, "EPS_CMD", {"FUNCCODE": code})
        wanted = "ENABLED" if action == "enable" else "DISABLED"
        wait_check(f"{TARGET} {HK} SHED_ENABLE == '{wanted}'", TIMEOUT_S)
        say(f"onboard load shedding {wanted}")
    elif action != "status":
        raise RuntimeError(f"PDU_ACTION {action!r} is not status, shed, enable or disable")
    status()


main()
