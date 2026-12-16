# Data provenance — the truth/knowledge boundary

This is the written rule the acceptance check exists to enforce. Where a
sentence here and a test disagree, the test wins and this file is a bug.

## The two sources

| | Onboard knowledge | Truth |
| --- | --- | --- |
| Producer | Basilisk *sensors* (biased IMU, noisy rates) decoded by cFS `bsk_link` | Basilisk *navigator state*, straight from the plant |
| Path | sim → ZMQ link (`:5580+20N`) → cFS bus → `gs_tcp` beacon (`:5050+2N`) | sim → ZMQ truth (`:5590+20N`) → truth relay → TCP (`:5150+2N`) |
| COSMOS targets | `SAT_*` (flight) | `TRUTH_*` (ground) |
| Packets | CCSDS, cFS-stamped, EDS/TopicId-defined | bare EDS `BSK_LINK/TruthState` under a 4-byte ground header |
| Can be commanded | yes (uplink `:5051+2N`) | **no — no command defs exist** |

```mermaid
flowchart LR
  PLANT["Basilisk plant"]
  PLANT -- "sensor messages<br/>bias + noise applied" --> BL["bsk_link → cFS bus<br/>(flight software decodes)"]
  BL --> BEACON["gs_tcp beacon :5050+2N<br/>out-only socket"]
  BEACON --> SAT["SAT_* target<br/>= knowledge"]
  GND["ground commands"] -- "uplink :5051+2N<br/>the only inbound door" --> BL
  PLANT -- "navigator state,<br/>untouched" --> GW["truth relay<br/>:5590+20N → :5150+2N"]
  GW --> TRT["TRUTH_* target<br/>= truth"]
```


No arrow leaves the truth side toward the flight side, and none can: the
`TRUTH_*` targets ship no commands, and the beacon refuses inbound bytes.
The check ladder proves it — an injection attempt on the truth wire is an
acceptance check that asserts *refusal logged*.

## What rides the flight wire

| Kind | Packet(s) | Provenance | Audit |
| --- | --- | --- | --- |
| Rate knowledge (the barrier's record) | `BSK_LINK_SENSOR_FRAME_TLM` | plant IMU message: bias + seeded random walk | frame-exact rule, freshness, check counters |
| Actuator/environment report (a bundle) | `BSK_LINK_ONBOARD_STATE_TLM`, `OBC_HK_TLM` | the plant's own device messages sampled per tick, mirrored by `obc_hk` | supervisor trips on it; counts vs producers |
| **Sensor opinions** | `BSK_LINK_NAV_STATE_TLM` (0x08CF), `BSK_LINK_ATTITUDE_STATE_TLM` (0x08D0) | a *modelled instrument* in the world — the plant's `gpsReceiver` / `starTracker` device, seeded, with the sigmas the vehicle's own TOML declared | two-sided, registry-driven: differ at device scale, agree as one world |
| **Tank ledger** (the world's books, not an opinion) | `BSK_LINK_FUEL_STATE_TLM` (0x08D8) | the world samples its own `FuelTank` outmsg every tick — the same read `truth()` reports, never re-derived; the burn's price was paid upstream, natively. The craft stays fuel-blind by owner decision: no app subscribes, no firmware claim | bit-identical to the TRUTH rows by construction (a divergence is a sampling bug, not a story); starved/throttled counts ride the frame and a never-declared tank rides as silence |
| **Access verdict** (the horizon's opinion, on the bus) | `BSK_LINK_CONTACT_STATE_TLM` (0x08DA) | the world fits one Basilisk `groundLocation` per referenced `[[ground_station]]` and samples the per-pair `AccessMsg` every tick, unioned per vehicle (visible = OR; geometry from the best station). GROUND-LINK(c) grew an RF tail beside the verdict: the best station's own `LinkBudget` supplies `CNR_DB` (downlink, dB), `MARGIN_DB` (against the scenario's declared floor — the floor itself never rides), `RX_POWER_DBW`, `FSPL_DB`, and `DARK_CODE` says *why* the door is shut (LINK / BELOW HORIZON / BELOW MARGIN). Infrastructure, not hardware: the row names no bskforge type, no app subscribes, and the FIT row-claim speaks only about this vehicle's data bus | the verdict computes every tick in contact and out — truth never blanks; a vehicle referencing no station ships no frame at all (absence, not zeros); a station referenced **without a tie** keeps zeros down the RF tail — Basilisk's own sentinel for *no RF declared*, never a measurement of silence, and `NaN` never rides: the two wires compare these fields for equality, and `NaN` is not equal to itself |
| **Electrical budget** (the world's watts, on the bus) | `BSK_LINK_POWER_STATE_TLM` (0x08DC) | the world samples its own Basilisk power family every tick — the battery's `batPowerOutMsg` books (level, net), the panel's and each load node's `nodePowerOutMsg` — for a vehicle that declared `[spacecraft.power]`; every field is the module's own report, so the load fields plus the array close on the battery net with no second arithmetic | Basilisk's sign rule rides unchanged (loads negative); before the plant's first step the level rides the DECLARED capacity and initial charge — books-not-open is read from the zero-capacity sentinel, never divided by it; a wattless scenario builds no battery and ships no frame at all (absence, not zeros); the craft never reads this frame (subscribers = []): power is read-only rule, and the anchored digests print unchanged with the section on or off |
| **Gate state** (the door's own testimony, ground-side only) | `GATE_STATE_TLM` (truth stream id 3, `BSK_LINK/GateState`) | generated by the **truth relay**, never by the world and never onboard: force-linked?, who spoke last (default / boot env / flag file), the latest verdict it saw, rows seen, frames it suppressed. The one packet on this stream the gateway authors rather than relays | it flows only while the wire is open, so during an enforced blackout it is **never received** — the indicator's silence is the reading, not a zero; under `force-link` it says `FORCE-LINK` while `LAST_VISIBLE` keeps saying `OUT OF CONTACT`, which is precisely the debugging picture the bypass exists to show |

The verdict also **decides whether either wire exists**: `gs_tcp` and the truth
gateway both enforce the row they carry — dark ⇒ beacon and truth frames stop,
uplink frames refused (EVS on the mission console; nothing onboard). That
enforcement is the only field of any packet either bridge reads, and the audit
is `gs_tcp`'s own refusal path, loud on the mission console; the bypass that holds the door open is a plant
file the shell writes, never a command on the gated path.

An opinion is a device output, not a quantity the harness happens to know. Each
one is a row in `registry/parts.toml` (its container, MsgId, EVS voice, check),
and its acceptance bound is read from the manifest line that built the device:
under `floor·σ` the flight wire is reading an oracle (the cheat), over
`3·√3·σ` the two wires describe different universes. A vehicle that declares no
such device announces the channel off — nothing is zero-filled — and a vehicle
that fits one without declaring its sigma stops the check, because a bound of
nothing grades a tautology.

The **tank row is the degenerate check**: one ledger seen on two wires, not two
opinions of one quantity. The stored-ATS acceptance makes the wire a declared
choice — `HOHMANN_VERDICTS=truth` (default) judges from the ground stream;
`HOHMANN_VERDICTS=bus` judges apoapsis, the radial fall near the tag, the
burn-tag pairing and the dry-end tank from **operator-visible packets alone**:
r/v from the quiet GNSS opinion, the tank from `FUEL_STATE` sampled, `BurnId`
from the craft's own `LAST_BURN_ID` claim row. A bus flight then publishes the
pair itself — a closing verdict demands the two fuel ledgers agree to the last
bit, because where the bus samples rather than opines, any delta is a sampling
bug, never a story. The applied-impulse ledger has no bus row by owner
decision: on the bus path it is *quoted* from the bench, never graded — exactly
the operator's honest position.

A **fourth kind** crosses the link and never reaches the bus:
`BSK_LINK/FitManifest`, the world's declared part fit plus the digest of the
registry it was started with. It rides the sensor socket once per tick and
is consumed inside `bsk_link`, which compares three views of one question — what
the TOML claims, what the binary was BUILT with, what the bus actually streams —
and reports the verdict on the event bus (`FIT MATCHED` / `SILENT` / `DENIED`, or
a `FIT ABORT` that refuses the barrier when the digests disagree). It has no
TopicId for the same reason truth has none: a telemetry identity would put a
*ground copy* of the verdict beside the flight one, and the next reader would
grade the wrong number. The absence is the tripwire, and a test pins it
(`tests/test_fit_handshake.py`).

The verdict's *successor* does reach the operator, but only through the craft's
own chain: `BSK_LINK/FitState` (0x08D9) restates the handshake's state — verdict,
the four masks, both digests, and a hardware-presence mask over the generated
type list (`sim/parts.fit_type_list`, baked to C as `orrery_fit_types.h`) — when
the fit KNOWLEDGE changes (boot handshake, session events) and not otherwise,
bus-internal and BEACON-EXCLUDED exactly like the step ack. The cadence is a
physics rule rather than a style choice: a row published inside the
sensor-frame wake moves the anchored digests, so how often it speaks is a
question about the world, not about the operator's console. The rule it leads
to is the one this document keeps repeating - physics may depend on the FRAME,
never on an arrival. A command whose effect is timed by arrival enters on
whichever pipe wake runs first, and binary layout can flip that coin: new
code in an unrelated app moves the layout. So `FCS_SET_GAIN`, `FCS_SET_AUTHORITY` (the
stamped sibling of the payloadless ENABLE/DISABLE) and `FCS_SET_LAW` (which side commands
one effector) carry their frame stamp (`ApplyFrame`; 0 or the legacy unstamped length keeps
on-arrival semantics for stored ceremonies): fcs stages the rule, and it
enters on the wake that processes a sensor frame at or past the stamp - a
command that arrives early is merely early, and one that arrives late says so
on the event bus. A stamped authority enters one frame earlier than an
arrival-timed one, which is a digest move recorded before the flight rather
than after it. The fit report's silence is still by construction - a
re-announcement of unchanged knowledge carries no information, and the age
semantics below make silence the normal reading, not a liveness gap. `obc_hk`, the
passive mirror, is the only ground of the operator's screen (`fit_report.txt` on
each SAT target): OBC_HK carries the verdict, the masks, one `Fitted*` byte per
hardware type — `UNKNOWN` until a manifest has actually been heard, because
absence is declared and never guessed from a zero — and staleness ages measured
on the HK wake against one shared frame watermark. Presence matters because a
bundle row claims ONE frame for four instruments: a deleted magnetometer moves
no row bit and no verdict, and its field-norm row goes on lying `0 T`; the
presence byte, declared by the world about its own hardware, is the honest row.
Ages read as a shape: one climbing is an instrument, all *source* ages frozen
while `OBC_HK` keeps flowing is the world silent with the craft alive (the fit
report's own age climbs uneventfully — its silence is health), and the armed
control law has its own record on the same silence (fcs's scheduler-beat
watchdog, `ENABLED->SAFE`, latched, ground recovery). All three are the
watchdog's own reads.

## The rules

1. **The flight software never sees truth.** `TruthState` deliberately has
   no TopicId, so no MsgId exists, so no cFS packet can exist. A tripwire
   test (`tests/test_eds2cosmos.py`) fails the build if any `TRUTH` packet
   appears in generated flight defs; the beacon wire audit would flag it as
   an UNKNOWN storm if a liar ever streamed one.
2. **Truth enters COSMOS on its own interfaces, per vehicle.** Born
   instance-aware: `TRUTH_<vehicle>` target, own gateway, own TCP port,
   `MAP_TARGET` explicit. Flight and truth never share a socket, an
   interface, or a target.
3. **The truth side is telemetry-only by construction, at three layers.**
   No command defs exist (a command fails at the def layer); the gateway
   counts and refuses any inbound byte and says so loudly (the `gs_tcp`
   beacon-refusal idiom, mirrored); there is nothing to command — truth has
   no actuators.
4. **Operators compare, never close loops on truth.** Screens put truth and
   knowledge side by side because the *gap* (gyro bias + noise, ~1e-5..1e-3
   rad/s on this vehicle) is the boundary made visible. Any control path that
   reads truth is a bug by definition — the acceptance check measures both
   halves: truth and knowledge MUST differ and MUST agree on the same world.
5. **Sim control (not built) is a third channel, never a truth-port write.**
   If and when ground may edit the world itself (fault injection, what-if
   runs), it gets its own port block, interface, and
   audit trail. A truth *downlink* is a window; a sim *uplink* is a hand.
6. **The craft clock is physics-fed; the ground borrows it only by named
   authority.** Every sensor frame re-slaves MET to its own timecode before
   the frame wakes anyone (`bsk_link`),
   so a decision made on a frame reads physics time. A ground `TIME SET` is
   therefore REFUSED while the frame holds authority (FOLLOW) — one authority
   at a time, so a set never quietly wins a tick against the next frame.
   `TIME SYNC FREEZE` hands the clock to the ground; sets then land
   forward-only (the clock never rewinds) and every verdict is an EVS event,
   graded against the craft's own last frame time. `OBC_HK`'s
   `MISSION_CLOCK_S` is the standing record: the ground can always read
   which clock the craft is running on.

## The machine-checked form

`sim/truth_exhibits.py` per vehicle: truth and
knowledge interfaces both stream; `TRUTH_STATE_TLM` is fresh by advancing
`SIM_TIME_S`; `|ω_truth|` vs `|ω_knowledge|` differ (>1e-6) yet agree
(<3e-3) while coasting; **every landed registry row with a `truth_pair` check
runs here** — GNSS as componentwise R/V against its declared sigmas, star
tracker as the representation-free angle gap between its quaternion and truth's
MRP at tick-exact epochs, both bounded by the manifest's own numbers
(`docs/adding_a_sensor.md`); enabling FCS **through the flight target** makes
`|ω|` fall **in the truth stream**; a `cmd` at the truth target fails with
"does not exist" at the def layer; raw bytes written to the truth port are
refused and logged; zero UNKNOWN-packet lines across all interfaces.
The def-side half of the same rule is pinned offline (every MsgId on the beacon against its own definition): every MsgId on the beacon is
byte-exact against its generated definition.

## Three things can be said about a number

The interface a value arrives on answers *where it came from*. A second, smaller
vocabulary answers *what kind of claim it is*. Every row belongs to exactly one
class; the ledger does not store that field yet, and the gap is named at the end
of this document, so today the class is what a reviewer enforces on a new row.

**measurement** — the vehicle's own hardware produced it. A transducer, an ADC, a
tracker, a receiver. Its class is `measurement`, whatever interface it lands on: a
calorimetric tank reading that reaches the ground through the ground station is
still a measurement, because the craft's hardware made it.

**truth** — the simulation declared it. No instrument exists for it anywhere. It
never enters the flight software, and it never reaches the FSW image; that is the
socket rule the harness checks. A plant book that rides the telemetry family —
the tank, the battery — is truth on the wire, and it is tolerated exactly where
the row makes no measurement claim. The taxonomy's job is to keep that visible,
not to pretend the socket is the whole story.

**derived** — computed from other rows by a stated formula. It adds no evidence.
A derived value keeps the classes of its parents visible through `inputs`, and
agreement with truth is a result, not a class: no amount of accuracy turns a
computation into a measurement.

The same part can be measured on one spacecraft and truth on another: `mag_field`
is a measurement from a boom magnetometer and truth for a vehicle that senses no
field. That is why a class belongs on the row, not on the part.

Every row also states **presence**: a named plant condition — `plant_fuel`,
`plant_css` — so a vehicle claims a row exactly when the module was built.
Silence is then the plant's own wiring, not a zero-filled frame, and a reader can
ask which message would have carried the value.

## Fuel, charge and the power budget

A mission asks two questions of these signals, not one: what did the spacecraft
report, and what was actually in the tank. The yard answers the second well and
the first not at all, and the difference is not cosmetic.

Both ledgers are landed and ride the bus: `fuel` (`FuelState`, 48 bytes —
remaining, spent, starved, throttled) from the tank's `fuelTankOutMsg`, and
`power` (`PowerState`, 56 bytes — level, net, array, hk, wheels) from the
battery's `batPowerOutMsg`, with the Basilisk sign rule intact so the four
spend/earn fields sum to the battery net. Presence for both is the plant's own
wiring: no tank, no battery, no frame — absence rather than zeros.

The underlying Basilisk messages carry more than the containers do:

| Signal | Message | Fields |
| --- | --- | --- |
| propellant | `FuelTankMsgPayload` from `FuelTank.fuelTankOutMsg` | `fuelMass`, `fuelMassDot`, `maxFuelMass` |
| battery | `PowerStorageStatusMsgPayload` from `SimpleBattery.batPowerOutMsg` | `storageLevel`, `storageCapacity`, `currentNetPower` |
| per-load demand | `PowerNodeUsageMsgPayload` from array, sink, wheel node | `netPower` |
| bus at the wheels | FSW `rwMotorVoltage` | `v_bus`, `v_hat` |
| wheel hardware | `RWConfigLogMsgPayload` | `Omega`, `u_current`, `u_max`, `frictionTorque` |

**None of these is a measurement.** `SimpleBattery`, `SimpleSolarPanel`,
`SimplePowerSink`, `ReactionWheelPower` and `FuelTank` carry no error model of any
kind — no `AMatrix`/`PMatrix`, no noise std, no bounds, no seed, checked field by
field on `bsk 2.12.2`. The sensors are modelled as instruments with datasheets; the
power and propellant systems are modelled as perfect books. The number that reaches
the operator's fuel row is the simulation's own, with no transducer between plant
and packet.

The registry knows this and says so: both parts are titled *ledger* and *books*, and
neither carries a `truth_pair` exhibit — `gnss`, `attitude` and `opnav` are the only
rows with one. That refusal is the correct discipline: a delta between a plant
number and the same plant number is a residual of zero by construction, and an
exhibit that shows it is measuring its own arithmetic.

So the honest options for a mission that wants a fuel or charge *reading*:

1. **Keep the books, class them as plant state.** Cheap, true, and it forbids the
   delta exhibit forever: there is no second number to differ from.
2. **Build the instrument.** A gauge is a bskforge-side sensor whose input is one
   of the messages above and whose output is a seeded, noisy telemetry copy:
   `noise_sigma` fractional of span (how a fuel gauge's datasheet error is
   quoted), `bias_fraction` for a gauge that reads high all mission, `rng_seed`
   per instrument — every Basilisk sensor ships the same default seed, so two
   vehicles' instruments are correlated by default. Then the bus carries a
   measurement, the exact books go to the ground target, and the delta plot is
   real: reported minus `fuelMass`, bounded by the declared sigma.

Option 2 is what makes a fuel or battery row join the ladder at `truth_pair`, and
nothing in Basilisk will supply it: the gauge is our work, and the doc says so.
Until it exists, no fuel or charge row may claim `measurement`. Omitted means no
module and no new column, the same absence law the sensors keep.

Battery **faults** are plant events, not gauge errors: a load that refuses and a
bus that browns out change what the vehicle does. A gauge that lies changes only
what the operator sees. The rows stay apart so the ladder can say which rung each
is on, and a brownout exhibit never gets to borrow a sensor's error budget.

### Degrees: the instrument, built

`thermal` is option 2 taken. `sensorThermal` is the node whose temperature the
simulation integrates — sunlight raises it, a shadow lets it fall — and
`tempMeasurement` is the vehicle's opinion of it, seeded per gauge
(`noise_sigma_C`, `rng_seed`). Only the opinion rides the bus: `ThermalState`
(32 bytes — `SimTimeS`, `Frame`, `GaugeId`, `Temp_C`) from the gauge's
`tempOutMsg`. The node's own number is the simulation's, so it belongs to the truth
channel, and that channel carries no degrees today.

That is also why the row promises no `truth_pair`. A bound between a measurement
and the number it was made from, one packet apart, grades its own arithmetic. The
pair is graded where both numbers exist — in-process, before any container fixes the
shape of the claim. `tests/test_thermal_exhibit.py` seats that a gauge declaring
1.5 °C errs at its own declared scale — measured 0.99 σ over the settled half — that
a gauge declaring *nothing* equals its node on every sample (perfect agreement, zero
evidence), and that the node moves at all. The
scenario that flies it, `sim/scenarios/thermal_probe.toml`, runs its panel from
+20.5 °C to +15.7 °C by setting into a shadow the kernels cast.

Declaring degrees is not free of company: a `sensorThermal` subscribes to
`sunEclipseInMsg`, so a craft that gains a panel gains the world's shadow model.
Nothing already in the plant is displaced, which is the half of the absence law a
new subscriber can break.

### A factor is not a sigma

`imuSensor` accepts `gyro_scale`, a per-axis multiplier, and Basilisk applies it to
whatever the instrument outputs: `report = scale ⊙ (rate + bias + walk)`. Measured on
the bench plant, seats in `tests/test_gyro_scale_exhibit.py`:

- A vehicle pointed at its reference and **not turning**, `gyro_scale =
  [1.02, 1.02, 1.02]`, reads exactly 1.02 × its declared bias on every axis. A factor
  never vanishes; a maneuver only makes it bigger.
- The same declaration on a vehicle turning at 0.048 rad/s adds 9.6e-4 rad/s — about
  2400 times what the same declaration adds at rest. One field, two magnitudes.
- Integrating the instrument over the bench's 120 s, a factor of one part in a
  thousand accumulates 5.7e-3 rad of attitude against the 5.2e-4 rad that
  `3·sqrt(3) × white_noise` allows: eleven times the declared bound.

The consequence is about bounds, not about the plant. Every error term the yard's
twenty plants declare today is stationary — `coarseSunSensor.noise_sigma`,
`imuSensor.gyro_bias` and `gyro_walk`, `magnetometer.noise_sigma`,
`starTracker.white_noise` — a census `tests/test_error_model_census.py` pins, and
which the registry bounds in exactly one case: `attitude` names
`angle_sigma = white_noise`. A bound built from a stationary sigma is the same size
whether the craft holds or slews, so it cannot be the bound for a term whose size is
rate × time. Nothing refuses a scenario that declares a factor, and nothing currently
grades one: no plant in the repository declares `gyro_scale` or `accel_scale`, and the
same test refuses the day one does.

So a factor is admitted by the schema and unaddressed here. If a plant comes to carry
one, the bound has to be told three things the registry does not store — the declared
factor, the rate it multiplies and the horizon it integrates over — or the row has to
say, as `fuel` and `power` do, that it promises no verdict.

### An uncommanded torque is invisible to a truth row

`[[spacecraft.disturbances]]` pushes a vehicle with no actuator behind it and publishes
no message, so it reaches the ground only by moving the vehicle. Measured on the bench,
seats in `tests/test_disturbance_plant.py`:

- `type = "externalTorque"` with `torque_B = [0, 0, 1e-4]` on an axis of `izz = 540`
  accelerates at 1.8510e-7 rad/s² against the promised 1.8519e-7, and the drift is still
  a straight line at the end of the horizon: nothing saturates or settles it.
- `type = "torquePulse"` reverses its amplitude, so its net impulse is zero. It leaves
  6e-9 rad/s of rate against the steady push's 2.2e-5, while shaking the rate at
  1.8e-6 rad/s — a hundred times the steady push's own shake. Drift and jitter are the
  only thing that tells the two apart; a row reporting one number would merge them.
- The gyro's report minus the true rate is unchanged by the push to 1e-12 rad/s while
  the vehicle's rate moves by 2e-5.

That last point is the boundary's, not the plant's. Every truth row ships a flight
reading next to the truth for the same instant, and acceptance reads the gap. A
disturbance moves both sides together, so the gap it produces is zero: a disturbance
cannot be graded that way at all. Its verdict would be truth against a predicted
`torque × horizon² / 2I` — a target the ground does not keep, since the prediction needs
the declared torque and the horizon, and neither is a measurement. So the yard declares
no disturbance, which `tests/test_error_model_census.py` pins across the plants, and a
scenario that wants one is asking for a new class of row rather than more coverage on an
old one.

### A joint ships its own state, and no verdict with it

`[[spacecraft.hinge]]` gives the dynamics a second body: an array on a root spring, with
angle and rate as its states and `BSK_LINK/HingeState` carrying both. Nothing measures
them, so the frame is not a measurement and the row promises no verdict — the class of
`fuel` and `power`, a shipper of truth. What it does promise is physics, and
`tests/test_hinge_plant.py` seats each number against the declaration:

- The beat is `2·pi·sqrt((I + m·d²)/k)`, to half a percent. The parallel-axis term is not
  decoration: the same array with its mass 1 m out from the root beats 1.73 times slower
  than bolted at the hinge, so an author who reads `inertia_kg_m2` as inertia about the
  hinge gets a joint that swings nearly twice as slowly as the one they sized for.
- Declared damping decays the envelope with time constant `2I/c`: 99.8 s measured against
  100.0 s promised.
- The swing writes itself on the bus. Held, with `k = 0.05` and `I = 1`, the peak
  counter-rate is 6.2916e-5 rad/s against the momentum-conserving
  `I_panel · thetaDot / I_yy` of 6.2997e-5 — ratio 0.9987, on the hinge axis only, opposite
  in sign. That is a joint's claim on a byte: a flexible bird is inferable from rate data
  the ground already receives, and the frame says which joint makes the wobble.

One field the schema offers is neither flown nor believed: `angle_ref_deg` moves nothing,
because the builder hands the value to Basilisk's effector, which never reads it, and no
motor stage is built. A hinge frame reports where a joint is, never where it is being held,
and the seat that pins that is written to be deleted the day a motor lands.

### A downlink moves bytes only while its site can see the craft

`[[downlinks]]` is finite traffic on a station tie: a queued volume, a requested rate, a
packet size, a retry limit, and losses drawn from a declared seed. Its module reports per
step the bit and packet error rates, the attempted / removed / delivered / dropped rates,
and the bits still queued. The arithmetic is sound and `tests/test_downlink_exhibit.py`
holds it:

- The channel runs at the ask and nowhere else: one active rate, exactly the declared
  1e6 bit/s, and the queue is a bound — 2e6 bits land in 2 s and the drain then stops.
- What leaves storage is what landed plus what was given up on, to the last bit.
- With packet error rate 1 a clear-it-to-make-room radio gives its queue up — 2e6 bits
  attempted, 0 delivered — and a queue larger than the pass keeps the difference aboard,
  because the horizon bounds attempts as well as deliveries.

The horizon rules the traffic. `min_elevation` belongs to the site's `GroundLocation`, which
produces the access verdict, and the plant holds the drain's `bitRateRequest` at zero while
that verdict is false. Measured on the committed door bench: the site clears its 75 deg door
at step 199, and no byte leaves before it. With the site parked 177.5 deg of longitude away
— best elevation **-86.4 deg**, access verdict false on all 1200 steps — a tie is declared,
the queue is full, and **nothing** is delivered.

Two readings a consumer of these numbers needs:

- **`CnrDb` is a free-space ratio, not an access prediction.** The contact row samples the
  tie's `LinkBudget`, which prices slant range and knows no occluder: **51.40 dB** with the
  craft overhead against **24.757 dB** with the site behind the planet, and that 26.6 dB is
  free-space loss over a far longer chord. So one frame can read `Visible=0`,
  `BestElevationDeg=-89.9` beside `CnrDb=24.74`. Access is `Visible` and `BestElevationDeg`;
  the RF tail is what two antennas and the distance between them are worth. A seat pins the
  pair so the meaning cannot drift into a link-quality claim, and the dictionary says it
  beside the field: `CnrDb`'s EDS description reads "no occluder priced, so a strong value
  is not a claim of visibility (see DarkCode)".
- **`droppedDataRate` changes unit with `remove_on`.** Under `"attempted"` it counts bytes
  lost; under `"delivered"` it counts attempts spent — measured **1.18e7** "bits lost"
  against a 2e6-bit queue that gave up nothing at all. No yard frame carries it; one that did
  would have to carry the policy beside it.

The gate is a Basilisk event, and Basilisk checks events only inside `ExecuteSimulation()`.
The yard's plant scans with `bskforge.step_processes` (`sim/lockstep.py`), which is
`TotalSim.SingleStepProcesses()` plus that check. A harness that steps the plant by hand and
omits it watches a drain that never opens, which reads as a radio failure and is not one.

That book is on the wire. `BSK_LINK/DownlinkState` (80 bytes, registry row `downlink`) ships the
drain's own report: the ask, the delivered rate, the bits still queued, and both cumulative
counters, with `RemovalPolicy` beside them so a reader knows which ledger law applies — under
`DELIVERED ONLY` the two counters are one number, under `ATTEMPTED` removed sits at or above
delivered. `droppedDataRate` is absent because its unit depends on that same declaration.
Presence is the plant's wiring: a vehicle claims the frame exactly when the world built a drain for
it. `sim/scenarios/downlink_probe.toml` is the one bench that hands the gate a job — 2e6 bits
waiting on a 47.1 s pass whose best elevation is 89.27 deg: the site clears its 75 deg door at
t=49.9 s, the drain asks on the next step, the queue is empty at t=52.0 s and the site stays up to
t=96.9 s, so a finished transfer cannot be mistaken for a cut one.
`tests/test_downlink_scenario.py` compares the frame with the module's report on every step. Every
other bench declares no traffic and ships no ledger, which is the same absence the fleet flies: the
shipped digests do not move.

### Who commands an effector is the world's wiring, and it ships

`FCS SET_LAW` names one plant law and who commands its effector from the stamped frame on:
the pointing law's torque lands on the wheels, the station-keeping hold's force lands on the
nozzles. The switch is inside the plant — an effector's command input has one publisher, so
the door re-points that input between the law and the bus, having first written a benign
command on the one the effector is about to read. The sim hears the switch as
`BSK_LINK/LawCommand` (32 bytes), egressed by fcs on the frame the order was stamped for:
one frame per handover, applied once, never a barrier frame.
`BSK_LINK/AuthorityState` (88 bytes, registry row `authority`) is that door's ledger — who
commands each effector now, and per effector the asks the ground named, the grants the plant
carried out, and the difference.

No truth pair, in the class of `fuel`, `power` and `downlink`: the owner of a wire is the
simulation's own state, shipped once, so it cannot differ from itself. What the row promises
is arithmetic, and `tests/test_authority.py` seats it: `asks − honoured = refused` per mounted
effector, and the frame's counts move by exactly the verdicts the door returned. Measured on
`twin_ops` with its sensor feed tapped, a re-asserted mode is an ask the plant refuses, so the
deputy's wheels read (2, 1, 1) after two handovers and one no-op.

Two refusals are about absence rather than authority. A vehicle that mounts no nozzles reports
`NozzlesOwner = UNMOUNTED` (0) with empty books — never a mode an absent effector is in — and
an order naming that effector, or a law number that is not a law, raises `RefusedNoEffector`
and no effector's asks: `chief` carries `RefusedNoEffector = 1` for a hold order it could
never fill. Because a handover is applied where it arrives, the ledger frame that reports an
order is the frame of the tick after the one that carried it.

## What the boundary does not yet hold

Three gaps are known and named rather than papered over:

- **The classes above are prose.** `registry/parts.toml` records presence, plant
  output, provider and container; it has no per-row class field. A row that says
  `kind = "truth_pair"` has an exhibit; nothing states that the row is a
  measurement. Until the class is a field with a check, this section is a
  convention the reviewer enforces, not the suite.
- **A plant book has no class that fits it.** `fuel` and `power` are truth shipped
  over the telemetry family because no gauge exists. They are titled ledger and
  books, and they carry no `truth_pair` — correctly, since a number cannot differ
  from itself. The day a mission buys a fuel gauge, that row becomes a measurement
  with a sigma and a residual, and only then.
- **Nothing in the flight software notices a stale input.** The FSW fuses what
  arrives; an instrument that freezes and an instrument that goes silent look the
  same to the estimator, and no yard row records the difference. Input age is a
  property the yard can state and cannot yet prove.
