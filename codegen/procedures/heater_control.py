"""Heater control: report the heaters, hand one to its thermostat, or switch it by hand.

Environment (Script Runner "Environment"):
  HEATER_ACTION  status (default), auto, manual, on or off
  HEATER         a heater name from HEATERS below, or "all" (default) for status

auto puts the heater under its THERMAL.Setpoints thermostat; manual leaves it where it
is for the ground. on and off take the heater to MANUAL first, then switch it through
EPS_SWITCH; eps refuses to close a heater it holds shed or the cutoff holds open.
"""

import os

from openc3.script import cmd, tlm, wait_check  # ty: ignore[missing-module-member]

TARGET = "SAT_CHIEF"
# begin generated: per-vehicle CFDP route, tables, pointing modes, SAFE mode, actionpoints
SWITCHES: dict[str, dict] = {}
HEATERS: list[str] = []
# end generated
TIMEOUT_S = 30.0
HK = "THERMAL_HK_TLM"


def say(msg: str) -> None:
    """Print one line to the Script Runner log."""
    print(f"[{TARGET}] {msg}", flush=True)


def thermal_hk() -> None:
    """Request THERMAL housekeeping and wait for the fresh packet."""
    frames = int(tlm(f"{TARGET} {HK} RECEIVED_COUNT"))
    cmd(TARGET, "THERMAL_SEND_HK")
    wait_check(f"{TARGET} {HK} RECEIVED_COUNT > {frames}", TIMEOUT_S)


def status(names: list[str]) -> None:
    """Print each heater's switch, control, zone temperature and band."""
    thermal_hk()
    for name in names:
        n = HEATERS.index(name)
        temp = tlm(f"{TARGET} {HK} ZONE_TEMP_C_{n}")
        low = tlm(f"{TARGET} {HK} LOW_C_{n}")
        high = tlm(f"{TARGET} {HK} HIGH_C_{n}")
        state = tlm(f"{TARGET} {HK} HEATER{n + 1}_STATE")
        control = tlm(f"{TARGET} {HK} HEATER{n + 1}_CONTROL")
        say(f"{name}: {state} under {control}, zone {temp:.2f} C, band {low:g}..{high:g} C")


def set_control(name: str, control: str) -> None:
    """Put one heater under AUTO or MANUAL control."""
    n = HEATERS.index(name) + 1
    cmd(TARGET, "THERMAL_SET_CONTROL", {"HEATER": n, "CONTROL": control})
    wait_check(f"{TARGET} {HK} HEATER{n}_CONTROL == '{control}'", TIMEOUT_S)


def main() -> None:
    """Apply HEATER_ACTION to HEATER and report the heaters."""
    if not HEATERS:
        raise RuntimeError("this vehicle has no heaters: its [pdu] section switches none")
    action = os.environ.get("HEATER_ACTION", "") or "status"
    name = os.environ.get("HEATER", "") or "all"
    if name != "all" and name not in HEATERS:
        raise RuntimeError(f"HEATER {name!r} is not 'all' or one of {HEATERS}")
    if action != "status" and name == "all":
        raise RuntimeError(f"HEATER_ACTION {action} needs one HEATER from {HEATERS}")
    if action in ("auto", "manual"):
        set_control(name, action.upper())
    elif action in ("on", "off"):
        set_control(name, "MANUAL")
        slot = SWITCHES[name]["slot"]
        cmd(TARGET, "EPS_SWITCH", {"SWITCH": slot, "ACTION": action.upper()})
        wanted = "ON" if action == "on" else "OFF"
        wait_check(f"{TARGET} {HK} HEATER{HEATERS.index(name) + 1}_STATE == '{wanted}'", TIMEOUT_S)
    elif action != "status":
        raise RuntimeError(f"HEATER_ACTION {action!r} is not status, auto, manual, on or off")
    status(HEATERS if name == "all" else [name])


main()
