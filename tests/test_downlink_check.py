"""``[[downlinks]]`` drains its queue only while the ground station has access.

bskforge holds ``bitRateRequest`` at zero while the station's access is false. The contact
frame's CNR comes from ``LinkBudget``, which ignores occlusion, and ``droppedDataRate`` counts
bytes under ``remove_on = "attempted"`` but retry attempts under ``"delivered"``.

Steps use ``bskforge.step_processes``: the access check is a Basilisk event, and
``TotalSim.SingleStepProcesses()`` does not run events.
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

CHECK_BENCH = fz.DEFAULT_SCENARIO.parent / "contact_window.toml"
SCENARIO_DIR = fz.DEFAULT_SCENARIO.parent

SPACECRAFT = "chief"
SITE = "bench_gate"

# The queue empties well inside the station pass over the 120 s run at dt 0.1.
QUEUE_BITS = 2.0e6
RATE_BPS = 1.0e6
LARGER_QUEUE_BITS = 2.0e7
DT = 0.1
STEPS = 1200

# Station minimum elevation, and link-budget CNR overhead and with the station behind Earth.
MIN_ELEV_DEG = 75.0
CNR_OVERHEAD_DB = 51.40
CNR_ANTIPODAL_DB = 24.757

# Transmit powers giving packet error rate 1 (no delivery) and a few lost packets.
HOPELESS_TX_W = 1.0e-5
MILD_TX_W = 1.0e-3


@dataclass(frozen=True)
class Log:
    """Downlink totals integrated over one run."""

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


def _replace_once(text: str, old: str, new: str) -> str:
    """``text`` with its single ``old`` replaced; fails if ``old`` is absent or repeated."""
    hits = text.count(old)
    assert hits == 1, f"expected one {old!r} in {CHECK_BENCH.name}, found {hits}"
    return text.replace(old, new)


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
    """Copy contact_window.toml with one ``[[downlinks]]`` entry and optional overrides."""
    text = CHECK_BENCH.read_text()
    if station_long is not None:
        text = _replace_once(text, "long = 5.18", f"long = {station_long}")
    if tx_power_w is not None:
        text = _replace_once(text, "tx_power = 100.0", f"tx_power = {tx_power_w}")
    text += (
        "\n[[downlinks]]\n"
        'name = "feed"\n'
        f'parent = "{SPACECRAFT}"\n'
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
    """Build a variant; return its context and the downlink, storage and access readers."""
    context = fz.ScenarioRunner(load_scenario(path)).build().context
    drain = context.modules_by_tag[f"{SPACECRAFT}_feed"]
    queue = context.modules_by_tag[f"{SPACECRAFT}_feed_queue"]
    return (
        context,
        drain.downlinkOutMsg.addSubscriber(),
        queue.storageUnitDataOutMsg.addSubscriber(),
        context.ground_access_msgs[(SITE, SPACECRAFT)].addSubscriber(),
    )


def _fly(path: Path, steps: int = STEPS) -> Log:
    """Fly a variant and integrate the downlink, storage and access messages."""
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
    return Log(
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
    log = _fly(_variant(tmp_path, "clean"))
    assert log.delivered == pytest.approx(QUEUE_BITS, rel=1.0e-9), (
        f"the path landed {log.delivered:.6g} bits of a {QUEUE_BITS:.6g}-bit queue"
    )
    assert log.dropped == 0.0, f"a 51 dB path gave up on {log.dropped:.6g} bits"
    assert log.queue_left == 0.0, "the queue reports bytes after the channel drained it"
    assert log.active_rates == (RATE_BPS,), (
        f"the channel was active at {log.active_rates}, not at the declared {RATE_BPS:.6g} bit/s"
    )


def test_the_queue_is_a_bound_measured_in_seconds_not_in_wishes(tmp_path: Path) -> None:
    """A larger queue drains at the declared rate."""
    log = _fly(_variant(tmp_path, "big", bits=LARGER_QUEUE_BITS), steps=int(60 / DT))
    assert log.delivered == pytest.approx(LARGER_QUEUE_BITS, rel=1.0e-9), (
        f"a {LARGER_QUEUE_BITS:.6g}-bit queue landed {log.delivered:.6g} bits in 60 s "
        f"at {RATE_BPS:.6g} bit/s, which needs 20 s and cannot need more"
    )
    assert log.active_rates == (RATE_BPS,), "the drain ran at a rate nobody declared"


def test_bytes_are_neither_made_nor_lost_between_queue_and_channel(tmp_path: Path) -> None:
    """Bits removed from storage equal bits delivered plus bits dropped."""
    for label, tx_w in (("clean", None), ("mild", MILD_TX_W), ("hopeless", HOPELESS_TX_W)):
        log = _fly(_variant(tmp_path, f"books_{label}", bits=LARGER_QUEUE_BITS, tx_power_w=tx_w))
        assert log.removed == pytest.approx(
            log.delivered + log.dropped,
            abs=1.0e-6 * LARGER_QUEUE_BITS,
        ), (
            f"{label}: storage lost {log.removed:.6g} bits while the channel reports "
            f"{log.delivered:.6g} delivered plus {log.dropped:.6g} dropped"
        )


def test_a_path_that_cannot_carry_the_request_lands_nothing_and_gives_the_queue_up(
    tmp_path: Path,
) -> None:
    """At packet error rate 1, nothing is delivered and the attempted queue is dropped.

    A queue larger than the pass can attempt keeps the remainder on board.
    """
    log = _fly(_variant(tmp_path, "hopeless", tx_power_w=HOPELESS_TX_W))
    assert log.per_max >= 0.999, (
        f"the weakest declared transmitter still reports a packet error rate of only "
        f"{log.per_max:.4g}, so this seat no longer prices a hopeless path"
    )
    assert log.delivered == 0.0, (
        f"a path with packet error rate {log.per_max:.4g} delivered {log.delivered:.6g} bits"
    )
    assert log.dropped == pytest.approx(QUEUE_BITS, rel=1.0e-9), (
        f"the whole queue should have been attempted and given up on, not {log.dropped:.6g}"
    )
    assert log.queue_left == 0.0, "the queue kept bytes the radio already stopped trying to send"

    # Attempts stop when the station sets, so the rest of a large queue stays on board.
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
    ), "storage lost bytes the log did not account for while the site was up"


def test_the_dropped_field_counts_attempts_when_the_radio_keeps_failed_packets(
    tmp_path: Path,
) -> None:
    """Under ``remove_on = "delivered"``, droppedDataRate counts attempts and exceeds the queue."""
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


def test_no_byte_leaves_before_the_site_clears_its_check(tmp_path: Path) -> None:
    """Delivery starts no earlier than the first step with station access."""
    log = _fly(_variant(tmp_path, "check"))
    assert log.first_access_step > 0, (
        f"the site was in view from step {log.first_access_step}: the bench no longer "
        "opens its contact window mid-run, so this seat proves nothing"
    )
    assert log.elevation_at_first_access >= MIN_ELEV_DEG, (
        f"access was granted at {log.elevation_at_first_access:+.2f} deg, under the "
        f"declared {MIN_ELEV_DEG} deg mask"
    )
    assert log.first_rate_step >= log.first_access_step, (
        f"the drain delivered from step {log.first_rate_step}, before the site cleared "
        f"its contact window at step {log.first_access_step}"
    )
    assert log.delivered == pytest.approx(QUEUE_BITS, rel=1.0e-9), (
        f"the site was up for {log.access_steps} steps and the channel landed only "
        f"{log.delivered:.6g} of {QUEUE_BITS:.6g} bits"
    )


def test_a_site_that_never_rises_receives_nothing_and_keeps_every_bit(tmp_path: Path) -> None:
    """A station that never has access receives nothing, and the queue stays full."""
    log = _fly(_variant(tmp_path, "occulted", station_long=180.0))
    assert log.access_steps == 0, (
        f"the site was in view for {log.access_steps} steps: the variant no longer "
        "declares a station the spacecraft cannot see"
    )
    assert log.elevation_max_deg < 0.0, (
        f"the best elevation all horizon was {log.elevation_max_deg:+.3f} deg: the site "
        "is above the horizon, so a delivery would not be the defect this seat excludes"
    )
    assert log.delivered == 0.0 and log.removed == 0.0, (
        f"the channel moved {log.removed:.6g} bits out of storage for a site whose "
        "access result was false on every step"
    )
    assert log.queue_left == pytest.approx(QUEUE_BITS, rel=1.0e-9), (
        "a site that never saw the spacecraft left the vehicle lighter by "
        f"{QUEUE_BITS - log.queue_left:.6g} bits"
    )


@pytest.mark.skipif(not eds_link.available(), reason="run edslink/build.sh")
def test_the_contact_rf_tail_is_a_free_space_ratio_not_an_access_prediction(
    tmp_path: Path,
) -> None:
    """CONTACTSTATE ``CnrDb`` is a free-space ratio, positive even with the station behind Earth."""
    far = _variant(tmp_path, "tail", station_long=180.0)
    config = load_scenario(far)
    sc_cfg = next(sc for sc in config.spacecraft if sc.name == SPACECRAFT)
    context, _report, _level, _access = _context(far)
    body = fz.ForgeBody(context, sc_cfg, control_period_s=float(config.simulation.dt.fsw))
    budget = context.link_budgets[(SITE, SPACECRAFT)]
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
    assert budget.ModelTag == f"{SPACECRAFT}_{SITE}_linkBudget", (
        "the frame's tail no longer comes from the tie's own budget, so read the meaning again"
    )


def test_only_the_probe_hands_the_check_a_job() -> None:
    """Only downlink_probe.toml declares ``[[downlinks]]``; other scenarios have no Basilisk events.

    Committed trajectory digests depend on that.
    """
    declaring = [
        path.name
        for path in sorted(SCENARIO_DIR.glob("*.toml"))
        if "downlinks" in tomllib.loads(path.read_text(encoding="utf-8"))
    ]
    assert declaring == ["downlink_probe.toml"], (
        f"these benches declare finite traffic and so carry a contact window: re-derive their "
        f"trajectory digests before quoting them again {declaring}"
    )
    context = fz.ScenarioRunner(load_scenario(fz.DEFAULT_SCENARIO)).build().context
    events = len(context.sim.activeEvents())
    assert events == 0, (
        f"the default sim carries {events} events, so the scan's added pass is no longer "
        "empty and every digest quoted from this checkout needs a re-flight"
    )


def test_a_vehicle_that_never_speaks_of_bits_ships_no_log() -> None:
    """A vehicle with no ``[[downlinks]]`` publishes no ``DOWNLINKSTATE`` frame."""
    config = load_scenario(fz.DEFAULT_SCENARIO)
    (sc_cfg, *_) = config.spacecraft
    context = fz.ScenarioRunner(config).build().context
    body = fz.ForgeBody(context, sc_cfg, control_period_s=float(config.simulation.dt.fsw))
    assert not body.has_sim_downlink, (
        f"{sc_cfg.name} reports a drain the default scenario never declared"
    )
    observers = fz.sim_observers(body, lambda: (0.0, 0))
    assert "DOWNLINKSTATE" not in observers, (
        f"{sc_cfg.name} streams a queue log with nothing queued: the frame would report "
        "a book its vehicle does not keep"
    )
