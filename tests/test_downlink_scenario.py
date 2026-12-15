"""``sim/scenarios/downlink_probe.toml``: a queue that waits for its horizon and closes.

The scenario exists so the ``BSK_LINK/DownlinkState`` row has a world to be landed by — the
yard's rule that a row is not shipped until something flies it. What it flies is the
narrowest case that still makes the row's claim: one craft, held, no actuators, one station
behind a 75 deg door, one declared queue. Nothing moves the vehicle but its orbit, so the
ledger's shape is attributable to the geometry and the clock alone.

The numbers below are measured on the shipped file: dark to 49.9 s, 47.1 s of contact, peak
elevation 89.27 deg, the site last up at 96.9 s, and the declared 2e6 bits — 2.1 s of drain at
the declared rate — all landed while the site is still up. Seats follow that order: the window
the file declares, the drain asking for nothing before it, the book closing inside it, and
the frame carrying exactly what the module reports at the same step.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from pathlib import Path

import pytest
from bskforge import load_scenario, step_processes

from sim import eds_link
from sim import forge_scenario as fz

SHIPPED = fz.DEFAULT_SCENARIO.parent / "downlink_probe.toml"

SITE = "gate"
DRAIN = "hold"

# The declaration, restated as the arithmetic the seats hold the world to.
QUEUE_BITS = 2.0e6
RATE_BPS = 1.0e6
DOOR_ELEV_DEG = 75.0
# The window this file's site and orbit produce at the declared epoch.
MIN_CONTACT_S = 40.0
MAX_CONTACT_S = 55.0
MIN_PEAK_ELEV_DEG = 85.0
# The gate is an event on the dynamics rate: one step between the site's verdict and the
# drain's ask is the most the plant can be blamed for.
MAX_GATE_LAG_S = 0.1

# The yard's speed rule for a scenario: flying it is a fraction of a second of wall.
WALL_BUDGET_S = 60.0
MAX_DURATION_S = 240.0


@dataclass(frozen=True)
class Flight:
    """One flight of the shipped probe: the site's verdict, the drain's book, the wire."""

    dt_s: float
    times: list[float]
    visible: list[bool]
    elevation_deg: list[float]
    ask_bps: list[float]
    delivered_rate_bps: list[float]
    queued_bits: list[float]
    delivered_bits: list[float]
    removed_bits: list[float]
    frames: list[eds_link.DownlinkState]

    @property
    def first_up(self) -> int:
        """The step whose verdict first says the site can see the craft."""
        return self.visible.index(True)

    @property
    def last_up(self) -> int:
        """The last such step, so ``LOS`` is the step after it."""
        return len(self.visible) - 1 - self.visible[::-1].index(True)


def _fly(path: Path = SHIPPED) -> Flight:
    """Fly the shipped world step for step, keeping the verdict, the module and the frames.

    The frames come from the row's provider, which is what ``plant_observers`` puts on the
    wire for ``DOWNLINKSTATE`` (``tests/test_stream_table.py`` pins that mapping and the
    refusal doors around it). Every field of the frame is then compared against the module's
    own report at the same step, so a landing that lost, duplicated or re-ordered frames
    cannot pass by being right on average.
    """
    config = load_scenario(path)
    (sc_cfg,) = config.spacecraft
    built = fz.ScenarioRunner(config).build()
    ctx = built.context
    body = fz.ForgeBody(ctx, sc_cfg, control_period_s=float(config.simulation.dt.fsw))
    drain = ctx.modules_by_tag[f"{sc_cfg.name}_{DRAIN}"]
    report = drain.downlinkOutMsg.addSubscriber()
    access = ctx.ground_access_msgs[(SITE, sc_cfg.name)].addSubscriber()
    ctx.sim.InitializeSimulation()
    times: list[float] = []
    visible: list[bool] = []
    elevation_deg: list[float] = []
    ask_bps: list[float] = []
    delivered_rate_bps: list[float] = []
    queued_bits: list[float] = []
    delivered_bits: list[float] = []
    removed_bits: list[float] = []
    frames: list[eds_link.DownlinkState] = []
    steps = int(float(config.simulation.duration) / float(config.simulation.dt.dynamics))
    for step in range(1, steps + 1):
        step_processes(ctx.sim)
        msg = report()
        sim_time_s = ctx.sim.TotalSim.CurrentNanos * 1e-9
        times.append(sim_time_s)
        visible.append(bool(access().hasAccess))
        elevation_deg.append(math.degrees(float(access().elevation)))
        ask_bps.append(float(drain.getBitRateRequest()))
        delivered_rate_bps.append(float(msg.deliveredDataRate))
        queued_bits.append(float(msg.availableDataBits))
        delivered_bits.append(float(msg.cumulativeDeliveredBits))
        removed_bits.append(float(msg.cumulativeRemovedBits))
        (payload,) = body.downlink_state_bytes(sim_time_s, step)
        frames.append(eds_link.decode_downlink_state(payload))
    return Flight(
        dt_s=float(config.simulation.dt.dynamics),
        times=times,
        visible=visible,
        elevation_deg=elevation_deg,
        ask_bps=ask_bps,
        delivered_rate_bps=delivered_rate_bps,
        queued_bits=queued_bits,
        delivered_bits=delivered_bits,
        removed_bits=removed_bits,
        frames=frames,
    )


@pytest.fixture(scope="module")
def flight() -> Flight:
    """One flight, shared: every seat reads the same steps of the same world."""
    return _fly()


def test_the_pass_this_file_declares_fits_inside_its_horizon(flight: Flight) -> None:
    """The bench is a real pass: dark, up, dark again, all inside the declared duration."""
    assert not flight.visible[0], (
        "the site is in view at t=0: the door no longer hides the craft, so this bench "
        "cannot show a queue waiting on a horizon"
    )
    assert not flight.visible[-1], (
        "the site is still up when the flight ends: the horizon never closed, so a ledger "
        "that stops moving proves nothing about loss of signal"
    )
    peak = max(flight.elevation_deg)
    assert peak >= MIN_PEAK_ELEV_DEG, (
        f"the best elevation all flight was {peak:.2f} deg, under the {DOOR_ELEV_DEG} deg "
        "door: the pass no longer opens, it merely knocks"
    )
    contact = sum(1 for seen in flight.visible if seen) * flight.dt_s
    assert MIN_CONTACT_S <= contact <= MAX_CONTACT_S, (
        f"the site was up for {contact:.1f} s, outside the {MIN_CONTACT_S}-{MAX_CONTACT_S} s "
        "this geometry declares: the seats below assume a pass the queue fits into with "
        "room to spare"
    )


def test_the_drain_asks_for_nothing_while_the_site_is_dark(flight: Flight) -> None:
    """The horizon gate's own output: zero ask, nothing landed, the queue whole."""
    dark = range(flight.first_up)
    assert all(flight.ask_bps[i] == 0.0 for i in dark), (
        f"the drain asked for {max(flight.ask_bps[i] for i in dark):.6g} bit/s while the "
        f"site was below its {DOOR_ELEV_DEG} deg door"
    )
    assert all(flight.delivered_rate_bps[i] == 0.0 for i in dark), (
        f"{max(flight.delivered_rate_bps[i] for i in dark):.6g} bit/s landed at a site whose "
        "verdict was false on every one of those steps"
    )
    assert all(flight.queued_bits[i] == pytest.approx(QUEUE_BITS, rel=1.0e-12) for i in dark), (
        "bytes left the queue before the site could see the craft"
    )
    opened = next(
        (i for i in range(flight.first_up, len(flight.times)) if flight.ask_bps[i] > 0.0),
        None,
    )
    assert opened is not None, "the site came up and the drain never asked for anything"
    lag = flight.times[opened] - flight.times[flight.first_up]
    assert 0.0 <= lag <= MAX_GATE_LAG_S, (
        f"the ask opened {lag:.3f} s after the verdict - more than one dynamics step, so the "
        "gate no longer rides the scan the verdict arrives on"
    )


def test_the_book_closes_while_the_site_is_still_up(flight: Flight) -> None:
    """The declared volume lands, and lands before LOS: a finished transfer, not a cut one."""
    assert flight.delivered_bits[-1] == pytest.approx(QUEUE_BITS, rel=1.0e-9), (
        f"the pass landed {flight.delivered_bits[-1]:.6g} of a {QUEUE_BITS:.6g}-bit queue"
    )
    empty = next((i for i, queued in enumerate(flight.queued_bits) if queued <= 1.0e-6), None)
    assert empty is not None, (
        f"the flight ended with {flight.queued_bits[-1]:.6g} bits still queued"
    )
    assert flight.visible[empty] and empty <= flight.last_up, (
        f"the queue emptied at t={flight.times[empty]:.1f} s, outside the site's pass "
        f"(LOS t={flight.times[flight.last_up]:.1f} s), so the horizon did not rule it"
    )


def test_the_ledger_obeys_the_policy_the_frame_names(flight: Flight) -> None:
    """Under ``DELIVERED ONLY`` the two counters are one number, on every step."""
    for index, frame in enumerate(flight.frames):
        assert frame.removal_policy == 1, (
            f"the frame at {flight.times[index]:.1f} s names policy {frame.removal_policy}, "
            "not DELIVERED ONLY: these seats read the counter pair under that law"
        )
        assert frame.cumulative_removed_bits == pytest.approx(
            frame.cumulative_delivered_bits, rel=1.0e-12, abs=1.0e-9
        ), (
            f"at {flight.times[index]:.1f} s storage lost {frame.cumulative_removed_bits:.6g} "
            f"bits while {frame.cumulative_delivered_bits:.6g} landed, under a policy that "
            "clears a packet only once it lands"
        )


def test_one_active_rate_and_nothing_between(flight: Flight) -> None:
    """The channel runs at the declared rate or not at all."""
    active = {round(rate, 6) for rate in flight.delivered_rate_bps if rate > 0.0}
    assert active == {RATE_BPS}, (
        f"the channel was active at {sorted(active)}, not at the declared {RATE_BPS:.6g} bit/s"
    )


def test_the_frame_is_the_drains_own_book(flight: Flight) -> None:
    """Every field the wire carries equals the module's report at the same step."""
    for index, frame in enumerate(flight.frames):
        assert frame.downlink_id == 1, (
            f"step {index} reports drain {frame.downlink_id}: the file declares one, so any "
            "other id means these frames are not this vehicle's"
        )
        assert frame.sim_time_s == pytest.approx(flight.times[index], abs=1.0e-9)
        assert frame.frame == index + 1, (
            f"the frame at {flight.times[index]:.1f} s carries frame counter {frame.frame}, "
            "not the step it was packed on: a ledger row that cannot be placed in time cannot "
            "be lined up with the contact row that explains it"
        )
        assert frame.bit_rate_request_bps == pytest.approx(flight.ask_bps[index], rel=1.0e-12)
        assert frame.delivered_data_rate_bps == pytest.approx(
            flight.delivered_rate_bps[index], rel=1.0e-12
        )
        assert frame.queued_bits == pytest.approx(flight.queued_bits[index], rel=1.0e-12)
        assert frame.cumulative_delivered_bits == pytest.approx(
            flight.delivered_bits[index], rel=1.0e-12
        )
        assert frame.cumulative_removed_bits == pytest.approx(
            flight.removed_bits[index], rel=1.0e-12
        )
        assert frame.link_active == int(flight.ask_bps[index] > 0.0), (
            f"at {flight.times[index]:.1f} s the frame reads link_active="
            f"{frame.link_active} beside an ask of {flight.ask_bps[index]:.6g} bit/s: the "
            "module's own link state tracks what the drain is asking for, not whether a "
            "packet happened to land on this step (packets are discrete)"
        )


def test_flying_the_probe_is_cheap() -> None:
    """The yard's rule for a scenario: a small world, flown in a fraction of its seconds."""
    config = load_scenario(SHIPPED)
    assert float(config.simulation.duration) <= MAX_DURATION_S
    started = time.monotonic()
    _fly()
    spent = time.monotonic() - started
    assert spent <= WALL_BUDGET_S, (
        f"flying downlink_probe cost {spent:.1f} s of wall, over the {WALL_BUDGET_S:.0f} s "
        "the yard budgets a scenario bench"
    )
