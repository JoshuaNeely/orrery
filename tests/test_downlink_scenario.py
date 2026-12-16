"""``sim/scenarios/downlink_probe.toml`` exercises ``BSK_LINK/DownlinkState``.

One spacecraft with no actuators, one ground station with a 75 deg minimum elevation, and
one queue that drains entirely during the single pass.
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

SITE = "site"
DRAIN = "hold"

# Values declared in downlink_probe.toml.
QUEUE_BITS = 2.0e6
RATE_BPS = 1.0e6
MIN_ELEV_DEG = 75.0
# Expected pass geometry for the declared orbit and station.
MIN_CONTACT_S = 40.0
MAX_CONTACT_S = 55.0
MIN_PEAK_ELEV_DEG = 85.0
# The access check is a dynamics-rate event, so the rate request may lag access by one step.
MAX_LINK_STATE_LAG_S = 0.1

# Wall-clock and duration limits for a scenario test.
WALL_BUDGET_S = 60.0
MAX_DURATION_S = 240.0


@dataclass(frozen=True)
class Flight:
    """Per-step access, downlink module output, and decoded DOWNLINKSTATE frames."""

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
        """Index of the first step with station access."""
        return self.visible.index(True)

    @property
    def last_up(self) -> int:
        """Index of the last step with station access."""
        return len(self.visible) - 1 - self.visible[::-1].index(True)


def _fly(path: Path = SHIPPED) -> Flight:
    """Fly the scenario, recording access, downlink output and DOWNLINKSTATE each step."""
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
    """One flight shared by the module's tests."""
    return _fly()


def test_the_pass_this_file_declares_fits_inside_its_horizon(flight: Flight) -> None:
    """The run covers one full pass: no access, access, then no access."""
    assert not flight.visible[0], (
        "the site is in view at t=0: the elevation mask no longer hides the vehicle, so this bench "
        "cannot show a queue waiting on a horizon"
    )
    assert not flight.visible[-1], (
        "the site is still up when the flight ends: the horizon never closed, so a log "
        "that stops moving proves nothing about loss of signal"
    )
    peak = max(flight.elevation_deg)
    assert peak >= MIN_PEAK_ELEV_DEG, (
        f"the best elevation all flight was {peak:.2f} deg, under the {MIN_ELEV_DEG} deg "
        "mask: the pass no longer opens, it merely knocks"
    )
    contact = sum(1 for seen in flight.visible if seen) * flight.dt_s
    assert MIN_CONTACT_S <= contact <= MAX_CONTACT_S, (
        f"the site was up for {contact:.1f} s, outside the {MIN_CONTACT_S}-{MAX_CONTACT_S} s "
        "this geometry declares: the seats below assume a pass the queue fits into with "
        "room to spare"
    )


def test_the_drain_asks_for_nothing_while_the_site_is_dark(flight: Flight) -> None:
    """Before access the rate request is zero and the queue is untouched."""
    dark = range(flight.first_up)
    assert all(flight.ask_bps[i] == 0.0 for i in dark), (
        f"the drain asked for {max(flight.ask_bps[i] for i in dark):.6g} bit/s while the "
        f"site was below its {MIN_ELEV_DEG} deg mask"
    )
    assert all(flight.delivered_rate_bps[i] == 0.0 for i in dark), (
        f"{max(flight.delivered_rate_bps[i] for i in dark):.6g} bit/s landed at a site whose "
        "result was false on every one of those steps"
    )
    assert all(flight.queued_bits[i] == pytest.approx(QUEUE_BITS, rel=1.0e-12) for i in dark), (
        "bytes left the queue before the site could see the spacecraft"
    )
    opened = next(
        (i for i in range(flight.first_up, len(flight.times)) if flight.ask_bps[i] > 0.0),
        None,
    )
    assert opened is not None, "the site came up and the drain never asked for anything"
    lag = flight.times[opened] - flight.times[flight.first_up]
    assert 0.0 <= lag <= MAX_LINK_STATE_LAG_S, (
        f"the ask opened {lag:.3f} s after the result - more than one dynamics step, so the "
        "contact no longer rides the scan the result arrives on"
    )


def test_the_book_closes_while_the_site_is_still_up(flight: Flight) -> None:
    """The whole queue is delivered before loss of signal."""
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


def test_the_log_obeys_the_policy_the_frame_names(flight: Flight) -> None:
    """Under ``DELIVERED ONLY``, cumulative removed bits equal cumulative delivered bits."""
    for index, frame in enumerate(flight.frames):
        assert frame.removal_policy == 1, (
            f"the frame at {flight.times[index]:.1f} s names policy {frame.removal_policy}, "
            "not DELIVERED ONLY: these seats read the counter pair under that rule"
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
    """Every DOWNLINKSTATE field equals the module's output at the same step."""
    for index, frame in enumerate(flight.frames):
        assert frame.downlink_id == 1, (
            f"step {index} reports drain {frame.downlink_id}: the file declares one, so any "
            "other id means these frames are not this vehicle's"
        )
        assert frame.sim_time_s == pytest.approx(flight.times[index], abs=1.0e-9)
        assert frame.frame == index + 1, (
            f"the frame at {flight.times[index]:.1f} s carries frame counter {frame.frame}, "
            "not the step it was packed on: a log row that cannot be placed in time cannot "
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
    """downlink_probe runs within the scenario duration and wall-clock limits."""
    config = load_scenario(SHIPPED)
    assert float(config.simulation.duration) <= MAX_DURATION_S
    started = time.monotonic()
    _fly()
    spent = time.monotonic() - started
    assert spent <= WALL_BUDGET_S, (
        f"flying downlink_probe cost {spent:.1f} s of wall, over the {WALL_BUDGET_S:.0f} s "
        "the stack budgets a scenario bench"
    )
