"""The ground link emulator: its open rule, its framing, and frames crossing it over loopback."""

from __future__ import annotations

import dataclasses
import socket
import struct
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import zmq

from control.cli import LINK_MODES
from sim import gcc_link
from sim.fleet import Ports, ports
from sim.ground_probe import build_cmd
from sim.link_emulator import (
    CONTACT_FMT,
    LINK_STATE_FMT,
    MODES,
    TOPIC_TRUTH_CONTACT,
    TOPIC_TRUTH_LINK,
    CfdpReader,
    FrameReader,
    LinkEmulator,
    link_open,
    pack_link_state,
    read_mode,
)

FreePorts = Callable[[int], list[int]]


def _tlm(msgid: int, body: bytes) -> bytes:
    """A CCSDS telemetry packet with ``body`` after the primary header."""
    return msgid.to_bytes(2, "big") + b"\xc0\x00" + (len(body) - 1).to_bytes(2, "big") + body


def _access(t: float, dark_code: int) -> bytes:
    return struct.pack(
        CONTACT_FMT, t, int(t), int(dark_code != 1), 30.0, 900.0, 0, 0, 0, 0, dark_code
    )


def test_the_cli_offers_the_modes_the_emulator_knows() -> None:
    """The control CLI's mode list is the emulator's."""
    assert LINK_MODES == MODES


def test_each_mode_opens_the_directions_it_names() -> None:
    """ENFORCE follows access; force-link opens, outage closes, one-way losses close one side."""
    assert link_open("enforce", True, True) == (True, True)
    assert link_open("enforce", True, False) == (False, False)
    assert link_open("enforce", False, False) == (True, True), "no access row yet: open"
    for access in (True, False):
        assert link_open("force-link", True, access) == (True, True)
        assert link_open("outage", True, access) == (False, False)
    assert link_open("uplink-loss", True, True) == (False, True)
    assert link_open("downlink-loss", True, True) == (True, False)
    assert link_open("uplink-loss", True, False) == (False, False)


def test_the_mode_file_reads_mode_and_note(tmp_path: Path) -> None:
    """A missing file reads as None and an unknown mode as enforce."""
    path = tmp_path / "chief"
    assert read_mode(path) is None
    assert read_mode(None) is None
    path.write_text("outage\ninstructor drill\n")
    assert read_mode(path) == ("outage", "instructor drill")
    path.write_text("banana\n")
    assert read_mode(path) == ("enforce", "")


def test_frames_split_whole_with_and_without_a_command_count() -> None:
    """Counted and bare commands split on the CCSDS length, across arbitrary chunking."""
    one = gcc_link.stamp(7) + build_cmd(0x1882, 0)
    two = build_cmd(0x1882, 1, b"\x01\x02\x03")
    stream = one + two
    reader = FrameReader(prefixed=True)
    got: list[bytes] = []
    for i in range(len(stream)):
        got += reader.feed(stream[i : i + 1])
    assert got == [one, two]
    assert not reader.buffer
    down = FrameReader(prefixed=False)
    packet = _tlm(0x08DA, b"x" * 48)
    assert down.feed(packet[:5]) == []
    assert down.feed(packet[5:] + packet) == [packet, packet]


def _segment(pdu: bytes) -> bytes:
    """One cf_tcp segment: length, stream id 1, then the PDU."""
    return (len(pdu) + 4).to_bytes(4, "big") + (1).to_bytes(4, "big") + pdu


def test_cfdp_segments_split_whole_and_refuse_a_bad_length() -> None:
    """A CFDP segment is returned only when complete; a length cf_tcp refuses raises."""
    one, two = _segment(b"\x01" * 20), _segment(b"\x02" * 300)
    reader = CfdpReader()
    assert reader.feed(one[:6]) == []
    assert reader.feed(one[6:] + two[:10]) == [one]
    assert reader.feed(two[10:]) == [two]
    with pytest.raises(ValueError, match="length"):
        CfdpReader().feed((5000).to_bytes(4, "big") + b"\0" * 8)


def test_link_state_packs_the_eds_layout() -> None:
    """LinkState is ten 8-byte fields, mode first, in MODES order."""
    payload = pack_link_state("downlink-loss", True, True, False, 12.5, 9, (1, 2, 3, 4))
    assert len(payload) == struct.calcsize(LINK_STATE_FMT) == 80
    assert struct.unpack(LINK_STATE_FMT, payload) == (4, 1, 1, 0, 12.5, 9, 1, 2, 3, 4)


class _Bench:
    """A link emulator between a fake world, a fake gs_tcp and one ground client."""

    def __init__(self, tmp_path: Path, free_ports: FreePorts) -> None:
        down, up, truth, state, radio_down, radio_up, cfdp, radio_cfdp = free_ports(8)
        block: Ports = dataclasses.replace(
            ports(0),
            downlink=down,
            uplink=up,
            truth=truth,
            link_state=state,
            radio_downlink=radio_down,
            radio_uplink=radio_up,
            cfdp=cfdp,
            radio_cfdp=radio_cfdp,
        )
        self.context = zmq.Context.instance()
        self.world = self.context.socket(zmq.PUB)
        self.world.bind(f"tcp://127.0.0.1:{truth}")
        self.radio_down = socket.create_server(("127.0.0.1", radio_down))
        self.radio_up = socket.create_server(("127.0.0.1", radio_up))
        self.radio_cfdp = socket.create_server(("127.0.0.1", radio_cfdp))
        self.mode_file = tmp_path / "chief"
        self.emulator = LinkEmulator(
            "chief", block, "127.0.0.1", "127.0.0.1", self.mode_file, bind_host="127.0.0.1"
        )
        self.state = self.context.socket(zmq.SUB)
        self.state.connect(f"tcp://127.0.0.1:{state}")
        self.state.setsockopt(zmq.SUBSCRIBE, TOPIC_TRUTH_LINK)
        self.thread = threading.Thread(target=self.emulator.run, daemon=True)
        self.thread.start()
        self.radio_down.settimeout(5)
        self.radio_up.settimeout(5)
        self.radio_cfdp.settimeout(5)
        self.gs_down, _ = self.radio_down.accept()
        self.gs_up, _ = self.radio_up.accept()
        self.cf_tcp, _ = self.radio_cfdp.accept()
        self.gs_up.settimeout(0.5)
        self.cf_tcp.settimeout(0.5)
        self.ground_cfdp = socket.create_connection(("127.0.0.1", cfdp), timeout=5)
        self.ground_cfdp.settimeout(0.5)
        self.ground_down = socket.create_connection(("127.0.0.1", down), timeout=5)
        self.ground_up = socket.create_connection(("127.0.0.1", up), timeout=5)
        self.ground_down.settimeout(0.5)
        time.sleep(0.5)  # ZMQ subscription and client accepts settle
        self.t = 0.0

    def tick(self, dark_code: int) -> None:
        """Publish one access row and wait for the emulator to apply it."""
        self.t += 1.0
        before = self.emulator.rows_seen
        self.world.send_multipart([TOPIC_TRUTH_CONTACT, _access(self.t, dark_code)])
        deadline = time.monotonic() + 5
        while self.emulator.rows_seen == before and time.monotonic() < deadline:
            time.sleep(0.01)
        assert self.emulator.rows_seen > before, "the emulator never read the access row"

    def set_mode(self, mode: str) -> None:
        self.mode_file.write_text(f"{mode}\ntest\n")

    def uplink(self, frame: bytes) -> bytes:
        """Send one command from the ground; return what reached gs_tcp."""
        self.ground_up.sendall(frame)
        return _read(self.gs_up)

    def downlink(self, frame: bytes) -> bytes:
        """Send one packet from gs_tcp; return what reached the ground."""
        self.gs_down.sendall(frame)
        return _read(self.ground_down)

    def cfdp_up(self, segment: bytes) -> bytes:
        """Send one CFDP segment from the ground; return what reached cf_tcp."""
        self.ground_cfdp.sendall(segment)
        return _read(self.cf_tcp)

    def cfdp_down(self, segment: bytes) -> bytes:
        """Send one CFDP segment from cf_tcp; return what reached the ground."""
        self.cf_tcp.sendall(segment)
        return _read(self.ground_cfdp)

    def close(self) -> None:
        self.emulator.request_stop()
        self.thread.join(timeout=5)
        for sock in (
            self.gs_down,
            self.gs_up,
            self.ground_down,
            self.ground_up,
            self.cf_tcp,
            self.ground_cfdp,
        ):
            sock.close()
        self.radio_down.close()
        self.radio_up.close()
        self.radio_cfdp.close()
        self.world.close(linger=0)
        self.state.close(linger=0)


def _read(sock: socket.socket) -> bytes:
    got = b""
    try:
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                return got
            got += chunk
    except TimeoutError:
        return got


@pytest.fixture()
def bench(tmp_path: Path, free_ports: FreePorts) -> Iterator[_Bench]:
    """A running emulator with its fake world, fake gs_tcp and ground client."""
    made = _Bench(tmp_path, free_ports)
    yield made
    made.close()


def test_frames_pass_in_contact_and_drop_out_of_contact(bench: _Bench) -> None:
    """In contact both directions pass whole frames; out of contact both drop them, unqueued."""
    command = gcc_link.stamp(1) + build_cmd(0x1882, 0)
    packet = _tlm(0x0801, b"h" * 32)
    bench.tick(0)
    assert bench.uplink(command) == command
    assert bench.downlink(packet) == packet
    bench.tick(1)
    assert bench.uplink(command) == b""
    assert bench.downlink(packet) == b""
    bench.tick(0)
    assert bench.downlink(packet) == packet, "a dropped frame came back after reacquisition"
    assert bench.emulator.counts == (1, 1, 2, 1)


def test_instructor_modes_apply_at_the_next_tick(bench: _Bench) -> None:
    """Force-link opens a dark link, outage closes a lit one, one-way losses close one side."""
    command = gcc_link.stamp(1) + build_cmd(0x1882, 0)
    packet = _tlm(0x0801, b"h" * 32)
    bench.tick(1)
    bench.set_mode("force-link")
    assert bench.downlink(packet) == b"", "the mode applied before a tick"
    bench.tick(1)
    assert bench.downlink(packet) == packet
    assert bench.uplink(command) == command
    bench.set_mode("outage")
    bench.tick(0)
    assert bench.downlink(packet) == b""
    assert bench.uplink(command) == b""
    bench.set_mode("uplink-loss")
    bench.tick(0)
    assert bench.uplink(command) == b""
    assert bench.downlink(packet) == packet
    bench.set_mode("downlink-loss")
    bench.tick(0)
    assert bench.uplink(command) == command
    assert bench.downlink(packet) == b""


def test_each_tick_publishes_the_link_state(bench: _Bench) -> None:
    """Every access row produces a LinkState naming the mode and both directions."""
    bench.set_mode("uplink-loss")
    bench.tick(0)
    deadline = time.monotonic() + 5
    state: tuple[float, ...] = ()
    while time.monotonic() < deadline:
        try:
            _, payload = bench.state.recv_multipart(zmq.NOBLOCK)
        except zmq.Again:
            time.sleep(0.02)
            continue
        state = struct.unpack(LINK_STATE_FMT, payload)
        if state[5] >= 1:
            break
    assert state[:4] == (MODES.index("uplink-loss"), 1, 0, 1), f"link state {state}"


def test_cfdp_follows_each_direction_of_the_link(bench: _Bench) -> None:
    """CFDP PDUs pass while their direction is open and drop, unqueued, while it is closed."""
    file_data, ack = _segment(b"\x04" * 200), _segment(b"\x05" * 12)
    bench.tick(0)
    assert bench.cfdp_down(file_data) == file_data
    assert bench.cfdp_up(ack) == ack
    bench.set_mode("outage")
    bench.tick(0)
    assert bench.cfdp_down(file_data) == b""
    assert bench.cfdp_up(ack) == b""
    bench.set_mode("uplink-loss")
    bench.tick(0)
    assert bench.cfdp_up(ack) == b""
    assert bench.cfdp_down(file_data) == file_data
    bench.set_mode("enforce")
    bench.tick(1)
    assert bench.cfdp_down(file_data) == b"", "CFDP crossed a link below the horizon"
    bench.tick(0)
    assert bench.cfdp_up(ack) == ack, "a dropped PDU came back after reacquisition"
    assert bench.emulator.counts == (2, 2, 2, 2)


def test_ground_commands_wait_for_the_radio(tmp_path: Path, free_ports: FreePorts) -> None:
    """A command sent before gs_tcp is reachable is delivered once the radio connects."""
    down, up, truth, state, radio_down, radio_up, cfdp, radio_cfdp = free_ports(8)
    block = dataclasses.replace(
        ports(0),
        downlink=down,
        uplink=up,
        truth=truth,
        link_state=state,
        radio_downlink=radio_down,
        radio_uplink=radio_up,
        cfdp=cfdp,
        radio_cfdp=radio_cfdp,
    )
    emulator = LinkEmulator("chief", block, "127.0.0.1", "127.0.0.1", None, "127.0.0.1")
    thread = threading.Thread(target=emulator.run, daemon=True)
    thread.start()
    command = gcc_link.stamp(1) + build_cmd(0x1882, 0)
    ground = socket.create_connection(("127.0.0.1", up), timeout=5)
    ground.sendall(command)
    time.sleep(0.3)
    gs_down = socket.create_server(("127.0.0.1", radio_down))
    gs_up = socket.create_server(("127.0.0.1", radio_up))
    gs_up.settimeout(5)
    gs_down.settimeout(5)
    try:
        tlm, _ = gs_down.accept()
        radio, _ = gs_up.accept()
        radio.settimeout(2)
        assert _read(radio) == command, "the command sent before the radio connected was lost"
        assert emulator.counts[:2] == (1, 0)
        radio.close()
        tlm.close()
    finally:
        emulator.request_stop()
        thread.join(timeout=5)
        ground.close()
        gs_down.close()
        gs_up.close()
