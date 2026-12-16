"""The clock origin offsets wire timecodes only; the simulation integrates from zero."""

from __future__ import annotations

from types import SimpleNamespace

from sim.lockstep import LockstepDriver
from sim.parts import REPO

BODY_SRC = "".join(
    (REPO / "sim/forge_scenario" / name).read_text(encoding="utf-8")
    for name in ("common.py", "body.py", "camera.py", "effectors.py", "frames.py")
)
LOCKSTEP_SRC = (REPO / "sim/lockstep.py").read_text(encoding="utf-8")


def test_the_clock_origin_labels_the_wire_never_the_sim() -> None:
    """The origin offsets `LockstepDriver.sim_time_s`; ForgeBody and the pacer use raw sim time."""
    driver = object.__new__(LockstepDriver)  # exercise the property without Basilisk
    driver.sim = SimpleNamespace(TotalSim=SimpleNamespace(CurrentNanos=5_000_000_000))
    driver.time_origin_s = 0.0
    assert driver.sim_time_s == 5.0, "the default origin must move NOTHING (digest safety)"
    driver.time_origin_s = 2_591_900.0
    assert driver.sim_time_s == 2_591_905.0, "the offset must land whole on the label"

    body = BODY_SRC
    assert "self._sim.TotalSim.CurrentNanos * 1e-9" in body, (
        "the simulation's raw clock read moved: "
        "burn stamps and cam deadlines are SIM-internal - keep them off the label"
    )
    assert "time_origin" not in body and "clock_offset" not in body, (
        "the clock origin leaked into ForgeBody: physics would read its own label"
    )

    pace = LOCKSTEP_SRC
    assert "(self.sim_time_s - self.time_origin_s) / wall" in pace, (
        "pace divides LABEL by wall-clock: an offset world would report millions "
        "of sim-seconds achieved on the first tick"
    )
    # run_to and the pacer must subtract the origin before comparing with raw nanos.
    assert "macros.sec2nano(sim_time_s - self.time_origin_s)" in LOCKSTEP_SRC, (
        "the run_to horizon compares a LABEL against raw CurrentNanos: an "
        "offset world never reaches its stop line"
    )
    assert "(self.sim_time_s - self.time_origin_s) / self.pace_rate" in LOCKSTEP_SRC, (
        "the pacer sleeps on the LABEL: origin+1 s is a 30-day time.sleep "
        "(the measured failure of months flight one)"
    )
