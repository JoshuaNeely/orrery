"""The scenario ``[[objectives]]``: what a trainee must achieve, graded after the run.

``[[objectives]]`` belongs to orrery: the loaders in ``sim/scenario_events.py`` take it off
the document before bskforge validates the rest. Each objective has an id, a description the
trainee reads, the spacecraft it applies to, and a weight or ``required = true``.
``sim/grading.py`` evaluates them against a flight record.

    [[objectives]]
    id = "recover"
    description = "Body rate back under 0.01 deg/s within 60 s of the wheel returning"
    kind = "recover"
    quantity = "rate_dps"
    below = 0.01
    within_s = 60.0
    after_event = "wheel-back"
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from sim.scenario_events import ID_PATTERN, ScenarioEvent, load_document
from sim.scenario_events import parse as parse_events
from sim.scenario_events import split as split_events

#: The scenario section this module owns.
SECTION = "objectives"

#: What a quantity objective measures, from the flight record's samples.
Quantity = Literal[
    "attitude_error_deg",
    "pointing_error_deg",
    "rate_dps",
    "battery_percent",
    "wheel_speed_rads",
    "fuel_used_kg",
]
UNITS: dict[str, str] = {
    "attitude_error_deg": "deg",
    "pointing_error_deg": "deg",
    "rate_dps": "deg/s",
    "battery_percent": "%",
    "wheel_speed_rads": "rad/s",
    "fuel_used_kg": "kg",
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Objective(_Strict):
    """Fields every objective has.

    Attributes:
        id: Short name, unique in the scenario.
        description: What the trainee must do, as the console shows it.
        vehicle: Spacecraft it applies to; may be omitted when the scenario has one.
        weight: Share of the score this objective carries.
        required: The run fails its grade when this objective is missed, whatever the score.
    """

    id: str = Field(pattern=ID_PATTERN)
    description: str = Field(min_length=1)
    vehicle: str | None = None
    weight: float = Field(default=1.0, ge=0)
    required: bool = False


class _Windowed(_Objective):
    """An objective judged over a window of the run.

    Attributes:
        after_event: Window opens when this ``[[events]]`` id fires.
        from_s: Window opens at this many simulated seconds from the start.
        until_s: Window closes at this many simulated seconds from the start.
    """

    after_event: str | None = Field(default=None, pattern=ID_PATTERN)
    from_s: float | None = Field(default=None, ge=0)
    until_s: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _one_start(self) -> _Windowed:
        if self.after_event is not None and self.from_s is not None:
            raise ValueError("a window opens at `after_event` or `from_s`, not both")
        if self.from_s is not None and self.until_s is not None and self.until_s <= self.from_s:
            raise ValueError("`until_s` must come after `from_s`")
        return self


class LimitObjective(_Windowed):
    """A quantity stays within a bound for the whole window: ``kind = "limit"``.

    Attributes:
        quantity: What is bounded.
        at_most: Upper bound, in the quantity's unit.
        at_least: Lower bound, in the quantity's unit.
        target_sigma_BN: Attitude the error is measured from (MRP); inertial by default.
        in_mode: Count only samples taken in this pointing mode.
    """

    kind: Literal["limit"] = "limit"
    quantity: Quantity
    at_most: float | None = None
    at_least: float | None = None
    target_sigma_BN: tuple[float, float, float] = (0.0, 0.0, 0.0)
    in_mode: str | None = None

    @model_validator(mode="after")
    def _one_bound(self) -> LimitObjective:
        if (self.at_most is None) == (self.at_least is None):
            raise ValueError("a limit names exactly one of `at_most` or `at_least`")
        return self


class HoldObjective(_Windowed):
    """A quantity stays under a threshold for long enough: ``kind = "hold"``.

    Attributes:
        quantity: What is held.
        below: Threshold, in the quantity's unit.
        for_s: Simulated seconds it must stay below.
        accumulate: ``continuous`` needs one unbroken stretch; ``cumulative`` adds them up.
        target_sigma_BN: Attitude the error is measured from (MRP); inertial by default.
        in_mode: Count only samples taken in this pointing mode.
    """

    kind: Literal["hold"] = "hold"
    quantity: Quantity
    below: float
    for_s: float = Field(gt=0)
    accumulate: Literal["continuous", "cumulative"] = "continuous"
    target_sigma_BN: tuple[float, float, float] = (0.0, 0.0, 0.0)
    in_mode: str | None = None


class RecoverObjective(_Objective):
    """A quantity is back under a threshold soon enough after an event: ``kind = "recover"``.

    Attributes:
        quantity: What must recover.
        below: Threshold, in the quantity's unit.
        within_s: Simulated seconds allowed after the event fires.
        after_event: The ``[[events]]`` id the clock starts from.
        target_sigma_BN: Attitude the error is measured from (MRP); inertial by default.
        in_mode: Count only samples taken in this pointing mode.
    """

    kind: Literal["recover"] = "recover"
    quantity: Quantity
    below: float
    within_s: float = Field(gt=0)
    after_event: str = Field(pattern=ID_PATTERN)
    target_sigma_BN: tuple[float, float, float] = (0.0, 0.0, 0.0)
    in_mode: str | None = None


class SafeModeObjective(_Objective):
    """The flight software enters safe mode no more often than allowed: ``kind = "safe_mode"``.

    Attributes:
        at_most: Most safe-mode entries allowed.
    """

    kind: Literal["safe_mode"] = "safe_mode"
    at_most: int = Field(ge=0)


class CommandsObjective(_Objective):
    """The spacecraft rejects no more ground commands than allowed: ``kind = "commands"``.

    Attributes:
        rejected_at_most: Most uplinked commands the command counter may refuse.
    """

    kind: Literal["commands"] = "commands"
    rejected_at_most: int = Field(ge=0)


class DownlinkObjective(_Objective):
    """Enough files reach the ground: ``kind = "downlink"``.

    Attributes:
        at_least: Fewest CFDP transfers the ground must confirm complete.
    """

    kind: Literal["downlink"] = "downlink"
    at_least: int = Field(ge=1)


Objective = Annotated[
    LimitObjective
    | HoldObjective
    | RecoverObjective
    | SafeModeObjective
    | CommandsObjective
    | DownlinkObjective,
    Field(discriminator="kind"),
]

OBJECTIVES = TypeAdapter(list[Objective])


def raw_objectives(doc: Mapping[str, Any]) -> list[Any]:
    """Return a scenario document's raw ``[[objectives]]`` tables."""
    raw = doc.get(SECTION, [])
    return raw if isinstance(raw, list) else [raw]


def parse(raw: list[Any]) -> list[Objective]:
    """Validate raw ``[[objectives]]`` tables; raises pydantic's ValidationError."""
    return OBJECTIVES.validate_python(raw)


def check(
    objectives: list[Objective], vehicles: list[str], event_ids: set[str]
) -> list[tuple[int, str]]:
    """Return (index, message) for every objective that names what the scenario lacks."""
    problems: list[tuple[int, str]] = []
    seen: set[str] = set()
    for index, objective in enumerate(objectives):
        if objective.id in seen:
            problems.append((index, f"objective id {objective.id!r} is used twice"))
        seen.add(objective.id)
        if objective.vehicle is None:
            if len(vehicles) != 1:
                problems.append((index, "name a `vehicle`: this scenario has several spacecraft"))
        elif objective.vehicle not in vehicles:
            problems.append(
                (
                    index,
                    f"names no spacecraft {objective.vehicle!r}; "
                    f"this scenario has {', '.join(vehicles)}",
                )
            )
        event = getattr(objective, "after_event", None)
        if event is not None and event not in event_ids:
            known = ", ".join(sorted(event_ids)) or "none"
            problems.append((index, f"names no event id {event!r}; event ids: {known}"))
    return problems


def vehicle_of(objective: Objective, vehicles: list[str]) -> str:
    """Return the spacecraft an objective applies to."""
    return objective.vehicle if objective.vehicle is not None else vehicles[0]


def load(path: str | Path) -> tuple[list[Objective], list[ScenarioEvent], list[str]]:
    """Read a scenario's objectives, events and spacecraft names, checked against each other.

    Raises ValueError (pydantic's ValidationError included) when they do not agree.
    """
    doc = load_document(path)
    _rest, raw_events = split_events(doc)
    events = parse_events(raw_events)
    objectives = parse(raw_objectives(doc))
    vehicles = [str(s.get("name")) for s in doc.get("spacecraft", []) if isinstance(s, Mapping)]
    ids = {e.id for e in events if e.id is not None}
    problems = check(objectives, vehicles, ids)
    if problems:
        raise ValueError(
            "[[objectives]]: "
            + "; ".join(f"objective {i + 1}: {message}" for i, message in problems)
        )
    return objectives, events, vehicles
