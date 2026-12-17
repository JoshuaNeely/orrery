"""Per-tick samples: each spacecraft's truth and FCS mode at every tick, for grading.

``samples.jsonl`` starts with a header line, then holds one line per tick:

    {"format": "orrery-samples", "version": 1, "time_origin_s": 0.0, "spacecraft": ["chief"]}
    {"t": 1.0, "chief": {"omega": [...], "sigma": [...], "battery": 0.6, "fuel_kg": null,
                         "wheel_rads": 12.5, "wheels_rads": [12.5, -3.1, 0.4], "fcs_mode": 1,
                         "pointing_mode": "sun_safe", "pointing_error_deg": 3.2,
                         "pdu": {"undervoltage": false, "trips": 0, "on": ["obc", "payload"]},
                         "zones_c": {"battery": 4.1}}}

``t`` is on the clock ``events.jsonl`` uses. ``omega`` (rad/s, body) and ``sigma`` (MRP) are
truth; ``battery`` is the state of charge as a fraction, ``wheel_rads`` the fastest wheel
and ``wheels_rads`` each wheel's signed speed; a quantity the spacecraft lacks is null.
``fcs_mode`` is what the flight software's step ack reported for the tick (0 disabled,
1 enabled, 2 safe), null without lockstep.
``pointing_mode`` and ``pointing_error_deg`` are the active pointing mode and the attitude
error to its reference, null without ``[[spacecraft.fsw.modes]]``.
``pdu`` holds the undervoltage cutoff, its trip count and the closed switches, null without
``[pdu.<vehicle>]``; ``zones_c`` each body-mounted thermal node's true temperature [deg C].
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from sim.forge_scenario.body import ForgeBody

FORMAT = "orrery-samples"
VERSION = 1
#: The samples file name, in the world's workspace and in the flight record.
SAMPLES_FILE = "samples.jsonl"


def body_sample(body: ForgeBody, fcs_mode: int | None) -> dict[str, Any]:
    """Return one spacecraft's sample for the current tick."""
    truth = body.truth()
    speeds = body.wheel_speeds
    fuel = body.fuel_remaining_kg()
    pointing_error: float | None = None
    if body.has_sim_guidance:
        error_deg, _rate, valid = body.tracking_error()
        pointing_error = error_deg if valid else None
    return {
        "omega": [float(v) for v in truth.omega_bn_b],
        "sigma": [float(v) for v in truth.sigma_bn],
        "battery": body.battery_fraction(),
        "fuel_kg": None if fuel is None else float(fuel),
        "wheel_rads": None if speeds is None else float(np.max(np.abs(speeds))),
        "wheels_rads": None if speeds is None else [float(v) for v in speeds],
        "fcs_mode": fcs_mode,
        "pointing_mode": body.pointing_mode,
        "pointing_error_deg": pointing_error,
        "pdu": pdu_sample(body),
        "zones_c": {name: round(t, 3) for name, t in body.zone_temperatures().items()},
    }


def pdu_sample(body: ForgeBody) -> dict[str, Any] | None:
    """The PDU's cutoff, trip count and closed switches, or None without a PDU."""
    if not body.has_pdu:
        return None
    return {
        "undervoltage": body.undervoltage,
        "trips": body.pdu_stats["trips"],
        "on": [name for name, on in body.switch_states().items() if on],
    }


class SampleRecorder:
    """Append one line per tick to ``samples.jsonl``; a tick listener of the lockstep driver."""

    def __init__(
        self,
        path: Path,
        bodies: Sequence[ForgeBody],
        fcs_modes: Callable[[], Sequence[int | None]],
        time_origin_s: float,
    ) -> None:
        """Write the header; ``fcs_modes`` returns each body's last reported FCS mode."""
        self.path = path
        self.bodies = list(bodies)
        self.fcs_modes = fcs_modes
        header = {
            "format": FORMAT,
            "version": VERSION,
            "time_origin_s": float(time_origin_s),
            "spacecraft": [body.name for body in self.bodies],
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(header) + "\n", encoding="utf-8")

    def tick(self, sim_time_s: float) -> None:
        """Append the tick's line."""
        modes = list(self.fcs_modes())
        row: dict[str, Any] = {"t": float(sim_time_s)}
        for body, mode in zip(self.bodies, modes, strict=True):
            row[body.name] = body_sample(body, mode)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, separators=(",", ":")) + "\n")


def read_samples(path: Path) -> tuple[dict[str, Any], Iterator[dict[str, Any]]]:
    """Return a samples file's header and an iterator over its tick lines.

    Raises ValueError when the header is missing or names another format.
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        raise ValueError(f"{path} is empty")
    header = json.loads(lines[0])
    if header.get("format") != FORMAT or header.get("version") != VERSION:
        raise ValueError(f"{path} is not an {FORMAT} v{VERSION} file")
    rows = (json.loads(line) for line in lines[1:] if line.strip())
    return header, rows
