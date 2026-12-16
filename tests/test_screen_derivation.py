"""`codegen/emit_screens.py` writes each vehicle's `equipment.txt` equipment screen.

Widgets reference only items in the generated defs. Checks: each pair vehicle lists its own
mounts, every widget item exists, a synthetic non-camera part generates correctly, and a
mounted row with no packet is rejected.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest

from codegen.emit_screens import PLUGIN, ScreenDefError, read_tlm_packets, write_screens
from sim.parts import REPO, Part, StoreCapability

SCENARIOS = REPO / "sim" / "scenarios"


def _part(**over: Any) -> Part:  # noqa: ANN401 - arbitrary Part field overrides
    base: dict[str, Any] = dict(
        name="reel",
        display="Synthetic recording drive (this test's world only)",
        kind="opinion",
        implemented=True,
        bskforge_types=("reeldrive",),
        bsk_output_msg="",
        zmq_topic="REELSTATE",
        eds_container="BSK_LINK/ReelState",
        container_bytes=32,
        topic_offset=900,
        topic_name="BSK_LINK_REEL_STATE_TLM_TOPICID",
        mid_name="BSK_LINK_REEL_STATE_TLM",
        evs_info="",
        evs_info_id=0,
        evs_label="",
        consumer="bsk_link",
    )
    base.update(over)
    return Part(**base)  # type: ignore[arg-type]


REEL_DEFS = """TELEMETRY SAT_PROBE BSK_LINK_REEL_STATE_TLM BIG_ENDIAN "reel state"
  APPEND_ID_ITEM PKTID 16 UINT 2260 "the packet id the stream classifies on"
  APPEND_ITEM SECONDS 32 UINT "auto-generated from EDS"
  APPEND_ITEM PAD_ALIGN 16 UINT "alignment padding"
  APPEND_ITEM RECORDING_WRITES 32 UINT "auto-generated from EDS"
"""


def _scratch_world(tmp_path: Path, scenario_text: str) -> tuple[Path, Path]:
    scen = tmp_path / "world.toml"
    scen.write_text(scenario_text, encoding="utf-8")
    defs = tmp_path / "plugin" / "targets" / "SAT_PROBE" / "cmd_tlm"
    defs.mkdir(parents=True)
    (defs / "probe_tlm_def.txt").write_text(REEL_DEFS, encoding="utf-8")
    return scen, tmp_path / "plugin"


def test_read_tlm_parses_the_real_defs() -> None:
    """`read_tlm_packets` parses the shipped telemetry definitions."""
    pkts = read_tlm_packets(PLUGIN / "targets" / "SAT_CHIEF" / "cmd_tlm")
    assert "BSK_LINK_ATTITUDE_STATE_TLM" in pkts
    items = pkts["BSK_LINK_ATTITUDE_STATE_TLM"].items
    assert items and "SIM_TIME_S" in items


def test_padding_never_shows(tmp_path: Path) -> None:
    """Padding items are dropped from parsed packets."""
    defs = tmp_path / "cmd_tlm"
    defs.mkdir()
    (defs / "x_tlm_def.txt").write_text(REEL_DEFS, encoding="utf-8")
    pkts = read_tlm_packets(defs)
    items = pkts["BSK_LINK_REEL_STATE_TLM"].items
    assert "RECORDING_WRITES" in items and "PAD_ALIGN" not in items


def test_a_reel_world_forgets_the_camera(tmp_path: Path) -> None:
    """A synthetic recording-drive part and store generate a stable screen without camera code."""
    scen, plugin = _scratch_world(
        tmp_path,
        """
[[spacecraft]]
name = "probe"

[[spacecraft.effectors]]
type = "reeldrive"
name = "recording1"

[[store]]
parent = "probe"
payload = "recording"
capacity_bytes = 4096
capacity_files = 9
""",
    )
    parts = [
        _part(
            store=StoreCapability(
                payload="recording", rate_block="recorder", rate_field="write_rate"
            )
        )
    ]
    landed = write_screens(scen, parts=parts, plugin=plugin)
    text = landed[0].read_text(encoding="utf-8")
    assert "SAT_PROBE BSK_LINK_REEL_STATE_TLM RECORDING_WRITES" in text
    assert "[reel]" in text
    assert "recorder outlet: recording payload, 4096 bytes / 9 files" in text
    # A second run writes identical bytes.
    again = write_screens(scen, parts=parts, plugin=plugin)
    assert again[0].read_text(encoding="utf-8") == text


def test_a_mounted_row_without_a_frame_refuses(tmp_path: Path) -> None:
    """A mounted part with no packet in the defs, or not implemented, raises `ScreenDefError`."""
    scen, plugin = _scratch_world(
        tmp_path,
        """
[[spacecraft]]
name = "probe"

[[spacecraft.effectors]]
type = "ghostdrive"
name = "g1"
""",
    )
    ghost = _part(
        name="ghost",
        display="Phantom",
        bskforge_types=("ghostdrive",),
        mid_name="BSK_LINK_GHOST_STATE_TLM",
    )
    with pytest.raises(ScreenDefError, match=r"ghost.*BSK_LINK_GHOST_STATE_TLM.*stale"):
        write_screens(scen, parts=[ghost], plugin=plugin)
    unimplemented = dataclasses.replace(ghost, implemented=False)
    with pytest.raises(ScreenDefError, match="not implemented"):
        write_screens(scen, parts=[unimplemented], plugin=plugin)


def test_missing_defs_refuse(tmp_path: Path) -> None:
    """Missing defs raise `ScreenDefError` pointing at regen_defs.sh."""
    scen = tmp_path / "world.toml"
    scen.write_text('[[spacecraft]]\nname = "probe"\n', encoding="utf-8")
    with pytest.raises(ScreenDefError, match=r"regen_defs\.sh"):
        write_screens(scen, parts=[], plugin=tmp_path / "plugin")


def _ship_scratch(tmp_path: Path, *targets: str) -> Path:
    """Copy only the given targets' telemetry defs into a scratch plugin directory."""
    plugin = tmp_path / "plugin"
    for target in targets:
        src = PLUGIN / "targets" / target / "cmd_tlm"
        dst = plugin / "targets" / target / "cmd_tlm"
        dst.mkdir(parents=True)
        for f in src.glob("*_tlm_def.txt"):
            (dst / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    return plugin


def test_pair_and_camera_scenarios_catalog_their_own_mounts(tmp_path: Path) -> None:
    """Each vehicle's screen lists its own camera rows and store sizing."""
    plugin = _ship_scratch(tmp_path, "SAT_CHIEF", "SAT_DEPUTY")
    write_screens(SCENARIOS / "pair_ops.toml", plugin=plugin)
    chief = (plugin / "targets" / "SAT_CHIEF" / "screens" / "equipment.txt").read_text()
    deputy = (plugin / "targets" / "SAT_DEPUTY" / "screens" / "equipment.txt").read_text()
    # Both GEO vehicles carry a camera, sun sensors and a sized store.
    assert "[attitude]" in chief
    for name, text in (("chief", chief), ("deputy", deputy)):
        assert "[opnav]" in text and "[camstate]" in text, f"{name} mounted an camera unseen"
        assert "[sunaspect]" in text, f"{name} sun cells missing from its carries"
        assert "recorder outlet: cam payload, 33554432 bytes / 256 files" in text, (
            f"{name} store not sized on its own screen"
        )

    write_screens(SCENARIOS / "camera_record.toml", plugin=plugin)
    chief_camera = (plugin / "targets" / "SAT_CHIEF" / "screens" / "equipment.txt").read_text()
    assert "[opnav]" in chief_camera and "[camstate]" in chief_camera
    assert "recorder outlet: cam payload, 67108864 bytes / 512 files" in chief_camera


def test_every_widget_references_a_real_item(tmp_path: Path) -> None:
    """Every LABELVALUE widget references a packet and item that exist in the defs."""
    plugin = _ship_scratch(tmp_path, "SAT_CHIEF", "SAT_DEPUTY")
    for scen in (SCENARIOS / "pair_ops.toml", SCENARIOS / "camera_record.toml"):
        write_screens(scen, plugin=plugin)
    for target in ("SAT_CHIEF", "SAT_DEPUTY"):
        defs = read_tlm_packets(PLUGIN / "targets" / target / "cmd_tlm")
        screen = plugin / "targets" / target / "screens" / "equipment.txt"
        n = 0
        for line in screen.read_text(encoding="utf-8").splitlines():
            if not line.strip().startswith("LABELVALUE"):
                continue
            _verb, tgt, packet, item = line.split()
            assert tgt == target, f"{target}: screen references {tgt}"
            assert packet in defs, f"{target}: invented packet {packet}"
            assert item in defs[packet].items, f"{target}.{packet}: invented item {item}"
            n += 1
        assert n > 10, f"{target}: a screen with {n} widgets is barely a catalog"


def test_the_store_line_follows_the_scenario(tmp_path: Path) -> None:
    """The recorder line shows the scenario's store sizing."""
    plugin = _ship_scratch(tmp_path, "SAT_CHIEF")
    text = (SCENARIOS / "camera_record.toml").read_text(encoding="utf-8")
    text = text.replace("capacity_bytes = 67108864", "capacity_bytes = 4096")
    text = text.replace("capacity_files = 512", "capacity_files = 9")
    scen = tmp_path / "small_store.toml"
    scen.write_text(text, encoding="utf-8")
    write_screens(scen, plugin=plugin)
    screen = (plugin / "targets" / "SAT_CHIEF" / "screens" / "equipment.txt").read_text()
    assert "recorder outlet: cam payload, 4096 bytes / 9 files" in screen
    assert "67108864" not in screen
