"""Planned maneuvers: the plan's rules, the geometry, and what a copy flies from them."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from services.agent import HttpError, Process
from services.world import Run, Settings, World
from sim import forge_scenario as fz
from sim.maneuvers import (
    Maneuver,
    PlanError,
    along,
    inertial_dv,
    parse,
    ric_basis,
    strongest_axis,
    turned_toward,
)
from sim.predict import PLAN_FILE, STATE_FILE, PredictError, Snapshot, capture, predict
from sim.track import LEADING, PER_SPACECRAFT, ROWS_FILE

SCENARIOS = Path(__file__).resolve().parent.parent / "sim" / "scenarios"
RENDEZVOUS = SCENARIOS / "rendezvous.toml"
NAMES = ["chief", "deputy"]


def _maneuver(**changes: object) -> dict:
    return {"spacecraft": "chief", "t": 90.0, "dv_mps": [0.0, 0.5, 0.0], **changes}


@pytest.mark.parametrize(
    ("item", "why"),
    [
        (_maneuver(spacecraft="ghost"), "is not one of"),
        (_maneuver(t=60.0), "outside the window"),
        (_maneuver(t=700.0), "outside the window"),
        (_maneuver(dv_mps=[0.0, 0.0]), "three numbers"),
        (_maneuver(dv_mps=[0.0, 0.0, 0.0]), "more than 0"),
        (_maneuver(dv_mps=[2000.0, 0.0, 0.0]), "at most 1000"),
        (_maneuver(frame="lvlh"), "frame is one of"),
        (_maneuver(method="warp"), "method is one of"),
        (_maneuver(burn=1), "unknown fields"),
    ],
)
def test_a_maneuver_the_window_cannot_fly_is_refused(item: dict, why: str) -> None:
    """Who, when, how much, the frame and the method are each checked before flying."""
    with pytest.raises(PlanError, match=why):
        parse([item], NAMES, 60.0, 600.0)


def test_a_plan_is_flown_in_time_order() -> None:
    """Maneuvers are sorted by run time, with RIC and impulse by default."""
    plan = parse([_maneuver(t=300.0), _maneuver(t=120.0)], NAMES, 60.0, 600.0)
    assert [m.t for m in plan] == [120.0, 300.0]
    assert (plan[0].frame, plan[0].method) == ("ric", "impulse")


def test_ric_directions_follow_the_orbit() -> None:
    """Radial is out from the body, in-track along the velocity, cross-track along h."""
    r, v = np.array([7.0e6, 0.0, 0.0]), np.array([0.0, 7546.0, 0.0])
    assert np.allclose(ric_basis(r, v), np.eye(3))
    dv = inertial_dv(Maneuver("chief", 1.0, [1.0, 2.0, 3.0]), r, v)
    assert np.allclose(dv, [1.0, 2.0, 3.0]), dv
    inertial = Maneuver("chief", 1.0, [1.0, 0.0, 0.0], frame="inertial")
    assert np.allclose(inertial_dv(inertial, -r, -v), [1.0, 0.0, 0.0])


def test_turning_toward_a_direction_points_the_body_axis_along_it() -> None:
    """The turned attitude carries the body axis onto the direction, even from opposite."""
    rng = np.random.default_rng(3)
    for direction in ([0.0, 0.0, 1.0], [-1.0, 0.0, 0.0], rng.normal(size=3)):
        target = np.asarray(direction) / np.linalg.norm(direction)
        C = turned_toward(np.eye(3), np.array([1.0, 0.0, 0.0]), target)
        assert np.allclose(C.T @ [1.0, 0.0, 0.0], target), (direction, C)
        assert np.allclose(C @ C.T, np.eye(3))


def test_the_thrusters_push_only_where_they_can() -> None:
    """An RCS set pushes along an off-axis direction; a lone engine only along itself."""
    rcs = np.array([[1.0, 0, 0], [-1.0, 0, 0], [0, 1.0, 0], [0, -1.0, 0]])
    force, on = along(rcs, np.full(4, 10.0), np.array([1.0, 1.0, 0.0]), 0.1)
    assert force == pytest.approx(10.0 * np.sqrt(2.0), rel=1e-5)
    assert on == pytest.approx([0.1, 0.0, 0.1, 0.0], abs=1e-6)
    engine = np.array([[0.0, 0.0, 1.0]])
    assert along(engine, np.array([50.0]), np.array([0.0, 1.0, 0.0]), 0.1)[0] == 0.0
    assert np.allclose(strongest_axis(rcs[[0, 2, 2]], np.array([30.0, 20.0, 20.0])), [0, 1, 0])


@pytest.fixture(scope="module")
def snapshot() -> Snapshot:
    """The rendezvous fleet at t = 60 s, with the stand-in controller off."""
    live = fz.ForgeFleet(RENDEZVOUS, kp_rads=np.zeros(3))
    live.run_to(60.0)
    return capture(live)


def _rows(directory: Path) -> np.ndarray:
    head = json.loads((directory / "track.json").read_text())
    return np.fromfile(directory / ROWS_FILE, dtype="<f8").reshape(-1, head["row"]["width"])


def _velocity(rows: np.ndarray, k: int) -> np.ndarray:
    start = LEADING + PER_SPACECRAFT * k + 3
    return rows[:, start : start + 3]


def test_an_impulse_changes_the_velocity_at_its_time(tmp_path: Path, snapshot: Snapshot) -> None:
    """Before the impulse the copy is the coast to the bit; after it, faster by the Δv."""
    predict(RENDEZVOUS, snapshot, 120.0, tmp_path / "coast")
    coast = _rows(tmp_path / "coast" / "track")
    plan = [_maneuver(t=snapshot.t + 30.0)]
    summary = predict(RENDEZVOUS, snapshot, 120.0, tmp_path / "plan", plan=plan, base="p1")
    kicked = _rows(tmp_path / "plan" / "track")
    flown = summary["maneuvers"][0]
    assert (flown["method"], flown["ended"]) == ("impulse", "complete"), flown
    assert flown["delivered_mps"] == pytest.approx(0.5), flown
    before = kicked[:, 0] <= snapshot.t + 30.0 + 1e-9
    assert np.array_equal(kicked[before], coast[before]), "the plan left the coast before its time"
    gap = _velocity(kicked, 0)[~before][0] - _velocity(coast, 0)[~before][0]
    assert np.allclose(gap, flown["dv_N"], atol=1e-4), (gap, flown["dv_N"])
    assert summary["base"] == "p1" and not summary["coast"], summary
    assert summary["plan"][0]["dv_mps"] == [0.0, 0.5, 0.0]


def test_a_pointed_burn_delivers_the_planned_dv(tmp_path: Path, snapshot: Snapshot) -> None:
    """The chief turns its strongest thrusters along the Δv and fires until it is ordered."""
    plan = [_maneuver(t=snapshot.t + 30.0, dv_mps=[0.1, 0.3, -0.2], method="point")]
    flown = predict(RENDEZVOUS, snapshot, 120.0, tmp_path, plan=plan)["maneuvers"][0]
    assert flown["ended"] == "complete", flown
    assert flown["delivered_mps"] == pytest.approx(flown["planned_mps"], rel=0.01), flown
    assert flown["duration_s"] > 0.0 and flown["fuel_kg"] > 0.0, flown
    assert flown["thrust_n"] == pytest.approx(60.0, rel=1e-3), flown


def test_a_burn_the_vehicle_cannot_fly_fails_the_prediction(
    tmp_path: Path, snapshot: Snapshot
) -> None:
    """A burn on a vehicle with no thrusters, or a maneuver due mid-burn, is refused."""
    deputy = [_maneuver(spacecraft="deputy", t=snapshot.t + 30.0, method="thrusters")]
    with pytest.raises(PredictError, match="no thrusters"):
        predict(RENDEZVOUS, snapshot, 120.0, tmp_path / "a", plan=deputy)
    overlapping = [
        _maneuver(t=snapshot.t + 10.0, dv_mps=[0.0, 10.0, 0.0], method="point"),
        _maneuver(t=snapshot.t + 12.0),
    ]
    with pytest.raises(PredictError, match="before the burn before it ends"):
        predict(RENDEZVOUS, snapshot, 120.0, tmp_path / "b", plan=overlapping)


def _world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setattr(Process, "start", lambda self: None)
    world = World(Settings(work=tmp_path, host="127.0.0.1", port=0))
    world.runs["r1"] = Run(tmp_path / "r1", "rendezvous", [("chief", 0), ("deputy", 1)])
    earlier = world.runs["r1"].predictions / "p1"
    earlier.mkdir(parents=True)
    state = {"tick": 60, "elapsed_s": 60.0, "t": 60.0, "epoch": None, "vehicles": []}
    state["vehicles"] = [{"name": n} for n in NAMES]
    (earlier / STATE_FILE).write_text(json.dumps(state))
    return world


def test_a_plan_from_an_earlier_snapshot_is_kept_beside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``from`` reuses p1's snapshot; the plan names p1 as its base, and so does a plan of it."""
    world = _world(tmp_path, monkeypatch)
    body = {"id": "p2", "horizon_s": 600, "from": "p1", "maneuvers": [_maneuver()]}
    made = world.predict("r1", body)
    out = world.runs["r1"].predictions / "p2"
    assert json.loads((out / STATE_FILE).read_text())["t"] == 60.0
    plan = json.loads((out / PLAN_FILE).read_text())
    assert plan["base"] == "p1" and plan["maneuvers"][0]["method"] == "impulse", plan
    assert (made["base"], made["plan"]) == ("p1", plan["maneuvers"]), made
    world.runs["r1"].forecasts.clear()
    world.predict("r1", {**body, "id": "p3", "from": "p2"})
    assert json.loads((out.parent / "p3" / PLAN_FILE).read_text())["base"] == "p1"


def test_a_plan_the_window_cannot_fly_is_refused_before_it_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bad plan is a 400 with its reason, and leaves no prediction behind."""
    world = _world(tmp_path, monkeypatch)
    body = {"id": "p2", "horizon_s": 600, "from": "p1", "maneuvers": [_maneuver(t=5.0)]}
    with pytest.raises(HttpError, match="outside the window") as caught:
        world.predict("r1", body)
    assert caught.value.status == 400, caught.value
    assert not (world.runs["r1"].predictions / "p2").exists()
    with pytest.raises(HttpError) as missing:
        world.predict("r1", {**body, "from": "p9"})
    assert missing.value.status == 404, missing.value


def test_deleting_a_coast_deletes_the_plans_from_its_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The coast goes with every plan based on it; another coast and its plans stay."""
    world = _world(tmp_path, monkeypatch)
    run = world.runs["r1"]
    other = run.predictions / "p9"
    other.mkdir()
    (other / STATE_FILE).write_text((run.predictions / "p1" / STATE_FILE).read_text())
    plan = {"horizon_s": 600, "maneuvers": [_maneuver()]}
    world.predict("r1", {**plan, "id": "p2", "from": "p1"})
    run.forecasts.clear()
    world.predict("r1", {**plan, "id": "p3", "from": "p9"})
    assert world.delete_prediction("r1", "p1") == ["p1", "p2"]
    assert sorted(p.name for p in run.predictions.iterdir()) == ["p3", "p9"]
    with pytest.raises(HttpError) as caught:
        world.delete_prediction("r1", "p1")
    assert caught.value.status == 404, caught.value
