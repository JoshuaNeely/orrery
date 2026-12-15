"""``[[downlinks]]`` delivers bytes the horizon says cannot arrive, so no frame ships them.

A downlink is finite traffic on a station tie — queued volume, requested rate, packet size,
retry limit, losses drawn from a seed — and ``downlinkHandling`` reports the packet error
rate, the attempted / removed / delivered / dropped rates and the bits still queued on every
step. The arithmetic is sound, and the seats below hold it. The path is not: the tie is a
``LinkBudget`` between two antennas with no occluder in it, while the site's
``min_elevation`` is applied only by the ``GroundLocation`` that makes the access verdict.

With the door bench's site moved 172 deg of longitude away — best elevation -3.20 deg,
access false on all 1200 steps of the horizon — the budget still reports 24.757 dB of
carrier, and a declared downlink delivers 2,000,000 of 2,000,000 bits at exactly the
requested 1,000,000 bit/s. A ``BSK_LINK/DownlinkState`` row would tell an operator that a
site received a queue it could never hear, one frame after ``BSK_LINK/ContactState`` said
the site was below the horizon, so that frame is not landed. Two asks go upstream instead:
gate the budget or the drain on the ``GroundLocation`` access bskforge already builds for
exactly this purpose, and say which unit ``droppedDataRate`` carries. Neither is fixed in
the yard's own wrapper, because an occluder invented in ``sim/`` would make the wire
disagree with the plant in precisely the direction that hides the defect.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import pytest
from bskforge import load_scenario

from sim import eds_link
from sim import forge_scenario as fz

DOOR_BENCH = fz.DEFAULT_SCENARIO.parent / "contact_door.toml"

CRAFT = "chief"
SITE = "bench_gate"

# The declared ask and the declared queue, and the horizon the bench already flies: 120 s
# of world at dt 0.1. The queue is sized to empty well inside the horizon so a finite
# volume is visible rather than implied.
QUEUE_BITS = 2.0e6
RATE_BPS = 1.0e6
LARGER_QUEUE_BITS = 2.0e7
DT = 0.1
STEPS = 1200

# Measured: the tie's carrier as the site recedes from overhead. The budget prices the
# slant range (51.4 dB overhead, 24.76 dB with the site on the far side of the planet) and
# nothing else, so the noise floor for a below-horizon link is 20 dB, not zero.
CNR_OVERHEAD_DB = 51.4
CNR_ANTIPODAL_DB = 24.757

# A transmitter at this power cannot close the link at all: packet error rate reaches 1,
# nothing lands, and the retry limit decides what happens to the bytes.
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


def _fly(path: Path, steps: int = STEPS) -> Ledger:
    """Fly a variant, keeping the drain's report, the queue, and the site's own verdict."""
    config = load_scenario(path)
    context = fz.ScenarioRunner(config).build().context
    drain = context.modules_by_tag[f"{CRAFT}_feed"]
    queue = context.modules_by_tag[f"{CRAFT}_feed_queue"]
    report = drain.downlinkOutMsg.addSubscriber()
    level = queue.storageUnitDataOutMsg.addSubscriber()
    access = context.ground_access_msgs[(SITE, CRAFT)].addSubscriber()
    context.sim.InitializeSimulation()
    delivered = dropped = removed = 0.0
    per_max = cnr_max = 0.0
    access_steps = 0
    elevation_max_deg = -90.0
    rates: set[float] = set()
    for _ in range(steps):
        context.sim.TotalSim.SingleStepProcesses()
        msg = report()
        site = access()
        delivered += msg.deliveredDataRate * DT
        dropped += msg.droppedDataRate * DT
        removed += msg.storageRemovalRate * DT
        per_max = max(per_max, msg.per)
        cnr_max = max(cnr_max, msg.cnr_dB)
        access_steps += 1 if site.hasAccess else 0
        elevation_max_deg = max(elevation_max_deg, math.degrees(float(site.elevation)))
        if msg.deliveredDataRate > 0.0:
            rates.add(round(msg.deliveredDataRate, 6))
    return Ledger(
        delivered=delivered,
        dropped=dropped,
        removed=removed,
        queue_left=float(level().storageLevel),
        per_max=per_max,
        cnr_max=cnr_max,
        access_steps=access_steps,
        elevation_max_deg=elevation_max_deg,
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
            ledger.delivered + ledger.dropped, abs=1.0e-6 * LARGER_QUEUE_BITS
        ), (
            f"{label}: storage lost {ledger.removed:.6g} bits while the channel reports "
            f"{ledger.delivered:.6g} delivered plus {ledger.dropped:.6g} dropped"
        )


def test_a_path_that_cannot_carry_the_request_lands_nothing_and_gives_the_queue_up(
    tmp_path: Path,
) -> None:
    """With packet error rate 1 and a clear-it-to-make-room policy, nothing arrives."""
    ledger = _fly(_variant(tmp_path, "hopeless", bits=LARGER_QUEUE_BITS, tx_power_w=HOPELESS_TX_W))
    assert ledger.per_max >= 0.999, (
        f"the weakest declared transmitter still reports a packet error rate of only "
        f"{ledger.per_max:.4g}, so this seat no longer prices a hopeless path"
    )
    assert ledger.delivered == 0.0, (
        f"a path with packet error rate {ledger.per_max:.4g} delivered {ledger.delivered:.6g} bits"
    )
    assert ledger.dropped == pytest.approx(LARGER_QUEUE_BITS, rel=1.0e-9), (
        f"the whole queue should have been attempted and given up on, not {ledger.dropped:.6g}"
    )
    assert ledger.queue_left == 0.0, "the queue kept bytes the radio already stopped trying to send"


def test_the_dropped_field_counts_attempts_when_the_radio_keeps_failed_packets(
    tmp_path: Path,
) -> None:
    """The same field changes unit with ``remove_on``: bytes lost, or attempts spent.

    Under ``remove_on = "delivered"`` nothing leaves the vehicle and the queue is whole at
    the end, while the module reports MORE dropped bits than the queue ever held - it is
    counting attempts at the retry limit. A frame field that means bytes under one
    declaration and attempts under another cannot be published, because an operator has no
    way to know which one they are reading.
    """
    holds = _fly(
        _variant(
            tmp_path,
            "keeps",
            bits=LARGER_QUEUE_BITS,
            tx_power_w=HOPELESS_TX_W,
            remove_on="delivered",
        )
    )
    assert holds.delivered == 0.0 and holds.queue_left == pytest.approx(
        LARGER_QUEUE_BITS, rel=1.0e-9
    ), "nothing landed, so the declared policy must leave the queue intact"
    assert holds.dropped > LARGER_QUEUE_BITS, (
        f"the field reported {holds.dropped:.6g} dropped bits against a "
        f"{LARGER_QUEUE_BITS:.6g}-bit queue that lost nothing: it has stopped meaning bytes"
    )


@pytest.mark.skipif(not eds_link.available(), reason="run edslink/build.sh")
def test_nothing_in_the_budget_knows_the_planet_is_in_the_way(tmp_path: Path) -> None:
    """A site that never rises still receives the whole queue, at full rate, loudly.

    This is the seat that keeps the row un-adopted and the reason it is written to be
    deleted the day the tie is gated on the access message bskforge already builds: it pins
    a contradiction rather than a behaviour, and a fix upstream should break it loudly.
    """
    far = _variant(tmp_path, "occulted", station_long=180.0)
    ledger = _fly(far)
    assert ledger.access_steps == 0, (
        f"the site was in view for {ledger.access_steps} steps: the variant no longer "
        "declares a station the craft cannot see"
    )
    assert ledger.elevation_max_deg < 0.0, (
        f"the best elevation all horizon was {ledger.elevation_max_deg:+.3f} deg: the site "
        "is above the horizon, so a strong carrier would be honest"
    )
    assert ledger.cnr_max > 20.0, (
        f"the budget reports only {ledger.cnr_max:.3f} dB for a site at "
        f"{ledger.elevation_max_deg:+.3f} deg: has something started to occlude it?"
    )
    assert ledger.delivered == pytest.approx(QUEUE_BITS, rel=1.0e-9), (
        f"the channel delivered {ledger.delivered:.6g} bits to a site whose access verdict "
        "was false on every step"
    )

    # The same blindness is already on the operator's face: the contact row samples this
    # budget, so its frame pairs the dark verdict with the carrier it just measured.
    config = load_scenario(far)
    sc_cfg = next(sc for sc in config.spacecraft if sc.name == CRAFT)
    context = fz.ScenarioRunner(config).build().context
    body = fz.ForgeBody(context, sc_cfg, control_period_s=float(config.simulation.dt.fsw))
    context.sim.InitializeSimulation()
    ticks = 20
    for _ in range(ticks):
        context.sim.TotalSim.SingleStepProcesses()
    shipped = eds_link.decode_contact_state(body.contact_state_bytes(float(ticks), ticks))
    assert not shipped.visible, "the frame's own verdict says the site is visible: no contradiction"
    assert shipped.best_elevation_deg < 0.0, "the frame reports a site above the horizon"
    assert shipped.cnr_db > 20.0, (
        f"the frame carries {shipped.cnr_db:.3f} dB of carrier with "
        f"{shipped.best_elevation_deg:+.3f} deg of elevation: read the seat above"
    )


def test_the_budget_does_respond_to_distance_so_the_blindness_is_specific(tmp_path: Path) -> None:
    """Overhead 51.4 dB, antipodal 24.8 dB: the model is not dead, it is horizon-blind.

    Without this seat the finding above could be read as "the budget returns a constant",
    which would be a different defect with a different cure.
    """
    overhead = _fly(_variant(tmp_path, "overhead", station_long=2.5))
    antipodal = _fly(_variant(tmp_path, "antipodal", station_long=180.0))
    assert overhead.cnr_max == pytest.approx(CNR_OVERHEAD_DB, abs=0.1), (
        f"the site overhead reports {overhead.cnr_max:.3f} dB, not the {CNR_OVERHEAD_DB} dB "
        "these seats quote"
    )
    assert antipodal.cnr_max == pytest.approx(CNR_ANTIPODAL_DB, abs=0.1), (
        f"the same tie with the site behind the planet reports {antipodal.cnr_max:.3f} dB, "
        f"not the {CNR_ANTIPODAL_DB} dB these seats quote"
    )
    assert overhead.cnr_max - antipodal.cnr_max > 25.0, (
        "distance no longer costs the link anything: this is not horizon blindness now"
    )
