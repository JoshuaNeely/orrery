"""The access result and the transponder row from the simulation side, without flight software.

A vehicle referencing ground stations gets one truth access row and one transponder row per
tick from groundLocation's AccessMsgs: visible is the OR over stations, geometry and RF come
from the best station. A vehicle referencing none publishes neither. Geometry: equatorial
600 km circular orbit.
"""

from __future__ import annotations

import math
from typing import Any

import pytest
from bskforge.loader import validate_scenario

from codegen.eds_sources import CFS
from sim import forge_scenario as fz
from sim.eds_link import available, decode_contact_state, decode_transponder_state
from sim.forge_scenario.frames import TRANSPONDER_CNR_SIGMA_DB
from sim.link_emulator import pack_link_state
from sim.parts import equipment_bit

pytestmark = [
    pytest.mark.skipif(not CFS.is_dir(), reason="cFS is not fetched: run scripts/fetch_cfs.sh"),
    pytest.mark.skipif(not available(), reason="run edslink/build.sh to build the EDS database"),
]

MUE = 3.986004418e14  # [m^3/s^2] Earth gravitational parameter
RE = 6378137.0  # [m] Earth equatorial radius (sphere in these tests)
ALT = 600.0e3  # [m] test orbit altitude
R_ORB = RE + ALT  # [m] orbit radius
V_CIRC = math.sqrt(MUE / R_ORB)  # [m/s] circular speed at ALT


def vehicle(
    name: str,
    longitude_deg: float,
    stations: list[str],
    tie: dict | list[dict] | None = None,
) -> dict:
    """A hub-only vehicle on an equatorial circular orbit over ``longitude_deg``.

    ``tie`` is an optional ``[[spacecraft.link]]`` entry (or list of them).
    """
    lam = math.radians(longitude_deg)
    doc: dict = {
        "name": name,
        "ground_stations": stations,
        "orbit": {
            "type": "rv",
            "rv": {
                "position": [R_ORB * math.cos(lam), R_ORB * math.sin(lam), 0.0],
                "velocity": [-V_CIRC * math.sin(lam), V_CIRC * math.cos(lam), 0.0],
            },
        },
    }
    if tie is not None:
        doc["link"] = tie if isinstance(tie, list) else [tie]
    return doc


def station(
    name: str,
    longitude_deg: float,
    min_elevation: float = 5.0,
    *,
    radio: bool = False,
    antenna: dict | None = None,
) -> dict:
    """An equatorial ground station at ``longitude_deg``, with an antenna if requested."""
    row = {
        "name": name,
        "lat": 0.0,
        "long": longitude_deg,
        "elevation": 0.0,
        "min_elevation": min_elevation,
    }
    if radio or antenna is not None:
        row["antenna"] = antenna or {"directivity_db": 40.0, "tx_power": 20.0}
    return row


DEAF = {"directivity_db": 9.1, "tx_power": 20.0, "noise_temperature_K": 30000.0}


def doc(vehicles: list[dict], stations: list[dict] | None = None) -> Any:  # noqa: ANN401
    """A validated minimal fleet document with an optional station registry."""
    data: dict = {
        "simulation": {"name": "contact-world", "duration": 120.0},
        "spacecraft": vehicles,
    }
    if stations:
        data["ground_station"] = stations
    return validate_scenario(data)


def fly_first_vehicle(config: Any) -> tuple[fz.ForgeBody, Any]:  # noqa: ANN401
    """Build the first vehicle without the loop, step one second, and return body and context."""
    (sc_cfg, *_) = config.spacecraft
    built = fz.ScenarioRunner(config).build()
    ctx = built.context
    body = fz.ForgeBody(ctx, sc_cfg, control_period_s=float(config.simulation.dt.fsw))
    ctx.sim.InitializeSimulation()
    for _ in range(int(1.0 / float(config.simulation.dt.dynamics))):
        ctx.sim.TotalSim.SingleStepProcesses()
    return body, ctx


def result_msgs(ctx: Any, vehicle_name: str) -> list[Any]:  # noqa: ANN401
    """Return the AccessMsgs for one vehicle across its stations."""
    return [msg for (_, veh), msg in ctx.ground_access_msgs.items() if veh == vehicle_name]


class TestAbsenceRule:
    """A vehicle with no ground station publishes no contact frame."""

    def test_no_reference_no_frame_no_claim(self) -> None:
        """No access messages, no TRANSPONDER observer, and no equipment bit."""
        body, ctx = fly_first_vehicle(doc([vehicle("sc1", 0.0, [])]))
        assert result_msgs(ctx, "sc1") == []
        assert body.has_sim_contact is False
        observers = fz.sim_observers(body, lambda: (0.0, 0))
        assert "TRANSPONDER" not in observers
        assert body.declared_equipment() & equipment_bit("transponder") == 0


class TestResult:
    """One station, one vehicle."""

    def test_overhead_station_reads_near_nadir(self) -> None:
        """Directly overhead: visible, elevation near 90 deg, range near altitude."""
        body, _ = fly_first_vehicle(doc([vehicle("sc1", 0.0, ["site"])], [station("site", 0.0)]))
        assert body.has_sim_contact is True
        assert body.declared_equipment() & equipment_bit("transponder") != 0
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 1
        assert frame.best_elevation_deg > 80.0
        assert ALT / 1000.0 * 0.95 < frame.slant_range_km < ALT / 1000.0 * 1.35

    def test_antipodal_stays_dark_and_never_blanks(self) -> None:
        """On the far side: visible 0 with a negative elevation and a real range."""
        body, _ = fly_first_vehicle(doc([vehicle("sc1", 180.0, ["site"])], [station("site", 0.0)]))
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 0
        assert frame.best_elevation_deg < 0.0
        assert frame.slant_range_km > ALT / 1000.0  # a real range, never a zero-fill


class TestUnionRule:
    """Several stations: visible by OR, geometry from the best station."""

    def test_visible_is_or_and_geometry_is_the_best_station(self) -> None:
        """A station out of view does not hide one in view; the best elevation is reported."""
        body, ctx = fly_first_vehicle(
            doc(
                [vehicle("sc1", 10.0, ["bright", "dark"])],
                [station("bright", 0.0), station("dark", 180.0)],
            )
        )
        assert len(result_msgs(ctx, "sc1")) == 2
        results = [msg.read() for msg in result_msgs(ctx, "sc1")]
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 1  # OR: the bright site alone carries it
        expected = max(math.degrees(float(v.elevation)) for v in results)
        assert frame.best_elevation_deg == pytest.approx(expected, abs=1e-9)

    def test_all_dark_reports_the_least_dark(self) -> None:
        """With no station in view, the highest elevation is reported."""
        body, ctx = fly_first_vehicle(
            doc(
                [vehicle("sc1", 60.0, ["a", "b"])],
                [station("a", 0.0), station("b", 180.0)],
            )
        )
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        results = [float(v.elevation) for v in (msg.read() for msg in result_msgs(ctx, "sc1"))]
        assert frame.visible == 0
        assert frame.best_elevation_deg == pytest.approx(math.degrees(max(results)), abs=1e-9)
        assert frame.best_elevation_deg < 0.0


class TestRfTail:
    """RF link fields and the no-contact reason code (horizon first, then margin).

    Without a ``[[spacecraft.link]]`` entry the RF fields stay zero.
    """

    @staticmethod
    def _spacecraft_tie(floor: float) -> dict:
        """A ``[[spacecraft.link]]`` entry with an antenna and a minimum CNR."""
        return {
            "station": "site",
            "min_cnr_db": floor,
            "antenna": {"directivity_db": 30.0, "tx_power": 100.0},
        }

    def test_reference_without_tie_keeps_the_tail_zero(self) -> None:
        """A station with no link entry reports zero RF fields and code 0."""
        body, _ = fly_first_vehicle(doc([vehicle("sc1", 0.0, ["site"])], [station("site", 0.0)]))
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 1
        assert (frame.cnr_db, frame.margin_db, frame.rx_power_dbw, frame.fspl_db) == (
            0.0,
            0.0,
            0.0,
            0.0,
        )
        assert frame.dark_code == 0  # LINK

    def test_tie_measures_and_margin_is_arithmetic(self) -> None:
        """Overhead with a link: RF fields are plausible and margin equals CNR minus the floor."""
        body, _ = fly_first_vehicle(
            doc(
                [vehicle("sc1", 0.0, ["site"], tie=self._spacecraft_tie(20.0))],
                [station("site", 0.0, radio=True)],
            )
        )
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 1
        assert frame.cnr_db > 0.0, "a budget at zenith measures; 0 would be the sentinel"
        assert 150.0 < frame.fspl_db < 220.0, "free-space loss at LEO is ~3-4 digits of dB"
        assert -140.0 < frame.rx_power_dbw < -40.0, "received power in the dBW range of sense"
        assert frame.margin_db == pytest.approx(frame.cnr_db - 20.0, abs=1e-9)
        assert frame.dark_code == 0

    def test_below_margin_speaks_when_the_floor_demands(self) -> None:
        """An unreachable CNR floor gives visible 1 with code 2 (below margin)."""
        body, _ = fly_first_vehicle(
            doc(
                [vehicle("sc1", 0.0, ["site"], tie=self._spacecraft_tie(1.0e6))],
                [station("site", 0.0, radio=True)],
            )
        )
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 1
        assert frame.margin_db < 0.0
        assert frame.dark_code == 2

    def test_horizon_outranks_margin_when_both_miss(self) -> None:
        """Below the horizon and below margin reports code 1 (horizon)."""
        body, _ = fly_first_vehicle(
            doc(
                [vehicle("sc1", 180.0, ["site"], tie=self._spacecraft_tie(1.0e6))],
                [station("site", 0.0, radio=True)],
            )
        )
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 0
        assert frame.dark_code == 1


class TestMixedStrengthUnion:
    """One strong and one weak station: visible by OR, RF fields from the best station."""

    @staticmethod
    def _tie(station: str) -> dict:
        return {
            "station": station,
            "min_cnr_db": 20.0,
            "antenna": {"directivity_db": 30.0, "tx_power": 100.0},
        }

    def test_strong_best_decides_while_a_deaf_site_shares_the_sky(self) -> None:
        """With both stations in view, the strong one sets the RF fields and code 0."""
        body, _ = fly_first_vehicle(
            doc(
                [
                    vehicle(
                        "sc1",
                        0.0,
                        ["strong", "deaf"],
                        tie=[self._tie("strong"), self._tie("deaf")],
                    )
                ],
                [
                    station("strong", 0.0, radio=True),
                    station("deaf", 2.0, antenna=DEAF),
                ],
            )
        )
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 1
        assert frame.cnr_db > 30.0, "the best station's dB is the row's dB"
        assert frame.dark_code == 0, "weakness elsewhere must not touch LINK"

    def test_only_deaf_visible_horizon_says_yes_margin_says_no(self) -> None:
        """With only the weak station in view: visible 1, code 2."""
        body, _ = fly_first_vehicle(
            doc(
                [
                    vehicle(
                        "sc1",
                        40.0,
                        ["strong", "deaf"],
                        tie=[self._tie("strong"), self._tie("deaf")],
                    )
                ],
                [
                    station("strong", 0.0, radio=True),
                    station("deaf", 40.0, antenna=DEAF),
                ],
            )
        )
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 1, "the union is an OR: the deaf site still sees"
        assert frame.cnr_db > 0.0, "measured - the zero sentinel is a different story"
        assert frame.margin_db < -10.0, "14-ish dB of honest slack, not a razor"
        assert frame.dark_code == 2

    def test_dark_everywhere_names_the_horizon_not_the_margin(self) -> None:
        """With neither station in view: code 1 (horizon)."""
        body, _ = fly_first_vehicle(
            doc(
                [
                    vehicle(
                        "sc1",
                        90.0,
                        ["strong", "deaf"],
                        tie=[self._tie("strong"), self._tie("deaf")],
                    )
                ],
                [
                    station("strong", 0.0, radio=True),
                    station("deaf", 40.0, antenna=DEAF),
                ],
            )
        )
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 0
        assert frame.dark_code == 1


class TestTransponder:
    """The onboard transponder row: lock and receiver state follow access, the CNR is noisy."""

    @staticmethod
    def _tie(floor: float) -> dict:
        return {
            "station": "site",
            "min_cnr_db": floor,
            "antenna": {"directivity_db": 30.0, "tx_power": 100.0},
        }

    def test_in_contact_locks_once_and_reads_a_noisy_cnr(self) -> None:
        """Overhead with a link: LOCKED, one acquisition, a CNR estimate near the budget's."""
        body, _ = fly_first_vehicle(
            doc(
                [vehicle("sc1", 0.0, ["site"], tie=self._tie(20.0))],
                [station("site", 0.0, radio=True)],
            )
        )
        truth = decode_contact_state(body.contact_state_bytes(1.0, 1))
        rows = [decode_transponder_state(body.transponder_state_bytes(1.0, k)) for k in (1, 2, 3)]
        assert [(r.carrier_lock, r.receiver_state, r.lock_count) for r in rows] == [(1, 2, 1)] * 3
        errors = [r.cnr_est_db - truth.cnr_db for r in rows]
        assert all(abs(e) < 5 * TRANSPONDER_CNR_SIGMA_DB for e in errors)
        assert len(set(errors)) == 3, "the CNR estimate carries no noise"

    def test_below_margin_acquires_without_lock(self) -> None:
        """Visible but under the CNR floor: ACQUIRING, no lock."""
        body, _ = fly_first_vehicle(
            doc(
                [vehicle("sc1", 0.0, ["site"], tie=self._tie(1.0e6))],
                [station("site", 0.0, radio=True)],
            )
        )
        row = decode_transponder_state(body.transponder_state_bytes(1.0, 1))
        assert (row.carrier_lock, row.receiver_state, row.lock_count) == (0, 1, 0)

    def test_below_the_horizon_hears_nothing(self) -> None:
        """On the far side: NO SIGNAL, no lock, a CNR estimate of noise around zero."""
        body, _ = fly_first_vehicle(doc([vehicle("sc1", 180.0, ["site"])], [station("site", 0.0)]))
        row = decode_transponder_state(body.transponder_state_bytes(1.0, 1))
        assert (row.carrier_lock, row.receiver_state, row.lock_count) == (0, 0, 0)
        assert abs(row.cnr_est_db) < 5 * TRANSPONDER_CNR_SIGMA_DB

    def test_instructor_modes_turn_the_carrier_off_or_on(self) -> None:
        """Outage and uplink-loss drop lock in view, force-link locks out of view."""
        lit, _ = fly_first_vehicle(
            doc(
                [vehicle("sc1", 0.0, ["site"], tie=self._tie(20.0))],
                [station("site", 0.0, radio=True)],
            )
        )

        def lock(body: fz.ForgeBody, mode: str, frame: int) -> tuple[int, int, int]:
            body.apply_link_state(
                pack_link_state(mode, True, True, True, 1.0, frame, (0, 0, 0, 0)), 1.0, frame
            )
            row = decode_transponder_state(body.transponder_state_bytes(1.0, frame))
            return row.carrier_lock, row.receiver_state, row.lock_count

        assert lock(lit, "enforce", 1) == (1, 2, 1)
        assert lock(lit, "outage", 2) == (0, 0, 1)
        assert lock(lit, "enforce", 3) == (1, 2, 2), "relock after the outage counts"
        assert lock(lit, "uplink-loss", 4) == (0, 0, 2)
        assert lock(lit, "downlink-loss", 5) == (1, 2, 3)
        dark, _ = fly_first_vehicle(doc([vehicle("sc1", 180.0, ["site"])], [station("site", 0.0)]))
        assert lock(dark, "enforce", 1) == (0, 0, 0)
        assert lock(dark, "force-link", 2) == (1, 2, 1)
