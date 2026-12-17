"""The Basilisk <-> cFS link schema in ``bsk_link.xml``.

Link types are little-endian so EdsLib bytes match the C structs flight apps read, and
``edslink/`` and ``codegen/eds2cosmos`` consume the same XML files.
"""

from __future__ import annotations

import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from codegen.eds_model import load_eds
from codegen.eds_sources import (
    CFS,
    CMAKE_MANIFEST,
    MISSION_DEFS_EDS,
    REPO,
    all_xml_files,
    cmake_manifest,
    db_source_dirs,
    mission_define_files,
)

pytestmark = pytest.mark.skipif(
    not CFS.is_dir(), reason="cFS is not fetched: run scripts/fetch_cfs.sh"
)

# The link package lives with the mission EDS because its frames have Software Bus TopicIds.
LINK_XML = MISSION_DEFS_EDS / "bsk_link.xml"
EDSLINK = REPO / "edslink"
DIST = EDSLINK / "dist"
ENCODINGS = ("IntegerDataEncoding", "FloatDataEncoding", "RealDataEncoding")


def test_link_package_declares_target_native_order() -> None:
    """Every link data type pins littleEndian; nothing inherits the bigEndian default."""
    root = ET.parse(LINK_XML).getroot()
    encodings = [el for el in root.iter() if el.tag.rsplit("}")[-1] in ENCODINGS]
    assert len(encodings) >= 3, "link package lost a data type"
    for enc in encodings:
        assert enc.get("byteOrder") == "littleEndian", (
            f"a {enc.get('sizeInBits')}-bit link field is {enc.get('byteOrder')!r}; the "
            "non-EDS cFE runtime puts payload bytes in target-native order"
        )
    assert 'byteOrder="bigEndian"' not in LINK_XML.read_text()


def test_codegen_parses_the_link_package_too() -> None:
    """The codegen EDS loader parses the link XML and finds its frames."""
    eds = load_eds(CFS, mission_define_files(), extra_files=[])
    assert "BSK_LINK/SensorFrame" in eds.types
    assert "BSK_LINK/TorqueCommand" in eds.types
    assert "BSK_LINK/OnboardState" in eds.types, (
        "onboard-state frame missing from the shared schema"
    )


def test_cmake_mirror_matches_the_python_enumeration() -> None:
    """edslink/eds_dirs.cmake is a current mirror of codegen.eds_sources."""
    assert CMAKE_MANIFEST.read_text() == cmake_manifest(db_source_dirs()), (
        "run: uv run python -m codegen.eds_sources --write"
    )
    assert LINK_XML in all_xml_files(), "link package missing from the shared EDS file list"


def test_step_ack_decode_matches_packed_bytes() -> None:
    """decode_step_ack reads the 24 B StepAck from plain struct bytes."""
    if not (DIST / "EdsLib.so").is_file():
        pytest.skip("run edslink/build.sh to build the EdsLib database and binding")
    import struct

    from sim.eds_link import decode_step_ack

    payload = struct.pack("<dQb3xI", 4.5, 9, 1, 7)
    ack = decode_step_ack(payload)
    assert (ack.sim_time_s, ack.frame, ack.mode, ack.torques_issued) == (4.5, 9, 1, 7)


def test_onboard_state_codec_round_trip() -> None:
    """OnboardState round-trips four of its wheel slots through the registry codec as C bytes."""
    if not (DIST / "EdsLib.so").is_file():
        pytest.skip("run edslink/build.sh to build the EdsLib database and binding")
    import struct

    from sim.eds_link import decode_onboard_state, encode_container

    wheels = (123.5, -60.25, 0.5, 7.0)
    slots = (*wheels, 0.0, 0.0)
    quat = (0.99, 0.01, -0.02, 0.03)
    css = (0.8, 0.1, 0.0, 0.5)
    mag = (-2.6e-5, 5e-6, 1.1e-5)

    payload = encode_container(
        "BSK_LINK/OnboardState",
        {
            "SimTimeS": 5.5,
            "Frame": 11,
            "WheelCount": 4,
            "WheelSpeeds": slots,
            "StQuatBn": quat,
            "CssCos": css,
            "MagB": mag,
        },
    )
    assert len(payload) == 160, "the registry row and the C pair pin 160 B"
    state = decode_onboard_state(payload)
    assert (state.sim_time_s, state.frame) == (5.5, 11)
    assert (state.wheel_speeds, state.st_quat_bn, state.css_cos, state.mag_b) == (
        wheels,
        quat,
        css,
        mag,
    )
    assert payload == struct.pack("<dQQ17d", 5.5, 11, 4, *slots, *quat, *css, *mag)


def test_nav_state_codec_round_trip() -> None:
    """NavState round-trips through the registry codec as plain C bytes."""
    if not (DIST / "EdsLib.so").is_file():
        pytest.skip("run edslink/build.sh to build the EdsLib database and binding")
    import struct

    from sim.eds_link import decode_nav_state, encode_container

    pos = (7.0e6, -2.0e5, 1.0e3)
    vel = (-0.3, 7.1, 0.2)

    payload = encode_container(
        "BSK_LINK/NavState",
        {"SimTimeS": 6.5, "Frame": 13, "RBnN": pos, "VBnN": vel},
    )
    assert len(payload) == 64, "the registry row and the C pair pin 64 B"
    fix = decode_nav_state(payload)
    assert (fix.sim_time_s, fix.frame) == (6.5, 13)
    assert (fix.r_bn_n, fix.v_bn_n) == (pos, vel)
    assert payload == struct.pack("<dQ6d", 6.5, 13, *pos, *vel)


def test_opnav_container_round_trips_through_the_registry_check() -> None:
    """OpNavState round-trips through the registry codec at 72 B."""
    if not (DIST / "EdsLib.so").is_file():
        pytest.skip("run edslink/build.sh to build the EdsLib database and binding")
    import struct

    from sim.eds_link import decode_opnav_state, encode_container

    los = (1.2e7, -3.4e5, 5.6e4)
    payload = encode_container(
        "BSK_LINK/OpNavState",
        {
            "SimTimeS": 3.5,
            "Frame": 7,
            "RBnB": los,
            "PlanetId": 1,
            "CameraId": 2,
            "Valid": 1,
            "FaultDetected": 0,
        },
    )
    assert payload == struct.pack("<dQ3d4Q", 3.5, 7, *los, 1, 2, 1, 0)
    assert len(payload) == 72, "the registry row and the XML container must agree on 72 B"
    fix = decode_opnav_state(payload)
    assert (fix.sim_time_s, fix.frame) == (3.5, 7)
    assert fix.r_bn_b == pytest.approx(los)
    assert (fix.planet_id, fix.camera_id) == (1, 2)
    assert fix.valid and not fix.fault_detected


def test_container_codec_refuses_unregistered_containers() -> None:
    """encode_container refuses containers that are not implemented registry parts."""
    if not (DIST / "EdsLib.so").is_file():
        pytest.skip("run edslink/build.sh to build the EdsLib database and binding")
    from sim.eds_link import LinkUnavailable, encode_container

    with pytest.raises(LinkUnavailable, match="not an implemented registry container"):
        encode_container("BSK_LINK/SensorFrame", {"SimTimeS": 1.0, "Frame": 2})
    with pytest.raises(LinkUnavailable, match="not an implemented registry container"):
        encode_container("BSK_LINK/CameraState", {"SimTimeS": 1.0})


def test_edslink_dist_env_selects_the_worlds_own_binding(tmp_path: Path) -> None:
    """EDSLINK_DIST selects the binding directory at import time.

    Runs in a subprocess because reloading the module would affect other tests.
    """
    probe = "import sim.eds_link as m; print(m.DIST); print(m.available())"
    other = tmp_path / "cp312-dist"
    other.mkdir()
    env = {**os.environ, "EDSLINK_DIST": str(other)}
    pointed = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert pointed.returncode == 0, pointed.stdout + pointed.stderr
    lines = pointed.stdout.splitlines()
    assert lines[0] == str(other)
    # Nothing is built there, so the link reports unavailable.
    assert lines[1] == "False"

    host = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        check=False,
    )
    assert host.returncode == 0, host.stdout + host.stderr
    assert host.stdout.splitlines()[0] == str(EDSLINK / "dist")


def test_built_database_encodes_frames_as_c_structs() -> None:
    """edslink/verify.py confirms EdsLib bytes equal struct.pack bytes for every link frame."""
    if not (DIST / "EdsLib.so").is_file():
        pytest.skip("run edslink/build.sh to build the EdsLib database and binding")
    result = subprocess.run(
        [sys.executable, str(EDSLINK / "verify.py")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "EDSLINK VERIFY OK" in result.stdout


def test_housekeeping_float_vector_decodes_at_model_offsets() -> None:
    """``FCS_HK_TLM.Kp`` is three little-endian float64s that wire_float decodes at model offsets.

    ``Packet.wire_get`` decodes integers, so it would return the bit pattern instead.
    """
    import struct

    from codegen.eds2cosmos import build_eds
    from codegen.eds_model import Leaf
    from sim.fcs_probe import wire_float
    from sim.ground_probe import CFS, MISSION_DEFS

    pkts = {p.name: p for p in build_eds(CFS, MISSION_DEFS).packets()}
    hk = pkts["FCS_HK_TLM"]
    offsets = []
    for i in range(3):
        leaf = next(item for item in hk.items if item.name.endswith(f".Kp_{i}"))
        assert isinstance(leaf, Leaf)
        assert (leaf.cbase, leaf.bits, leaf.big_endian) == ("float", 64, False)
        offsets.append(hk.byte_offset(f".Kp_{i}"))

    payload = bytearray(max(offsets) + 8)
    for off, value in zip(offsets, (11.0, 12.0, 13.0), strict=True):
        struct.pack_into("<d", payload, off, value)
    got = tuple(wire_float(bytes(payload), off) for off in offsets)
    assert got == (11.0, 12.0, 13.0)
