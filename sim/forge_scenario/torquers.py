"""Magnetorquer rods: the per-tick dipole command, rod faults and the TorquerState row.

orrery writes the MtbEffector's command input every tick. Its source is the Basilisk law
bskforge wired (``bundle.mtb.cmd_src_msg``) while the rods are onboard, otherwise the fcs
dipole frame of this tick, or zero without one. Each rod is then faulted and clamped to its
rated dipole, so both owners see the same hardware; an open torquers switch zeroes them all.
"""

from __future__ import annotations

from typing import Any

import numpy as np
from Basilisk.architecture import messaging

from sim.eds_link import DipoleCommand, encode_container
from sim.faults import vehicle_components
from sim.forge_scenario.common import VehicleBase
from sim.parts import max_torquers

#: TorquerState owner numbers (bsk_link.xml); 0 means no rods.
OWNER_NUMBERS = {"onboard": 1, "ground": 2}


class TorquerMixin(VehicleBase):
    """The ``ForgeBody`` part that drives its magnetorquer rods."""

    _authority: dict[str, str]
    _authority_table: dict[str, dict[str, int]]
    _controller_source: dict[str, Any]
    _faults: dict[str, dict[str, dict[str, Any]]]
    _dipole_msg: Any
    _torquer_source: Any
    _torquer_law: str | None
    _rod_names: list[str]
    _rod_max: np.ndarray
    _rod_applied: np.ndarray
    _rod_saturated: int
    _dipole_pending: DipoleCommand | None
    _rod_from_fcs: bool
    _torquer_stats: dict[str, int]

    def _wire_torquers(
        self,
        ctx: Any,  # noqa: ANN401 - bskforge SimContext (SWIG types inside)
        sc_cfg: Any,  # noqa: ANN401 - bskforge SpacecraftSection
    ) -> None:
        """Subscribe the rods to orrery's command and record who owns them at start."""
        bars = [bar for e in sc_cfg.effectors if e.type == "mtb" for bar in e.bars]
        rods = [c for c in vehicle_components(sc_cfg).values() if c.kind == "torquer"]
        self._rod_names = [c.name for c in sorted(rods, key=lambda c: c.index)]
        self._rod_max = np.array([float(bar.max_dipole) for bar in bars])
        self._rod_applied = np.zeros(len(bars))
        self._rod_saturated = 0
        self._dipole_pending = None
        self._rod_from_fcs = False
        self._torquer_stats = {
            "frames": 0,
            "applied": 0,
            "refused_onboard": 0,
            "saturated_ticks": 0,
        }
        self._dipole_msg = None
        self._torquer_source = None
        self._torquer_law = None
        mtb = self.bundle.mtb
        if mtb is None:
            return
        if len(bars) > max_torquers():
            raise ValueError(
                f"{self.name}: {len(bars)} magnetorquer rods; the wire carries {max_torquers()}"
            )
        self._torquer_source = mtb.cmd_src_msg
        fsw = sc_cfg.fsw
        if self._torquer_source is not None and fsw is not None:
            law = fsw.momentum_management or fsw.allocation
            self._torquer_law = law.type if law is not None else None
        self._dipole_msg = messaging.MTBCmdMsg()
        mtb.effector.mtbCmdInMsg.subscribeTo(self._dipole_msg)
        owner = "onboard" if self._torquer_source is not None else "ground"
        self._authority["torquers"] = owner
        self._authority_table["torquers"] = {"asks": 0, "honoured": 0, "refused": 0}
        if self._torquer_source is not None:
            self._controller_source["torquers"] = self._torquer_source
            print(
                f"{self.name}: magnetorquers flown by [spacecraft.fsw] {self._torquer_law}; "
                "fcs dipole frames are refused until a handover to ground"
            )

    @property
    def has_torquers(self) -> bool:
        """True when the vehicle mounts magnetorquer rods."""
        return self._dipole_msg is not None

    def apply_dipoles(self, cmd: DipoleCommand) -> None:
        """Take one fcs dipole frame for the coming tick; it is not held past that tick."""
        self._torquer_stats["frames"] += 1
        if self._authority.get("torquers") == "onboard":
            self._torquer_stats["refused_onboard"] += 1
            return
        self._dipole_pending = cmd

    def _rod_faults(self) -> tuple[dict[int, str], int]:
        """Each faulted rod's fault (``fail`` wins over ``stuck``) and the faulted-rod mask."""
        out: dict[int, str] = {}
        for index, name in enumerate(self._rod_names):
            active = self._faults.get(name, {})
            if "fail" in active:
                out[index] = "fail"
            elif "stuck" in active:
                out[index] = "stuck"
        return out, sum(1 << index for index in out)

    def write_dipoles(self) -> None:
        """Write this tick's rod dipoles from the owner's command, after faults and the clamp."""
        if self._dipole_msg is None:
            return
        count = len(self._rod_max)
        wanted = np.zeros(count)
        from_fcs = False
        if self._authority.get("torquers") == "onboard" and self._torquer_source is not None:
            raw = np.asarray(self._torquer_source.read().mtbDipoleCmds, dtype=float)
            wanted[:] = raw[:count]
        elif self._dipole_pending is not None:
            values = np.asarray(self._dipole_pending.dipoles[:count], dtype=float)
            wanted[: len(values)] = values
            self._torquer_stats["applied"] += 1
            from_fcs = True
        self._dipole_pending = None
        faults, _ = self._rod_faults()
        for index, fault in faults.items():
            if fault == "fail":
                wanted[index] = 0.0
            else:
                held = self._faults[self._rod_names[index]]["stuck"]
                if "held" not in held:
                    held["held"] = float(self._rod_applied[index])
                wanted[index] = held["held"]
        if not self.powered("torquers"):
            wanted[:] = 0.0
        clamped = np.clip(wanted, -self._rod_max, self._rod_max)
        self._rod_saturated = sum(1 << i for i in range(count) if abs(wanted[i]) > self._rod_max[i])
        if self._rod_saturated:
            self._torquer_stats["saturated_ticks"] += 1
        self._rod_applied = clamped
        self._rod_from_fcs = from_fcs and bool(np.any(clamped != 0.0))
        payload = messaging.MTBCmdMsgPayload()
        payload.mtbDipoleCmds = clamped.tolist()
        self._dipole_msg.write(payload)

    def torquer_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``TorquerState``: applied dipoles, saturation and fault masks, owner."""
        assert self._dipole_msg is not None, "torquer_state_bytes without magnetorquers"
        applied = [0.0] * max_torquers()
        applied[: len(self._rod_applied)] = [float(v) for v in self._rod_applied]
        _, faulted = self._rod_faults()
        return encode_container(
            "BSK_LINK/TorquerState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "RodCount": len(self._rod_applied),
                "Owner": OWNER_NUMBERS.get(self._authority.get("torquers", ""), 0),
                "Applied": tuple(applied),
                "SaturatedMask": self._rod_saturated,
                "FaultedMask": faulted,
            },
        )

    @property
    def fcs_torquing(self) -> bool:
        """True when the rods applied a nonzero dipole from an fcs frame on the last tick."""
        return self._rod_from_fcs

    @property
    def torquer_dipoles(self) -> list[float]:
        """The dipole each rod applied on the last tick [A m^2]."""
        return [float(v) for v in self._rod_applied]

    @property
    def torquer_stats(self) -> dict[str, int]:
        """Dipole frames received from fcs, applied and refused, and ticks with a clamped rod."""
        return dict(self._torquer_stats)
