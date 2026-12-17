"""Ground-client test driver: a COSMOS-role client against the gs_tcp gateway.

Reads telemetry on :5050 and sends an EDS-built OBC NOOP on :5051, checking EVS
and the command counter; commands sent to the telemetry port must be refused.
"""

from __future__ import annotations

import socket
import time
from pathlib import Path

from codegen.eds2cosmos import build_eds

REPO = Path(__file__).resolve().parents[1]
CFS = REPO / "cfs_mission/cFS"
MISSION_DEFS = REPO / "cfs_mission/mission/orrery_defs/eds"

OBC_NOOP_EID = 2  # obc_hk_events.h OBC_HK_NOOP_INF_EID
OBC_NOOP_FC = 0
GS_TCP_STRAY_RX_EID = 8  # gs_tcp_events.h GS_TCP_STRAY_RX_ERR_EID


def cfs_checksum(header_and_body_wo_checksum: bytes) -> int:
    """Return the cFE command checksum: 0xFF XOR every byte, so a valid packet folds to 0.

    Matches cfe_msg_sechdr_checksum.c; SC validates stored ATS commands the same way.
    """
    chksum = 0xFF
    for byte in header_and_body_wo_checksum:
        chksum ^= byte
    return chksum


def build_cmd(msgid: int, funccode: int, payload: bytes = b"", seq: int = 0) -> bytes:
    """Assemble a cFS command: CCSDS primary + FC + checksum + payload."""
    body = bytearray([funccode, 0])
    body += payload
    length = len(body) - 1  # octets after primary header, minus 1
    head = msgid.to_bytes(2, "big") + (0x4000 | seq).to_bytes(2, "big") + length.to_bytes(2, "big")
    packet = bytearray(head) + body
    packet[7] = cfs_checksum(bytes(packet[:7]) + bytes(packet[8:]))
    return bytes(packet)


class GroundClient:
    """CCSDS-over-TCP client for one spacecraft's ground link.

    Frames go out unnumbered: the ground station (``sim/link_emulator.py``) puts the
    vehicle's ground command count on each one, whichever client sent it.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        tlm_port: int = 5050,
        cmd_port: int = 5051,
        resync_msgid: int | None = None,
    ) -> None:
        """Connect the downlink and uplink sessions; ``resync_msgid`` resyncs at once."""
        self.tlm = socket.create_connection((host, tlm_port), timeout=5)
        self.tlm.settimeout(1.0)
        self.cmd = socket.create_connection((host, cmd_port), timeout=5)
        self.tlm_port = tlm_port
        self._buf = b""
        self.sent = 0  # frames sent on this session
        if resync_msgid is not None:
            self.resync(resync_msgid)

    def close(self) -> None:
        """Close both TCP sessions."""
        self.tlm.close()
        self.cmd.close()

    def recv_packet(self, deadline: float) -> bytes | None:
        """Return the next complete CCSDS packet, or None at the deadline."""
        while time.monotonic() < deadline:
            if len(self._buf) >= 6:
                total = int.from_bytes(self._buf[4:6], "big") + 7
                if len(self._buf) >= total:
                    pkt, self._buf = self._buf[:total], self._buf[total:]
                    return bytes(pkt)
            try:
                chunk = self.tlm.recv(65536)
            except TimeoutError:
                continue
            if not chunk:
                raise ConnectionError("gs_tcp closed the connection")
            self._buf += chunk
        return None

    def send_packet(self, data: bytes) -> None:
        """Send one CCSDS command packet; the station numbers it."""
        self.cmd.sendall(data)
        self.sent += 1

    def resync(self, msgid: int) -> None:
        """Send GS_TCP_RESYNC: the count the station puts on it becomes the vehicle's baseline."""
        self.send_packet(build_cmd(msgid, 0))

    def send_on_downlink(self, data: bytes) -> None:
        """Send a command frame to the telemetry port, which must refuse it."""
        self.tlm.sendall(data)


def main() -> int:
    """Run the ground round trip and return the process exit code."""
    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    obc_cmd = pkts["OBC_CMD"]
    obc_tlm = pkts["OBC_HK_TLM"]
    evs_evt = pkts["CFE_EVS_LONG_EVENT_MSG"]

    app_off = evs_evt.byte_offset(".AppName")
    eid_off = evs_evt.byte_offset(".EventID")
    msg_off = evs_evt.byte_offset(".Message")

    client = GroundClient()
    print(f"connected to gs_tcp, OBC_CMD msgid=0x{obc_cmd.msgid:04X}")

    seen_msgids: dict[int, int] = {}
    noop_event = False
    counter_before: int | None = None
    counter_after: int | None = None
    sent = False
    # OBC_HK_TLM arrives every second and its CommandCounter moves only on a ground NOOP.
    deadline = time.monotonic() + 60.0

    while time.monotonic() < deadline and not (noop_event and counter_after):
        pkt = client.recv_packet(min(deadline, time.monotonic() + 1.0))
        if pkt is None:
            continue
        msgid = int.from_bytes(pkt[:2], "big")
        seen_msgids[msgid] = seen_msgids.get(msgid, 0) + 1

        if msgid == obc_tlm.msgid:
            value = obc_tlm.wire_get(pkt, ".CommandCounter")
            if not sent:
                counter_before = value
            # The first packet after sending can predate the command.
            elif counter_after is None and counter_before is not None and value != counter_before:
                counter_after = value

        if not sent:
            # Send the NOOP only after a baseline counter is known.
            if counter_before is not None and len(seen_msgids) >= 3:
                client.send_packet(build_cmd(obc_cmd.msgid, OBC_NOOP_FC))
                sent = True
                print("sent OBC NOOP via uplink :5051")
            continue

        if msgid == evs_evt.msgid:
            # payload is little-endian
            app = pkt[app_off : app_off + 20].split(b"\x00")[0].decode(errors="replace")
            eid = int.from_bytes(pkt[eid_off : eid_off + 2], "little")
            text = pkt[msg_off:].split(b"\x00")[0].decode(errors="replace")
            if app == "OBC_HK" and eid == OBC_NOOP_EID:
                noop_event = True
                print(f"EVS event via TCP: [{app}/{eid}] {text}")

    # A command sent to the telemetry port must not execute and must raise one EVS event.
    stray_complaint = False
    stray_freeze_checked = False
    if counter_after is not None:
        client.send_on_downlink(build_cmd(obc_cmd.msgid, OBC_NOOP_FC, seq=1))
        print("sent OBC NOOP via downlink :5050 (must be refused)")
        stray_deadline = time.monotonic() + 30.0
        while time.monotonic() < stray_deadline and not (stray_complaint and stray_freeze_checked):
            pkt = client.recv_packet(min(stray_deadline, time.monotonic() + 1.0))
            if pkt is None:
                continue
            msgid = int.from_bytes(pkt[:2], "big")
            if msgid == obc_tlm.msgid:
                value = obc_tlm.wire_get(pkt, ".CommandCounter")
                stray_freeze_checked = True
                if value > counter_after:
                    print(f"DOWNLINK INJECTED A COMMAND: counter {counter_after} -> {value}")
                    counter_after = value  # fail below
            if msgid == evs_evt.msgid:
                app = pkt[app_off : app_off + 20].split(b"\x00")[0].decode(errors="replace")
                eid = int.from_bytes(pkt[eid_off : eid_off + 2], "little")
                if app == "GS_TCP" and eid == GS_TCP_STRAY_RX_EID:
                    stray_complaint = True
                    text = pkt[msg_off:].split(b"\x00")[0].decode(errors="replace")
                    print(f"EVS complaint via TCP: [{app}/{eid}] {text}")

    client.close()

    distinct = sorted(seen_msgids)
    print(
        f"distinct msgids streamed: {len(distinct)} -> "
        + ", ".join(f"0x{m:04X}(n={seen_msgids[m]})" for m in distinct[:12])
    )
    ok = (
        noop_event
        and counter_after is not None
        and counter_before is not None  # for the type checker
        and len(distinct) >= 3
        and counter_after == counter_before + 1
        and stray_complaint
        and stray_freeze_checked
    )
    print(f"counter {counter_before} -> {counter_after}; noop event packet received: {noop_event}")
    print(f"downlink-port command refused with EVS complaint: {stray_complaint}")
    print("GROUND ROUND TRIP OK" if ok else "GROUND ROUND TRIP FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
