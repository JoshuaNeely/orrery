"""Truth gateway broadcast and the operator truth reader, over loopback TCP.

Uses a real gateway on free loopback ports and a fake simulation publishing real EDS truth frames.
"""

from __future__ import annotations

import dataclasses
import socket
import struct
import threading
import time
from collections.abc import Callable

import pytest
import zmq

from codegen.eds2cosmos import TRUTH_LINK_PACKET_ID, TRUTH_PACKET_ID
from sim.eds_link import encode_truth_state
from sim.fleet import Ports, ports
from sim.link_emulator import TOPIC_TRUTH_LINK, pack_link_state
from sim.lockstep import TOPIC_TRUTH, TOPIC_TRUTH_CONTACT
from sim.truth_client import (
    TruthClientError,
    TruthRow,
    connect,
    decode_truth,
    read_frames,
    separation,
)
from sim.truth_gateway import TruthGateway, build_frame

FreePorts = Callable[[int], list[int]]

TRUTH_BYTES = 176  # BSK_LINK/TruthState payload length


def _truth_payload(t: float, x: float = 7.0e6) -> bytes:
    return bytes(
        encode_truth_state(
            sim_time_s=t,
            r_bn_n=(x, 0.0, 0.0),
            v_bn_n=(0.0, 7.4e3, 0.0),
            sigma_bn=(0.0, 0.0, 0.0, 1.0),
            omega_bn_b=(0.0, 0.0, 0.0),
        )
    )


def test_live_stream_is_frame_aligned_and_decodable(free_ports: FreePorts) -> None:
    """A healthy reader receives whole truth frames in time order."""
    gw, pub, block = _start(9, free_ports)
    try:
        sock = connect("127.0.0.1", block.truth_tcp, timeout_s=5.0)
        stop = threading.Event()

        def feed() -> None:
            n = 0
            while not stop.is_set():
                pub.send_multipart([TOPIC_TRUTH, _truth_payload(1.0 + n)])
                n += 1
                time.sleep(0.02)

        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()
        try:
            frames = read_frames(sock, want=3, timeout_s=15.0)
        finally:
            stop.set()
            feeder.join(timeout=2)
        truths = [f for f in frames if f.packet_id == TRUTH_PACKET_ID]
        assert len(truths) == 3
        assert all(len(f.payload) == TRUTH_BYTES for f in truths)
        rows = [decode_truth(f.payload) for f in truths]
        assert rows == sorted(rows, key=lambda r: r.sim_time_s)
    finally:
        _stop(gw)


def test_slow_peer_is_dropped_not_desynchronized(free_ports: FreePorts) -> None:
    """A peer whose buffer fills is dropped while other peers stay frame-aligned.

    The slow client sets a small receive buffer and never reads.
    """
    gw, pub, block = _start(10, free_ports)
    try:
        slow = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        slow.connect(("127.0.0.1", block.truth_tcp))
        good = connect("127.0.0.1", block.truth_tcp, timeout_s=5.0)

        n = 0
        deadline = time.monotonic() + 25.0
        while gw.slow_drops == 0 and time.monotonic() < deadline:
            for _ in range(20):
                pub.send_multipart([TOPIC_TRUTH, _truth_payload(100.0 + n)])
                n += 1
            time.sleep(0.03)
        assert gw.slow_drops >= 1, "the slow peer was never dropped - the old bug lives"

        stop = threading.Event()

        def feed() -> None:
            k = n
            while not stop.is_set():
                pub.send_multipart([TOPIC_TRUTH, _truth_payload(200.0 + k)])
                k += 1
                time.sleep(0.02)

        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()
        try:
            frames = read_frames(good, want=5, timeout_s=15.0)
        finally:
            stop.set()
            feeder.join(timeout=2)
        truths = [f for f in frames if f.packet_id == TRUTH_PACKET_ID]
        assert all(len(f.payload) == TRUTH_BYTES for f in truths)
        # Frames decode in time order, so they start on frame boundaries.
        rows = [decode_truth(f.payload) for f in truths]
        assert rows == sorted(rows, key=lambda r: r.sim_time_s)
    finally:
        slow.close()
        _stop(gw)


def test_silence_names_the_check() -> None:
    """A reader that gets only a link-state frame raises naming the emulator's mode."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def speak_then_silence() -> None:
        client, _ = server.accept()
        link = pack_link_state("outage", False, False, False, 42.0, 7, (1, 2, 3, 4))
        client.sendall(build_frame(link, packet_id=TRUTH_LINK_PACKET_ID))
        time.sleep(3.0)
        client.close()
        server.close()

    threading.Thread(target=speak_then_silence, daemon=True).start()
    sock = connect("127.0.0.1", port, timeout_s=5.0)
    with pytest.raises(TruthClientError) as refused:
        read_frames(sock, want=1, timeout_s=1.5)
    message = str(refused.value)
    assert "mode=outage" in message
    assert "access=False" in message
    assert "rows_seen=7" in message


def test_truth_flows_out_of_contact_and_the_link_state_is_relayed(free_ports: FreePorts) -> None:
    """An out-of-contact access row gates nothing, and the emulator's state rides as id 3."""
    link_state = free_ports(1)[0]
    context = zmq.Context.instance()
    link_pub = context.socket(zmq.PUB)
    link_pub.bind(f"tcp://127.0.0.1:{link_state}")
    gw, pub, block = _start(11, free_ports, link_state=link_state)
    try:
        sock = connect("127.0.0.1", block.truth_tcp, timeout_s=5.0)
        time.sleep(0.3)
        dark = struct.pack("<dQQddddddQ", 5.0, 5, 0, -10.0, 9000.0, 0, 0, 0, 0, 1)
        stop = threading.Event()

        def feed() -> None:
            n = 0
            while not stop.is_set():
                pub.send_multipart([TOPIC_TRUTH_CONTACT, dark])
                pub.send_multipart([TOPIC_TRUTH, _truth_payload(1.0 + n)])
                link_pub.send_multipart(
                    [
                        TOPIC_TRUTH_LINK,
                        pack_link_state("enforce", False, False, False, 5.0, n, (0, 0, 0, 0)),
                    ]
                )
                n += 1
                time.sleep(0.02)

        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()
        try:
            frames = read_frames(sock, want=5, timeout_s=15.0)
        finally:
            stop.set()
            feeder.join(timeout=2)
        assert len([f for f in frames if f.packet_id == TRUTH_PACKET_ID]) == 5, (
            "truth stopped while the access row said out of contact"
        )
        assert gw.frames > 5
    finally:
        _stop(gw)
        link_pub.close(linger=0)


def test_separation_math_is_frame_matched() -> None:
    """`separation` gives range 100 m, zero radial rate and the relative speed."""
    chief = TruthRow(
        sim_time_s=5.0,
        r_bn_n=(7.0e6, 0.0, 0.0),
        v_bn_n=(0.0, 7.4e3, 0.0),
        sigma_bn=(0.0, 0.0, 0.0, 1.0),
        omega_bn_b=(0.0, 0.0, 0.0),
    )
    deputy = TruthRow(
        sim_time_s=5.0,
        r_bn_n=(7.0e6 + 100.0, 0.0, 0.0),
        v_bn_n=(0.0, 7.4e3 + 0.0073, 0.0),
        sigma_bn=(0.0, 0.0, 0.0, 1.0),
        omega_bn_b=(0.0, 0.0, 0.0),
    )
    s = separation(chief, deputy)
    assert s["rng_m"] == pytest.approx(100.0)
    assert s["radial_mps"] == pytest.approx(0.0, abs=1e-9)
    assert s["rel_speed_mps"] == pytest.approx(0.0073)


# --- helpers


def _start(
    instance: int, free_ports: FreePorts, link_state: int = 0
) -> tuple[TruthGateway, zmq.Socket, Ports]:
    """Start a gateway on free loopback ports; returns it, its truth PUB and its ports."""
    truth, truth_tcp = free_ports(2)
    block = dataclasses.replace(ports(instance), truth=truth, truth_tcp=truth_tcp)
    if link_state:
        block = dataclasses.replace(block, link_state=link_state)
    context = zmq.Context.instance()
    pub = context.socket(zmq.PUB)
    pub.bind(f"tcp://127.0.0.1:{block.truth}")
    gw = TruthGateway(
        instance=instance,
        name=f"test{instance}",
        block=block,
        link_host="127.0.0.1" if link_state else "",
    )
    thread = threading.Thread(target=gw.run, daemon=True)
    thread.start()
    time.sleep(0.4)  # ZMQ slow-joiner grace
    return gw, pub, block


def _stop(gw: TruthGateway) -> None:
    gw.request_stop()
    time.sleep(0.2)  # the gateway closes its sockets on exit
