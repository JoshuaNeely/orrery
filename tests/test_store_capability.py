"""`emit_store` derives store rows from registry `[part.store]` declarations, not part names.

A writer with no sized store is rejected, and so is a store no part declares. A synthetic
non-camera part exercises the whole path, and the shipped scenarios keep their exact rows.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from codegen.emit_store import StoreConfigError, store_rows
from sim.parts import REPO, load_registry

SCENARIOS = REPO / "sim" / "scenarios"

FAKE_REGISTRY = """
[[part]]
name = "reel"
display = "Synthetic recording recorder (this test's world only)"
zmq_topic = "REELSTATE"
eds_container = "BSK_LINK/ReelState"
container_bytes = 32
topic_offset = 900
topic_name = "BSK_LINK_REEL_STATE_TLM_TOPICID"
mid_name = "BSK_LINK_REEL_STATE_TLM"
consumer = "bsk_link"

[part.store]
payload = "recording"
rate_block = "recorder"
rate_field = "write_rate"
"""


def _registry(tmp_path: Path) -> Path:
    reg = tmp_path / "parts_fake.toml"
    reg.write_text(FAKE_REGISTRY, encoding="utf-8")
    return reg


def _scenario(tmp_path: Path, text: str) -> Path:
    scen = tmp_path / "fake_world.toml"
    scen.write_text(text, encoding="utf-8")
    return scen


def test_the_real_registry_declares_exactly_the_cam_outlet() -> None:
    """The real registry declares exactly one store payload, cam."""
    caps = {p.store.payload: p.store for p in load_registry() if p.store is not None}
    assert set(caps) == {"cam"}
    assert caps["cam"].rate_block == "camera"
    assert caps["cam"].rate_field == "record_rate"


def test_real_scenarios_keep_their_rows_exact(tmp_path: Path) -> None:
    """Shipped scenarios produce their expected store rows."""
    golden = {
        "camera_record.toml": [("chief", "cam", 67108864, 512)],
        "camera_downlink.toml": [("chief", "cam", 67108864, 512)],
    }
    for name, expected in golden.items():
        assert store_rows(SCENARIOS / name) == expected
    # Every scenario that declares stores produces rows.
    for scen in sorted(SCENARIOS.glob("*.toml")):
        if "[[store]]" not in scen.read_text(encoding="utf-8"):
            continue
        rows = store_rows(scen)
        assert rows, f"{scen.name}: declares stores yet store_rows returns none"


def test_a_foreign_part_flights_the_whole_rule(tmp_path: Path) -> None:
    """A synthetic recording-recorder part produces its store row with no camera-specific code."""
    reg, scen = (
        _registry(tmp_path),
        _scenario(
            tmp_path,
            """
[[recorder]]
parent = "probe"
write_rate = 2

[[store]]
parent = "probe"
payload = "recording"
capacity_bytes = 4096
capacity_files = 8
""",
        ),
    )
    assert store_rows(scen, registry=load_registry(reg)) == [("probe", "recording", 4096, 8)]


def test_a_writer_without_a_recorder_is_refused(tmp_path: Path) -> None:
    """A writer with no sized store raises `StoreConfigError`."""
    reg, scen = (
        _registry(tmp_path),
        _scenario(
            tmp_path,
            """
[[recorder]]
parent = "probe"
write_rate = 2
""",
        ),
    )
    with pytest.raises(StoreConfigError, match=r"recording.*no sized recorder.*probe"):
        store_rows(scen, registry=load_registry(reg))


def test_a_recorder_no_part_declares_is_refused(tmp_path: Path) -> None:
    """A store whose payload no part declares raises `StoreConfigError`."""
    reg, scen = (
        _registry(tmp_path),
        _scenario(
            tmp_path,
            """
[[store]]
parent = "probe"
payload = "ghost"
capacity_bytes = 4096
capacity_files = 8
""",
        ),
    )
    with pytest.raises(StoreConfigError, match=r"no part declares.*ghost"):
        store_rows(scen, registry=load_registry(reg))


def test_two_parts_cannot_claim_one_payload(tmp_path: Path) -> None:
    """Two parts declaring the same store payload are rejected at registry load."""
    reg = _registry(tmp_path)
    dupe = reg.read_text(encoding="utf-8") + FAKE_REGISTRY.replace(
        'name = "reel"', 'name = "spool"'
    ).replace("REEL", "SPOOL").replace("900", "901")
    reg.write_text(dupe, encoding="utf-8")
    with pytest.raises(ValueError, match="one recorder payload claimed by two parts"):
        load_registry(reg)


def test_sizing_rules_survive_the_generalization(tmp_path: Path) -> None:
    """Store size limits and one row per store apply to any payload."""
    reg, scen = (
        _registry(tmp_path),
        _scenario(
            tmp_path,
            """
[[store]]
parent = "probe"
payload = "recording"
capacity_bytes = 4096
capacity_files = 513
""",
        ),
    )
    with pytest.raises(StoreConfigError, match="beyond its own index"):
        store_rows(scen, registry=load_registry(reg))
    scen.write_text(
        """
[[store]]
parent = "probe"
payload = "recording"
capacity_bytes = 4096
capacity_files = 8

[[store]]
parent = "probe"
payload = "recording"
capacity_bytes = 8192
capacity_files = 8
""",
        encoding="utf-8",
    )
    with pytest.raises(StoreConfigError, match="two truths about one store"):
        store_rows(scen, registry=load_registry(reg))


def test_no_scenario_out_grows_the_camera_a_store() -> None:
    """Every scenario camera with a nonzero record_rate has a cam store row."""
    for scen in sorted(SCENARIOS.glob("*.toml")):
        doc = tomllib.loads(scen.read_text(encoding="utf-8"))
        if not doc.get("store"):
            continue
        old_writers = {
            str(c["parent"]) for c in doc.get("camera", []) if int(c.get("record_rate", 0)) > 0
        }
        rows = store_rows(scen)
        cam_rows = {v for v, p, _n, _f in rows if p == "cam"}
        assert old_writers <= cam_rows, f"{scen.name}: a writer lost its recorder's row"
