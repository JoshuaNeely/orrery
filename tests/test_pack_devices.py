"""A mission pack's devices take faults from the world, and their bus traffic reaches the record."""

from __future__ import annotations

import asyncio
import json
import struct
from pathlib import Path

import pytest

from control.packs import PackStore
from sim import forge_scenario as fz
from sim.contract import (
    DEVFAULTS_FMT,
    DEVTRACE_HEAD,
    DEVTRACE_RECORD,
    pack_device_faults,
    unpack_device_trace,
)
from sim.faults import ANY_DEVICE, catalogue, catalogue_json, check_fault
from sim.pack_devices import ENV, DeviceTrace, PackDeviceError, declared
from sim.scenario_events import check
from sim.scenario_events import parse as parse_events
from tests.test_instructor import CHIEF
from tests.test_pack_install import REF, SCENARIOS, _Services, _zip_dir
from tests.test_packs import DEVICE, FLIGHT, MAPPING, _pack, _tar


def _found(devices: list[str] | None) -> dict:
    return catalogue(
        [{"name": "chief", "sensors": [{"type": "imuSensor"}]}], devices={"chief": devices}
    )


def test_a_pack_vehicle_names_its_devices_apart_from_its_sensors() -> None:
    """``device:imu`` and the sensor ``imu`` are two components; faults check their values."""
    found = _found(["imu", "wheels"])
    assert {"imu", "device:imu", "device:wheels"} <= set(found["chief"])
    command = {"vehicle": "chief", "component": "device:imu", "fault": "corrupt", "value": 0.01}
    assert check_fault(command, found)["value"] == 0.01
    for value, why in ((None, "needs a value"), (0.0, r"\(0, 1\]"), (1.5, r"\(0, 1\]")):
        with pytest.raises(ValueError, match=why):
            check_fault({**command, "value": value}, found)
    with pytest.raises(ValueError, match="takes faults silent, stuck, dropout, latency, corrupt"):
        check_fault({**command, "fault": "bias", "value": 1.0}, found)
    with pytest.raises(ValueError, match="no component 'device:gyro'"):
        check_fault({**command, "component": "device:gyro"}, found)
    dropout = {**command, "fault": "dropout", "value": 0.2}
    assert check_fault(dropout, found)["value"] == 0.2
    with pytest.raises(ValueError, match=r"dropout is a probability in \(0, 1\]"):
        check_fault({**dropout, "value": 0.0}, found)
    late = {**command, "fault": "latency", "value": 3.0}
    assert check_fault(late, found)["value"] == 3.0
    for value in (0.0, 2.5, 65.0):
        with pytest.raises(ValueError, match="latency is whole steps, 1 to 64"):
            check_fault({**late, "value": value}, found)


def test_devices_not_yet_known_accept_any_device_name_and_stay_out_of_menus() -> None:
    """Before the pack resolves, any ``device:<name>`` passes; the menus list no stand-in."""
    found = _found(None)
    command = {"vehicle": "chief", "component": "device:gyro", "fault": "silent"}
    assert check_fault(command, found)["component"] == "device:gyro"
    with pytest.raises(ValueError, match="no component 'device:'"):
        check_fault({**command, "component": "device:"}, found)
    assert ANY_DEVICE not in str(catalogue_json(found)), catalogue_json(found)
    plain = catalogue([{"name": "chief"}])
    with pytest.raises(ValueError, match="no component 'device:gyro'"):
        check_fault(command, plain)


def test_the_faults_frame_carries_one_fault_per_device_in_mapping_order() -> None:
    """Unused entries are zero; the frame is the size the link app checks."""
    body = pack_device_faults(4.0, 4, [(0, 0.0), (3, 0.25)])
    assert len(body) == struct.calcsize(DEVFAULTS_FMT) == 536
    fields = struct.unpack(DEVFAULTS_FMT, body)
    assert fields[:7] == (4.0, 4, 2, 0, 0.0, 3, 0.25), fields[:7]
    assert set(fields[7:]) == {0}
    with pytest.raises(ValueError, match="33 devices"):
        pack_device_faults(0.0, 1, [(0, 0.0)] * 33)


def test_a_world_sends_each_device_its_strongest_fault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A device takes its first fault of silent, stuck, dropout, latency, corrupt; clear ends it."""
    monkeypatch.setenv(ENV, json.dumps({"chief": ["gyro", "wheels"]}))
    world = fz.ForgeScenario(CHIEF)
    body = world.body
    assert body.devices == ["gyro", "wheels"]
    body.inject_fault("device:gyro", "corrupt", 0.5)
    body.inject_fault("device:wheels", "stuck")
    codes = struct.unpack(DEVFAULTS_FMT, body.device_faults_frame(1.0, 1))[3:7]
    assert codes == (3, 0.5, 2, 0.0), codes
    body.inject_fault("device:wheels", "latency", 2.0)
    codes = struct.unpack(DEVFAULTS_FMT, body.device_faults_frame(1.5, 1))[5:7]
    assert codes == (2, 0.0), f"stuck outranks latency, sent {codes}"
    body.clear_fault("device:wheels")
    body.inject_fault("device:wheels", "dropout", 0.1)
    body.inject_fault("device:wheels", "latency", 2.0)
    codes = struct.unpack(DEVFAULTS_FMT, body.device_faults_frame(1.7, 1))[5:7]
    assert codes == (4, 0.1), f"dropout outranks latency, sent {codes}"
    body.inject_fault("device:gyro", "silent")
    assert struct.unpack(DEVFAULTS_FMT, body.device_faults_frame(2.0, 2))[3] == 1
    body.clear_fault("device:gyro")
    assert struct.unpack(DEVFAULTS_FMT, body.device_faults_frame(3.0, 3))[3:5] == (0, 0.0)
    events = parse_events(
        [{"at": 5.0, "action": {"kind": "fault", "vehicle": "chief",
                                "component": "device:tracker", "fault": "silent"}}]
    )  # fmt: skip
    problems = check(events, {"chief": body.components})
    assert problems and "no component 'device:tracker'" in problems[0][1], problems


def test_a_world_refuses_device_names_that_do_not_parse(monkeypatch: pytest.MonkeyPatch) -> None:
    """A malformed device list is refused before anything is built."""
    for raw in ("{", '{"chief": "gyro"}', '{"chief": [1]}'):
        monkeypatch.setenv(ENV, raw)
        with pytest.raises(PackDeviceError, match=ENV):
            declared()
    monkeypatch.setenv(ENV, "{")
    with pytest.raises(fz.ForgeError, match=ENV):
        fz.ForgeScenario(CHIEF)


def _trace_body(step: int, dropped: int, records: list[tuple[int, int, int, bytes]]) -> bytes:
    body = struct.pack(DEVTRACE_HEAD, step, dropped)
    for device, kind, ident, data in records:
        body += struct.pack(DEVTRACE_RECORD, step, device, kind, len(data), ident) + data
    return body


def test_the_trace_file_names_each_device_and_splits_i2c_transfers(tmp_path: Path) -> None:
    """Each record becomes a line; I2C splits written and read bytes; drops get their own line."""
    trace = DeviceTrace(tmp_path / "devices.jsonl", {"chief": ["gyro", "wheels", "tracker"]})
    body = _trace_body(
        7,
        2,
        [
            (0, 3, 0x68 | (1 << 16), b"\x10\x00\x12"),
            (0, 4 | 0x80, 0x68 | (1 << 16), b"\x10"),
            (1, 6, 0x181, b"\x00\x00\x80\x3f"),
            (2, 2 | 0x80, 0, b"$ATT"),
        ],
    )
    trace.write("chief", 7.0, body)
    trace.write("chief", 8.0, b"\x00")
    lines = [json.loads(line) for line in (tmp_path / "devices.jsonl").read_text().splitlines()]
    assert lines[0]["spacecraft"] == {"chief": ["gyro", "wheels", "tracker"]}
    gyro, nak, wheel, tracker, dropped = lines[1:]
    assert (gyro["device"], gyro["kind"], gyro["address"], gyro["write"], gyro["read"]) == (
        "gyro", "i2c", 0x68, "10", "0012"
    )  # fmt: skip
    assert nak["kind"] == "i2c_nak" and nak["faulted"] and "read" not in nak, nak
    assert (wheel["device"], wheel["id"], wheel["data"]) == ("wheels", 0x181, "0000803f")
    assert tracker["faulted"] and tracker["data"] == b"$ATT".hex(), tracker
    assert dropped == {"t": 7.0, "vehicle": "chief", "step": 7, "dropped": 2}
    assert (trace.records, trace.dropped, trace.malformed) == (4, 2, 1)


def test_a_trace_that_runs_past_its_frame_is_refused() -> None:
    """A record whose length overruns the body, or an unknown kind, does not decode."""
    whole = _trace_body(1, 0, [(0, 1, 0, b"abc")])
    assert unpack_device_trace(whole)[2][0].data == b"abc"
    with pytest.raises(ValueError, match="runs past"):
        unpack_device_trace(whole[:-1])
    with pytest.raises(ValueError, match="kind 9"):
        unpack_device_trace(_trace_body(1, 0, [(0, 9, 0, b"")]))


def test_a_pack_record_without_device_names_takes_them_from_its_pack(tmp_path: Path) -> None:
    """Control fills in the device list of a record written without one."""
    store = PackStore(tmp_path / "packs")
    image = _tar({**FLIGHT, "exe/cpu1/orrery_devices.so": b"", "exe/cpu1/devices/models.so": b""})
    root = _pack(tmp_path / "pack", flight=image)
    (root / "mapping.toml").write_text(MAPPING + DEVICE)
    record = asyncio.run(store.install(_zip_dir(root), _Services(), "admin"))
    assert record.devices == ["wheels", "gyro"]
    path = store.root / record.ref / "record.json"
    raw = json.loads(path.read_text())
    del raw["devices"]
    path.write_text(json.dumps(raw))
    assert store.get(record.ref).devices == ["wheels", "gyro"]
    assert "devices" in json.loads(path.read_text())


_DEVICE_EVENT = """
[[events]]
at = 30.0
action = { kind = "fault", vehicle = "chief", component = "device:gyro", fault = "silent" }
"""


def test_the_plan_and_console_take_device_faults_only_on_a_pack_spacecraft(
    tmp_path: Path,
) -> None:
    """Before the pack resolves, a device fault passes on a pack spacecraft and fails elsewhere."""
    from console.validation import validate_text
    from control.plan import PlanError, plan_scenario

    text = (SCENARIOS / "pair_ops.toml").read_text(encoding="utf-8")
    path = tmp_path / "pair_devices.toml"
    path.write_text(text + f'\n[pack]\nchief = "{REF}"\n' + _DEVICE_EVENT, encoding="utf-8")
    assert [v.name for v in plan_scenario(path).vehicles if v.pack] == ["chief"]
    report = validate_text(path.read_text(), stem="pair_devices", scratch=tmp_path)
    assert report.ok, [d.message for d in report.diagnostics if d.severity == "error"]
    path.write_text(text + _DEVICE_EVENT, encoding="utf-8")
    with pytest.raises(PlanError, match="no component 'device:gyro'"):
        plan_scenario(path)
    report = validate_text(path.read_text(), stem="pair_devices", scratch=tmp_path)
    assert not report.ok
