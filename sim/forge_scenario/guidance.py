"""Pointing modes: apply fcs pointing requests and report the tracking error per tick."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from bskforge import ModeError

from sim.eds_link import PointingCommand, encode_container
from sim.forge_scenario.common import VehicleBase
from sim.forge_scenario.effectors import AUTHORITY_ONBOARD
from sim.pointing_modes import PointingError, PointingMode, by_id, catalogue

#: GuidanceState LastResult values (bsk_link.xml).
RESULT_NONE, RESULT_APPLIED, RESULT_REFUSED = 0, 1, 2

#: A wheel within this fraction of its speed or torque limit counts as saturated.
SATURATION_FRACTION = 0.99


class GuidanceMixin(VehicleBase):
    """The ``ForgeBody`` part that owns the vehicle's pointing modes."""

    _modes: Any
    _catalogue: list[PointingMode]
    _vehicles: list[str]
    _mode_entered_s: float
    _last_seq: int
    _last_result: int
    _pointing_stats: dict[str, int]
    _wheel_speed_max: np.ndarray | None
    _wheel_torque_max: np.ndarray | None
    _authority: dict[str, str]
    _wheel_sub: Any
    _num_wheels: int
    _readers: dict[int, Any]

    def _wire_guidance(
        self,
        ctx: Any,  # noqa: ANN401 - bskforge SimContext (SWIG types inside)
        sc_cfg: Any,  # noqa: ANN401 - bskforge SpacecraftSection
    ) -> None:
        """Read the vehicle's built modes and the wheel limits that mark saturation."""
        self._modes = self.bundle.modes
        self._catalogue = catalogue(ctx.config, sc_cfg.name) if self._modes is not None else []
        self._vehicles = [sc.name for sc in ctx.config.spacecraft]
        self._mode_entered_s = 0.0
        self._last_seq = 0
        self._last_result = RESULT_NONE
        self._pointing_stats = {"applied": 0, "refused": 0}
        self._readers = {}
        rw_cfg = sc_cfg.reaction_wheels()
        self._wheel_speed_max = None
        self._wheel_torque_max = None
        if rw_cfg is not None:
            self._wheel_speed_max = np.array([w.max_speed for w in rw_cfg.wheels], dtype=float)
            torques = [w.max_torque for w in rw_cfg.wheels]
            if all(t is not None for t in torques):
                self._wheel_torque_max = np.array(torques, dtype=float)
        if self._modes is not None:
            print(f"{self.name}: pointing modes {self._modes.names}, {self._modes.active} in force")

    @property
    def has_sim_guidance(self) -> bool:
        """True when the vehicle declares ``[[spacecraft.fsw.modes]]``."""
        return self._modes is not None

    @property
    def pointing_catalogue(self) -> list[PointingMode]:
        """The vehicle's modes in id order, as fcs numbers them."""
        return list(self._catalogue)

    @property
    def pointing_mode(self) -> str | None:
        """Name of the mode the controller follows, or None without modes."""
        return self._modes.active if self._modes is not None else None

    @property
    def pointing_stats(self) -> dict[str, int]:
        """Pointing requests applied and refused by the simulation."""
        return dict(self._pointing_stats)

    def apply_pointing(self, cmd: PointingCommand) -> str:
        """Apply one fcs pointing request at this tick boundary; return ``applied`` or why not."""
        self._last_seq = int(cmd.seq)
        try:
            mode = by_id(self._catalogue, int(cmd.mode_id))
            params = mode.unpack(cmd.params, len(cmd.params), self._vehicles)
            self.select_mode(mode.name, **params)
        except (PointingError, ModeError) as exc:
            self._last_result = RESULT_REFUSED
            self._pointing_stats["refused"] += 1
            print(f"{self.name}: pointing request {cmd.seq} refused: {exc}")
            return "refused"
        self._last_result = RESULT_APPLIED
        self._pointing_stats["applied"] += 1
        print(
            f"{self.name}: pointing request {cmd.seq} applied at t={self.sim_time_s:.1f}s: "
            f"mode {self._modes.active} {params or ''}".rstrip()
        )
        return "applied"

    def select_mode(self, name: str, **params: Any) -> None:  # noqa: ANN401 - parameter values
        """Make ``name`` the active mode; re-entering the active mode restarts its clock."""
        if self._modes is None:
            raise ModeError(f"spacecraft {self.name!r} declares no [[spacecraft.fsw.modes]]")
        self._modes.select(name, **params)
        self._mode_entered_s = self.sim_time_s

    def tracking_error(self) -> tuple[float, float, bool]:
        """Return attitude error [deg], rate error [deg/s] and whether the reference is valid.

        The error is invalid until the active mode's guidance has run after the switch.
        """
        msg = self._modes.guidance_msg
        written_ns = self._written_ns(msg)
        if written_ns is None or written_ns <= round(self._mode_entered_s * 1e9):
            return 0.0, 0.0, False
        payload = msg.read()
        sigma = np.asarray(payload.sigma_BR, dtype=float).reshape(-1)
        omega = np.asarray(payload.omega_BR_B, dtype=float).reshape(-1)
        if not (np.all(np.isfinite(sigma)) and np.all(np.isfinite(omega))):
            return 0.0, 0.0, False
        angle = math.degrees(4.0 * math.atan(float(np.linalg.norm(sigma))))
        return angle, math.degrees(float(np.linalg.norm(omega))), True

    def _written_ns(self, msg: Any) -> int | None:  # noqa: ANN401 - Basilisk message (C or C++)
        """When a module last wrote ``msg`` [ns], or None if it never has."""
        header = getattr(msg, "header", None)
        if header is not None:
            return int(header.timeWritten) if header.isWritten else None
        reader = self._readers.get(id(msg))
        if reader is None:
            reader = self._readers[id(msg)] = msg.addSubscriber()
        return int(reader.timeWritten()) if reader.isWritten() else None

    def _wheels_saturated(self) -> bool:
        if self._wheel_sub is None or self._wheel_speed_max is None:
            return False
        speeds = np.abs(np.asarray(self._wheel_sub().wheelSpeeds, dtype=float).reshape(-1))
        speeds = speeds[: self._num_wheels]
        if np.any(speeds >= SATURATION_FRACTION * self._wheel_speed_max[: len(speeds)]):
            return True
        allocation = self.bundle.fsw.get("allocation")
        if allocation is None or self._wheel_torque_max is None:
            return False
        torque = np.abs(
            np.asarray(allocation.rwMotorTorqueOutMsg.read().motorTorque, dtype=float).reshape(-1)
        )[: self._num_wheels]
        return bool(np.any(torque >= SATURATION_FRACTION * self._wheel_torque_max[: len(torque)]))

    def guidance_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``GuidanceState``: active mode, tracking error, reference and wheel health."""
        assert self._modes is not None, "guidance_state_bytes without pointing modes"
        error_deg, rate_dps, valid = self.tracking_error()
        mode_id = next(m.id for m in self._catalogue if m.name == self._modes.active)
        return encode_container(
            "BSK_LINK/GuidanceState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "ActiveMode": mode_id,
                "TimeInModeS": max(self.sim_time_s - self._mode_entered_s, 0.0),
                "AttErrorDeg": error_deg,
                "RateErrorDps": rate_dps,
                "ReferenceValid": int(valid),
                "Saturated": int(self._wheels_saturated()),
                "Engaged": int(self._authority.get("wheels") == AUTHORITY_ONBOARD),
                "LastSeq": self._last_seq,
                "LastResult": self._last_result,
            },
        )
