"""A mission pack's radio: gs_tcp's two radio ports in front of the pack's UDP ground apps.

The link emulator dials a flight computer's radio downlink and uplink ports and speaks plain
CCSDS (``sim/link_emulator.py``). A pack flies its own ground apps, such as cFS's to_lab and
ci_lab, over UDP; this bridge serves the radio ports for it, so the link emulator, the space
link and the ground station treat a pack's spacecraft like any other.

- Downlink: every UDP datagram the pack sends to ``127.0.0.1:<tlm port>`` goes, whole, to
  every client of the downlink port.
- Uplink: each CCSDS packet read from an uplink client, its 4-byte ground command count
  stripped, goes as one datagram to ``127.0.0.1:<cmd port>``; after each read the client
  gets a 4-byte big-endian receipt of the packets read on its connection.
- With ``--enable MID:CODE`` the bridge sends the telemetry app its output-enable command,
  carrying ``127.0.0.1``, every ``ENABLE_RETRY_S`` until the first datagram arrives.

    python -m services.pack_radio --downlink 5400 --uplink 5401 --tlm 2234 --cmd 1234
"""

from __future__ import annotations

import argparse
import logging
import selectors
import signal
import socket
import struct
import sys
import time
from dataclasses import dataclass, field

log = logging.getLogger("orrery.pack_radio")

#: A ground command count prefix starts with this tag in its top nibble.
GCC_TAG = 0xA0
GCC_TAG_MASK = 0xF0
GCC_PREFIX_BYTES = 4
PRIMARY_HDR = 6
RECEIPT_BYTES = 4
ENABLE_RETRY_S = 0.5
LOOPBACK = "127.0.0.1"
#: The largest CCSDS packet a UDP datagram carries.
MAX_DATAGRAM = 65535


def command_packet(mid: int, code: int, payload: bytes) -> bytes:
    """Return a cFE command packet: primary header, function code, checksum, payload."""
    length = PRIMARY_HDR + 2 + len(payload)
    body = bytearray(struct.pack(">HHHBB", mid, 0xC000, length - PRIMARY_HDR - 1, code & 0x7F, 0))
    body += payload
    checksum = 0xFF
    for byte in body:
        checksum ^= byte
    body[7] = checksum
    return bytes(body)


def enable_payload(address: str) -> bytes:
    """The output-enable command's destination address, NUL-padded to 16 bytes."""
    return address.encode("ascii")[:15].ljust(16, b"\0")


def split_packets(buffer: bytearray) -> list[bytes]:
    """Remove and return every whole CCSDS packet in ``buffer``, each without its count prefix."""
    packets: list[bytes] = []
    while True:
        start = GCC_PREFIX_BYTES if buffer and (buffer[0] & GCC_TAG_MASK) == GCC_TAG else 0
        if len(buffer) < start + PRIMARY_HDR:
            return packets
        header = buffer[start : start + PRIMARY_HDR]
        total = start + ((header[4] << 8) | header[5]) + PRIMARY_HDR + 1
        if len(buffer) < total:
            return packets
        packets.append(bytes(buffer[start:total]))
        del buffer[:total]


@dataclass
class _Client:
    sock: socket.socket
    uplink: bool
    buffer: bytearray = field(default_factory=bytearray)
    read: int = 0


class PackRadio:
    """The two radio ports and the pack's two UDP ports."""

    def __init__(
        self, downlink: int, uplink: int, tlm: int, cmd: int, enable: tuple[int, int] | None
    ) -> None:
        """Listen on the radio ports and on the telemetry port; send commands to ``cmd``."""
        self.cmd = (LOOPBACK, cmd)
        self.enable = enable
        self.selector = selectors.DefaultSelector()
        self.clients: dict[socket.socket, _Client] = {}
        self.listeners = {
            self._listen(downlink): False,
            self._listen(uplink): True,
        }
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind((LOOPBACK, tlm))
        self.udp.setblocking(False)
        self.selector.register(self.udp, selectors.EVENT_READ)
        self.downlinked = 0
        self.uplinked = 0
        self._enable_at = 0.0
        self.running = True
        log.info(
            "pack_radio downlink :%d uplink :%d, telemetry udp :%d, commands udp :%d",
            downlink,
            uplink,
            tlm,
            cmd,
        )

    def _listen(self, port: int) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", port))
        sock.listen(4)
        sock.setblocking(False)
        self.selector.register(sock, selectors.EVENT_READ)
        return sock

    def serve(self) -> None:
        """Pass traffic until stopped."""
        while self.running:
            self._send_enable()
            for key, _ in self.selector.select(timeout=0.5):
                sock = key.fileobj
                assert isinstance(sock, socket.socket)
                if sock in self.listeners:
                    self._accept(sock, self.listeners[sock])
                elif sock is self.udp:
                    self._downlink()
                else:
                    self._read(self.clients[sock])
        self.close()

    def _send_enable(self) -> None:
        if self.enable is None or self.downlinked or time.monotonic() < self._enable_at:
            return
        self._enable_at = time.monotonic() + ENABLE_RETRY_S
        mid, code = self.enable
        packet = command_packet(mid, code, enable_payload(LOOPBACK))
        self.udp.sendto(packet, self.cmd)

    def _accept(self, listener: socket.socket, uplink: bool) -> None:
        sock, peer = listener.accept()
        sock.setblocking(False)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.clients[sock] = _Client(sock, uplink)
        self.selector.register(sock, selectors.EVENT_READ)
        log.info("%s client %s:%d connected", "uplink" if uplink else "downlink", *peer[:2])

    def _drop(self, client: _Client, why: str) -> None:
        self.selector.unregister(client.sock)
        client.sock.close()
        del self.clients[client.sock]
        log.info("%s client closed (%s)", "uplink" if client.uplink else "downlink", why)

    def _downlink(self) -> None:
        while True:
            try:
                packet = self.udp.recv(MAX_DATAGRAM)
            except BlockingIOError:
                return
            if len(packet) < PRIMARY_HDR:
                continue
            if not self.downlinked:
                log.info("telemetry flowing from the pack")
            self.downlinked += 1
            for client in [c for c in self.clients.values() if not c.uplink]:
                try:
                    client.sock.sendall(packet)
                except OSError as exc:
                    self._drop(client, str(exc))

    def _read(self, client: _Client) -> None:
        try:
            data = client.sock.recv(MAX_DATAGRAM)
        except OSError as exc:
            self._drop(client, str(exc))
            return
        if not data:
            self._drop(client, "closed by the peer")
            return
        if not client.uplink:
            return
        client.buffer += data
        for packet in split_packets(client.buffer):
            self.udp.sendto(packet, self.cmd)
            client.read += 1
            self.uplinked += 1
        try:
            client.sock.sendall(client.read.to_bytes(RECEIPT_BYTES, "big"))
        except OSError as exc:
            self._drop(client, str(exc))

    def close(self) -> None:
        """Close every socket."""
        for sock in [*self.listeners, *self.clients, self.udp]:
            sock.close()
        self.selector.close()


def _enable(text: str) -> tuple[int, int]:
    mid, _, code = text.partition(":")
    return int(mid, 0), int(code, 0)


def main(argv: list[str] | None = None) -> int:
    """Serve one pack's radio until a stop signal."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--downlink", type=int, required=True, help="radio downlink TCP port")
    ap.add_argument("--uplink", type=int, required=True, help="radio uplink TCP port")
    ap.add_argument("--tlm", type=int, required=True, help="UDP port the pack sends telemetry to")
    ap.add_argument("--cmd", type=int, required=True, help="UDP port the pack reads commands on")
    ap.add_argument("--enable", type=_enable, help="MID:CODE of the output-enable command")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    radio = PackRadio(args.downlink, args.uplink, args.tlm, args.cmd, args.enable)

    def stop(_signum: int, _frame: object) -> None:
        radio.running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    radio.serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())
