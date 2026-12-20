"""docs/link-contract.md is the wire: a peer built from it alone flies the world."""

from __future__ import annotations

import struct
import threading
from pathlib import Path

import numpy as np
import pytest
import zmq

from sim.contract import (
    ACTUATORS_FMT,
    CONTRACT_VERSION,
    HELLO_FMT,
    STEP_FMT,
    Actuators,
    pack_actuators,
    pack_hello,
    unpack_actuators,
    unpack_hello,
)
from sim.eds_link import (
    available,
    decode_step_ack,
    encode_equipment_manifest,
    encode_sensor_frame,
    encode_step_ack,
    encode_torque_command,
)
from sim.lockstep import (
    ACK_MODE_NONE,
    TOPIC_ACK,
    TOPIC_CMD,
    TOPIC_SENSOR,
    LockStalled,
    LockstepChannel,
    LockstepDriver,
    bind_link,
)

pytestmark = pytest.mark.skipif(
    not available(), reason="run edslink/build.sh to build the EDS database"
)

# The formats docs/link-contract.md gives.
SENSOR = "<d3dQ"
EQUIPMENT = "<dQII4IQ"
ACK = "<dQB3xI"
CMD = "<d3dQ"
STEP = "<dQ"
HELLO = "<II32s"
ACTUATORS = "<dQIIII8d16d8d"


def test_each_contract_format_is_the_byte_layout_the_world_and_bsk_link_use() -> None:
    """The documented struct formats pack the same bytes as the EDS encoders."""
    cases = [
        (SENSOR, (12.5, 0.1, -0.2, 0.3, 7), encode_sensor_frame(12.5, (0.1, -0.2, 0.3), 7), 40),
        (
            EQUIPMENT,
            (1.0, 2, 5, 0xDEADBEEF, 1, 2, 0, 0, 9),
            encode_equipment_manifest(1.0, 2, 5, "deadbeef", [1, 2], 9),
            48,
        ),
        (ACK, (12.5, 7, 1, 3), encode_step_ack(12.5, 7, 1, 3), 24),
        (CMD, (12.5, 1e-3, 2e-3, 3e-3, 7), encode_torque_command(12.5, (1e-3, 2e-3, 3e-3), 7), 40),
    ]
    for fmt, values, encoded, size in cases:
        packed = struct.pack(fmt, *values)
        assert struct.calcsize(fmt) == size, (
            f"{fmt} is {struct.calcsize(fmt)} B, the contract says {size}"
        )
        assert packed == bytes(encoded), (
            f"{fmt} packs {packed.hex()}, the wire is {bytes(encoded).hex()}"
        )


def test_the_contract_only_frames_have_the_documented_formats_and_sizes() -> None:
    """STEP, HELLO and ACTUATORS are what the page says, byte for byte."""
    assert (STEP_FMT, HELLO_FMT, ACTUATORS_FMT) == (STEP, HELLO, ACTUATORS)
    sizes = {fmt: struct.calcsize(fmt) for fmt in (STEP, HELLO, ACTUATORS)}
    assert sizes == {STEP: 16, HELLO: 40, ACTUATORS: 288}, sizes


def test_an_actuators_frame_round_trips_and_names_only_its_commanded_groups() -> None:
    """A group left out arrives as None; counts trim the padded slots."""
    sent = Actuators(4.0, 9, (0.01, -0.02, 0.03), None, (1.5, -2.5))
    body = pack_actuators(sent)
    assert len(body) == 288
    flags, wheels, thrusters, rods = struct.unpack_from("<IIII", body, 16)
    assert (flags, wheels, thrusters, rods) == (0b101, 3, 0, 2)
    assert unpack_actuators(body) == sent


def test_an_actuators_frame_naming_more_slots_than_it_carries_is_refused() -> None:
    """A count past the slot table is a malformed frame, not a truncated one."""
    body = bytearray(pack_actuators(Actuators(0.0, 1, (0.0,), None, None)))
    struct.pack_into("<I", body, 20, 9)
    with pytest.raises(ValueError, match="9 wheels"):
        unpack_actuators(bytes(body))


def test_a_hello_carries_the_version_and_a_name_cut_to_its_field() -> None:
    """The name is NUL-padded ASCII of at most 32 bytes."""
    hello = unpack_hello(pack_hello(CONTRACT_VERSION, "demo-sat-" + "x" * 40))
    assert hello.version == CONTRACT_VERSION
    assert len(hello.name) == 32 and hello.name.startswith("demo-sat-"), hello.name


def test_an_ack_without_fcs_decodes_with_the_no_fcs_mode() -> None:
    """The world's decoder reads mode 255."""
    ack = decode_step_ack(struct.pack(ACK, 3.0, 4, ACK_MODE_NONE, 0))
    assert (ack.frame, ack.mode) == (4, ACK_MODE_NONE), ack


class _ContractPeer:
    """A flight image written from the contract: struct only, no EdsLib, no fcs.

    With ``wait_for_step`` it runs a step on ``STEP``, as the portable link app does;
    otherwise on ``SENSOR``.
    """

    def __init__(
        self,
        sensor_endpoint: str,
        cmd_endpoint: str,
        *,
        torque: tuple[float, ...] | None = None,
        wheels: tuple[float, ...] | None = None,
        hello: int | None = None,
        wait_for_step: bool = False,
    ) -> None:
        context = zmq.Context.instance()
        self._sub = context.socket(zmq.SUB)
        self._sub.connect(sensor_endpoint)
        self._sub.subscribe(b"")
        self._push = context.socket(zmq.PUSH)
        self._push.connect(cmd_endpoint)
        self._torque = torque
        self._wheels = wheels
        self._wait_for_step = wait_for_step
        self.steps_run: list[int] = []
        self.topics_before_step: list[list[bytes]] = []
        self._seen: list[bytes] = []
        if hello is not None:
            self._push.send_multipart([b"HELLO", pack_hello(hello, "contract-peer")])
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _ack(self, sim_time_s: float, frame: int) -> None:
        self._push.send_multipart(
            [b"ACK", struct.pack(ACK, sim_time_s, frame, ACK_MODE_NONE, len(self.steps_run))]
        )

    def _step(self, sim_time_s: float, frame: int) -> None:
        if frame in self.steps_run:
            self._ack(sim_time_s, frame)
            return
        self.steps_run.append(frame)
        self.topics_before_step.append(self._seen)
        self._seen = []
        if self._torque is not None:
            self._push.send_multipart([b"CMD", struct.pack(CMD, sim_time_s, *self._torque, frame)])
        if self._wheels is not None:
            actuators = Actuators(sim_time_s, frame, self._wheels, None, None)
            self._push.send_multipart([b"ACTUATORS", pack_actuators(actuators)])
        self._ack(sim_time_s, frame)

    def _run(self) -> None:
        while not self._stop.is_set():
            if self._sub.poll(50, zmq.POLLIN) != zmq.POLLIN:
                continue
            topic, body = self._sub.recv_multipart()
            if self._wait_for_step:
                if topic == b"STEP":
                    self._step(*struct.unpack(STEP, body))
                else:
                    self._seen.append(topic)
            elif topic == b"SENSOR":
                sim_time_s, _wx, _wy, _wz, frame = struct.unpack(SENSOR, body)
                self._step(sim_time_s, frame)

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)
        self._sub.close(linger=0)
        self._push.close(linger=0)


class _TotalSim:
    """A clock that advances one second per scan."""

    def __init__(self) -> None:
        self.CurrentNanos = 0

    @property
    def NextTaskTime(self) -> int:
        return self.CurrentNanos + 1_000_000_000

    def SingleStepProcesses(self) -> None:
        self.CurrentNanos += 1_000_000_000


class _Sim:
    def __init__(self) -> None:
        self.TotalSim = _TotalSim()

    def activeEvents(self) -> tuple[()]:
        return ()


def _fly(
    tmp_path: Path,
    peer_options: dict,
    *,
    steps: int = 3,
    step_marker: bool = False,
) -> tuple[LockstepDriver, LockstepChannel, _ContractPeer, list[np.ndarray], list[Actuators]]:
    """Fly ``steps`` lockstep steps against a contract peer; the caller closes both ends."""
    applied: list[np.ndarray] = []
    actuators: list[Actuators] = []
    channel = LockstepChannel(
        name="pack",
        gyro=lambda: np.array([0.05, -0.04, 0.03]),
        apply_torque=lambda torque: applied.append(np.asarray(torque, dtype=float).copy()),
        truth_provider=lambda: b"truth",
        kp=np.zeros(3),
        actuator_sink=actuators.append,
        step_marker=step_marker,
    )
    driver = LockstepDriver(
        _Sim(),
        control_period_s=1.0,
        channels=[channel],
        lockstep=True,
        ack_timeout_s=2.0,
        ack_retry_s=0.1,
    )
    driver.attach_channel(
        0,
        bind_link(
            f"ipc://{tmp_path}/sensor",
            f"ipc://{tmp_path}/cmd",
            f"ipc://{tmp_path}/truth",
            f"ipc://{tmp_path}/echo",
        ),
    )
    driver.flush_link()
    peer = _ContractPeer(f"ipc://{tmp_path}/sensor", f"ipc://{tmp_path}/cmd", **peer_options)
    try:
        for _ in range(steps):
            driver.control_tick()
            driver.sim.TotalSim.SingleStepProcesses()
    except BaseException:
        peer.close()
        driver.close()
        raise
    return driver, channel, peer, applied, actuators


def test_a_peer_written_from_the_contract_flies_the_world_in_lockstep(tmp_path: Path) -> None:
    """Each step waits for the peer, applies its torque, and records no fcs mode."""
    assert (TOPIC_SENSOR, TOPIC_ACK, TOPIC_CMD) == (b"SENSOR", b"ACK", b"CMD")
    torque = (1e-3, -2e-3, 5e-4)
    driver, channel, peer, applied, _ = _fly(tmp_path, {"torque": torque})
    try:
        assert peer.steps_run == [1, 2, 3], f"the peer ran steps {peer.steps_run}"
        assert driver.frame == 3, f"the world reached step {driver.frame}"
        assert len(applied) == 3, f"{len(applied)} torques applied over 3 steps"
        for each in applied:
            assert each == pytest.approx(np.array(torque)), f"applied {each}, commanded {torque}"
        assert channel.fcs_mode is None, f"a peer without fcs recorded fcs mode {channel.fcs_mode}"
        assert (driver.stale_torques, driver.foreign_frames, driver.bad_frames) == (0, 0, 0)
    finally:
        peer.close()
        driver.close()


def test_a_step_marker_follows_every_frame_of_its_step(tmp_path: Path) -> None:
    """A peer that runs on STEP has seen SENSOR and the equipment frame first, every step."""
    driver, _, peer, _, _ = _fly(tmp_path, {"wait_for_step": True}, step_marker=True)
    try:
        assert peer.steps_run == [1, 2, 3], f"the peer ran steps {peer.steps_run}"
        for step, topics in zip(peer.steps_run, peer.topics_before_step, strict=True):
            assert b"SENSOR" in topics, f"step {step} marked before its SENSOR: {topics}"
    finally:
        peer.close()
        driver.close()


def test_actuators_reach_the_vehicle_and_the_hello_is_recorded(tmp_path: Path) -> None:
    """Each step's ACTUATORS frame reaches the sink before the step's ACK releases it."""
    wheels = (0.01, -0.02, 0.005, 0.0)
    driver, channel, peer, _, actuators = _fly(
        tmp_path, {"wheels": wheels, "hello": CONTRACT_VERSION}
    )
    try:
        assert [a.frame for a in actuators] == [1, 2, 3], actuators
        assert all(a.wheel_torques_nm == wheels for a in actuators), actuators
        assert (channel.contract_version, channel.flight_name) == (
            CONTRACT_VERSION,
            "contract-peer",
        )
        assert channel.actuator_frames == 3
    finally:
        peer.close()
        driver.close()


def test_a_flight_image_on_another_contract_version_stops_the_run(tmp_path: Path) -> None:
    """The world names the version the image speaks and the one it runs."""
    with pytest.raises(LockStalled, match="speaks link contract 2; this world runs 1"):
        _fly(tmp_path, {"hello": 2})
