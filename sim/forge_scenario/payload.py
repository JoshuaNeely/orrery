"""The imaging payload: Basilisk's simpleInstrument writing into a partitionedStorageUnit.

One partition per ``[payload.<vehicle>]`` target. The payload app starts and stops collection
and frees the data of each product the ground has; the instrument produces data only while
collecting, its PDU switch (kind ``payload``) is closed and it carries no ``stuck_off``
fault. A ``partition_fail`` fault on ``storage`` empties that partition and keeps it empty.

Commands apply at tick boundaries, as PDU commands do: one stamped with frame F applies at
the boundary after frame F + 1's barrier.
"""

from __future__ import annotations

from typing import Any

from Basilisk.architecture import messaging
from Basilisk.simulation import partitionedStorageUnit, simpleInstrument

from sim.eds_link import PayloadCommand, encode_container
from sim.forge_scenario.common import ForgeError, VehicleBase
from sim.payload import MAX_TARGETS, Payload, Target

#: ``BSK_LINK/PayloadCommand`` actions.
STOP, COLLECT, FREE = 0, 1, 2
ACTIONS = {STOP: "stop", COLLECT: "collect", FREE: "free"}


class PayloadMixin(VehicleBase):
    """The ``ForgeBody`` part that runs the instrument and its partitioned storage."""

    _payload: Payload | None = None
    _faults: dict[str, dict[str, dict[str, Any]]]
    _instrument: Any
    _storage: Any
    _instrument_cmd: Any
    _storage_sub: Any
    _payload_queue: list[PayloadCommand]
    _payload_frame: int
    _payload_target: int
    _payload_stats: dict[str, int]
    _payload_log: list[dict[str, Any]]

    def _wire_payload(self, ctx: Any, payload: Payload | None, pdu: Any) -> None:  # noqa: ANN401 - bskforge SimContext, Pdu
        """Build the instrument and storage; refuse a payload without its PDU switch."""
        self._payload = payload
        self._payload_queue = []
        self._payload_frame = 0
        self._payload_target = 0
        self._payload_stats = {"applied": 0, "late": 0}
        self._payload_log = []
        if payload is None:
            return
        if pdu is None or not any(s.kind == "payload" for s in pdu.switch):
            raise ForgeError(
                f"{self.name}: [payload.{self.name}] draws power through a [pdu.{self.name}] "
                'switch of kind = "payload"; declare one'
            )
        instrument = simpleInstrument.SimpleInstrument()
        instrument.ModelTag = f"{self.name}_payload_instrument"
        instrument.nodeBaudRate = float(payload.rate_bps)
        instrument.nodeDataName = payload.target[0].name
        self._instrument_cmd = messaging.DeviceCmdMsg()
        self._instrument_cmd.write(messaging.DeviceCmdMsgPayload(deviceCmd=0))
        instrument.nodeStatusInMsg.subscribeTo(self._instrument_cmd)
        storage = partitionedStorageUnit.PartitionedStorageUnit()
        storage.ModelTag = f"{self.name}_payload_storage"
        storage.storageCapacity = float(payload.capacity_bits)
        storage.addDataNodeToModel(instrument.nodeDataOutMsg)
        for target in payload.target:
            storage.addPartition(target.name)
        ctx.add_dyn(instrument)
        ctx.add_dyn(storage)
        self._instrument = instrument
        self._storage = storage
        self._storage_sub = storage.storageUnitDataOutMsg.addSubscriber()
        print(
            f"{self.name}: payload at {payload.rate_bps:g} bit/s into "
            f"{payload.capacity_bits:g} bit over {len(payload.target)} targets "
            f"({', '.join(t.name for t in payload.target)})",
            flush=True,
        )

    # ---- queries ---------------------------------------------------------------------

    @property
    def has_payload(self) -> bool:
        """Whether the scenario declares ``[payload.<vehicle>]`` for this vehicle."""
        return self._payload is not None

    def _failed_partition(self) -> int:
        """The 1-based partition a ``partition_fail`` fault holds, 0 without one."""
        state = self._faults.get("storage", {}).get("partition_fail")
        return int(state["value"]) if state is not None else 0

    def _producing(self) -> bool:
        return (
            self._payload_target > 0
            and self.powered("payload")
            and "stuck_off" not in self._faults.get("instrument", {})
        )

    def partition_bits(self) -> list[float]:
        """Data held per partition [bit], in target order; a failed partition holds none."""
        if self._payload is None:
            return []
        stored = list(self._storage_sub().storedData)
        failed = self._failed_partition()
        return [
            float(stored[i]) if i < len(stored) and i + 1 != failed else 0.0
            for i in range(len(self._payload.target))
        ]

    @property
    def payload(self) -> Payload | None:
        """The vehicle's ``[payload.<vehicle>]`` section, if declared."""
        return self._payload

    def payload_target(self) -> Target | None:
        """The target the instrument writes, while it collects."""
        if self._payload is None or not self._producing():
            return None
        return self._payload.target[self._payload_target - 1]

    def payload_facts(self) -> dict[str, Any]:
        """Collection, its target and the storage fill, for grading and the debrief."""
        if self._payload is None:
            return {}
        stored = sum(self.partition_bits())
        target = self.payload_target()
        return {
            "collecting": target is not None,
            "target": None if target is None else target.name,
            "storage_fill_percent": round(100.0 * stored / float(self._payload.capacity_bits), 4),
            "stored_bits": round(stored, 1),
            "failed_partition": self._failed_partition() or None,
        }

    # ---- commands ------------------------------------------------------------------

    def apply_payload_command(self, cmd: PayloadCommand) -> None:
        """Queue one command from the payload app for its tick boundary."""
        if cmd.frame < self._payload_frame:
            self._payload_stats["late"] += 1
        self._payload_queue.append(cmd)

    def _apply_payload(self, cmd: PayloadCommand) -> None:
        assert self._payload is not None
        if not 1 <= cmd.target <= len(self._payload.target):
            print(f"{self.name}: payload command for target {cmd.target} refused", flush=True)
            return
        name = self._payload.target[cmd.target - 1].name
        self._payload_stats["applied"] += 1
        if cmd.action == COLLECT:
            self._payload_target = cmd.target
            self._instrument.nodeDataName = name
        elif cmd.action == STOP:
            self._payload_target = 0
        elif cmd.action == FREE:
            held = self.partition_bits()[cmd.target - 1]
            freed = min(float(cmd.bits), held)
            if freed > 0.0:
                self._storage.setDataBuffer([name], [-freed])
        self._payload_log.append(
            {
                "t": self.sim_time_s,
                "action": ACTIONS.get(cmd.action, str(cmd.action)),
                "target": name,
            }
        )
        print(
            f"{self.name}: payload {ACTIONS.get(cmd.action, cmd.action)} {name} "
            f"at frame {self._payload_frame} (sim {self.sim_time_s:.1f} s)",
            flush=True,
        )

    # ---- the tick boundary -----------------------------------------------------------

    def payload_boundary(self) -> None:
        """Apply due commands and faults, then set the instrument for the next step."""
        self._payload_frame += 1
        if self._payload is None:
            return
        due = [c for c in self._payload_queue if c.frame + 1 <= self._payload_frame]
        self._payload_queue = [c for c in self._payload_queue if c.frame + 1 > self._payload_frame]
        for cmd in due:
            self._apply_payload(cmd)
        failed = self._failed_partition()
        if 1 <= failed <= len(self._payload.target):
            stored = list(self._storage_sub().storedData)
            held = float(stored[failed - 1]) if failed <= len(stored) else 0.0
            if held > 0.0:
                self._storage.setDataBuffer([self._payload.target[failed - 1].name], [-held])
        on = self._producing()
        self._instrument_cmd.write(messaging.DeviceCmdMsgPayload(deviceCmd=int(on)))

    # ---- telemetry -------------------------------------------------------------------

    def payload_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``PayloadState``: collection, power, failures and storage fill."""
        assert self._payload is not None, "payload_state_bytes without a payload"
        out = self._storage_sub()
        bits = self.partition_bits() + [0.0] * (MAX_TARGETS - len(self._payload.target))
        failed = self._failed_partition()
        return encode_container(
            "BSK_LINK/PayloadState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "Collecting": int(self._producing()),
                "Target": self._payload_target,
                "Powered": int(self.powered("payload")),
                "FailedMask": (1 << (failed - 1)) if failed >= 1 else 0,
                "DataRateBps": float(out.currentNetBaud),
                "StoredBits": float(sum(bits)),
                "CapacityBits": float(self._payload.capacity_bits),
                "PartitionBits": tuple(bits),
                "CommandsApplied": self._payload_stats["applied"],
            },
        )

    @property
    def payload_log(self) -> list[dict[str, Any]]:
        """Every payload command the world applied, in order."""
        return list(self._payload_log)
