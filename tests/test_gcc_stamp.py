"""The COSMOS plugin's GCC stamper uses the same byte rule as `sim/gcc_link.py`.

Pins the golden vectors, the shared constants in C and both Python copies, that the
stamper is the last WRITE protocol on both vehicle interfaces, and the counter rule.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import Protocol, cast

from sim import gcc_link

REPO = Path(__file__).resolve().parents[1]
STAMP_PY = REPO / "cosmos_plugin" / "lib" / "gcc_stamp_protocol.py"
PLUGIN_TXT = REPO / "cosmos_plugin" / "plugin.txt"
CONTACT_C = REPO / "cfs_mission" / "mission" / "apps" / "gs_tcp" / "fsw" / "src" / "gs_tcp.c"
APP_H = REPO / "cfs_mission" / "mission" / "apps" / "gs_tcp" / "fsw" / "src" / "gs_tcp_app.h"


class StampModule(Protocol):
    """The plugin module's constants and protocol class."""

    TAG_NIBBLE: int
    PREFIX_BYTES: int
    GCC_MAX: int

    def stamp(self, counter: int) -> bytes:
        """Return the tag bytes for a count."""
        ...

    GccStampProtocol: type


def _plugin_module() -> StampModule:
    assert STAMP_PY.is_file(), f"the station's stamper is missing: {STAMP_PY}"
    spec = importlib.util.spec_from_file_location("gcc_stamp_protocol", STAMP_PY)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return cast(StampModule, mod)


def _interface_block(text: str, name: str) -> str:
    """Return the lines of one INTERFACE block up to the next INTERFACE or `# ---` line."""
    start = text.index(f"INTERFACE {name}")
    rest = text[start + len(f"INTERFACE {name}") :]
    end = len(rest)
    for stop in ("\nINTERFACE ", "\n# ---"):
        found = rest.find(stop)
        if found != -1:
            end = min(end, found)
    return rest[:end]


def test_the_stamp_follows_the_byte_rule() -> None:
    """The plugin stamper and `gcc_link` produce identical bytes for the golden vectors."""
    mod = _plugin_module()
    assert mod.TAG_NIBBLE == gcc_link.TAG_NIBBLE
    assert mod.PREFIX_BYTES == gcc_link.PREFIX_BYTES
    assert mod.GCC_MAX == gcc_link.GCC_MAX == 0x0FFFFFFF
    for counter, wire in gcc_link.GOLDEN:
        assert mod.stamp(counter) == wire, f"count {counter}: station and stack stamp differently"


def test_the_constants_are_one_rule_in_three_languages() -> None:
    """C, orrery and plugin share the window width, tag and prefix size."""

    def _define(text: str, name: str) -> int:
        found = re.search(rf"#define {name}\s+(0x[0-9A-Fa-f]+|\d+)", text)
        assert found, f"{name} is no longer a plain #define"
        return int(found.group(1), 16)

    header = APP_H.read_text(encoding="utf-8")
    mod = _plugin_module()
    assert _define(header, "GS_TCP_GCC_MAX") == mod.GCC_MAX == gcc_link.GCC_MAX
    assert _define(header, "GS_TCP_GCC_TAG") == mod.TAG_NIBBLE << 4
    assert _define(header, "GS_TCP_GCC_PREFIX_BYTES") == mod.PREFIX_BYTES


def test_the_stamper_is_last_on_both_vehicles_and_absent_elsewhere() -> None:
    """The stamper is the last WRITE protocol on both GS_TCP interfaces and absent on truth.

    The vehicle strips the tag before reading the CCSDS length, so the stamp must follow
    the length filler.
    """
    text = PLUGIN_TXT.read_text(encoding="utf-8")
    for name in ("GS_TCP_INT", "GS_TCP2_INT"):
        block = _interface_block(text, name)
        lines = [
            line.strip() for line in block.splitlines() if line.strip().startswith("PROTOCOL WRITE")
        ]
        assert lines, f"{name} writes nothing"
        assert lines[-1].startswith("PROTOCOL WRITE lib/gcc_stamp_protocol.py"), (
            f"{name}: the stamper must be the LAST WRITE protocol, got {lines}"
        )
        assert any("length_protocol.py" in line for line in lines[:-1]), (
            f"{name}: the stamper has no length filler before it: {lines}"
        )
    for name in ("TRUTH_CHIEF_INT", "TRUTH_DEPUTY_INT"):
        block = _interface_block(text, name)
        assert "gcc_stamp_protocol" not in block, (
            f"{name}: the truth stream speaks a different framing rule; the vehicle's "
            "peel site for it does not strip a tag, so stamping there corrupts frames"
        )


def test_the_gem_ships_the_file_the_manifest_names() -> None:
    """The gemspec ships lib/, which holds the stamper plugin.txt names."""
    gemspec = (REPO / "cosmos_plugin" / "openc3-cosmos-orrery.gemspec").read_text(encoding="utf-8")
    assert "Dir.glob('lib/**/*')" in gemspec, (
        "the gem does not ship lib/: the operator would resolve PROTOCOL WRITE "
        "lib/gcc_stamp_protocol.py to nothing and GS_TCP_INT would never connect"
    )


def test_the_counter_moves_as_the_vehicle_models_it() -> None:
    """The counter advances once per write, wraps to zero and is set only by GCC_SYNC."""
    mod = _plugin_module()
    p = mod.GccStampProtocol()
    first, _ = p.write_data(b"\x18\xc8\x00\x00")
    second, _ = p.write_data(b"\x18\xc8\x00\x00")
    assert first[:4] == gcc_link.stamp(1) and second[:4] == gcc_link.stamp(2)
    assert first[4:] == b"\x18\xc8\x00\x00", "the stamp prepends; it never rewrites the frame"

    p.counter = mod.GCC_MAX
    again, _ = p.write_data(b"\x00")
    assert again[:4] == gcc_link.stamp(0), "wrap must land on 0, the rule's own behaviour"

    assert p.protocol_cmd("GCC_SYNC", 41) is True
    frame, _ = p.write_data(b"\x00")
    assert frame[:4] == gcc_link.stamp(42), "sync sets the count; the next write carries +1"
    assert p.protocol_cmd("GCC_RESCUE", 0) is False, "an unknown command is refused, unanswered"
