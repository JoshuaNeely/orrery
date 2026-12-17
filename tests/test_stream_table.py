"""The simulation-to-flight stream table is defined by registry `stream_slot` values.

The walk reproduces the published order, the firmware digest ignores stream wiring, and a slot
without a presence/provider (or the reverse) fails registry load.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

import sim.forge_scenario as forge
from sim.parts import REPO, Part, load_registry, registry_digest

REGISTRY = REPO / "registry" / "parts.toml"

# Published stream order. It differs from registry file order; new rows append at the end.
FLOWN_ORDER = [
    "onboard",
    "gnss",
    "attitude",
    "opnav",
    "camstate",
    "fuel",
    "transponder",
    "sunaspect",
    "power",
    "thermal",
    "hinge",
    "downlink",
    "authority",
    "guidance",
    "torquers",
    "pdu",
    "payload",
    "module_telemetry",
]


def _streamed() -> list[Part]:
    rows = [p for p in load_registry() if p.stream_slot]
    return sorted(rows, key=lambda p: p.stream_slot)


def test_walked_order_is_the_flown_order() -> None:
    """Rows sorted by stream_slot give `FLOWN_ORDER`."""
    assert [p.name for p in _streamed()] == FLOWN_ORDER


def test_slots_are_dense_from_one() -> None:
    """Stream slots run 1..N without gaps."""
    assert [p.stream_slot for p in _streamed()] == list(range(1, len(FLOWN_ORDER) + 1))


def test_file_order_and_stream_order_legitimately_differ() -> None:
    """Registry file order differs from stream order."""
    file_order = [p.name for p in load_registry() if p.stream_slot]
    assert file_order != FLOWN_ORDER
    assert file_order[0] == "gnss" and FLOWN_ORDER[0] == "onboard"


def test_driver_knows_every_row_by_name() -> None:
    """Every streamed row's presence and provider are registered in `forge_scenario`."""
    for p in _streamed():
        assert p.presence in forge.STREAM_FACTS
        assert p.provider in forge.STREAM_PROVIDERS


def test_firmware_digest_blind_to_stream_wiring() -> None:
    """Removing stream wiring from every row leaves the registry digest unchanged.

    test_equipment_handshake covers the converse: a new topic or container changes the digest.
    """
    parts = load_registry()
    unwired = [dataclasses.replace(p, stream_slot=0, presence="", provider="") for p in parts]
    assert registry_digest(parts) == registry_digest(unwired)


def _mutated(tmp_path: Path, old: str, new: str, count: int = 1) -> Path:
    text = REGISTRY.read_text(encoding="utf-8")
    assert old in text
    out = tmp_path / "parts.toml"
    out.write_text(text.replace(old, new, count), encoding="utf-8")
    return out


def test_duplicate_slot_refuses(tmp_path: Path) -> None:
    """Two rows with the same stream_slot fail registry load."""
    with pytest.raises(ValueError, match="one publish slot"):
        load_registry(_mutated(tmp_path, "stream_slot = 3", "stream_slot = 4"))


def test_gap_in_slots_refuses(tmp_path: Path) -> None:
    """A gap in stream_slot numbering fails registry load."""
    with pytest.raises(ValueError, match="skip a number"):
        load_registry(_mutated(tmp_path, "stream_slot = 2", "stream_slot = 42"))


def test_streamed_row_without_a_provider_refuses(tmp_path: Path) -> None:
    """A streamed row without a provider fails load and names the row."""
    with pytest.raises(ValueError, match=r"attitude.*names no provider"):
        load_registry(_mutated(tmp_path, 'provider = "attitude_state"', 'provider = ""'))


def test_presence_without_a_slot_is_half_a_wire() -> None:
    """A row with a presence but no stream_slot fails validation."""
    from sim.parts import _validate_stream_rule

    row = next(p for p in load_registry() if p.stream_slot)
    ghost = dataclasses.replace(row, name="ghost", stream_slot=0, presence="sim_nav", provider="")
    with pytest.raises(ValueError, match="ghost"):
        _validate_stream_rule([*load_registry(), ghost], Path("synthetic"))
