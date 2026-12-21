# Forward prediction and maneuver planning

A forward prediction answers "what happens next" for a run in flight: the next
station passes and eclipses, and how close an approach comes, in time to act on it.
A plan answers "what happens if I do this": the same prediction with maneuvers in it,
set beside the coast.

The world takes a snapshot of itself at a tick boundary, and a copy of the world
started from that snapshot flies ahead faster than real time. The live run, its
flight software and its truth stream are not touched, and a paused run stays paused.

## What the copy is

`sim/predict.py` builds the copy from the run's scenario with:

- each vehicle's position, velocity, attitude, body rate, wheel speeds and fuel taken
  from the snapshot;
- the epoch moved to the snapshot, so the SPICE ephemerides, the Sun, the Moon and the
  Earth's orientation are those of that moment;
- no cameras, renderer interface or flight-software link.

Without a plan nothing commands the copy, so it **coasts**: wheels keep their speed,
thrusters stay off and the scenario's `[[events]]` do not fire. Power, thermal state and
orrery's PDU loads start from the scenario's own values, so the copy predicts neither
battery charge nor temperatures, and mission pack effectors are not attached.

With nothing acting on either, a copy reproduces the live world bit for bit:
`tests/test_predict.py` compares every row.

## Plans

A plan is a list of maneuvers ([`sim/maneuvers.py`](../sim/maneuvers.py)), each a Δv for
one vehicle at a run time inside the window:

| Field | Meaning |
| --- | --- |
| `spacecraft` | the vehicle that maneuvers |
| `t` | run time of the maneuver [s] |
| `dv_mps` | the Δv [m/s] |
| `frame` | `ric`: radial, in-track, cross-track of the vehicle's own orbit at `t`; or `inertial` |
| `method` | how it is flown: `impulse`, `thrusters` or `point` |

- **`impulse`** adds the Δv to the velocity at once.
- **`thrusters`** fires the vehicle's thrusters at the attitude it has, allocated as the
  live world allocates a burn (`sim/thruster_alloc.py`), until the impulse ordered
  equals the Δv. A direction the thrusters cannot push along at that attitude is refused.
- **`point`** turns the vehicle the shortest way so its strongest thruster group points
  along the Δv, then fires that group.

A burn uses the scenario's thruster ratings and tank, so it takes time, uses fuel and
delivers what the thruster model gives: ramps and short pulses make the delivered Δv
differ slightly from the plan, and the summary reports both. During a burn an ideal
controller holds the attitude, with no body rate, and the direction is fixed inertially at
the burn's start. Burns fly one at a time; a maneuver due before the burn before it ends
fails the prediction. A burn ends early when the tank runs dry, at the window's end, or
after an hour.

A plan starts from an earlier prediction's snapshot (`from`), so every plan of one moment
is flown from the same state even while the run flies on. Its **base** is the coast
prediction that took that snapshot, and a plan of a plan has the same base.

## What it reports

The copy writes a track ([`sim/track.py`](../sim/track.py)) whose time column continues
the run's, one row per second by default, and `prediction.json`:

| Field | Meaning |
| --- | --- |
| `from` | the snapshot's tick and run time |
| `until` | the run time the prediction reaches |
| `coast` | true when nothing commanded the copy |
| `base`, `plan` | the coast a plan is compared with, and its maneuvers |
| `maneuvers` | each maneuver as flown: Δv planned and delivered (`dv_N` inertial), burn time, thrust, fuel, and why it `ended` (`complete`, `fuel`, `window`, `limit`) |
| `passes` | each station pass: `aos` and `los`, null where the window cuts it |
| `eclipses` | each `penumbra` and `umbra` interval per spacecraft, by a conical shadow |
| `closest` | each pair of spacecraft's closest approach: run time and range |
| `wall_s` | wall seconds the copy took |

## Using it

In the console, Visualize on a run shows a **Prediction and plans** section. Whoever
conducts the run (the `instructor` role) can, while it flies:

1. choose how far ahead (90 minutes to 24 hours) and press **Predict**, for a coast;
2. with a prediction shown, press **Plan a maneuver**, set each maneuver's vehicle, run
   time (`T+12:00`), method, frame and Δv, and press **Fly plan**;
3. with a plan shown, press **Change this plan** to edit it and fly it again.

The shown prediction is drawn dashed on the globe (Earth-fixed and inertial frames) and in
RIC 3D about the selected spacecraft. A plan lists its maneuvers as flown and sets its
closest approaches, Δv and fuel beside its coast's. **Step through it** puts the
prediction in the views in place of the run, so the time slider, the trails and the RIC
views run through the predicted future, with a plan's coast dashed beside it; the run
flies on meanwhile. Anyone who can see the run can see its predictions; they are kept
with the run and copied into its flight record.

Through control's API:

| Method | Path | Role | |
| --- | --- | --- | --- |
| `POST` | `/api/runs/{run}/predictions` | instructor | `{"horizon_s": 5400, "sample_s": 1, "from": "p1", "maneuvers": [...]}`; 400 for a plan the window cannot fly, 409 while one runs |
| `GET` | `/api/runs/{run}/predictions` | observer | every prediction with its state, base, plan and summary |
| `GET` | `/api/predictions/{run}.{id}/track[/rows,/access,/path]` | observer | as a run's track |

A run has one prediction flying at a time, a horizon is at most seven days, and a plan
holds at most 20 maneuvers of at most 1000 m/s each.

From a snapshot file:

    uv run python -m sim.predict --scenario S.toml --state state.json --horizon 5400 --out DIR \
        [--plan plan.json]

where `plan.json` is `{"maneuvers": [...], "base": "p1"}`.
