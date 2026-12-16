"""CAM ground probe: command the cameras, compare commanded and actual state, check the store.

CAM_HK (commanded) and BSK_LINK_CAM_STATE_TLM (device) must agree except where
the app refuses a command. Modes: control, spam, record, pairs, store, snap.
"""

from __future__ import annotations

import argparse
import struct
import time

from codegen.eds2cosmos import build_eds
from codegen.eds_model import Packet
from sim.fcs_probe import wire_float
from sim.fleet import ports
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd

CAM_PACKETS = (
    "CAM_SET_CONFIG",
    "CAM_HK_TLM",
    "BSK_LINK_CAM_STATE_TLM",
    "BSK_LINK_CAM_STORAGE_TLM",
    "CAM_CMD",
)


class CamHk:
    """One decoded CAM_HK_TLM packet: the commanded camera state."""

    def __init__(self, pkt: bytes, model: Packet) -> None:
        """Decode CAM_HK_TLM."""

        def u(leaf: str) -> int:
            return model.wire_get(pkt, leaf)

        def f(leaf: str) -> float:
            return wire_float(pkt, model.byte_offset(leaf))

        self.cmds = u(".CommandCounter")
        self.errs = u(".CommandErrorCounter")
        self.shutter = u(".Shutter")
        self.camera_id = u(".CameraId")
        self.forwarded = u(".ConfigFramesForwarded")
        self.rate_cmd = f(".RenderRateCmd")
        self.recorded = u(".FramesRecorded")
        self.stored = u(".FramesStored")
        self.transferred = u(".FramesTransferred")
        self.snapshots_cmd = u(".SnapshotCmds")

    def __str__(self) -> str:
        """One readable line for the acceptance log."""
        return (
            f"hk: cmds={self.cmds} errs={self.errs} camera={self.camera_id} "
            f"cmd(shutter={self.shutter} rate={self.rate_cmd:g}) fwd={self.forwarded} "
            f"promises={self.recorded}/{self.stored}/{self.transferred} snaps={self.snapshots_cmd}"
        )


class CamState:
    """One decoded BSK_LINK_CAM_STATE_TLM packet: the actual camera state."""

    def __init__(self, pkt: bytes, model: Packet) -> None:
        """Decode BSK_LINK_CAM_STATE_TLM."""

        def u(leaf: str) -> int:
            return model.wire_get(pkt, leaf)

        self.sim_time_s = wire_float(pkt, model.byte_offset(".SimTimeS"))
        self.frame = u(".Frame")
        self.camera_id = u(".CameraId")
        self.shutter = u(".Shutter")
        self.rate = wire_float(pkt, model.byte_offset(".RenderRateS"))
        self.captured = u(".Captured")
        self.frames_recorded = u(".FramesRecorded")  # captures sent to the store
        self.snapshots = u(".Snapshots")  # triggered single captures

    def key(self) -> tuple[int, float]:
        """Return the (shutter, rate) pair that identifies a state transition."""
        return (self.shutter, round(self.rate, 6))

    def __str__(self) -> str:
        """One readable line for the acceptance log."""
        return (
            f"camstate t={self.sim_time_s:6.1f}s shutter={self.shutter} "
            f"rate={self.rate:g}s captured={self.captured} recorded={self.frames_recorded} "
            f"snaps={self.snapshots}"
        )


class CamStorage:
    """One decoded BSK_LINK_CAM_STORAGE_TLM packet: bsk_link's /cf/img totals."""

    def __init__(self, pkt: bytes, model: Packet) -> None:
        """Decode BSK_LINK_CAM_STORAGE_TLM."""
        self.sim_time_s = wire_float(pkt, model.byte_offset(".SimTimeS"))
        self.files_stored = model.wire_get(pkt, ".FilesStored")
        self.bytes_stored = model.wire_get(pkt, ".BytesStored")
        self.capacity_bytes = model.wire_get(pkt, ".CapacityBytes")
        self.capacity_files = model.wire_get(pkt, ".CapacityFiles")
        self.files_now = model.wire_get(pkt, ".FilesNow")
        self.used_bytes = model.wire_get(pkt, ".UsedBytes")
        self.generation = model.wire_get(pkt, ".Generation")
        self.files_evicted = model.wire_get(pkt, ".FilesEvicted")
        self.captures_lost = model.wire_get(pkt, ".CapturesLost")
        self.transfers_acked = model.wire_get(pkt, ".TransfersAcked")
        self.state = model.wire_get(pkt, ".State")

    def __str__(self) -> str:
        """One readable line for the acceptance log."""
        return (
            f"storage t={self.sim_time_s:6.1f}s files={self.files_stored} bytes={self.bytes_stored}"
        )

    def recorder_str(self) -> str:
        """Format the recorder capacity, usage and eviction counters on one line."""
        return (
            f"capacity={self.capacity_bytes}B/{self.capacity_files} files "
            f"now={self.files_now}/{self.capacity_files} used={self.used_bytes}B "
            f"gen={self.generation} evicted={self.files_evicted} "
            f"lost={self.captures_lost} acked={self.transfers_acked} state={self.state}"
        )


def set_config(model: Packet, seq: int, shutter: int, camera_id: int, rate_s: float) -> bytes:
    """Build a CAM_SET_CONFIG: u8 shutter, u8 camera id, 6 B pad, f64 seconds."""
    payload = struct.pack("<BB", shutter, camera_id) + b"\x00" * 6 + struct.pack("<d", rate_s)
    return build_cmd(model.msgid, 0, payload, seq=seq)


def snap(cmd_model: Packet, seq: int) -> bytes:
    """Build a CAM_CMD FC 2 SNAP trigger (header only, no payload)."""
    return build_cmd(cmd_model.msgid, 2, seq=seq)


def main(argv: list[str] | None = None) -> int:
    """Drive or watch one camera run and return the process exit code."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block")
    ap.add_argument(
        "--mode", choices=("control", "spam", "record", "pairs", "store", "snap"), default="spam"
    )
    ap.add_argument("--duration", type=float, default=56.0, help="wall seconds to watch")
    args = ap.parse_args(argv)
    block = ports(args.instance)

    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    missing = [name for name in CAM_PACKETS if name not in pkts]
    if missing:
        raise SystemExit(f"the schema has no {missing} - defs older than the app?")
    cfg_model, hk_model, cs_model, store_model = (
        pkts["CAM_SET_CONFIG"],
        pkts["CAM_HK_TLM"],
        pkts["BSK_LINK_CAM_STATE_TLM"],
        pkts["BSK_LINK_CAM_STORAGE_TLM"],
    )

    client = GroundClient(tlm_port=block.downlink, cmd_port=block.uplink)
    print(
        f"connected; CAM_SET_CONFIG=0x{cfg_model.msgid:04X} CAM_HK=0x{hk_model.msgid:04X} "
        f"CamState=0x{cs_model.msgid:04X} CamStorage=0x{store_model.msgid:04X} mode={args.mode}"
    )

    # Spam-mode schedule in wall seconds from connect (about sim seconds when paced).
    # The first close waits until the boot render stream has ended.
    sends = {
        20.0: ("accept-close", (0, 1, 4.0)),
        34.0: ("accept-reopen", (1, 1, 4.0)),
        40.0: ("refuse-zero", (1, 1, 0.0)),
        41.0: ("refuse-shutter", (2, 1, 2.0)),
        42.0: ("ghost-camera", (1, 7, 2.0)),
        45.0: ("accept-restore", (1, 1, 2.0)),
    }
    # Two-camera schedule: camera 2 closes and reopens while camera 1 holds a
    # different setting, so commands to one camera must not affect the other.
    sends_pairs = {
        18.0: ("cam2-open", (1, 2, 3.0)),
        28.0: ("cam1-fast", (1, 1, 2.5)),
        38.0: ("cam2-close", (0, 2, 3.0)),
        46.0: ("cam2-reopen", (1, 2, 3.0)),
    }
    if args.mode == "pairs":
        sends = sends_pairs
    # Snap schedule: the scenario stores only triggered captures (record_mode = "snap").
    # One trigger fires while streaming, one after the shutter closes; a trigger on a
    # closed shutter opens it for one frame and closes it again.
    sends_snap = {8.0: ("stream-open", (1, 1, 1.0)), 48.0: ("shutter-close", (0, 1, 1.0))}
    pulses = {30.0: "pulse-open-leg", 55.0: "pulse-closed-leg"}
    sent: list[str] = []

    t0 = time.monotonic()
    hk_seen = 0
    cs_seen = 0
    last_hk: CamHk | None = None
    last_cs: CamState | None = None
    last_store: CamStorage | None = None
    store_seen = 0
    transitions: list[CamState] = []  # distinct (shutter, rate) states, in order
    by_id: dict[int, CamState] = {}  # latest device state per camera (pairs)
    trans_by_id: dict[int, list[CamState]] = {}  # per-camera transitions (pairs)
    closed_window: list[tuple[float, int]] = []  # (t, captured) while shutter closed
    last_poll = 0.0
    seq = 0

    deadline = t0 + args.duration
    try:
        while time.monotonic() < deadline:
            now = time.monotonic() - t0
            if args.mode in ("spam", "pairs"):
                for at, (label, (shutter, camera_id, rate)) in sends.items():
                    if now >= at and label not in sent:
                        client.send_packet(set_config(cfg_model, seq, shutter, camera_id, rate))
                        seq += 1
                        sent.append(label)
                        print(
                            f"t={now:5.1f}s sent CAM_SET_CONFIG shutter={shutter} "
                            f"camera={camera_id} rate={rate:g} ({label})"
                        )
            if args.mode == "snap":
                for at, (label, (shutter, camera_id, rate)) in sends_snap.items():
                    if now >= at and label not in sent:
                        client.send_packet(set_config(cfg_model, seq, shutter, camera_id, rate))
                        seq += 1
                        sent.append(label)
                        print(
                            f"t={now:5.1f}s sent CAM_SET_CONFIG shutter={shutter} "
                            f"camera={camera_id} rate={rate:g} ({label})"
                        )
                for at, label in pulses.items():
                    if now >= at and label not in sent:
                        before = (
                            f"captured={last_cs.captured} recorded={last_cs.frames_recorded}"
                            if last_cs
                            else "cold"
                        )
                        client.send_packet(snap(pkts["CAM_CMD"], seq))
                        seq += 1
                        sent.append(label)
                        print(f"t={now:5.1f}s sent CAM_CMD SNAP ({label}) {before}")
            if args.mode in ("spam", "record", "pairs", "store", "snap") and now - last_poll >= 2.0:
                client.send_packet(build_cmd(pkts["CAM_SEND_HK"].msgid, 0))
                last_poll = now

            pkt = client.recv_packet(min(deadline, time.monotonic() + 0.5))
            if pkt is None:
                continue
            msgid = int.from_bytes(pkt[:2], "big")
            if msgid == hk_model.msgid:
                hk_seen += 1
                last_hk = CamHk(pkt, hk_model)
                print(f"t={now:5.1f}s {last_hk}")
            elif msgid == cs_model.msgid:
                cs_seen += 1
                state = CamState(pkt, cs_model)
                if args.mode == "pairs":
                    # Track transitions per camera id.
                    by_id[state.camera_id] = state
                    per_camera = trans_by_id.setdefault(state.camera_id, [])
                    if not per_camera or per_camera[-1].key() != state.key():
                        per_camera.append(state)
                        print(f"t={now:5.1f}s cam{state.camera_id}: {state}")
                if not transitions or transitions[-1].key() != state.key():
                    transitions.append(state)
                    if args.mode != "pairs":
                        print(f"t={now:5.1f}s {state}")
                if state.shutter == 0:
                    closed_window.append((state.sim_time_s, state.captured))
                if args.mode == "snap" and (
                    last_cs is None or state.snapshots != last_cs.snapshots
                ):
                    # Log the delivery time of each triggered capture.
                    print(f"t={now:5.1f}s pulse witness: {state}")
                last_cs = state
            elif msgid == store_model.msgid:
                store_seen += 1
                index = CamStorage(pkt, store_model)
                if last_store is None or (
                    index.files_stored,
                    index.captures_lost,
                    index.files_evicted,
                ) != (last_store.files_stored, last_store.captures_lost, last_store.files_evicted):
                    print(f"t={now:5.1f}s {index}")
                last_store = index
    finally:
        client.close()

    reasons: list[str] = []
    if last_cs is None:
        reasons.append("no CamState frame ever arrived: the device view is deaf")

    if args.mode == "control":
        if cs_seen < 10:
            reasons.append(f"control leg barely heard the link: {cs_seen} CamState frames")
        if transitions and not all(key == (1, 2.0) for key in (t.key() for t in transitions)):
            reasons.append(
                f"control leg saw device transitions it never commanded: "
                f"{[str(t) for t in transitions]}"
            )
        if last_cs is not None and last_cs.captured < 10:
            reasons.append(
                f"camera never streamed: captured={last_cs.captured} after {args.duration:g}s"
            )
        result = "CAM CONTROL OK" if not reasons else "CAM CONTROL FAILED"
    elif args.mode == "record":
        # No commands: recording is configured by record_rate in the scenario TOML.
        # CamState.recorded, CamStorage and CAM_HK must all show it.
        keys = []
        if last_store is None:
            reasons.append("no CamStorage frame ever arrived: the index is deaf")
        if last_hk is None:
            reasons.append("no CAM_HK ever arrived: the four-number report is deaf")
        if last_cs is not None and last_cs.frames_recorded < 1:
            reasons.append("the store outlet never sent a capture (recorded stayed 0)")
        if last_store is not None:
            if last_store.files_stored < 1:
                reasons.append("no image file completed under /cf/img")
            if last_store.bytes_stored < 1:
                reasons.append("the index counted a file with no bytes")
        if last_hk is not None:
            if last_hk.recorded < 1:
                reasons.append(f"CAM_HK recorded stuck at {last_hk.recorded}")
            if last_store is not None and last_hk.stored != last_store.files_stored:
                reasons.append(
                    f"CAM_HK stored={last_hk.stored} disagrees with the index "
                    f"{last_store.files_stored}"
                )
            if last_hk.transferred != 0:
                reasons.append(
                    "FramesTransferred moved without a transfer: that is a lie, not a feature"
                )
        result = "CAM RECORD OK" if not reasons else "CAM RECORD FAILED"
    elif args.mode == "store":
        # The scenario sizes a tiny recorder: files must be stored, the capacity
        # must refuse captures, and with no transfers nothing may be evicted or acked.
        if last_store is None:
            reasons.append("no CamStorage frame ever arrived: the index is deaf")
        else:
            print(f"final recorder: {last_store.recorder_str()}")
            if last_store.state == 3:
                reasons.append(
                    "state 3: the craft ran unclaimed - the scenario's size "
                    "never reached the binary"
                )
            if last_store.capacity_bytes <= 0 or last_store.capacity_files <= 0:
                reasons.append(
                    f"capacity {last_store.capacity_bytes}B/{last_store.capacity_files}: "
                    "the declared recorder did not arrive on the wire"
                )
            if last_store.files_stored < 1:
                reasons.append(
                    "not one file landed: the outlet was closed, the store was never tested"
                )
            if last_store.captures_lost < 1:
                reasons.append(
                    f"a recorder bounded at {last_store.capacity_files} files refused nothing "
                    "in the whole flight: the bound is decoration"
                )
            if last_store.files_now > last_store.capacity_files:
                reasons.append(
                    f"files_now={last_store.files_now} exceeds the declared cap "
                    f"{last_store.capacity_files}"
                )
            if last_store.files_evicted > last_store.files_stored + last_store.files_now:
                reasons.append(
                    f"recycled {last_store.files_evicted}, but only {last_store.files_stored} "
                    f"landed and {last_store.files_now} stand: a deletion out of nothing"
                )
            # evicted > 0 with acked == 0 is allowed: acks can carry over from a previous boot.
            if last_store.transfers_acked != 0:
                reasons.append(
                    "a class 1 completion was counted as report: 'sent' is not 'received'"
                )
            if last_store.state != 2:
                reasons.append(
                    f"state ended at {last_store.state}, want 2: a refused recorder reports FULL"
                )
            if last_hk is None:
                reasons.append(
                    "no CAM_HK ever arrived: no housekeeping to cross-check the index against"
                )
            elif last_store is not None:
                if last_hk.stored != last_store.files_stored:
                    reasons.append(
                        f"CAM_HK stored={last_hk.stored} disagrees with the index "
                        f"{last_store.files_stored}"
                    )
                if last_hk.transferred != 0:
                    reasons.append(
                        "FramesTransferred moved with no request flown: a lie, not a feature"
                    )
            if last_cs is not None:
                # Refused captures are a subset of recorded-minus-stored.
                diverged = last_cs.frames_recorded - last_store.files_stored
                if last_store.captures_lost > diverged:
                    reasons.append(
                        f"CapturesLost={last_store.captures_lost} exceeds the recorded-vs-stored "
                        f"divergence {diverged}: the loss is counted twice"
                    )
        result = "CAM STORE OK" if not reasons else "CAM STORE FAILED"
    elif args.mode == "snap":
        # Two triggers sent, two captures delivered, two files stored, and nothing else.
        # A trigger on a closed shutter must leave it closed.
        if last_cs is None or last_store is None or last_hk is None:
            reasons.append("the pulse leg went deaf on the device, index, or HK view")
        else:
            if last_hk.snapshots_cmd != 2:
                reasons.append(f"the leg sent 2 pulses; CAM_HK counted {last_hk.snapshots_cmd}")
            if last_cs.snapshots != 2:
                reasons.append(
                    f"the sim delivered {last_cs.snapshots} snapshots against "
                    f"{last_hk.snapshots_cmd} asks: a pulse went uncounted or conjured"
                )
            if last_store.files_stored != 2:
                reasons.append(
                    f"only pulses may land on this bench: store holds "
                    f"{last_store.files_stored} files, want exactly 2"
                )
            if last_cs.shutter != 0:
                reasons.append(
                    "the closed-leg pulse left the shutter open: the restore is required"
                )
        result = "CAM SNAP OK" if not reasons else "CAM SNAP FAILED"
    elif args.mode == "pairs":
        # Both cameras report independently and a command to one never changes the other.
        if not {1, 2} <= set(by_id):
            reasons.append(f"the device view never showed both cameras: ids={sorted(by_id)}")
        for cam_id, state in sorted(by_id.items()):
            if state.captured < 1:
                reasons.append(f"camera {cam_id} never streamed: captured={state.captured}")
        cam1, cam2 = by_id.get(1), by_id.get(2)
        if cam1 is not None and cam1.key() != (1, 2.5):
            reasons.append(
                f"camera 1 ended at {cam1.key()}, want (1, 2.5): the fast cadence did not stick"
            )
        if cam2 is not None and cam2.key() != (1, 3.0):
            reasons.append(f"camera 2 ended at {cam2.key()}, want (1, 3.0) after the reopen")
        if any(state.key()[0] == 0 for state in trans_by_id.get(1, [])):
            reasons.append("camera 1's shutter closed: a command aimed at camera 2 edited camera 1")
        if last_hk is None:
            reasons.append("no CAM_HK ever arrived: the commanded view is deaf")
        else:
            if last_hk.errs != 0:
                reasons.append(f"the pairs leg refused {last_hk.errs} well-formed orders")
            if last_hk.camera_id != 2:
                reasons.append(f"the commanded camera ended at {last_hk.camera_id}, want 2")
            # CAM_HK reports the last commanded camera; its CamState must match exactly.
            if cam2 is not None and (last_hk.shutter, round(last_hk.rate_cmd, 3)) != cam2.key():
                reasons.append(
                    f"per-camera divergence: CAM_HK commands {last_hk.shutter}/"
                    f"{last_hk.rate_cmd:g} while camera 2 confirms {cam2.key()}"
                )
        result = "CAM PAIRS OK" if not reasons else "CAM PAIRS FAILED"
    else:
        if last_hk is None:
            reasons.append("no CAM_HK ever arrived: the commanded view is deaf")
        else:
            if last_hk.cmds < 4:
                reasons.append(f"accepted commands stuck at {last_hk.cmds} (expected >= 4)")
            if last_hk.errs < 2:
                reasons.append(f"refusals stuck at {last_hk.errs} (expected >= 2)")
            if last_hk.forwarded < 4:
                reasons.append(f"only {last_hk.forwarded} configs egressed (expected >= 4)")
            if last_hk.camera_id != 1:
                reasons.append(
                    f"the commanded camera ended at {last_hk.camera_id}, not 1 (restore lost)"
                )
            if (last_hk.shutter, round(last_hk.rate_cmd, 3)) != (1, 2.0):
                reasons.append(
                    f"final commanded state is {last_hk.shutter}/{last_hk.rate_cmd}, want 1/2.0"
                )
            if (last_hk.recorded, last_hk.stored, last_hk.transferred) != (0, 0, 0):
                reasons.append(
                    "a witness counter moved without its mechanism: that is a lie, not a feature"
                )
        keys = [t.key() for t in transitions]
        for want, where in ((0, 4.0), (1, 4.0), (1, 2.0)):
            if (want, where) not in keys:
                reasons.append(
                    f"device never confirmed shutter={want} rate={where}: a command was lost"
                )
        if keys and keys[-1] != (1, 2.0):
            reasons.append(f"device ended at {keys[-1]}, not the restored (1, 2.0)")
        if len(closed_window) >= 2:
            delta = closed_window[-1][1] - closed_window[0][1]
            if delta > 1:
                reasons.append(
                    f"the camera captured {delta} frames while the shutter was closed "
                    "(a closed shutter that still streams is a fake)"
                )
        else:
            reasons.append("the close window never reached the device view at all")
        result = "CAM COMMAND OK" if not reasons else "CAM COMMAND FAILED"

    states_txt = keys if args.mode == "spam" else "watched"
    print(f"camstate frames={cs_seen} hk frames={hk_seen} states={states_txt}")
    for why in reasons:
        print(f"  reason: {why}")
    print(result)
    return 0 if not reasons else 1


if __name__ == "__main__":
    raise SystemExit(main())
