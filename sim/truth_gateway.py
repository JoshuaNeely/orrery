"""Truth relay: forwards one vehicle's Basilisk truth to ground clients.

Subscribes to the simulation's ZMQ truth channel (``:5590+20N``) and serves a
length-framed TCP stream on the vehicle's truth port (``5150+2N``). Telemetry
only: nothing is forwarded out of contact, and inbound bytes are ignored.
"""

from __future__ import annotations

import argparse
import os
import select
import signal
import socket
import struct
import sys
import time

import zmq

from codegen.eds2cosmos import (
    TRUTH_CONTACT_PACKET_ID,
    TRUTH_HEADER_BYTES,
    TRUTH_LINK_PACKET_ID,
    TRUTH_PACKET_ID,
)
from sim.fleet import Ports, ports
from sim.lockstep import TOPIC_TRUTH, TOPIC_TRUTH_CONTACT

assert TRUTH_HEADER_BYTES == 4  # length field counts octets after the 4-byte header

HEARTBEAT_S = 30.0
CONTACT_FMT = "<dQQdd" + "ddddQ"  # contact state + RF link budget, 80 B
CONTACT_BYTES = struct.calcsize(CONTACT_FMT)
LINK_STATE_FMT = "<QQQdQQ"  # BSK_LINK/LinkState, field order of the EDS container

# Packet id per ZMQ topic; frames on any other topic are dropped and logged.
PACKET_IDS = {TOPIC_TRUTH: TRUTH_PACKET_ID, TOPIC_TRUTH_CONTACT: TRUTH_CONTACT_PACKET_ID}

# Out-of-contact reason codes, matching the EDS <States>; unknown codes count as no contact.
DARK_WORDS = {0: "LINK", 1: "BELOW HORIZON", 2: "BELOW MARGIN"}


def in_contact(contact_seen: bool, dark_code: int, bypass: bool) -> bool:
    """Return True when frames may pass: no contact row yet, code 0 (LINK), or bypassed.

    Mirrors the gs_tcp contact rule in C; the two must stay identical.
    """
    return (not contact_seen) or dark_code == 0 or bypass


def read_contact_flag(path: str) -> tuple[bool, bool]:
    """Read the bypass flag file and return (force, present).

    A missing file leaves the environment setting in force; an unparsable file means enforce.
    """
    if not path:
        return False, False
    try:
        first = open(path, encoding="utf-8").readline().split()
    except OSError:
        return False, False
    return (first[0] == "force-link") if first else False, True


def pack_link_state(
    force_linked: bool,
    source: int,
    last_visible: bool,
    result_sim_time_s: float,
    rows_seen: int,
    frames_dropped: int,
) -> bytes:
    """Encode the LINK_STATE_TLM payload in ``BSK_LINK/LinkState`` field order."""
    return struct.pack(
        LINK_STATE_FMT,
        1 if force_linked else 0,
        source,
        1 if last_visible else 0,
        result_sim_time_s,
        rows_seen,
        frames_dropped,
    )


def build_frame(payload: bytes, packet_id: int = TRUTH_PACKET_ID) -> bytes:
    """Frame a payload as [id][reserved][u16 BE length][payload].

    The length counts octets after the 4-byte header, as COSMOS's length protocol expects.
    """
    return struct.pack(">BBH", packet_id, 0, len(payload)) + payload


class TruthGateway:
    """One ZMQ subscriber in, N TCP clients out, per vehicle."""

    def __init__(self, instance: int, name: str = "", block: Ports | None = None) -> None:
        """Bind the truth TCP port and connect the ZMQ truth PUB of ``block`` or the instance."""
        block = block or ports(instance)
        self.label = name or f"instance{instance}"
        self.frames = 0
        self.stray_bytes = 0
        self.stray_warned = False
        self.slow_drops = 0
        self._stopping = False
        self.unknown_topics: set[bytes] = set()

        # Contact state, same rule as gs_tcp.
        self.flag_path = os.environ.get("ORRERY_LINK_CONTACT_FILE", "")
        self.bypass = os.environ.get("ORRERY_LINK_CONTACT", "") == "force-link"
        self.bypass_source = 1 if self.bypass else 0  # 0 default, 1 env, 2 file
        self.contact_seen = False
        self.visible = False
        self.dark_code = 0
        self.result_sim_time_s = 0.0
        self.rows_seen = 0
        self.frames_dropped = 0
        self._last_flag_check = 0.0
        self._last_link_emit = 0.0
        self._short_row_warned = False

        self._context = zmq.Context.instance()
        self._sub = self._context.socket(zmq.SUB)
        self._sub.connect(f"tcp://127.0.0.1:{block.truth}")
        # Subscribe to all topics: "TRUTH" is a prefix of "TRUTH_CONTACT", so a
        # prefix filter would deliver contact frames twice. PACKET_IDS routes them.
        self._sub.setsockopt(zmq.SUBSCRIBE, b"")

        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind(("0.0.0.0", block.truth_tcp))
        self._server.listen(4)
        self._server.setblocking(False)

        self._poller = select.poll()
        self._poller.register(self._server.fileno(), select.POLLIN)
        # The SUB socket is drained in _drain_sub, not fd-polled.
        self._clients: dict[int, socket.socket] = {}
        self._log(
            f"truth gateway up: zmq tcp://127.0.0.1:{block.truth} -> "
            f"tcp 0.0.0.0:{block.truth_tcp} (telemetry-only); link contact "
            f"{'FORCE-LINK' if self.bypass else 'enforce'} boot, flag file "
            f"{self.flag_path or 'unset'} (arms only on a contact row)"
        )

    def _log(self, message: str) -> None:
        print(f"[truth {self.label}] {message}", flush=True)

    def _accept(self) -> None:
        try:
            client, addr = self._server.accept()
        except OSError:
            return
        client.setblocking(False)
        self._clients[client.fileno()] = client
        self._poller.register(client.fileno(), select.POLLIN)
        self._log(f"truth client connected from {addr} ({len(self._clients)} now)")

    def _drop(self, fd: int) -> None:
        client = self._clients.pop(fd, None)
        if client is None:
            return
        try:
            self._poller.unregister(fd)
        except (KeyError, OSError):
            pass
        try:
            client.close()
        except OSError:
            pass

    def _serve_client_read(self, fd: int) -> None:
        """Read and discard inbound bytes on the truth port."""
        client = self._clients[fd]
        try:
            data = client.recv(4096)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            self._log("truth client disconnected")
            self._drop(fd)
            return
        if data:
            self.stray_bytes += len(data)
            if not self.stray_warned:
                self.stray_warned = True
                self._log(
                    f"REFUSING {len(data)} inbound bytes on the truth port: "
                    "this interface is telemetry-only (no truth uplink exists)"
                )
        elif not data:
            self._log("truth client disconnected")
            self._drop(fd)

    def _broadcast(self, frame: bytes) -> None:
        """Send one frame to every client, whole or not at all.

        A client whose socket buffer is full is dropped, since a partial send
        would desynchronize its stream.
        """
        for fd in list(self._clients):
            try:
                self._clients[fd].sendall(frame)
            except (BlockingIOError, InterruptedError):
                self.slow_drops += 1
                self._log(
                    f"dropping slow truth client fd={fd}: its buffer filled "
                    "mid-frame; a partial stream is worse than no stream"
                )
                self._drop(fd)
            except OSError as exc:
                self._log(f"broadcast to fd={fd} failed: {exc}; dropping")
                self._drop(fd)

    def _open(self) -> bool:
        return in_contact(self.contact_seen, self.dark_code, self.bypass)

    def _emit_link_state(self) -> None:
        """Send the contact state packet, only while in contact."""
        self._last_link_emit = time.monotonic()
        self._broadcast(
            build_frame(
                pack_link_state(
                    self.bypass,
                    self.bypass_source,
                    self.visible,
                    self.result_sim_time_s,
                    self.rows_seen,
                    self.frames_dropped,
                ),
                TRUTH_LINK_PACKET_ID,
            )
        )

    def _service_contact(self) -> None:
        """Re-read the bypass flag about once a second and send the periodic contact state."""
        now = time.monotonic()
        if now - self._last_flag_check >= 1.0:
            self._last_flag_check = now
            force, present = read_contact_flag(self.flag_path)
            if present and force != self.bypass:
                self.bypass = force
                self.bypass_source = 2
                self._log(
                    f"CONTACT bypass {'ENGAGED' if force else 'released'} (flag file): "
                    + (
                        "comms forced while the horizon may disagree"
                        if force
                        else "back to the result"
                    )
                )
                if self._open():
                    self._emit_link_state()  # report a bypass change immediately
        if self.contact_seen and self._open() and now - self._last_link_emit >= HEARTBEAT_S:
            self._emit_link_state()

    def _note_contact_row(self, payload: bytes) -> None:
        """Update contact state from a contact row before deciding whether that row passes.

        The row that reports loss of contact is dropped; the row that reports
        reacquisition is forwarded. Same ordering as gs_tcp.
        """
        if len(payload) != CONTACT_BYTES:
            if not self._short_row_warned:
                self._short_row_warned = True
                self._log(f"REFUSING contact row of unexpected size {len(payload)} B")
            return
        (
            sim_time_s,
            _frame,
            visible,
            _el,
            _rng,
            cnr_db,
            margin_db,
            _rx,
            _fspl,
            dark_code,
        ) = struct.unpack(CONTACT_FMT, payload)
        was = self._open()
        self.rows_seen += 1
        self.result_sim_time_s = sim_time_s
        if (
            self.contact_seen
            and self.dark_code != 0
            and int(dark_code) != 0
            and int(dark_code) != self.dark_code
        ):
            # A change between out-of-contact reasons is logged; contact stays closed.
            old_word = DARK_WORDS.get(self.dark_code, "UNKNOWN DARK")
            new_word = DARK_WORDS.get(int(dark_code), "UNKNOWN DARK")
            self._log(
                f"CONTACT dark REASON {old_word} -> {new_word} "
                f"(cnr={cnr_db:.1f} dB, margin={margin_db:.1f} dB)"
            )
        self.visible = bool(visible)
        self.dark_code = int(dark_code)
        armed_now = not self.contact_seen
        self.contact_seen = True
        if armed_now:
            self._log("CONTACT armed: the world now speaks of the horizon")
        now = self._open()
        if was and not now:
            self._log(
                f"CONTACT LOST ({DARK_WORDS.get(dark_code, 'UNKNOWN DARK')}): "
                f"the truth stream goes dark (cnr={cnr_db:.1f} dB, "
                f"margin={margin_db:.1f} dB)"
            )
        elif not was and now:
            self._log(f"CONTACT ACQUIRED: truth restored (cnr={cnr_db:.1f} dB)")
            self._emit_link_state()

    def request_stop(self) -> None:
        """Stop the pump loop in-process, as SIGTERM does; used by tests."""
        self._stopping = True

    def close(self) -> None:
        """Release every socket: clients, server, SUB."""
        for fd in list(self._clients):
            self._drop(fd)
        try:
            self._server.close()
        except OSError:
            pass
        self._sub.close()

    def run(self) -> None:
        """Pump until SIGTERM or ``request_stop``.

        The ZMQ socket is drained nonblocking each iteration because
        ``select.poll`` on a pyzmq fd can miss readiness.
        """
        last_beat = time.monotonic()
        while not self._stopping:
            for fd, event in self._poller.poll(50):
                if not event & select.POLLIN:
                    continue
                if fd == self._server.fileno():
                    self._accept()
                elif fd in self._clients:
                    self._serve_client_read(fd)
            self._drain_sub()
            self._service_contact()
            if time.monotonic() - last_beat >= HEARTBEAT_S:
                last_beat = time.monotonic()
                if self.frames or self._clients:
                    self._log(
                        f"frames={self.frames} dropped_out_of_contact={self.frames_dropped} "
                        f"clients={len(self._clients)} stray_inbound_bytes={self.stray_bytes}"
                    )
        self.close()

    def _drain_sub(self) -> None:
        """Forward queued truth frames without blocking; count frames dropped out of contact."""
        while True:
            try:
                topic, payload = self._sub.recv_multipart(zmq.NOBLOCK)
            except zmq.Again:
                return
            packet_id = PACKET_IDS.get(topic)
            if packet_id is None:
                # Log an unknown topic once and drop its frames.
                if topic not in self.unknown_topics:
                    self.unknown_topics.add(topic)
                    self._log(f"REFUSING frames on unknown truth topic {topic!r}")
                continue
            if packet_id == TRUTH_CONTACT_PACKET_ID:
                self._note_contact_row(payload)
            if not self._open():
                self.frames_dropped += 1
                continue
            self.frames += 1
            self._broadcast(build_frame(payload, packet_id))


def main(argv: list[str] | None = None) -> int:
    """Run one gateway; the world service starts one per spacecraft with --instance."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to serve")
    ap.add_argument("--name", default="", help="vehicle name for log lines")
    args = ap.parse_args(argv)

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    TruthGateway(args.instance, args.name).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
