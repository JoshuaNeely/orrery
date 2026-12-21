# Forward prediction

A forward prediction answers "what happens next" for a run in flight: the next
station passes and eclipses, and how close an approach comes, in time to act on it.
The world takes a snapshot of itself at a tick boundary, and a copy of the world
started from that snapshot flies ahead faster than real time. The live run, its
flight software and its truth stream are not touched.

## What the copy is

`sim/predict.py` builds the copy from the run's scenario with:

- each vehicle's position, velocity, attitude, body rate, wheel speeds and fuel taken
  from the snapshot;
- the epoch moved to the snapshot, so the SPICE ephemerides, the Sun, the Moon and the
  Earth's orientation are those of that moment;
- no cameras, renderer interface or flight-software link.

Nothing commands the copy, so it **coasts**: wheels keep their speed, thrusters stay off
and the scenario's `[[events]]` do not fire. Power, thermal state and orrery's PDU loads
start from the scenario's own values, so the copy predicts neither battery charge nor
temperatures, and mission pack effectors are not attached.

With nothing acting on either, a copy reproduces the live world bit for bit:
`tests/test_predict.py` compares every row.

## What it reports

The copy writes a track ([`sim/track.py`](../sim/track.py)) whose time column continues
the run's, one row per second by default, and `prediction.json`:

| Field | Meaning |
| --- | --- |
| `from` | the snapshot's tick and run time |
| `until` | the run time the prediction reaches |
| `passes` | each station pass: `aos` and `los`, null where the window cuts it |
| `eclipses` | each `penumbra` and `umbra` interval per spacecraft, by a conical shadow |
| `closest` | each pair of spacecraft's closest approach: run time and range |
| `wall_s` | wall seconds the copy took |

## Using it

In the console, Visualize on a flying run shows a **Prediction** section. Whoever
conducts the run (the `instructor` role) chooses how far ahead (90 minutes to 24
hours) and presses **Predict**. The predicted
path is drawn dashed in the Earth-fixed and inertial frames, and the panel lists the
passes, eclipses and closest approaches it found. Anyone who can see the run can see
its predictions; they are kept with the run and copied into its flight record.

Through control's API:

| Method | Path | Role | |
| --- | --- | --- | --- |
| `POST` | `/api/runs/{run}/predictions` | instructor | `{"horizon_s": 5400, "sample_s": 1}`; 409 while one runs |
| `GET` | `/api/runs/{run}/predictions` | observer | every prediction with its state and summary |
| `GET` | `/api/predictions/{run}.{id}/track[/rows,/access,/path]` | observer | as a run's track |

A run has one prediction flying at a time, and a horizon is at most seven days.

From a snapshot file:

    uv run python -m sim.predict --scenario S.toml --state state.json --horizon 5400 --out DIR
