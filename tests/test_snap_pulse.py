"""Camera snapshot trigger (CAM_CMD FC 2): a snapshot is the first capture after the request.

* Only the SNAP handler forwards Pulse=1; SET_CONFIG and re-sent configs carry 0.
* A request is satisfied only by a capture whose ordinal is past the baseline taken at request time.
* A capture not yet on disk keeps the request pending with the shutter open; a missed deadline
  drops it uncounted, so CamState.Snapshots below CAM_HK.SnapshotCmds shows the shortfall.
* The trigger holds the shutter while requests are open, then restores the last ground command.
"""

from __future__ import annotations

import re
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]
BXML = REPO / "cfs_mission" / "mission" / "orrery_defs" / "eds" / "bsk_link.xml"
CXML = REPO / "cfs_mission" / "mission" / "orrery_defs" / "eds" / "cam.xml"
CAM_C = REPO / "cfs_mission" / "mission" / "apps" / "cam" / "fsw" / "src" / "cam_app.c"


def _container_entries(xml: str, name: str) -> list[str]:
    """Return the entry names of one ContainerDataType in declaration order."""
    block = re.search(rf'<ContainerDataType name="{name}".*?</ContainerDataType>', xml, re.DOTALL)
    assert block, f"{name} is no longer in the EDS tree"
    return re.findall(r'<Entry name="([^"]+)"', block.group(0))


def test_the_wire_speaks_the_pulse_on_both_sides() -> None:
    """CamConfig ends with Pulse, CamState ends with Snapshots and CAM_HK counts SnapshotCmds."""
    bxml = BXML.read_text()
    assert _container_entries(bxml, "CamConfig")[-1] == "Pulse", (
        "the ask edge must ride the config frame"
    )
    assert _container_entries(bxml, "CamState")[-1] == "Snapshots", (
        "the delivery monitor must ride the device view"
    )
    hk = _container_entries(CXML.read_text(), "HkTlm_Payload")
    assert "SnapshotCmds" in hk, "the asks have no counter: divergence would be invisible"


def test_the_pulse_is_an_edge_with_exactly_one_source() -> None:
    """cam_app forwards Pulse=1 from one call site and Pulse=0 from the other.

    The pulse is a parameter, not state, so a re-forwarded config cannot carry a stale pulse.
    FC 2 is header-only, and SNAP before the first SET_CONFIG is rejected.
    """
    c = CAM_C.read_text()
    calls = re.findall(r"CAM_ForwardConfig\((\w+)\)", c)
    assert sorted(calls) == ["0", "1"], (
        f"config forwards must be exactly the steady (0) and pulse (1) edges: {calls}"
    )
    assert "case 2:" in c and "CAM_HandleSnap" in c, (
        "FC 2 is in the schema but not in the dispatcher"
    )
    assert "CameraId == 0" in c[c.index("static void CAM_HandleSnap") :], (
        "SNAP does not refuse an uncommanded camera"
    )
    xml = CXML.read_text()
    snap = re.search(r'<ContainerDataType name="SnapCmd".*?</ContainerDataType>', xml, re.DOTALL)
    assert snap and 'entry="Sec.FunctionCode" value="2"' in snap.group(0)


# -- simulation side, without a Basilisk simulation ------------------------------


def _body(tmp: Path, rate: int = 100, mode: str = "cadence") -> Any:  # noqa: ANN401 - a bundle of test doubles
    """Return a `ForgeBody` skeleton wired only to a store outlet, plus its captures.

    Returns (body, store, emitted, camera, captures). Captures 1..4 exist on disk
    (t = 1.0 .. 4.0 s). rate=100 keeps cadence recording from sending anything, so every
    send comes from a trigger. ``mode="snap"`` disables cadence recording entirely.
    """
    from sim import forge_scenario as fz

    captures = [1.0, 2.0, 3.0, 4.0]
    for t in captures:
        (tmp / f"{t:.6f}.png").write_bytes(b"png-" + bytes([int(t * 7)]) * 8)

    emitted: list[bytes] = []
    body = object.__new__(fz.ForgeBody)
    body.name = "unit"
    body._store_emit = emitted.append
    store = {
        "mode": mode,
        "rate": rate,
        "dir": tmp,
        "sent": set(),
        "count": 0,
        "snap": [],
        "snaps": 0,
        "steady_shutter": 0,
    }
    module = SimpleNamespace(cameraIsOn=1, renderRate=1_000_000_000)
    camera = (1, module, None, None, None, None, store)
    return body, store, emitted, camera, captures


def _sent_ordinals(emitted: list[bytes]) -> list[int]:
    """Return the capture ordinals sent, read from the IMG chunk headers."""
    return [struct.unpack_from("<QQII", payload)[1] for payload in emitted]


def test_a_pulse_pays_with_the_next_capture_then_restores(tmp_path: Path) -> None:
    """A request at baseline 2 sends capture 3, counts it and closes the shutter again."""
    body, store, emitted, camera, captures = _body(tmp_path)
    store["snap"].append({"baseline": 2, "deadline_s": 999.0})
    assert body._pump_snap(camera, captures, sim_time_s=10.0) == 1
    assert _sent_ordinals(emitted) == [3], "the pulse took a frame other than the next capture"
    assert store["snap"] == [] and store["snaps"] == 1
    assert camera[1].cameraIsOn == 0, "the pulse left the shutter it borrowed open"


def test_a_pulse_waits_patiently_and_holds_the_shutter(tmp_path: Path) -> None:
    """A request whose capture is not on disk stays pending with the shutter open."""
    body, store, emitted, camera, captures = _body(tmp_path)
    (tmp_path / "3.000000.png").unlink()
    store["steady_shutter"] = 0
    camera[1].cameraIsOn = 0
    store["snap"].append({"baseline": 2, "deadline_s": 999.0})
    assert body._pump_snap(camera, captures, sim_time_s=10.0) == 0
    assert emitted == [] and store["snaps"] == 0
    assert len(store["snap"]) == 1, "the ask gave up before its deadline"
    assert camera[1].cameraIsOn == 1, "the pulse closed the shutter before its frame could render"
    # When the file appears, the pending request sends it on the next step.
    (tmp_path / "3.000000.png").write_bytes(b"late")
    assert body._pump_snap(camera, captures, sim_time_s=11.0) == 1
    assert _sent_ordinals(emitted) == [3] and camera[1].cameraIsOn == 0


def test_an_ask_never_buys_two_frames(tmp_path: Path) -> None:
    """A capture already sent satisfies the request without sending it again."""
    body, store, emitted, camera, captures = _body(tmp_path)
    store["sent"].add("3.000000.png")
    store["snap"].append({"baseline": 2, "deadline_s": 999.0})
    assert body._pump_snap(camera, captures, sim_time_s=10.0) == 1
    assert emitted == [], "a standing send was re-sent for the same ask"
    assert store["snaps"] == 1 and store["snap"] == []


def test_a_missed_deadline_drops_the_ask_uncounted(tmp_path: Path) -> None:
    """A request past its deadline is dropped uncounted and the shutter is restored."""
    body, store, emitted, camera, captures = _body(tmp_path)
    (tmp_path / "3.000000.png").unlink()
    store["steady_shutter"] = 0
    camera[1].cameraIsOn = 0
    store["snap"].append({"baseline": 2, "deadline_s": 9.0})
    assert body._pump_snap(camera, captures, sim_time_s=10.0) == 0
    assert store["snap"] == [] and store["snaps"] == 0 and emitted == []
    assert camera[1].cameraIsOn == 0, "a dropped ask left the shutter commandeered"


def test_the_config_frame_round_trips_with_its_edge() -> None:
    """CamConfig round-trips Pulse, and steady frames default to 0."""
    from sim.eds_link import decode_cam_config, encode_cam_config

    steady = bytes(encode_cam_config(3.5, 42, 1, 0, 4.25))
    assert len(steady) == 48, "the CamConfig row declares 48 B (Pulse included)"
    assert decode_cam_config(steady).pulse == 0

    pulse = bytes(encode_cam_config(4.0, 43, 1, 0, 4.25, pulse=1))
    cfg = decode_cam_config(pulse)
    assert cfg.pulse == 1 and cfg.shutter == 0, (
        "the edge must not masquerade as a steady shutter command"
    )


def test_snap_mode_closes_the_cadence_check_by_declaration(tmp_path: Path) -> None:
    """In snap mode cadence recording sends nothing and each request sends one capture.

    rate 0 never reaches the modulo, and a delivered snapshot counts as recorded.
    """
    body, store, emitted, camera, captures = _body(tmp_path, rate=0, mode="snap")
    assert body._pump_store(camera, captures) == 0, "snap mode shipped a steady capture"
    assert emitted == []
    store["snap"].append({"baseline": 2, "deadline_s": 999.0})
    assert body._pump_snap(camera, captures, sim_time_s=10.0) == 1
    assert _sent_ordinals(emitted) == [3]
    assert body._pump_store(camera, captures) == 1, "a delivered pulse is not counted as recorded"
    assert body._pump_store(camera, captures) == 1, "the steady outlet stays shut forever"


def test_the_snap_scenario_declares_its_own_check() -> None:
    """camera_snap.toml declares snap mode without record_rate and has a sized store."""
    import tomllib

    facts = tomllib.loads((REPO / "sim" / "scenarios" / "camera_snap.toml").read_text())
    cams = facts["camera"]
    assert len(cams) == 1 and cams[0]["record_mode"] == "snap"
    assert "record_rate" not in cams[0], (
        "cadence smuggled beside a declared snap outlet: the schema would refuse this file"
    )
    assert cams[0].get("downlink", False) is False
    assert any(row["parent"] == cams[0]["parent"] for row in facts["store"]), (
        "an open outlet with no sized recorder"
    )


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
