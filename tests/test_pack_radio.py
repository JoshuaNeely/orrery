"""A pack's radio bridge speaks gs_tcp's radio protocol on one side and UDP on the other."""

from __future__ import annotations

import socket
import threading
import time

import pytest

from services.agent import HttpError
from services.fsw import _radio_argv
from services.pack_radio import (
    PackRadio,
    command_packet,
    enable_payload,
    split_packets,
)


def _free_port(kind: int = socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_a_command_packet_carries_its_code_and_a_valid_checksum() -> None:
    """The XOR of every byte is 0xFF, as cFE's checksum validation requires."""
    packet = command_packet(0x1880, 6, enable_payload("127.0.0.1"))
    assert packet[:2] == b"\x18\x80" and packet[6] == 6
    assert int.from_bytes(packet[4:6], "big") == len(packet) - 7 == 17
    total = 0xFF
    for byte in packet:
        total ^= byte
    assert total == 0, "cFE validates a command when the checksum over it is zero"
    assert packet[8:] == b"127.0.0.1".ljust(16, b"\0")


def test_uplink_bytes_split_into_packets_without_their_command_count() -> None:
    """A 4-byte count prefix is dropped; a partial packet waits for the rest."""
    one, two = command_packet(0x1880, 0, b""), command_packet(0x1884, 1, b"ab")
    buffer = bytearray(b"\xa0\x00\x00\x07" + one + two[:5])
    assert split_packets(buffer) == [one]
    buffer += two[5:]
    assert split_packets(buffer) == [two] and not buffer


def test_the_bridge_carries_both_directions_and_receipts_each_read() -> None:
    """Downlink datagrams reach a radio client; uplink packets reach the command port."""
    down, up = _free_port(), _free_port()
    tlm, cmd = _free_port(socket.SOCK_DGRAM), _free_port(socket.SOCK_DGRAM)
    ground = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ground.bind(("127.0.0.1", cmd))
    ground.settimeout(2)
    radio = PackRadio(down, up, tlm, cmd, (0x1880, 6))
    thread = threading.Thread(target=radio.serve, daemon=True)
    thread.start()
    try:
        enable, _ = ground.recvfrom(256)
        assert enable == command_packet(0x1880, 6, enable_payload("127.0.0.1"))
        downlink = socket.create_connection(("127.0.0.1", down), timeout=2)
        uplink = socket.create_connection(("127.0.0.1", up), timeout=2)
        time.sleep(0.2)
        telemetry = command_packet(0x0880, 0, b"hk")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as pack:
            pack.sendto(telemetry, ("127.0.0.1", tlm))
        assert downlink.recv(256) == telemetry
        noop = command_packet(0x1884, 0, b"")
        uplink.sendall(b"\xa0\x00\x00\x01" + noop)
        assert uplink.recv(4) == (1).to_bytes(4, "big")
        while (got := ground.recvfrom(256)[0]) != noop:
            assert got[:2] == b"\x18\x80", f"only enables precede the command, saw {got.hex()}"
        assert radio.uplinked == 1 and radio.downlinked == 1
        downlink.close()
        uplink.close()
    finally:
        radio.running = False
        thread.join(timeout=5)
        ground.close()


def test_a_slot_offsets_the_pack_ports_by_its_number() -> None:
    """A slot adds its number, the processor id less one, to each UDP base."""
    env = {"ORRERY_TLM_PORT": "5404", "ORRERY_CMD_PORT": "5405"}
    argv = _radio_argv({"tlm": 2234, "cmd": 1234, "enable": [0x1880, 6]}, env, 2)
    assert argv is not None
    assert argv[argv.index("--tlm") + 1] == "2236" and argv[argv.index("--cmd") + 1] == "1236"
    assert argv[argv.index("--enable") + 1] == f"{0x1880}:6"
    assert argv[argv.index("--downlink") + 1] == "5404"
    assert _radio_argv(None, env, 2) is None
    with pytest.raises(HttpError, match="ORRERY_TLM_PORT"):
        _radio_argv({"tlm": 1, "cmd": 2}, {}, 0)
    with pytest.raises(HttpError, match="enable"):
        _radio_argv({"tlm": 1, "cmd": 2, "enable": [1]}, env, 0)
