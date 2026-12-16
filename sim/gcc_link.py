"""Ground command count prefix for uplink frames.

Each uplink frame is preceded by a big-endian 4-byte prefix: leading nibble 0xA
(impossible in a CCSDS command header) plus a 28-bit count. Wrap is treated as a
resync. ``gs_tcp.c`` parses the same format.
"""

from __future__ import annotations

import struct

#: Prefix length in octets, ahead of the CCSDS frame.
PREFIX_BYTES = 4

#: Leading nibble of the prefix. A CCSDS frame's first byte never exceeds 0x3F.
TAG_NIBBLE = 0xA
GCC_MAX = 0x0FFFFFFF  # 28-bit window; mirrors GS_TCP_GCC_MAX in gs_tcp_app.h
_TAG_SHIFT = 28
_COUNTER_MASK = (1 << _TAG_SHIFT) - 1

#: Highest representable count.
MAX_COUNTER = _COUNTER_MASK

#: Big-endian, so the tag is the first byte; must match ``gs_tcp`` and the COSMOS protocol.
_WIRE = ">I"

#: Reference vectors: count and expected prefix bytes.
GOLDEN: tuple[tuple[int, bytes], ...] = (
    (0, b"\xa0\x00\x00\x00"),
    (1, b"\xa0\x00\x00\x01"),
    (255, b"\xa0\x00\x00\xff"),
    (256, b"\xa0\x00\x01\x00"),
    (65536, b"\xa0\x01\x00\x00"),
    (MAX_COUNTER, b"\xaf\xff\xff\xff"),
)


def stamp(counter: int) -> bytes:
    """Return the 4-byte prefix for ``counter``, wrapping at 28 bits."""
    if counter < 0:
        raise ValueError(f"a command count cannot be negative: {counter}")
    return struct.pack(_WIRE, (TAG_NIBBLE << _TAG_SHIFT) | (counter & _COUNTER_MASK))


def tagged(prefix: bytes) -> bool:
    """True when the bytes start with the prefix tag."""
    return len(prefix) >= PREFIX_BYTES and (prefix[0] & 0xF0) == (TAG_NIBBLE << 4)


def read(prefix: bytes) -> int | None:
    """Return the count a prefix carries, or ``None`` when it has no tag."""
    if not tagged(prefix):
        return None
    return struct.unpack(_WIRE, bytes(prefix[:PREFIX_BYTES]))[0] & _COUNTER_MASK


def station_model(announced: int, reads_since_anchor: int) -> int:
    """Return the count the vehicle expects from a well-behaved station.

    ``announced + 1`` after a resync, plus one per frame read since, accepted or refused.
    """
    return (announced + 1 + reads_since_anchor) & GCC_MAX


def vector_text() -> str:
    """Format the reference vectors on one line."""
    return "  ".join(f"{c}={''.join(f'{b:02x}' for b in wire)}" for c, wire in GOLDEN)
