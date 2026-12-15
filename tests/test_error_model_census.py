"""Which instrument errors the yard's plants declare, and which of them anything bounds.

A scenario can declare an error on an instrument without saying what would ever
check it. That is sometimes right - the flight software's estimate is graded against
truth, and a filter absorbs a stationary error it is fed - but it is not
*self-evidently* right, and a yard that cannot say which declared errors are bounded
and which are not has no way to notice a new one that needs a bound.

So this file is a census and not a refusal. It walks every plant's raw TOML, lists
the error terms written into it, and compares that list against the field names the
registry's ``[part.declared]`` maps name. A plant picking up a new kind of error
fails here, where the answer is a sentence about what would bound it, rather than
somewhere the number has to be discovered by failing a flight.

Parsed from TOML, not from bskforge: what matters here is what an author *wrote*.
Schema defaults are the plant's business, and ``sim/truth_exhibits.py`` judges
devices by the loaded values, defaults included.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from sim.parts import load_registry

REPO = Path(__file__).resolve().parents[1]
SCENARIOS = REPO / "sim" / "scenarios"

# Field-name fragments that describe a magnitude of instrument error.
ERROR_FRAGMENTS = ("bias", "walk", "scale", "noise", "sigma", "limit", "correlation")

# ... except these, which name where an instrument is pointed rather than how far it
# is wrong: a mounting angle is geometry, and no bound is owed it.
MOUNT_FIELDS = frozenset({"sigma_SB", "sigma_PB", "sigma_BN"})

# Every instrument error term written into the yard's plants: ``type.field``.
DECLARED_TERMS = frozenset(
    {
        "coarseSunSensor.noise_sigma",
        "imuSensor.gyro_bias",
        "imuSensor.gyro_walk",
        "magnetometer.noise_sigma",
        "starTracker.white_noise",
    }
)

# What would bound each term that no bound names. The point of spelling these out is
# that a new unbounded term cannot join the list without somebody saying this about it.
UNBOUNDED = {
    "coarseSunSensor.noise_sigma": (
        "no row carries a CSS reading's verdict: `sunaspect` reports the aspect and "
        "names no sigma, so the datasheet figure is plant detail"
    ),
    "imuSensor.gyro_bias": (
        "bounded in effect by `attitude`'s tracker-derived sigma, because the estimate "
        "is what is graded; the raw gyro report carries no promise of its own"
    ),
    "imuSensor.gyro_walk": (
        "as the bias: absorbed by the filter over the horizon, and a bound on the "
        "report would need the correlation time, which the row does not store"
    ),
    "magnetometer.noise_sigma": (
        "the magnetometer feeds attitude determination and no row of its own, so its "
        "sigma reaches the ground only inside the attitude estimate"
    ),
}


def _written_terms() -> frozenset[str]:
    """Every ``sensor-type.field`` the plants declare that describes instrument error."""
    terms: set[str] = set()
    for path in sorted(SCENARIOS.glob("*.toml")):
        with path.open("rb") as handle:
            document = tomllib.load(handle)
        for vehicle in document.get("spacecraft", []):
            if not isinstance(vehicle, dict):
                continue
            for sensor in vehicle.get("sensors", []):
                if not isinstance(sensor, dict):
                    continue
                kind = str(sensor.get("type", "?"))
                for field in sensor:
                    if field in MOUNT_FIELDS:
                        continue
                    if any(fragment in field for fragment in ERROR_FRAGMENTS):
                        terms.add(f"{kind}.{field}")
    return frozenset(terms)


def _bounded_fields() -> frozenset[str]:
    """The schema field names the registry reads bounds out of a fleet file."""
    return frozenset(value for row in load_registry() for value in row.declared.values())


def _written_disturbances() -> frozenset[str]:
    """Every ``disturbance-type`` the plants declare."""
    kinds: set[str] = set()
    for path in sorted(SCENARIOS.glob("*.toml")):
        with path.open("rb") as handle:
            document = tomllib.load(handle)
        for vehicle in document.get("spacecraft", []):
            if not isinstance(vehicle, dict):
                continue
            for disturbance in vehicle.get("disturbances", []):
                if isinstance(disturbance, dict):
                    kinds.add(str(disturbance.get("type", "?")))
    return frozenset(kinds)


def test_no_plant_declares_an_uncommanded_torque() -> None:
    """Nothing pushes a yard craft without an actuator, and the reason is a boundary law.

    A disturbance enters the dynamics rather than an instrument, so the flight-minus-truth
    gap every truth row grades is unchanged by it: `tests/test_disturbance_plant.py` seats
    that at 1e-12 rad/s while the vehicle's rate moves by 2e-5. Grading one needs truth
    compared against a predicted `torque / inertia`, which is a target the ground does not
    keep. A plant that declares a torque has therefore bought a row of a new kind, not
    extra coverage on an existing one.
    """
    assert _written_disturbances() == frozenset(), sorted(_written_disturbances())


def test_the_plants_declare_exactly_the_censused_error_terms() -> None:
    """No plant picks up a new instrument error term without being noticed."""
    assert _written_terms() == DECLARED_TERMS, (
        f"plants declare {sorted(_written_terms() ^ DECLARED_TERMS)} beyond the census"
    )


def test_only_one_declared_term_is_named_by_a_bound() -> None:
    """The registry bounds the tracker's sigma and nothing else the plants declare."""
    bounded = _bounded_fields()
    named = {term for term in DECLARED_TERMS if term.split(".", 1)[1] in bounded}
    assert named == {"starTracker.white_noise"}, sorted(named)
    unbounded = DECLARED_TERMS - named
    assert unbounded == frozenset(UNBOUNDED), sorted(unbounded ^ frozenset(UNBOUNDED))


def test_no_plant_declares_a_factor() -> None:
    """A factor is unbounded by anything here, so none is flown: see the provenance doc.

    `gyro_scale` and `accel_scale` multiply the whole instrument output, rate and
    bias together, so their size is set by the maneuver and the horizon. Neither has
    a bound the registry can express, and `tests/test_gyro_scale_exhibit.py` measures
    the same declaration landing 2400 times harder on a turning craft than on a held
    one. A plant that starts declaring one has decided something the row cannot
    promise: say so in `docs/data_provenance.md`, or bound it, before adding it.
    """
    factors = {term for term in _written_terms() if "scale" in term}
    assert not factors, sorted(factors)
