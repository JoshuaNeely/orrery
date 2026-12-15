"""``[[downlinks]]`` moves bytes only while the site can see the craft.

A downlink is finite traffic on a station tie — queued volume, requested rate, packet size,
retry limit, losses drawn from a seed — and ``downlinkHandling`` turns the tie's
carrier-to-noise ratio into packet error rate and drains the queue at the rate the path
supports. The seats below hold that arithmetic on the door bench: one active rate, exactly the
one declared; a queue that is a bound in seconds; what leaves storage equal to what landed
plus what was given up on.

The horizon rules the traffic. ``min_elevation`` belongs to the site's ``GroundLocation``,
which produces the access verdict, and bskforge holds the drain's ``bitRateRequest`` at zero
while that verdict is false: on this bench the first byte leaves at step 199, the step the
site clears its 75 deg door, and a site parked 177 deg away receives nothing and keeps every
bit it was given. The plant and ``BSK_LINK/ContactState`` tell one story.

Two readings a wire consumer needs, both seated here. The contact frame's RF tail samples the
``LinkBudget``, which prices slant range and no occluder — 51.40 dB overhead, 24.76 dB with
the site behind the planet — so it is a modelled free-space ratio and not an access
prediction, and one frame can read ``Visible=0`` beside 24.74 dB. And ``droppedDataRate``
changes unit with ``remove_on``: bytes under ``"attempted"``, attempts under ``"delivered"``,
where the module reports 1.18e7 bits lost while nothing leaves the vehicle at all.

The harness hand-steps with ``bskforge.step_processes``. Basilisk checks events only inside
``ExecuteSimulation()``, and the horizon gate is one, so a plant scanned with
``TotalSim.SingleStepProcesses()`` never opens its drain.
"""

from __future__ import annotations

import math
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from bskforge import load_scenario, step_processes
from bskforge.build.context import SimContext

from sim import eds_link
from sim import forge_scenario as fz

DOOR_BENCH = fz.DEFAULT_SCENARIO.parent / "contact_door.toml"
SCENARIO_DIR = fz.DEFAULT_SCENARIO.parent

CRAFT = "chief"
SITE = "bench_gate"

# The declared ask and the declared queue, on the 120 s of world the bench flies at dt 0.1.
# The queue is sized to empty well inside the site's pass so a finite volume is visible
# rather than implied.
QUEUE_BITS = 2.0e6
RATE_BPS = 1.0e6
LARGER_QUEUE_BITS = 2.0e7
DT = 0.1
STEPS = 1200

# The site's declared horizon, and what the tie's budget charges for distance: 51.40 dB with
# the craft overhead, 24.76 dB with the site behind the planet. The budget has no occluder in
# it, so the second number is what a path through 6371 km of rock is worth to the model.
DOOR_ELEV_DEG = 75.0
CNR_OVERHEAD_DB = 51.40
CNR_ANTIPODAL_DB = 24.757

# A transmitter at this power cannot close the link at all: packet error rate reaches 1,
# nothing lands, and the retry limit decides what happens to the bytes. One at this power
# still closes it, barely, and loses a handful of packets.
HOPELESS_TX_W = 1.0e-5
MILD_TX_W = 1.0e-3


@dataclass(frozen=True)
class Ledger:
    """What one flight of one declared downlink did, integrated over the horizon."""

    delivered: float
    dropped: float
    removed: float
    queue_left: float
    per_max: float
    cnr_max: float
    access_steps: int
    elevation_max_deg: float
    first_access_step: int
    first_rate_step: int
    elevation_at_first_access: float
    active_rates: tuple[float, ...]


def _variant(
    tmp_path: Path,
    label: str,
    *,
    station_long: float | None = None,
    tx_power_w: float | None = None,
    bits: float = QUEUE_BITS,
    rate: float = RATE_BPS,
    remove_on: str = "attempted",
) -> Path:
    """The door bench with one ``[[downlinks]]`` row, and optionally a moved site.

    The bench is never edited on disk: it grades access-door crossing times that must not
    move, so every variant here is a copy that adds traffic to the tie it already declares.
    """
    text = DOOR_BENCH.read_text()
    if station_long is not None:
        text = text.replace("long = 2.5", f"long = {station_long}")
    if tx_power_w is not None:
        text = text.replace("tx_power = 100.0", f"tx_power = {tx_power_w}")
    text += (
        "\n[[downlinks]]\n"
        'name = "feed"\n'
        f'parent = "{CRAFT}"\n'
        f'station = "{SITE}"\n'
        f"bits_available = {bits}\n"
        f"bit_rate_request = {rate}\n"
        "packet_size_bits = 1024.0\n"
        "max_retransmissions = 4\n"
        f'remove_on = "{remove_on}"\n'
        "rng_seed = 1234\n"
    )
    path = tmp_path / f"downlink_{label}.toml"
    path.write_text(text)
    return path


def _context(
    path: Path,
) -> tuple[SimContext, Callable[[], Any], Callable[[], Any], Callable[[], Any]]:
    """Build one variant and hand back its context plus the three views the seats read."""
    context = fz.ScenarioRunner(load_scenario(path)).build().context
    drain = context.modules_by_tag[f"{CRAFT}_feed"]
    queue = context.modules_by_tag[f"{CRAFT}_feed_queue"]
    return (
        context,
        drain.downlinkOutMsg.addSubscriber(),
        queue.storageUnitDataOutMsg.addSubscriber(),
        context.ground_access_msgs[(SITE, CRAFT)].addSubscriber(),
    )


def _fly(path: Path, steps: int = STEPS) -> Ledger:
    """Fly a variant, keeping the drain's report, the queue, and the site's own verdict."""
    context, report, level, access = _context(path)
    context.sim.InitializeSimulation()
    delivered = dropped = removed = 0.0
    per_max = cnr_max = 0.0
    access_steps = 0
    elevation_max_deg = -90.0
    first_access_step = first_rate_step = -1
    elevation_at_first_access = -90.0
    rates: set[float] = set()
    for step in range(steps):
        step_processes(context.sim)
        msg = report()
        site = access()
        delivered += msg.deliveredDataRate * DT
        dropped += msg.droppedDataRate * DT
        removed += msg.storageRemovalRate * DT
        per_max = max(per_max, msg.per)
        cnr_max = max(cnr_max, msg.cnr_dB)
        if site.hasAccess:
            access_steps += 1
            if first_access_step < 0:
                first_access_step = step
                elevation_at_first_access = math.degrees(float(site.elevation))
        elevation_max_deg = max(elevation_max_deg, math.degrees(float(site.elevation)))
        if msg.deliveredDataRate > 0.0:
            rates.add(round(msg.deliveredDataRate, 6))
            if first_rate_step < 0:
                first_rate_step = step
    return Ledger(
        delivered=delivered,
        dropped=dropped,
        removed=removed,
        queue_left=float(level().storageLevel),
        per_max=per_max,
        cnr_max=cnr_max,
        access_steps=access_steps,
        elevation_max_deg=elevation_max_deg,
        first_access_step=first_access_step,
        first_rate_step=first_rate_step,
        elevation_at_first_access=elevation_at_first_access,
        active_rates=tuple(sorted(rates)),
    )


def test_the_channel_delivers_exactly_what_it_asked_for_and_no_more_than_it_holds(
    tmp_path: Path,
) -> None:
    """A clean path delivers the queue at the declared rate, and stops at the queue."""
    ledger = _fly(_variant(tmp_path, "clean"))
    assert ledger.delivered == pytest.approx(QUEUE_BITS, rel=1.0e-9), (
        f"the path landed {ledger.delivered:.6g} bits of a {QUEUE_BITS:.6g}-bit queue"
    )
    assert ledger.dropped == 0.0, f"a 51 dB path gave up on {ledger.dropped:.6g} bits"
    assert ledger.queue_left == 0.0, "the queue reports bytes after the channel drained it"
    assert ledger.active_rates == (RATE_BPS,), (
        f"the channel was active at {ledger.active_rates}, not at the declared {RATE_BPS:.6g} bit/s"
    )


def test_the_queue_is_a_bound_measured_in_seconds_not_in_wishes(tmp_path: Path) -> None:
    """Ten times the bytes, ten times the time: the drain runs at the ask, not faster."""
    ledger = _fly(_variant(tmp_path, "big", bits=LARGER_QUEUE_BITS), steps=int(60 / DT))
    assert ledger.delivered == pytest.approx(LARGER_QUEUE_BITS, rel=1.0e-9), (
        f"a {LARGER_QUEUE_BITS:.6g}-bit queue landed {ledger.delivered:.6g} bits in 60 s "
        f"at {RATE_BPS:.6g} bit/s, which needs 20 s and cannot need more"
    )
    assert ledger.active_rates == (RATE_BPS,), "the drain ran at a rate nobody declared"


def test_bytes_are_neither_made_nor_lost_between_queue_and_channel(tmp_path: Path) -> None:
    """What leaves storage is what landed plus what was given up on, over the horizon."""
    for label, tx_w in (("clean", None), ("mild", MILD_TX_W), ("hopeless", HOPELESS_TX_W)):
        ledger = _fly(_variant(tmp_path, f"books_{label}", bits=LARGER_QUEUE_BITS, tx_power_w=tx_w))
        assert ledger.removed == pytest.approx(
            ledger.delivered + ledger.dropped,
            abs=1.0e-6 * LARGER_QUEUE_BITS,
        ), (
            f"{label}: storage lost {ledger.removed:.6g} bits while the channel reports "
            f"{ledger.delivered:.6g} delivered plus {ledger.dropped:.6g} dropped"
        )


def test_a_path_that_cannot_carry_the_request_lands_nothing_and_gives_the_queue_up(
    tmp_path: Path,
) -> None:
    """With packet error rate 1 and a clear-it-to-make-room policy, nothing arrives.

    The queue is sized to the pass on purpose: at the declared rate the site's 47 s of
    visibility chews through about 1.18e7 bits, so a bigger queue would be bounded by the
    horizon rather than by the retry limit. That bound is the block at the end of this seat.
    """
    ledger = _fly(_variant(tmp_path, "hopeless", tx_power_w=HOPELESS_TX_W))
    assert ledger.per_max >= 0.999, (
        f"the weakest declared transmitter still reports a packet error rate of only "
        f"{ledger.per_max:.4g}, so this seat no longer prices a hopeless path"
    )
    assert ledger.delivered == 0.0, (
        f"a path with packet error rate {ledger.per_max:.4g} delivered {ledger.delivered:.6g} bits"
    )
    assert ledger.dropped == pytest.approx(QUEUE_BITS, rel=1.0e-9), (
        f"the whole queue should have been attempted and given up on, not {ledger.dropped:.6g}"
    )
    assert ledger.queue_left == 0.0, "the queue kept bytes the radio already stopped trying to send"

    # The horizon bounds attempts as well as deliveries: a queue the pass cannot chew
    # through is still aboard when the site sets, radio intact and bytes unspent.
    longer = _fly(
        _variant(tmp_path, "hopeless_long", bits=LARGER_QUEUE_BITS, tx_power_w=HOPELESS_TX_W)
    )
    assert longer.delivered == 0.0
    assert longer.dropped < LARGER_QUEUE_BITS, (
        f"the site spent {longer.dropped:.6g} bits of a {LARGER_QUEUE_BITS:.6g}-bit queue: "
        "the pass no longer bounds the attempts, so read the seat above"
    )
    assert longer.queue_left == pytest.approx(
        LARGER_QUEUE_BITS - longer.dropped, abs=1.0e-6 * LARGER_QUEUE_BITS
    ), "storage lost bytes the ledger did not account for while the site was up"


def test_the_dropped_field_counts_attempts_when_the_radio_keeps_failed_packets(
    tmp_path: Path,
) -> None:
    """The same field changes unit with ``remove_on``: bytes lost, or attempts spent.

    Under ``remove_on = "delivered"`` nothing leaves the vehicle and the queue is whole at the
    end, while the module reports MORE dropped bits than the queue ever held — it is counting
    attempts at the retry limit. A frame field that means bytes under one declaration and
    attempts under another cannot be published, because an operator has no way to know which
    one they are reading.
    """
    holds = _fly(
        _variant(
            tmp_path,
            "keeps",
            bits=QUEUE_BITS,
            tx_power_w=HOPELESS_TX_W,
            remove_on="delivered",
        )
    )
    assert holds.delivered == 0.0 and holds.queue_left == pytest.approx(QUEUE_BITS, rel=1.0e-9), (
        "nothing landed, so the declared policy must leave the queue intact"
    )
    assert holds.removed == 0.0, (
        f"the policy keeps failed packets, yet storage reports {holds.removed:.6g} bits gone"
    )
    assert holds.dropped > QUEUE_BITS, (
        f"the field reported {holds.dropped:.6g} dropped bits against a "
        f"{QUEUE_BITS:.6g}-bit queue nothing left: it has stopped meaning bytes"
    )


def test_no_byte_leaves_before_the_site_clears_its_door(tmp_path: Path) -> None:
    """The plant's traffic waits for the same horizon ``BSK_LINK/ContactState`` reports."""
    ledger = _fly(_variant(tmp_path, "door"))
    assert ledger.first_access_step > 0, (
        f"the site was in view from step {ledger.first_access_step}: the bench no longer "
        "opens its door mid-run, so this seat proves nothing"
    )
    assert ledger.elevation_at_first_access >= DOOR_ELEV_DEG, (
        f"access was granted at {ledger.elevation_at_first_access:+.2f} deg, under the "
        f"declared {DOOR_ELEV_DEG} deg door"
    )
    assert ledger.first_rate_step >= ledger.first_access_step, (
        f"the drain delivered from step {ledger.first_rate_step}, before the site cleared "
        f"its door at step {ledger.first_access_step}"
    )
    assert ledger.delivered == pytest.approx(QUEUE_BITS, rel=1.0e-9), (
        f"the site was up for {ledger.access_steps} steps and the channel landed only "
        f"{ledger.delivered:.6g} of {QUEUE_BITS:.6g} bits"
    )


def test_a_site_that_never_rises_receives_nothing_and_keeps_every_bit(tmp_path: Path) -> None:
    """The tie is still there and the queue is full: what is missing is the horizon."""
    ledger = _fly(_variant(tmp_path, "occulted", station_long=180.0))
    assert ledger.access_steps == 0, (
        f"the site was in view for {ledger.access_steps} steps: the variant no longer "
        "declares a station the craft cannot see"
    )
    assert ledger.elevation_max_deg < 0.0, (
        f"the best elevation all horizon was {ledger.elevation_max_deg:+.3f} deg: the site "
        "is above the horizon, so a delivery would not be the defect this seat excludes"
    )
    assert ledger.delivered == 0.0 and ledger.removed == 0.0, (
        f"the channel moved {ledger.removed:.6g} bits out of storage for a site whose "
        "access verdict was false on every step"
    )
    assert ledger.queue_left == pytest.approx(QUEUE_BITS, rel=1.0e-9), (
        "a site that never saw the craft left the vehicle lighter by "
        f"{QUEUE_BITS - ledger.queue_left:.6g} bits"
    )


@pytest.mark.skipif(not eds_link.available(), reason="run edslink/build.sh")
def test_the_contact_rf_tail_is_a_free_space_ratio_not_an_access_prediction(
    tmp_path: Path,
) -> None:
    """What the frame's ``CnrDb`` means, pinned so no consumer reads it as an access verdict.

    The tie's ``LinkBudget`` prices the slant range between two antennas and no occluder, and
    the contact row samples it: 51.40 dB with the craft overhead against 24.76 dB with the
    site behind the planet, which is the 26 dB difference in path length and nothing else.
    So one 80-byte frame can say a site is below its horizon and carry carrier for it, and
    the ICD has to say so out loud.
    """
    far = _variant(tmp_path, "tail", station_long=180.0)
    config = load_scenario(far)
    sc_cfg = next(sc for sc in config.spacecraft if sc.name == CRAFT)
    context, _report, _level, _access = _context(far)
    body = fz.ForgeBody(context, sc_cfg, control_period_s=float(config.simulation.dt.fsw))
    budget = context.link_budgets[(SITE, CRAFT)]
    context.sim.InitializeSimulation()
    ticks = 20
    overhead = _fly(_variant(tmp_path, "tail_overhead"))
    for _ in range(ticks):
        step_processes(context.sim)
    shipped = eds_link.decode_contact_state(body.contact_state_bytes(float(ticks), ticks))
    assert not shipped.visible, "the frame says the site is visible: nothing to pin here"
    assert shipped.best_elevation_deg < 0.0, "the frame reports a site above the horizon"
    assert shipped.cnr_db > 20.0, (
        f"the frame carries only {shipped.cnr_db:.3f} dB with "
        f"{shipped.best_elevation_deg:+.3f} deg of elevation: did the budget learn to occlude?"
    )
    assert shipped.cnr_db == pytest.approx(CNR_ANTIPODAL_DB, abs=0.1), (
        f"the behind-the-planet tie reports {shipped.cnr_db:.3f} dB, not the "
        f"{CNR_ANTIPODAL_DB} dB the ICD quotes"
    )
    assert overhead.cnr_max - shipped.cnr_db > 25.0, (
        "distance no longer costs the link anything: this tail is not a free-space ratio"
    )
    assert budget.ModelTag == f"{CRAFT}_{SITE}_linkBudget", (
        "the frame's tail no longer comes from the tie's own budget, so read the meaning again"
    )


def test_only_the_probe_hands_the_gate_a_job() -> None:
    """Every other bench scans with no event to check, so no shipped digest moves.

    The horizon gate is the only Basilisk event bskforge builds, and the plant now checks
    events on every scan. A scenario that declares no ``[[downlinks]]`` carries no event, so
    its scan is the arithmetic it always was — the committed trajectory digests stand.
    ``downlink_probe.toml`` is the one bench that declares traffic, and it is new ground: no
    digest was ever quoted from it.
    """
    declaring = [
        path.name
        for path in sorted(SCENARIO_DIR.glob("*.toml"))
        if "downlinks" in tomllib.loads(path.read_text(encoding="utf-8"))
    ]
    assert declaring == ["downlink_probe.toml"], (
        f"these benches declare finite traffic and so carry a gate: re-derive their "
        f"trajectory digests before quoting them again {declaring}"
    )
    context = fz.ScenarioRunner(load_scenario(fz.DEFAULT_SCENARIO)).build().context
    events = len(context.sim.activeEvents())
    assert events == 0, (
        f"the default plant carries {events} events, so the scan's added pass is no longer "
        "empty and every digest quoted from this yard needs a re-flight"
    )


def test_a_vehicle_that_never_speaks_of_bits_ships_no_ledger() -> None:
    """Absence, not zeros: no drain is built, so the registry feeds no ``DOWNLINKSTATE``.

    The fleet flies exactly this case - no operational vehicle declares a queue - so the
    wire it sends carries no ledger row and the digests quoted from those flights stand.
    """
    config = load_scenario(fz.DEFAULT_SCENARIO)
    (sc_cfg, *_) = config.spacecraft
    context = fz.ScenarioRunner(config).build().context
    body = fz.ForgeBody(context, sc_cfg, control_period_s=float(config.simulation.dt.fsw))
    assert not body.has_plant_downlink, (
        f"{sc_cfg.name} reports a drain the default scenario never declared"
    )
    observers = fz.plant_observers(body, lambda: (0.0, 0))
    assert "DOWNLINKSTATE" not in observers, (
        f"{sc_cfg.name} streams a queue ledger with nothing queued: the frame would report "
        "a book its vehicle does not keep"
    )
