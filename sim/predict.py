"""Forward prediction: a copy of a flying world, started from its state at a tick and run ahead.

A snapshot (``state.json``) is every vehicle's truth at a tick boundary, taken by the world's
``snapshot`` run-control command. The copy is the run's scenario with its epoch moved to the
snapshot and each vehicle starting from it. Nothing commands the copy, so it coasts: wheels
keep their speed, thrusters stay off and the scenario's ``[[events]]`` do not fire. Cameras,
the renderer interface and the flight-software link are not built.

The copy writes a track (``sim/track.py``) whose time column continues the run's, and
``prediction.json``: station passes, eclipses and each pair's closest approach.

    uv run python -m sim.predict --scenario S.toml --state DIR/state.json --horizon 5400 --out DIR
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import re
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from sim.track import (
    ACCESS_FILE,
    LEADING,
    PER_SPACECRAFT,
    ROWS_FILE,
    Recorders,
    Station,
    TrackRecorder,
    header,
)

if TYPE_CHECKING:
    from sim.run_control import RunControl

#: The snapshot, the summary and the track, inside one prediction's directory.
STATE_FILE = "state.json"
SUMMARY_FILE = "prediction.json"
TRACK_DIR = "track"
#: A prediction id: it names a directory, so it is a plain slug.
PREDICTION_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
#: The longest look ahead one prediction may take [s].
MAX_HORIZON_S = 7 * 86400.0
#: Simulated seconds run between draining the recorders into the track.
CHUNK_S = 600.0
#: Seconds between a prediction's track rows, unless the caller asks for others.
SAMPLE_S = 1.0
#: Mean solar radius [m], for the shadow cone.
SUN_RADIUS_M = 6.957e8
#: TDB seconds past J2000 are counted from this TDB calendar instant.
J2000_TDB = datetime(2000, 1, 1, 12)


class PredictError(ValueError):
    """A prediction that cannot be made; the message says why."""


@dataclass(frozen=True)
class VehicleState:
    """One vehicle at the snapshot, positions and velocities relative to the central body."""

    name: str
    r_N: list[float]
    v_N: list[float]
    sigma_BN: list[float]
    omega_BN_B: list[float]
    wheel_speeds_rads: list[float] | None = None
    fuel_kg: float | None = None


@dataclass(frozen=True)
class Snapshot:
    """A world's state at one tick boundary.

    ``elapsed_s`` is integrated time since the run's start; ``t`` is the run's labelled time,
    the track's time column, which adds the clock origin.
    """

    tick: int
    elapsed_s: float
    t: float
    epoch: str | None
    vehicles: list[VehicleState]

    def to_dict(self) -> dict[str, Any]:
        """Return the snapshot as JSON-ready data."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Snapshot:
        """Read a snapshot written by ``to_dict``."""
        return cls(
            tick=int(data["tick"]),
            elapsed_s=float(data["elapsed_s"]),
            t=float(data["t"]),
            epoch=data.get("epoch"),
            vehicles=[VehicleState(**v) for v in data["vehicles"]],
        )


def capture(world: Any) -> Snapshot:  # noqa: ANN401 - ForgeScenario or ForgeFleet, duck-typed
    """Return ``world``'s state now; call it only between ticks."""
    planet = world._planet_msg.read()
    center_r = np.asarray(planet.PositionVector, dtype=float).reshape(3)
    center_v = np.asarray(planet.VelocityVector, dtype=float).reshape(3)
    vehicles = []
    for body in world.track_bodies():
        truth = body.truth()
        speeds = body.wheel_speeds
        vehicles.append(
            VehicleState(
                name=body.name,
                r_N=(np.asarray(truth.r_bn_n) - center_r).tolist(),
                v_N=(np.asarray(truth.v_bn_n) - center_v).tolist(),
                sigma_BN=list(truth.sigma_bn),
                omega_BN_B=list(truth.omega_bn_b),
                wheel_speeds_rads=None if speeds is None else [float(s) for s in speeds],
                fuel_kg=body.fuel_remaining_kg(),
            )
        )
    elapsed = world.ctx.sim.TotalSim.CurrentNanos * 1e-9
    return Snapshot(
        tick=int(world.driver.frame),
        elapsed_s=elapsed,
        t=world.clock_offset_s + elapsed,
        epoch=world.config.world.epoch,
        vehicles=vehicles,
    )


def register(control: RunControl, world: Any, directory: Path) -> None:  # noqa: ANN401
    """Serve ``snapshot`` on ``control``: write ``directory/<id>/state.json`` at the boundary."""

    def snapshot(command: dict[str, Any]) -> dict[str, Any]:
        ident = command.get("id")
        if not isinstance(ident, str) or not PREDICTION_ID.match(ident):
            raise ValueError("a snapshot id is lowercase letters, digits, '_' or '-'")
        target = directory / ident
        if target.exists():
            raise ValueError(f"prediction {ident!r} exists")
        state = capture(world)
        target.mkdir(parents=True)
        (target / STATE_FILE).write_text(json.dumps(state.to_dict()) + "\n", encoding="utf-8")
        return {"id": ident, "t": state.t}

    control.register("snapshot", snapshot)


def _ephemeris_seconds(epoch: str) -> float:
    """TDB seconds past J2000 at ``epoch``, in any form SPICE reads."""
    from Basilisk.topLevelModules import pyswice
    from Basilisk.utilities.supportDataTools import dataFetcher
    from Basilisk.utilities.supportDataTools.spiceKernels import DEFAULT_KERNELS

    leapseconds = next(k for k in DEFAULT_KERNELS if str(k.value).endswith(".tls"))
    pyswice.furnsh_c(str(dataFetcher.get_path(leapseconds)))
    out = pyswice.new_doubleArray(1)
    try:
        pyswice.str2et_c(epoch, out)
        return float(pyswice.doubleArray_getitem(out, 0))
    finally:
        pyswice.delete_doubleArray(out)


def epoch_after(epoch: str, seconds: float) -> str:
    """Return ``epoch`` moved on by ``seconds``, as a TDB calendar string."""
    # TDB has no leap seconds, so calendar arithmetic on it is exact.
    moved = J2000_TDB + timedelta(seconds=_ephemeris_seconds(epoch) + seconds)
    return moved.strftime("%Y-%m-%d %H:%M:%S.%f") + " TDB"


def _wheel_entries(craft: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        wheel
        for effector in craft.get("effectors") or []
        if effector.get("type") == "reactionWheels"
        for wheel in effector.get("wheels") or []
    ]


def _tank(craft: dict[str, Any]) -> dict[str, Any] | None:
    tanks = [
        e["fuel_tank"]
        for e in craft.get("effectors") or []
        if e.get("type") == "thrusters" and isinstance(e.get("fuel_tank"), dict)
    ]
    return tanks[0] if len(tanks) == 1 else None


def derive(document: dict[str, Any], snapshot: Snapshot, horizon_s: float) -> dict[str, Any]:
    """Return the scenario document a copy flies: ``document`` started from ``snapshot``.

    ``document`` is the bskforge part of the run's scenario, without orrery's sections.
    """
    doc = copy.deepcopy(document)
    world = doc.setdefault("world", {})
    spice = world.get("spice") or {}
    central = str(world.get("central_body", "earth")).lower()
    if spice.get("zero_base") and str(spice["zero_base"]).lower() != central:
        raise PredictError("a prediction needs the central body at the inertial origin")
    if snapshot.epoch:
        world["epoch"] = epoch_after(snapshot.epoch, snapshot.elapsed_s)
    # The copy draws nothing; a renderer interface would wait for a renderer at reset.
    doc.pop("camera", None)
    doc.pop("visualization", None)
    simulation = doc.setdefault("simulation", {})
    simulation["duration"] = float(horizon_s)
    states = {v.name: v for v in snapshot.vehicles}
    crafts = doc.get("spacecraft") or []
    if sorted(states) != sorted(c.get("name") for c in crafts):
        raise PredictError(
            f"the snapshot has {sorted(states)} but the scenario flies "
            f"{sorted(c.get('name') for c in crafts)}"
        )
    for craft in crafts:
        state = states[craft["name"]]
        craft["orbit"] = {"type": "rv", "rv": {"position": state.r_N, "velocity": state.v_N}}
        attitude = craft.setdefault("attitude", {})
        attitude["initial"] = {"sigma_BN": state.sigma_BN, "omega_BN_B": state.omega_BN_B}
        craft.pop("viz", None)
        wheels = _wheel_entries(craft)
        if state.wheel_speeds_rads is not None and wheels:
            if len(wheels) != len(state.wheel_speeds_rads):
                raise PredictError(
                    f"{craft['name']}: {len(state.wheel_speeds_rads)} wheel speeds for "
                    f"{len(wheels)} declared wheels"
                )
            for wheel, speed in zip(wheels, state.wheel_speeds_rads, strict=True):
                wheel["initial_speed"] = speed * 60.0 / (2.0 * math.pi)
        tank = _tank(craft)
        if tank is not None and state.fuel_kg is not None:
            tank["fuel_mass"] = max(state.fuel_kg, 1e-9)
    return doc


def _shadowed(r: np.ndarray, sun: np.ndarray, radius_m: float) -> tuple[np.ndarray, np.ndarray]:
    """Return (in penumbra or umbra, in umbra) per row; ``r`` and ``sun`` from the body center."""
    to_sun = sun - r
    d_sun = np.linalg.norm(to_sun, axis=1)
    d_body = np.linalg.norm(r, axis=1)
    sun_half = np.arcsin(np.clip(SUN_RADIUS_M / d_sun, -1.0, 1.0))
    body_half = np.arcsin(np.clip(radius_m / d_body, -1.0, 1.0))
    cos_sep = np.einsum("ij,ij->i", to_sun, -r) / (d_sun * d_body)
    separation = np.arccos(np.clip(cos_sep, -1.0, 1.0))
    return separation < sun_half + body_half, separation < body_half - sun_half


def _intervals(t: np.ndarray, flag: np.ndarray) -> list[list[float | None]]:
    """``[start, end]`` of each run of True; an edge of the window gives None."""
    out: list[list[float | None]] = []
    start: float | None = None
    inside = False
    for i, on in enumerate(flag):
        if on and not inside:
            start = None if i == 0 else float(t[i])
            inside = True
        elif not on and inside:
            out.append([start, float(t[i])])
            inside = False
    if inside:
        out.append([start, None])
    return out


def _passes(directory: Path, head: dict[str, Any]) -> list[dict[str, Any]]:
    """Every station pass in the track's access log, with None at an open edge."""
    stations = [s["name"] for s in head["stations"]]
    vehicles = head["spacecraft"]
    opened: dict[tuple[int, int], float | None] = {}
    out: list[dict[str, Any]] = []
    first = True
    for line in (directory / ACCESS_FILE).read_text(encoding="utf-8").splitlines():
        entry = json.loads(line)
        now = {tuple(p) for p in entry["pairs"]}
        for pair in now - set(opened):
            opened[pair] = None if first else float(entry["t"])
        for pair in set(opened) - now:
            out.append(_pass(stations, vehicles, pair, opened.pop(pair), float(entry["t"])))
        first = False
    out += [_pass(stations, vehicles, p, aos, None) for p, aos in opened.items()]
    return sorted(out, key=lambda p: (p["aos"] is not None, p["aos"] or 0.0))


def _pass(
    stations: list[str],
    vehicles: list[str],
    pair: tuple[int, int],
    aos: float | None,
    los: float | None,
) -> dict[str, Any]:
    return {"station": stations[pair[0]], "spacecraft": vehicles[pair[1]], "aos": aos, "los": los}


def summarize(directory: Path) -> dict[str, Any]:
    """Return the events a predicted track holds: passes, eclipses and closest approaches."""
    head = json.loads((directory / "track.json").read_text(encoding="utf-8"))
    rows = np.fromfile(directory / ROWS_FILE, dtype="<f8").reshape(-1, head["row"]["width"])
    t = rows[:, 0]
    sun = rows[:, 10:13]
    names = head["spacecraft"]
    position = {
        name: rows[:, LEADING + PER_SPACECRAFT * k : LEADING + PER_SPACECRAFT * k + 3]
        for k, name in enumerate(names)
    }
    eclipses = []
    for name, r in position.items():
        shadow, umbra = _shadowed(r, sun, float(head["radius_m"]))
        eclipses += [
            {"spacecraft": name, "kind": kind, "entry": a, "exit": b}
            for kind, flag in (("penumbra", shadow & ~umbra), ("umbra", umbra))
            for a, b in _intervals(t, flag)
        ]
    closest = []
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            distance = np.linalg.norm(position[a] - position[b], axis=1)
            k = int(np.argmin(distance))
            closest.append({"a": a, "b": b, "t": float(t[k]), "range_m": float(distance[k])})
    return {
        "passes": _passes(directory, head),
        "eclipses": sorted(eclipses, key=lambda e: (e["entry"] is not None, e["entry"] or 0.0)),
        "closest": closest,
    }


def predict(
    scenario: Path,
    snapshot: Snapshot,
    horizon_s: float,
    out: Path,
    sample_s: float = SAMPLE_S,
) -> dict[str, Any]:
    """Fly the copy of ``scenario`` from ``snapshot`` for ``horizon_s`` into ``out``.

    The track keeps one row per ``sample_s``, at least one per dynamics step.
    """
    from Basilisk.utilities import macros
    from bskforge import ScenarioRunner
    from bskforge.loader import validate_scenario

    from sim.scenario_events import load_document, split

    if not 0.0 < horizon_s <= MAX_HORIZON_S:
        raise PredictError(f"a horizon is more than 0 and at most {MAX_HORIZON_S:.0f} s")
    rest, _orrery = split(load_document(scenario))
    config = validate_scenario(derive(rest, snapshot, horizon_s), source=f"{scenario} (copy)")
    started = time.monotonic()
    built = ScenarioRunner(config).build()
    ctx = built.context
    names = [c.name for c in config.spacecraft]
    index = {name: i for i, name in enumerate(names)}
    stations = list(config.ground_station)
    moon = ctx.planet_state_msgs.get("moon")
    step_s = max(float(sample_s), float(config.simulation.dt.dynamics))
    every = macros.sec2nano(step_s)
    recorders = Recorders(
        spacecraft=[ctx.bundles[name].sc.scStateOutMsg.recorder(every) for name in names],
        planet=ctx.rotating_planet_msg().recorder(every),
        sun=ctx.ensure_sun_msg().recorder(every),
        moon=moon.recorder(every) if moon is not None else None,
        access=[
            (s, index[vehicle], msg.recorder(every))
            for s, station in enumerate(stations)
            for (name, vehicle), msg in ctx.ground_access_msgs.items()
            if name == station.name and vehicle in index
        ],
    )
    for recorder in recorders.all():
        ctx.add_dyn(recorder)
    track_dir = out / TRACK_DIR
    track = TrackRecorder(
        track_dir,
        header(
            scenario=scenario.stem,
            central_body=config.world.central_body.lower(),
            radius_m=float(ctx.central_body.radEquator),
            epoch=snapshot.epoch,
            dt_s=step_s,
            spacecraft=names,
            stations=[
                Station(s.name, s.lat, s.long, s.elevation, s.min_elevation) for s in stations
            ],
        ),
        recorders,
        snapshot.t,
    )
    ctx.sim.InitializeSimulation()
    elapsed = 0.0
    while elapsed < horizon_s - 1e-9:
        elapsed = min(elapsed + CHUNK_S, horizon_s)
        ctx.sim.ConfigureStopTime(macros.sec2nano(elapsed))
        ctx.sim.ExecuteSimulation()
        track.tick()
    track.close()
    summary = {
        "from": {"tick": snapshot.tick, "t": snapshot.t},
        "until": snapshot.t + horizon_s,
        "horizon_s": horizon_s,
        "coast": True,
        "wall_s": round(time.monotonic() - started, 3),
        **summarize(track_dir),
    }
    (out / SUMMARY_FILE).write_text(json.dumps(summary) + "\n", encoding="utf-8")
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    """Fly one prediction from a snapshot; print its summary path."""
    parser = argparse.ArgumentParser(
        prog="python -m sim.predict", description=__doc__.split("\n")[0]
    )
    parser.add_argument("--scenario", type=Path, required=True, help="the run's scenario TOML")
    parser.add_argument("--state", type=Path, required=True, help="a snapshot's state.json")
    parser.add_argument("--horizon", type=float, required=True, help="seconds to look ahead")
    parser.add_argument("--out", type=Path, required=True, help="the prediction's directory")
    parser.add_argument("--sample", type=float, default=SAMPLE_S, help="seconds between track rows")
    args = parser.parse_args(argv)
    snapshot = Snapshot.from_dict(json.loads(args.state.read_text(encoding="utf-8")))
    try:
        summary = predict(args.scenario, snapshot, args.horizon, args.out, args.sample)
    except PredictError as exc:
        print(f"prediction refused: {exc}", file=sys.stderr)
        return 2
    print(
        f"predicted {summary['horizon_s']:.0f} s from t={snapshot.t:.1f} s in "
        f"{summary['wall_s']:.1f} s: {args.out / SUMMARY_FILE}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
