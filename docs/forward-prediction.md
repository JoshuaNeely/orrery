# Forward prediction and maneuver planning

A forward prediction answers "what happens next" for a run in flight: the next
station passes and eclipses, and how close an approach comes, in time to act on it.
A plan answers "what happens if I do this": the same prediction with maneuvers in it,
set beside the coast. A plan that holds up can then be flown on the run itself, through
its flight software, and the run measured against it.

The world takes a snapshot of itself at a tick boundary, and a copy of the world
started from that snapshot flies ahead faster than real time. The live run, its
flight software and its truth stream are not touched, and a paused run stays paused.

## What the copy is

`sim/predict.py` builds the copy from the run's scenario with:

- each vehicle's position, velocity, attitude, body rate, wheel speeds and fuel taken
  from the snapshot, or, starting from the **estimate**, each orbit from the vehicle's
  GNSS fix (below);
- the epoch moved to the snapshot, so the SPICE ephemerides, the Sun, the Moon and the
  Earth's orientation are those of that moment;
- no cameras, renderer interface or flight-software link.

Without a plan nothing commands the copy, so it **coasts**: wheels keep their speed,
thrusters stay off and the scenario's `[[events]]` do not fire. Power, thermal state and
orrery's PDU loads start from the scenario's own values, so the copy predicts neither
battery charge nor temperatures, and mission pack effectors are not attached.

With nothing acting on either, a copy reproduces the live world bit for bit:
`tests/test_predict.py` compares every row.

## Starting from the estimate

A snapshot keeps each vehicle's GNSS receiver fix beside its truth: the receiver's
output with its declared error model, before injected faults. A prediction with
`"start": "estimate"` starts every vehicle that has a receiver from its fix, so the copy
knows the orbit as the ground would, and a vehicle without one from the truth. A scenario
with no receiver refuses the estimate. Plans take the start of the prediction whose
snapshot they use, and the summary names the vehicles started from a fix (`estimated`).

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

## Flying a plan on the run

A finished plan can be flown on the run it was made from. Each maneuver becomes a
scheduled `burn` on the world's timeline (`sim/instructor.py`), due at the plan's time for
it. At that tick the world, as the ground:

1. takes the plan's inertial Δv (`dv_N`, as the copy flew it);
2. turns it into the body axis the vehicle points along then, and the force its
   thrusters give exactly along that axis, capped at `FCS.Limits` `BurnMaxForceN`;
3. uplinks `FCS_CMD` `PropArmCmd` and `FCS_BURN` with that force, axis and the duration
   that gives the Δv at the vehicle's mass.

The flight software flies the burn: it holds the body axis, not the inertial direction,
and the run's contact, limits and inhibits apply as to any command. A burn the vehicle
cannot fly then (no thrusters along the axis, a duration past `BurnMaxDurationS`) is
refused and logged. Every burn sent or refused is in `events.jsonl` with source `plan`,
and in the debrief.

One plan flies at a time. Withdrawing it drops the burns not yet due. While a plan
flies, or after, the run reports how far the live state is from the plan at the run's
newest row: range, speed and the offset in the planned vehicle's RIC frame. The
difference is what the flight software, the attitude and the estimate did that the copy
did not.

## What it reports

The copy writes a track ([`sim/track.py`](../sim/track.py)) whose time column continues
the run's, one row per second by default, and `prediction.json`:

| Field | Meaning |
| --- | --- |
| `from` | the snapshot's tick and run time |
| `until` | the run time the prediction reaches |
| `coast` | true when nothing commanded the copy |
| `base`, `plan` | the coast a plan is compared with, and its maneuvers |
| `start`, `estimated` | `truth` or `estimate`, and the vehicles started from a GNSS fix |
| `maneuvers` | each maneuver as flown: Δv planned and delivered (`dv_N` inertial), burn time, thrust, fuel, and why it `ended` (`complete`, `fuel`, `window`, `limit`) |
| `passes` | each station pass: `aos` and `los`, null where the window cuts it |
| `eclipses` | each `penumbra` and `umbra` interval per spacecraft, by a conical shadow |
| `closest` | each pair of spacecraft's closest approach: run time and range |
| `wall_s` | wall seconds the copy took |

## Using it

In the console, the **Plans** button on Visualize opens the predictions and plans panel.
Whoever conducts the run (the `instructor` role) can, while it flies:

1. choose how far ahead (90 minutes to 24 hours) and where to start (**From truth** or
   **From GNSS fix**), and press **Predict**, for a coast;
2. with a prediction shown, press **Plan a maneuver**, set each maneuver's vehicle, run
   time (`T+12:00`), method, frame and Δv, and press **Predict plan**;
3. with a plan shown, press **Change this plan** to edit it and predict it again;
4. with a finished plan shown, press **Fly on the live run**; the panel lists each burn
   as it is sent or refused, the live run's offset from the plan, and **Withdraw burns
   not yet fired**;
5. delete a prediction; deleting a coast deletes the plans flown from its snapshot.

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
| `POST` | `/api/runs/{run}/predictions` | instructor | `{"horizon_s": 5400, "sample_s": 1, "start": "estimate"}` for a coast, `{"horizon_s": 5400, "from": "p1", "maneuvers": [...]}` for a plan; 400 for a plan the window cannot fly, 409 while one runs |
| `GET` | `/api/runs/{run}/predictions` | observer | every prediction with its state, base, start, plan, flight and summary |
| `DELETE` | `/api/runs/{run}/predictions/{id}` | instructor | the prediction and the plans from its snapshot; their ids |
| `POST` | `/api/runs/{run}/predictions/{id}/fly` | instructor | schedule a finished plan's burns on the run; 409 while another flies |
| `DELETE` | `/api/runs/{run}/predictions/{id}/fly` | instructor | drop a flying plan's burns not yet due |
| `GET` | `/api/runs/{run}/predictions/{id}/deviation` | observer | the live run less the prediction now, or null outside its window |
| `GET` | `/api/predictions/{run}.{id}/track[/rows,/access,/path]` | observer | as a run's track |

A run has one prediction flying at a time, a horizon is at most seven days, and a plan
holds at most 20 maneuvers of at most 1000 m/s each.

From a snapshot file:

    uv run python -m sim.predict --scenario S.toml --state state.json --horizon 5400 --out DIR \
        [--plan plan.json] [--start estimate]

where `plan.json` is `{"maneuvers": [...], "base": "p1"}`.
