"""Ground command count prefix: the ground encoder and the C reader in gs_tcp agree.

Pins the golden vectors, the wrap rule, that no command frame can carry the tag,
and that the C constants and byte order match `sim/gcc_link.py`.
"""

from __future__ import annotations

import re
from pathlib import Path

from sim import gcc_link
from sim.ground_probe import build_cmd

REPO = Path(__file__).resolve().parent.parent
APP_H = REPO / "cfs_mission/mission/apps/gs_tcp/fsw/src/gs_tcp_app.h"
CONTACT_C = REPO / "cfs_mission/mission/apps/gs_tcp/fsw/src/gs_tcp.c"


def _define(header: str, name: str) -> int:
    """Parse one `#define NAME 0xNN[u]` from a header as an int."""
    found = re.search(rf"^#define\s+{name}\s+(0x[0-9A-Fa-f]+|\d+)u?", header, re.MULTILINE)
    assert found, f"{name} is not defined in gs_tcp_app.h: did the prefix rule move?"
    return int(found.group(1), 0)


def test_the_golden_vectors_hold_both_ways() -> None:
    """Golden vectors encode and decode in both directions."""
    for counter, wire in gcc_link.GOLDEN:
        assert gcc_link.stamp(counter) == wire, f"{counter} stamps wrong"
        assert gcc_link.read(wire) == counter, f"{wire!r} reads back wrong"
    assert gcc_link.tagged(gcc_link.stamp(7)) is True


def test_a_command_frame_can_never_wear_the_tag() -> None:
    """No command frame from `build_cmd` starts with the tag nibble.

    A 14-bit message id caps the first byte at 0x3F, so the 0xA tag is unreachable.
    """
    assert 0xA0 > 0x3F, "the tag byte must be unreachable for a 14-bit message id"
    for msgid in (0x0000, 0x0001, 0x08AA, 0x18AA, 0x19AA, 0x2AA0, 0x3FFE, 0x3FFF):
        for seq in (0, 1, 159, 160, 175, 176, 255, 256, 0x3FFF):
            frame = build_cmd(msgid, 0, b"", seq=seq)
            assert gcc_link.read(frame[: gcc_link.PREFIX_BYTES]) is None, (
                f"a real frame wears the tag: msgid={msgid:#06x} seq={seq} -> "
                f"{frame[:4].hex()}. The peel loop would strip four bytes of header"
            )


def test_the_counter_wraps_by_rule_and_never_silently_aliases() -> None:
    """The counter wraps to zero past the 28-bit maximum."""
    assert gcc_link.MAX_COUNTER == (1 << 28) - 1
    assert gcc_link.stamp(gcc_link.MAX_COUNTER + 1) == gcc_link.stamp(0)
    assert gcc_link.stamp(gcc_link.MAX_COUNTER)[-1] == 0xFF
    assert gcc_link.read(gcc_link.stamp(0)) == 0


def test_the_spacecraft_reads_the_same_wire_the_ground_writes() -> None:
    """gs_tcp's constants and big-endian byte order match the ground encoder."""
    header = APP_H.read_text(encoding="utf-8")
    assert _define(header, "GS_TCP_GCC_PREFIX_BYTES") == gcc_link.PREFIX_BYTES
    assert _define(header, "GS_TCP_GCC_TAG_MASK") == 0xF0
    assert _define(header, "GS_TCP_GCC_TAG") == gcc_link.TAG_NIBBLE << 4, (
        "the spacecraft's tag nibble is not the ground's: one of the two moved"
    )

    source = CONTACT_C.read_text(encoding="utf-8")
    match = re.search(r"GccLast\s*=\s*(.*?);", source, re.DOTALL)
    assert match, "gs_tcp.c no longer assembles GccLast: the read moved, and this pin moves with it"
    read = " ".join(match.group(1).split())
    order = [int(index) for index in re.findall(r"Partial\[(\d)\]", read)]
    assert order == [0, 1, 2, 3], f"the spacecraft reads bytes {order}, expected 0,1,2,3 big-endian"
    assert "<< 24" in read and "<< 16" in read and "<< 8" in read, (
        f"the spacecraft's assembly is not a big-endian 32-bit read: {read}"
    )
    assert "0x0Fu" in read, "the spacecraft must mask the tag nibble out of the counter"


def test_the_cost_model_is_the_same_rule_in_both_languages() -> None:
    """The station count model in gs_tcp.c matches `gcc_link.station_model`.

    The model is the count announced at the last resync plus one per frame read.
    """
    assert gcc_link.station_model(0, 0) == 1, "the boot anchor: the station's first frame is 1"
    assert gcc_link.station_model(6, 0) == 7, (
        "the announcement IS a frame written: the shadow rests at announced + 1"
    )
    assert gcc_link.station_model(6, 5) == 12, "announced 6, five frames read since: 12"
    assert gcc_link.station_model(gcc_link.MAX_COUNTER, 0) == 0, (
        "the shadow wraps with the counter, or one frame past the top it aliases"
    )

    header = APP_H.read_text(encoding="utf-8")
    assert _define(header, "GS_TCP_GCC_MAX") == gcc_link.GCC_MAX, (
        "the spacecraft's window and the ground's are not the same width"
    )
    source = CONTACT_C.read_text(encoding="utf-8")
    assert source.count("GS_TCP_AppData.StationNext =") == 2, (
        "the shadow advances at exactly ONE place (a frame read) and re-anchors "
        "at exactly ONE place (a resync): per-branch arithmetic is how this "
        "model was wrong on each of its first two flights"
    )
    assert "= (Gcc + 1u) & GS_TCP_GCC_MAX;" in source, (
        "a resync must re-anchor the shadow: the station's counter is what it "
        "ANNOUNCED, not what the vehicle last accepted"
    )
    assert "StationExpected" not in source and "StationRestarts" not in source, (
        "the vehicle must not carry drift machinery it can never fire: while "
        "the station is bare the shadow and any pair of it move together by "
        "construction - dead code in a flight app misstates what is monitored"
    )


def test_the_bench_grades_events_the_spacecraft_owns() -> None:
    """The GCC event ids and texts the probes expect are defined and sent by gs_tcp.c."""
    header = (REPO / "cfs_mission/mission/apps/gs_tcp/fsw/src/gs_tcp_events.h").read_text(
        encoding="utf-8"
    )
    source = CONTACT_C.read_text(encoding="utf-8")
    bench = (REPO / "sim/command_count.py").read_text(encoding="utf-8")
    for symbol, want, needle, bench_name in (
        ("GS_TCP_GCC_STAMP_EID", 17, "ground command count", "EID_STAMP"),
        ("GS_TCP_GCC_BARE_ERR_EID", 18, "no ground command count", "EID_BARE"),
        ("GS_TCP_GCC_REJ_ERR_EID", 19, "CMD REJECTED", "EID_REJECT"),
        ("GS_TCP_GCC_RESYNC_ERR_EID", 20, "re-baselined", "EID_RESYNC"),
    ):
        assert _define(header, symbol) == want, f"{symbol} is not {want} in gs_tcp_events.h"
        spoken = re.search(rf"CFE_EVS_SendEvent\(\s*{symbol}.*?\);", source, re.DOTALL)
        assert spoken, f"nothing sends {symbol}: the event exists only on paper"
        assert needle in " ".join(spoken.group(0).split()), (
            f"{symbol} does not say {needle!r}: the bench is listening for words the spacecraft "
            "stopped saying"
        )
        hardcoded = re.search(rf"^{bench_name} = (\d+)", bench, re.MULTILINE)
        assert hardcoded and int(hardcoded.group(1)) == want, (
            f"sim/command_count.py does not pin {bench_name} = {want}"
        )


def test_the_rule_is_a_leaf() -> None:
    """`gcc_link` imports only `struct`, so the station plugin can share it."""
    text = (REPO / "sim/gcc_link.py").read_text(encoding="utf-8")
    imports = re.findall(r"^(?:import|from)\s+([\w.]+)", text, re.MULTILINE)
    assert imports == ["__future__", "struct"], (
        f"the byte rule should be a leaf, it imports {imports}"
    )
