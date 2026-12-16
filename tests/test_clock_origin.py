"""The clock origin offsets wire timecodes only; the simulation integrates from zero."""

from __future__ import annotations

from types import SimpleNamespace

from sim.lockstep import LockstepRig
from sim.parts import REPO

FORGE_SRC = (REPO / "sim/forge_scenario.py").read_text(encoding="utf-8")
LOCKSTEP_SRC = (REPO / "sim/lockstep.py").read_text(encoding="utf-8")


def test_the_clock_origin_labels_the_wire_never_the_plant() -> None:
    """The origin offsets `LockstepRig.sim_time_s`; ForgeBody and the pacer use raw sim time."""
    rig = object.__new__(LockstepRig)  # exercise the property without Basilisk
    rig.sim = SimpleNamespace(TotalSim=SimpleNamespace(CurrentNanos=5_000_000_000))
    rig.time_origin_s = 0.0
    assert rig.sim_time_s == 5.0, "the default origin must move NOTHING (digest safety)"
    rig.time_origin_s = 2_591_900.0
    assert rig.sim_time_s == 2_591_905.0, "the offset must land whole on the label"

    body = FORGE_SRC[FORGE_SRC.index("class ForgeBody") : FORGE_SRC.index("class ForgeScenario")]
    assert "self._sim.TotalSim.CurrentNanos * 1e-9" in body, (
        "the plant's raw clock read moved: "
        "burn stamps and cam deadlines are PLANT-internal - keep them off the label"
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
