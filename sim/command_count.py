"""Ground command count check: two ground clients share the station's one count per vehicle.

The ground station (``sim/link_emulator.py``) numbers every uplink frame; the spacecraft
accepts a frame only when its count is the vehicle count plus one. Two clients on the
same uplink port, as COSMOS and a scripted session are, interleave commands and every one
is accepted; a ``GS_TCP_RESYNC`` from either re-baselines the count and nothing is refused.

    uv run python -m sim.command_count [--instance N]
"""

from __future__ import annotations

import argparse
import time

from codegen.eds2cosmos import build_eds
from codegen.eds_model import Packet
from sim.fcs_probe import FrameLog
from sim.fleet import ports
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd
from sim.scheduled_flight import FcsCounters

FCS_NOOP_FC = 0  # fcs_app.h: FC 0 NOOP
FCS_ENABLE_FC = 1  # fcs_app.h: FC 1 ENABLE
SEND_VCC_FC = 1  # gs_tcp.xml: request one GS_TCP_VCC_TLM packet
SETTLE = 3.0  # wall seconds for a command to land
NOOPS = 4  # NOOPs each client sends


def _vcc(pkt: bytes, vcc_tlm: Packet) -> dict[str, int]:
    """Decode the counters of one GS_TCP_VCC_TLM packet."""
    names = ("Vcc", "Accepted", "RejectedTagged", "RejectedBare", "Resyncs")
    return {name: int(vcc_tlm.wire_get(pkt, f".{name}") or 0) for name in names}


def main(argv: list[str] | None = None) -> int:
    """Run the shared-count check and return the process exit code."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to address")
    ap.add_argument("--duration", type=float, default=90.0, help="wall seconds to allow")
    args = ap.parse_args(argv)
    block = ports(args.instance)

    pkts = {p.name: p for p in build_eds(CFS, MISSION_DEFS).packets()}
    fcs_cmd, gs_cmd = pkts["FCS_CMD"], pkts["GS_TCP_CMD"]
    vcc_tlm, fcs_hk = pkts["GS_TCP_VCC_TLM"], pkts["FCS_HK_TLM"]
    scripted = GroundClient(tlm_port=block.downlink, cmd_port=block.uplink)
    operator = GroundClient(tlm_port=block.downlink, cmd_port=block.uplink)
    log = FrameLog(pkts)
    rows: list[dict[str, int]] = []
    counters: FcsCounters | None = None
    deadline = time.monotonic() + args.duration

    def listen(seconds: float) -> None:
        nonlocal counters
        until = min(deadline, time.monotonic() + seconds)
        while time.monotonic() < until:
            pkt = scripted.recv_packet(until)
            if pkt is None:
                continue
            msgid = int.from_bytes(pkt[:2], "big")
            log.feed(msgid, pkt)
            if msgid == vcc_tlm.msgid:
                rows.append(_vcc(pkt, vcc_tlm))
            elif msgid == fcs_hk.msgid:
                counters = FcsCounters(pkt, fcs_hk)

    def row() -> dict[str, int] | None:
        seen = len(rows)
        scripted.send_packet(build_cmd(gs_cmd.msgid, SEND_VCC_FC))
        listen(SETTLE)
        return rows[-1] if len(rows) > seen else None

    try:
        while log.sensor_count < 3 and time.monotonic() < deadline:
            listen(1.0)
        operator.resync(pkts["GS_TCP_RESYNC"].msgid)
        listen(SETTLE)
        base = row()
        if base is None:
            print("COMMAND COUNT FAILED: no GS_TCP_VCC_TLM answered SEND_VCC")
            return 1
        for _ in range(NOOPS):
            scripted.send_packet(build_cmd(fcs_cmd.msgid, FCS_NOOP_FC))
            operator.send_packet(build_cmd(fcs_cmd.msgid, FCS_NOOP_FC))
        listen(SETTLE)
        scripted.resync(pkts["GS_TCP_RESYNC"].msgid)
        operator.send_packet(build_cmd(fcs_cmd.msgid, FCS_NOOP_FC))
        listen(SETTLE)
        end = row()
    finally:
        scripted.close()
        operator.close()
    if end is None:
        print("COMMAND COUNT FAILED: no GS_TCP_VCC_TLM after the commands")
        return 1
    # Both clients' NOOPs, the operator's NOOP after the resync and the SEND_VCC requests.
    want_accepted = 2 * NOOPS + 1 + 1
    refused = end["RejectedTagged"] - base["RejectedTagged"]
    accepted = end["Accepted"] - base["Accepted"]
    print(f"vcc {base['Vcc']} -> {end['Vcc']}, accepted +{accepted}, refused +{refused}")
    if refused or end["RejectedBare"] != base["RejectedBare"]:
        print("COMMAND COUNT FAILED: the spacecraft refused a command the station numbered")
        return 1
    if accepted < want_accepted or end["Resyncs"] != base["Resyncs"] + 1:
        print(
            f"COMMAND COUNT FAILED: accepted +{accepted} (want {want_accepted}), "
            f"resyncs {base['Resyncs']} -> {end['Resyncs']} (want one more)"
        )
        return 1
    print("COMMAND COUNT OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
