"""Where a world's bodies come from: the ephemeris, or a named exception.

A panel's degrees and a craft's orbit both depend on where the Sun and the Moon
are, so a scenario that places them by hand is a scenario whose shadow, insolation
and third-body pull are all the author's invention. The rule for new scenarios:
declare ``[world.spice]``, declare an epoch, and name the gravitating bodies. The
kernels answer for the rest.

The exceptions are named one by one below, and a scenario is grandfathered by
appearing here and by nothing else — so the list doubles as a census of how much of
the fleet speaks from the kernels and how much does not.

Kernels are not in the repository, so nothing here loads a world. The declarations
are the half a machine without ``de430.bsp`` can still check, and which bodies a
world names is a fact a reader should not have to dig out of twenty files.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
SCENARIOS = REPO / "sim" / "scenarios"

# Every scenario that does not ask the kernels where its bodies are: a point-mass
# central body, a spelled sun vector, and nothing else pulling.
GRANDFATHERED = frozenset(
    {
        "burn.toml",
        "camera_downlink.toml",
        "camera_ops.toml",
        "camera_record.toml",
        "camera_snap.toml",
        "chief.toml",
        "chief_contact.toml",
        "contact_door.toml",
        "detumble_forge.toml",
        "formation_eye.toml",
        "fuel.toml",
        "hohmann.toml",
        "rendezvous.toml",
        "subsecond.toml",
        "twin_cam.toml",
        "two_eyes.toml",
    }
)

# What each kernels world asks the ephemeris for, so the reader who wonders what
# pulls on a scenario has the answer without opening it.
KERNELS_BODIES = {
    "hinge_probe.toml": ["earth", "moon", "sun"],
    "downlink_probe.toml": ["earth", "moon", "sun"],
    "lunar_pair.toml": ["earth", "moon", "sun"],
    "lunar_speed.toml": ["earth", "moon", "sun"],
    "thermal_probe.toml": ["earth", "moon", "sun"],
    "twin_ops.toml": ["earth", "moon", "sun"],
}


@dataclass(frozen=True)
class DeclaredWorld:
    """One scenario's claim about where its bodies come from.

    An epoch and a central body are part of the claim: bodies with no time to be
    placed at, or a world with nothing central in it, is a scenario that will not
    build rather than one that speaks from the kernels.
    """

    name: str
    asks_kernels: bool
    epoch: str
    bodies: list[str]
    sun: list[float] | None


def _declared_world(name: str) -> DeclaredWorld:
    """Read one scenario's ``[world]`` table: raw TOML, no schema, no Basilisk."""
    with (SCENARIOS / name).open("rb") as fh:
        loaded: dict[str, Any] = tomllib.load(fh)
    world: dict[str, Any] = loaded.get("world", {})
    gravities = [g for g in world.get("gravities", []) if isinstance(g, dict)]
    epoch = world.get("epoch")
    spice: dict[str, Any] = world.get("spice", {})
    sun = world.get("sun")
    position = sun.get("position") if isinstance(sun, dict) else None
    return DeclaredWorld(
        name=name,
        asks_kernels=bool(
            spice.get("enabled") is True
            and isinstance(epoch, str)
            and epoch
            and gravities
            and any(g.get("central") for g in gravities)
        ),
        epoch=epoch if isinstance(epoch, str) else "",
        bodies=[str(g.get("name", "")) for g in gravities],
        sun=[float(v) for v in position] if isinstance(position, list) else None,
    )


def _kernels_worlds() -> list[DeclaredWorld]:
    """Every scenario on disk that asks the ephemeris, in file-name order."""
    return [w for w in (_declared_world(n) for n in sorted(_on_disk())) if w.asks_kernels]


def _on_disk() -> list[str]:
    """Every scenario file, by name."""
    return sorted(p.name for p in SCENARIOS.glob("*.toml"))


def test_every_scenario_is_a_kernels_world_or_a_named_exception() -> None:
    """No scenario sits outside both lists, and no exception has been deleted."""
    on_disk = set(_on_disk())
    kernels = {w.name for w in _kernels_worlds()}
    stray = on_disk - kernels - GRANDFATHERED
    assert not stray, f"neither a kernels world nor a named exception: {sorted(stray)}"
    gone = GRANDFATHERED - on_disk
    assert not gone, f"the exception list names scenarios that are gone: {sorted(gone)}"


def test_an_exception_is_still_the_world_it_was_named_for() -> None:
    """A grandfathered scenario that starts declaring bodies must leave the list.

    The list's claim is that these files invent their world. Once one names an
    epoch and gravitating bodies, keeping its name here makes the census wrong.
    """
    drifted = sorted(n for n in GRANDFATHERED if _declared_world(n).asks_kernels)
    assert not drifted, f"declares an ephemeris world, still an exception: {drifted}"


def test_the_kernels_worlds_and_the_bodies_they_name() -> None:
    """The bodies each kernels world pulls on, and no kernels world unlisted."""
    assert {w.name: w.bodies for w in _kernels_worlds()} == KERNELS_BODIES


def test_kernels_worlds_that_share_an_epoch_share_their_spelled_sun() -> None:
    """One epoch, one answer: worlds agreeing on time agree on the Sun's place.

    ``[world.sun]`` is the vector a world reads when the Sun is not a gravitating
    body; a kernels world keeps the row to say what the kernels answer at its
    epoch. Two kernels worlds at one epoch therefore cannot spell it differently,
    and the day one moves its epoch alone, this fails and names which.
    """
    by_epoch: dict[str, list[DeclaredWorld]] = {}
    for world in _kernels_worlds():
        assert world.sun is not None, f"{world.name}: a kernels world with no sun vector"
        by_epoch.setdefault(world.epoch, []).append(world)
    assert by_epoch, "no kernels world spells its sun, so nothing checks the row"
    for epoch, worlds in by_epoch.items():
        for world in worlds[1:]:
            assert world.sun == worlds[0].sun, f"{world.name} spells the Sun elsewhere at {epoch}"
