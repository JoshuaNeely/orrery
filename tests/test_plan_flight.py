"""Flying a plan on the live run, a copy started from the GNSS fixes, and live-vs-plan deviation."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from Basilisk.utilities import RigidBodyKinematics as rbk

from services.agent import HttpError, Process
from services.world import FLIGHT_FILE, Run, Settings, World
from sim import forge_scenario as fz
from sim.forge_scenario.common import ForgeError
from sim.fsw_tables import scenario_defaults
from sim.predict import (
    PLAN_FILE,
    STATE_FILE,
    SUMMARY_FILE,
    TRACK_DIR,
    PredictError,
    Snapshot,
    capture,
    deviation,
    predict,
)
from sim.run_control import RunControl
from sim.scenario_events import Timeline
from sim.track import LEADING, ROWS_FILE

SCENARIOS = Path(__file__).resolve().parent.parent / "sim" / "scenarios"
RENDEZVOUS = SCENARIOS / "rendezvous.toml"
BURN = SCENARIOS / "burn.toml"


def test_scheduled_commands_fire_in_time_order_and_withdraw_by_plan() -> None:
    """A plan's commands fire once at their time; a withdrawal drops only that plan's unfired."""
    timeline = Timeline([])
    timeline.schedule("p2", 30.0, {"kind": "note", "text": "second"})
    timeline.schedule("p2", 20.0, {"kind": "note", "text": "first"})
    timeline.schedule("p3", 40.0, {"kind": "note", "text": "other"})
    assert timeline.due_scheduled(19.0) == []
    fired = timeline.due_scheduled(30.0)
    assert [s.command["text"] for s in fired] == ["first", "second"], fired
    assert timeline.due_scheduled(30.0) == [], "a scheduled command fired twice"
    timeline.schedule("p2", 50.0, {"kind": "note", "text": "late"})
    assert timeline.withdraw("p2") == 1
    assert [(s.tag, s.fired) for s in timeline.scheduled] == [
        ("p2", True),
        ("p2", True),
        ("p3", False),
    ], timeline.scheduled


def test_a_scheduled_command_is_logged_as_the_plans(tmp_path: Path) -> None:
    """The run-control log names the source ``plan`` and the plan's id, and keeps refusals."""
    events = tmp_path / "events.jsonl"
    control = RunControl(None, events)
    seen: list[dict[str, Any]] = []
    control.register("note", lambda command: seen.append(command) or {})
    control.timeline = Timeline([])
    control.timeline.schedule("p2", 5.0, {"kind": "note", "text": "burn"})
    assert control.run_scheduled(50, 5.0, 5.0) == 1
    record = json.loads(events.read_text().splitlines()[0])
    assert (record["source"], record["args"]["plan"]) == ("plan", "p2"), record
    assert seen[0]["text"] == "burn", seen
    control.timeline.schedule("p2", 6.0, {"kind": "warp"})
    control.run_scheduled(60, 6.0, 6.0)
    refused = json.loads(events.read_text().splitlines()[1])
    assert "unknown command kind" in refused["refused"] and "result" not in refused, refused


@pytest.fixture(scope="module")
def rendezvous() -> Any:  # noqa: ANN401 - ForgeFleet
    """The rendezvous fleet at t = 30 s, with the stand-in controller off."""
    live = fz.ForgeFleet(RENDEZVOUS, kp_rads=np.zeros(3))
    live.run_to(30.0)
    return live


def test_a_burn_is_sized_at_the_attitude_and_mass_now(rendezvous: Any) -> None:  # noqa: ANN401
    """The body axis is the Δv in the body frame; the duration gives |Δv| at the force.

    A Δv the thrusters cannot push along at the attitude, or a vehicle without them, is refused.
    """
    chief = next(b for b in rendezvous.track_bodies() if b.name == "chief")
    C_BN = np.asarray(rbk.MRP2C(np.asarray(chief.truth().sigma_bn)))
    dv_N = C_BN.T @ np.array([0.3, 0.1, 0.0])
    force, duration, axis = chief.burn_order(dv_N, 1000.0)
    assert np.allclose(axis, C_BN @ dv_N / np.linalg.norm(dv_N)), axis
    mass = float(chief.bundle.sc.scMassOutMsg.read().massSC)
    assert duration == pytest.approx(np.linalg.norm(dv_N) * mass / force), (force, duration)
    capped, longer, _ = chief.burn_order(dv_N, force / 2.0)
    assert (capped, longer) == pytest.approx((force / 2.0, 2.0 * duration)), (capped, longer)
    with pytest.raises(ForgeError, match="cannot push along body"):
        chief.burn_order(C_BN.T @ np.array([0.0, 0.0, 0.2]), 1000.0)
    deputy = next(b for b in rendezvous.track_bodies() if b.name == "deputy")
    with pytest.raises(ForgeError, match="no thrusters"):
        deputy.burn_order(dv_N, 1000.0)


def test_a_copy_started_from_the_estimate_starts_at_the_gnss_fix(tmp_path: Path) -> None:
    """With ``start = "estimate"`` the copy's first row is the receiver's fix, not the truth."""
    live = fz.ForgeFleet(BURN, lockstep=False)
    live.run_to(20.0)
    snapshot = capture(live)
    fixed = snapshot.vehicles[0]
    assert fixed.fix_r_N is not None, "burn.toml carries a GNSS receiver"
    error = np.linalg.norm(np.subtract(fixed.fix_r_N, fixed.r_N))
    assert 0.0 < error < 1000.0, f"fix error {error} m is not a receiver's"
    summary = predict(BURN, snapshot, 30.0, tmp_path / "p1", start="estimate")
    assert (summary["start"], summary["estimated"]) == ("estimate", [fixed.name]), summary
    head = json.loads((tmp_path / "p1" / TRACK_DIR / "track.json").read_text())
    rows = np.fromfile(tmp_path / "p1" / TRACK_DIR / ROWS_FILE, dtype="<f8")
    first = rows[: head["row"]["width"]]
    assert np.allclose(first[LEADING : LEADING + 3], fixed.fix_r_N, atol=1e-3), first


def test_an_estimate_needs_a_receiver() -> None:
    """A snapshot with no GNSS fix refuses to start from the estimate."""
    bare = Snapshot(1, 1.0, 1.0, None, [])
    with pytest.raises(PredictError, match="GNSS receiver"):
        bare.estimated()


def test_the_deviation_is_zero_on_the_plan_and_grows_off_it(
    tmp_path: Path,
    rendezvous: Any,  # noqa: ANN401
) -> None:
    """A track measured against itself is on plan; an in-track kick shows up as range."""
    snapshot = capture(rendezvous)
    predict(RENDEZVOUS, snapshot, 120.0, tmp_path / "coast")
    kick = {"spacecraft": "chief", "t": snapshot.t + 10.0, "dv_mps": [0.0, 0.5, 0.0]}
    predict(RENDEZVOUS, snapshot, 120.0, tmp_path / "plan", plan=[kick])
    coast, plan = tmp_path / "coast" / TRACK_DIR, tmp_path / "plan" / TRACK_DIR
    same = deviation(coast, coast)
    assert same is not None and all(c["range_m"] == 0.0 for c in same["spacecraft"]), same
    off = deviation(plan, coast)
    assert off is not None, "the coast's last row is inside the plan's window"
    chief = next(c for c in off["spacecraft"] if c["spacecraft"] == "chief")
    assert chief["range_m"] > 10.0 and chief["speed_mps"] == pytest.approx(0.5, rel=0.05), chief


def _world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[World, list[dict]]:
    """A world with a finished plan p2 of coast p1, whose run-control commands are recorded."""
    monkeypatch.setattr(Process, "start", lambda self: None)
    world = World(Settings(work=tmp_path, host="127.0.0.1", port=0))
    run = world.runs["r1"] = Run(tmp_path / "r1", "rendezvous", [("chief", 0), ("deputy", 1)])
    run.root.mkdir(parents=True, exist_ok=True)
    shutil.copy(RENDEZVOUS, run.scenario)
    sent: list[dict] = []

    def control(_run_id: str, command: dict) -> dict:
        sent.append(command)
        return {"ok": True, "tick": 70, "sim_time_s": 70.0, "withdrawn": 1}

    monkeypatch.setattr(world, "control", control)
    state = {"tick": 60, "elapsed_s": 60.0, "t": 1060.0, "epoch": None, "vehicles": []}
    for name, plan in (("p1", None), ("p2", {"maneuvers": [{"t": 1200.0}], "base": "p1"})):
        out = run.predictions / name
        out.mkdir(parents=True)
        (out / STATE_FILE).write_text(json.dumps(state))
        flown = [{"spacecraft": "chief", "t": 1200.0, "dv_N": [0.0, 0.2, 0.0]}] if plan else []
        (out / SUMMARY_FILE).write_text(json.dumps({"maneuvers": flown}))
        if plan:
            (out / PLAN_FILE).write_text(json.dumps(plan))
    return world, sent


def test_flying_a_plan_schedules_its_burns_in_run_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each burn is due at its time less the clock origin, with the vehicle's FCS limits."""
    world, sent = _world(tmp_path, monkeypatch)
    entry = world.fly("r1", "p2")
    limits = scenario_defaults(world.runs["r1"].scenario, "chief")["FCS.Limits"]
    assert sent == [
        {
            "kind": "schedule",
            "plan": "p2",
            "burns": [
                {
                    "at": 200.0,
                    "vehicle": "chief",
                    "dv_N": [0.0, 0.2, 0.0],
                    "max_force_n": limits["BurnMaxForceN"],
                    "max_duration_s": limits["BurnMaxDurationS"],
                    "maneuver": 1,
                }
            ],
        }
    ], sent
    assert entry["flight"]["state"] == "flying" and entry["flight"]["t"] == 1070.0, entry
    applied = {"source": "plan", "sim_time_s": 200.0, "args": {"plan": "p2", "maneuver": 1}}
    world.runs["r1"].events.write_text(
        json.dumps({**applied, "result": {"force_n": 30.0, "duration_s": 1.5}})
        + "\n"
        + json.dumps({**applied, "args": {"plan": "p9"}, "refused": "elsewhere"})
        + "\n"
    )
    fired = world.predictions("r1")[1]["flight"]["fired"]
    assert fired == [
        {
            "maneuver": 1,
            "vehicle": None,
            "t": 1200.0,
            "refused": None,
            "force_n": 30.0,
            "duration_s": 1.5,
        }
    ], fired
    with pytest.raises(HttpError) as again:
        world.fly("r1", "p2")
    assert again.value.status == 409, again.value
    with pytest.raises(HttpError, match="not a finished plan"):
        world.fly("r1", "p1")


def test_withdrawing_or_deleting_a_flying_plan_drops_its_burns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A withdrawal records how many burns were dropped; deleting the coast withdraws first."""
    world, sent = _world(tmp_path, monkeypatch)
    world.fly("r1", "p2")
    entry = world.withdraw("r1", "p2")
    assert entry["flight"]["state"] == "withdrawn" and entry["flight"]["withdrawn"] == 1, entry
    assert sent[-1] == {"kind": "withdraw", "plan": "p2"}, sent
    with pytest.raises(HttpError) as twice:
        world.withdraw("r1", "p2")
    assert twice.value.status == 404, twice.value
    flight = world.runs["r1"].predictions / "p2" / FLIGHT_FILE
    flight.write_text(json.dumps({"state": "flying"}))
    monkeypatch.setattr(world.runs["r1"], "world", type("Flying", (), {"running": True})())
    assert world.delete_prediction("r1", "p1") == ["p1", "p2"]
    assert sent[-1] == {"kind": "withdraw", "plan": "p2"}, sent
