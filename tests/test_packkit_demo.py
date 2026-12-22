"""demo-sat's stock cFS image, with packkit's link app and device host, flies the world in lockstep.

Needs examples/packs/demo-sat/build.sh run first and Docker: the core runs in the firmware
image, whose IPC namespace allows the message queue depth cFS needs.
"""

from __future__ import annotations

import os
import shutil
import socket
import struct
import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
import zmq

from sim.contract import (
    CONTRACT_VERSION,
    DEVICE_FAULTS,
    STEP_FMT,
    Actuators,
    Hello,
    TraceRecord,
    pack_device_faults,
    unpack_actuators,
    unpack_device_trace,
    unpack_hello,
)
from sim.eds_link import available
from sim.lockstep import ACK_MODE_NONE, LockstepChannel, LockstepDriver, bind_link

REPO = Path(__file__).resolve().parents[1]
CPU1 = REPO / "examples/packs/demo-sat/build/exe/cpu1"
IMAGE = os.environ.get("ORRERY_PACKKIT_IMAGE", "orrery-firmware:dev")
VEHICLE = "demo-sat"
GAIN = 10.0  # DEMO_ACS_GAIN
OMEGA = np.array([0.05, -0.04, 0.03])
STEPS = 20
# docs/link-contract.md
SENSOR_FMT = "<d3dQ"
ACK_FMT = "<dQB3xI"


def _image_present() -> bool:
    if shutil.which("docker") is None:
        return False
    found = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False)
    return found.returncode == 0


pytestmark = [
    pytest.mark.skipif(not available(), reason="run edslink/build.sh to build the EDS database"),
    pytest.mark.skipif(
        not (CPU1 / "core-cpu1").exists(), reason="run examples/packs/demo-sat/build.sh"
    ),
    pytest.mark.skipif(not _image_present(), reason=f"needs Docker and the {IMAGE} image"),
]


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


def _free_ports(count: int) -> list[int]:
    holders = []
    for _ in range(count):
        holder = socket.socket()
        holder.bind(("127.0.0.1", 0))
        holders.append(holder)
    ports = [holder.getsockname()[1] for holder in holders]
    for holder in holders:
        holder.close()
    return ports


def _start_core(sensor: str, cmd: str) -> str:
    """Run demo-sat's core in the firmware image, dialed into the given endpoints."""
    name = f"orrery-packkit-{uuid.uuid4().hex[:8]}"
    subprocess.run(
        [
            "docker", "run", "--detach", "--name", name,
            "--network", "host", "--sysctl", "fs.mqueue.msg_max=64",
            "--user", f"{os.getuid()}:{os.getgid()}",
            "--volume", f"{CPU1}:/fsw", "--workdir", "/fsw",
            "--env", f"ORRERY_ZMQ_SENSOR_ENDPOINT={sensor}",
            "--env", f"ORRERY_ZMQ_CMD_ENDPOINT={cmd}",
            "--env", f"ORRERY_VEHICLE={VEHICLE}",
            IMAGE, "./container-start",
        ],
        check=True,
        capture_output=True,
    )  # fmt: skip
    return name


def _stop_core(name: str) -> None:
    """Print the core's log for a failing test, then remove its container."""
    logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True, check=False)
    subprocess.run(["docker", "rm", "--force", name], capture_output=True, check=False)
    print(logs.stdout[-4000:], logs.stderr[-4000:])


def _core_log(name: str) -> str:
    """The core's console so far: stdout and stderr."""
    logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True, check=False)
    return logs.stdout + logs.stderr


#: demo-sat's devices in mapping order, and each step's faults by device: (fault, value).
DEVICES = ("gyro", "wheels", "tracker")
FAULTS: dict[int, dict[str, tuple[str, float]]] = {}
TRACE: list[TraceRecord] = []


def _faults_frame(sim_time_s: float, frame: int) -> bytes:
    """DEVFAULTS for ``frame`` from ``FAULTS``."""
    due = FAULTS.get(frame, {})
    return pack_device_faults(
        sim_time_s,
        frame,
        [(DEVICE_FAULTS[due[d][0]], due[d][1]) if d in due else (0, 0.0) for d in DEVICES],
    )


@pytest.fixture
def world(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[LockstepDriver, LockstepChannel, list[Actuators], str]]:
    """A lockstep world bound on loopback, with the demo-sat core dialed into it."""
    monkeypatch.setenv("ORRERY_FIRST_TICK_WAIT_S", "60")
    sensor, cmd, truth, echo = (f"tcp://127.0.0.1:{p}" for p in _free_ports(4))
    actuators: list[Actuators] = []
    FAULTS.clear()
    TRACE.clear()
    channel = LockstepChannel(
        name=VEHICLE,
        gyro=lambda: OMEGA,
        apply_torque=lambda torque: None,
        truth_provider=lambda: b"truth",
        kp=np.zeros(3),
        actuator_sink=actuators.append,
        step_marker=True,
        device_fault_provider=_faults_frame,
        device_trace_sink=lambda body: TRACE.extend(unpack_device_trace(body)[2]),
    )
    driver = LockstepDriver(
        _Sim(),
        control_period_s=1.0,
        channels=[channel],
        lockstep=True,
        ack_timeout_s=10.0,
        ack_retry_s=0.5,
    )
    driver.attach_channel(0, bind_link(sensor, cmd, truth, echo))
    driver.flush_link()

    name = _start_core(sensor, cmd)
    try:
        yield driver, channel, actuators, name
    finally:
        _stop_core(name)
        driver.close()


def test_demo_sat_acks_every_step_and_commands_its_wheels(
    world: tuple[LockstepDriver, LockstepChannel, list[Actuators], str],
) -> None:
    """Each step reaches demo_acs through its gyro; its CAN wheels' torques return before ACK."""
    driver, channel, actuators, name = world
    for _ in range(STEPS):
        driver.control_tick()
        driver.sim.TotalSim.SingleStepProcesses()

    assert driver.frame == STEPS, f"the world reached step {driver.frame}, wanted {STEPS}"
    assert (channel.contract_version, channel.flight_name) == (CONTRACT_VERSION, VEHICLE), (
        f"HELLO recorded version {channel.contract_version} name {channel.flight_name!r}"
    )
    assert [a.frame for a in actuators] == list(range(1, STEPS + 1)), (
        f"ACTUATORS arrived for steps {[a.frame for a in actuators]}"
    )
    want = tuple(GAIN * OMEGA)
    for each in actuators:
        assert each.wheel_torques_nm == pytest.approx(want), (
            f"step {each.frame}: wheel torques {each.wheel_torques_nm}, want {want}"
        )
        assert (each.thruster_on_times_s, each.rod_dipoles_am2) == (None, None), each
    assert channel.fcs_mode is None, f"a pack without fcs recorded fcs mode {channel.fcs_mode}"
    assert (driver.stale_torques, driver.foreign_frames, driver.bad_frames) == (0, 0, 0)
    log = _core_log(name)
    for line in (
        "orrery_devices: gyro on i2c /dev/i2c-1 at 0x68",
        "orrery_devices: wheels on can can0",
        "orrery_devices: tracker on serial /dev/ttyS1",
        "orrery_devices tracker: streaming on",
        "devices: 3 placed, 10 inputs, 3 outputs",
        "gyro on /dev/i2c-1 at 0x68, wheels on can0, star tracker on /dev/ttyS1",
    ):
        assert line in log, f"the core's log lacks {line!r}:\n{log[-3000:]}"


def test_device_faults_reach_the_drivers_and_the_trace_shows_them(
    world: tuple[LockstepDriver, LockstepChannel, list[Actuators], str],
) -> None:
    """Silent wheel controllers command nothing; a silent gyro stops acknowledging; both clear."""
    driver, channel, actuators, name = world
    for frame in (4, 5, 6):
        FAULTS[frame] = {"wheels": ("silent", 0.0)}
    for frame in (7, 8, 9):
        FAULTS[frame] = {"gyro": ("silent", 0.0)}
    for _ in range(12):
        driver.control_tick()
        driver.sim.TotalSim.SingleStepProcesses()

    want = tuple(GAIN * OMEGA)
    torques = {a.frame: a.wheel_torques_nm for a in actuators}
    for frame in range(1, 13):
        expected = (0.0, 0.0, 0.0) if frame in (4, 5, 6) else want
        assert torques.get(frame) == pytest.approx(expected), (
            f"step {frame}: wheel torques {torques.get(frame)}, want {expected}"
        )
    by_step: dict[int, set[tuple[str, str, bool]]] = {}
    for record in TRACE:
        entry = (DEVICES[record.device], record.kind, record.faulted)
        by_step.setdefault(record.step, set()).add(entry)
    assert ("gyro", "i2c", False) in by_step[2], by_step[2]
    assert ("wheels", "can_out", False) in by_step[2], by_step[2]
    assert ("wheels", "can_in", True) in by_step[5], by_step[5]
    assert not any(e[:2] == ("wheels", "can_out") for e in by_step[5]), by_step[5]
    assert ("gyro", "i2c_nak", True) in by_step[8], by_step[8]
    assert ("gyro", "i2c", False) in by_step[11], by_step[11]
    assert any(r.kind == "serial_out" and r.data.startswith(b"$ATT") for r in TRACE)
    assert channel.device_trace_frames >= 12, channel.device_trace_frames
    assert (driver.stale_torques, driver.foreign_frames, driver.bad_frames) == (0, 0, 0)
    log = _core_log(name)
    for line in (
        "orrery_devices wheels: fault silent",
        "orrery_devices wheels: fault cleared",
        "orrery_devices gyro: fault silent",
        "a gyro read failed",
    ):
        assert line in log, f"the core's log lacks {line!r}:\n{log[-3000:]}"


class _Wire:
    """The world's two sockets, driven by hand."""

    def __init__(self) -> None:
        sensor_port, cmd_port = _free_ports(2)
        self.sensor = f"tcp://127.0.0.1:{sensor_port}"
        self.cmd = f"tcp://127.0.0.1:{cmd_port}"
        context = zmq.Context.instance()
        self.pub = context.socket(zmq.PUB)
        self.pub.bind(self.sensor)
        self.pull = context.socket(zmq.PULL)
        self.pull.bind(self.cmd)

    def recv(self, timeout_s: float) -> tuple[bytes, bytes] | None:
        if not self.pull.poll(int(timeout_s * 1000)):
            return None
        topic, body = self.pull.recv_multipart()
        return topic, body

    def sensor_frame(self, frame: int) -> None:
        body = struct.pack(SENSOR_FMT, float(frame - 1), *OMEGA, frame)
        self.pub.send_multipart([b"SENSOR", body])

    def step(self, frame: int) -> None:
        self.pub.send_multipart([b"STEP", struct.pack(STEP_FMT, float(frame - 1), frame)])

    def until_ack(self, frame: int, timeout_s: float = 10.0) -> list[tuple[bytes, bytes]]:
        """Frames received up to and including the ACK for ``frame``."""
        got: list[tuple[bytes, bytes]] = []
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            part = self.recv(0.2)
            if part is None:
                continue
            got.append(part)
            if part[0] == b"ACK" and struct.unpack(ACK_FMT, part[1])[1] == frame:
                return got
        raise AssertionError(f"no ACK for step {frame} within {timeout_s:g} s; got {got}")

    def close(self) -> None:
        self.pub.close(linger=0)
        self.pull.close(linger=0)


def test_the_link_app_keeps_the_repeat_and_restart_rules() -> None:
    """A lost STEP runs on SENSOR's repeat, an acked step is re-acked, a lower step resets."""
    wire = _Wire()
    name = _start_core(wire.sensor, wire.cmd)
    try:
        hello = wire.recv(60.0)
        assert hello is not None and hello[0] == b"HELLO", f"first frame {hello}"
        assert unpack_hello(hello[1]) == Hello(CONTRACT_VERSION, VEHICLE)

        # No STEP at all: the world's SENSOR resends run the step.
        deadline = time.monotonic() + 60.0
        got: list[tuple[bytes, bytes]] = []
        while not any(t == b"ACK" for t, _ in got):
            assert time.monotonic() < deadline, f"step 1 never ran on repeated SENSOR: {got}"
            wire.sensor_frame(1)
            part = wire.recv(0.5)
            if part is not None:
                got.append(part)
                got += list(iter(lambda: wire.recv(0.1), None))
        topics = [t for t, _ in got]
        assert topics.index(b"ACTUATORS") < topics.index(b"ACK"), topics
        first_ack = next(b for t, b in got if t == b"ACK")
        assert struct.unpack(ACK_FMT, first_ack)[1:3] == (1, ACK_MODE_NONE)

        # A repeat of the acked step gets the same ACK and nothing else.
        wire.step(1)
        repeat = wire.until_ack(1)
        assert repeat == [(b"ACK", first_ack)], repeat

        wire.sensor_frame(5)
        wire.step(5)
        five = wire.until_ack(5)
        assert [t for t, _ in five] == [b"DEVTRACE", b"ACTUATORS", b"ACK"], five
        assert unpack_actuators(five[1][1]).frame == 5

        # A lower step number is a restarted world: step 2 runs, it is not re-acked as old.
        wire.sensor_frame(2)
        wire.step(2)
        two = wire.until_ack(2)
        assert [t for t, _ in two] == [b"DEVTRACE", b"ACTUATORS", b"ACK"], two
        assert unpack_actuators(two[1][1]).wheel_torques_nm == pytest.approx(tuple(GAIN * OMEGA))
    finally:
        _stop_core(name)
        wire.close()
