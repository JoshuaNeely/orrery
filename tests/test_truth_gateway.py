"""Truth gateway frame header, which COSMOS's length protocol and generated defs decode.

Header: [packet id u8][reserved u8][u16 BE length of bytes after the header], then the payload.
"""

from __future__ import annotations

import struct
from pathlib import Path

from codegen.eds2cosmos import (
    TRUTH_CONTACT_PACKET_ID,
    TRUTH_HEADER_BYTES,
    TRUTH_LINK_PACKET_ID,
    TRUTH_PACKET_ID,
)
from sim.fleet import truth_target
from sim.lockstep import TOPIC_TRUTH, TOPIC_TRUTH_CONTACT
from sim.truth_gateway import PACKET_IDS, build_frame, in_contact, read_contact_flag

TRUTH_PAYLOAD_BYTES = 176  # BSK_LINK/TruthState: 22 LE f64 (14 orbit + burn + fuel)
CONTACT_PAYLOAD_BYTES = 80  # BSK_LINK/ContactState: 5 result + 5 RF fields


def test_frame_header_matches_the_generated_def_and_protocol() -> None:
    """A truth frame has id 1, a zero reserved byte, the payload length, then the payload."""
    payload = bytes(range(TRUTH_PAYLOAD_BYTES))
    frame = build_frame(payload)
    assert len(frame) == TRUTH_HEADER_BYTES + TRUTH_PAYLOAD_BYTES == 180
    packet_id, reserved, length = struct.unpack_from(">BBH", frame)
    assert packet_id == TRUTH_PACKET_ID == 1  # def: APPEND_ID_ITEM PACKET_ID 8 UINT 1
    assert reserved == 0  # def: HEADER_RESERVED "zero on the wire"
    # COSMOS length protocol: total = field + 4.
    assert length == TRUTH_PAYLOAD_BYTES
    assert frame[TRUTH_HEADER_BYTES:] == payload


def test_contact_frame_shares_the_framing_and_brings_its_own_id() -> None:
    """A contact frame uses the same header with packet id 2."""
    payload = bytes(range(CONTACT_PAYLOAD_BYTES))
    frame = build_frame(payload, TRUTH_CONTACT_PACKET_ID)
    assert len(frame) == TRUTH_HEADER_BYTES + CONTACT_PAYLOAD_BYTES == 84
    packet_id, reserved, length = struct.unpack_from(">BBH", frame)
    assert packet_id == TRUTH_CONTACT_PACKET_ID == 2  # def: PACKET_ID 8 UINT 2
    assert reserved == 0
    assert length == CONTACT_PAYLOAD_BYTES
    assert frame[TRUTH_HEADER_BYTES:] == payload


def test_truth_topics_map_exactly_to_the_def_packet_ids() -> None:
    """Truth topics map to packet ids 1 and 2; id 3 is gateway-generated and not topic-routed."""
    assert PACKET_IDS == {
        TOPIC_TRUTH: TRUTH_PACKET_ID,
        TOPIC_TRUTH_CONTACT: TRUTH_CONTACT_PACKET_ID,
    }
    assert TRUTH_LINK_PACKET_ID == 3
    assert TRUTH_LINK_PACKET_ID not in PACKET_IDS.values()


class TestCheckRule:
    """Python copy of the link contact rule gs_tcp applies in C."""

    def test_unarmed_link_or_bypassed_opens_and_nothing_else(self) -> None:
        """Contact is open when unarmed, when the result is LINK (0), or when forced.

        Any nonzero result closes it. With no result yet the link stays open, so vehicles
        without a ground station keep their truth stream.
        """
        assert in_contact(False, 2, False)  # unarmed
        assert in_contact(True, 0, False)  # LINK
        assert not in_contact(True, 1, False)  # BELOW HORIZON
        assert not in_contact(True, 2, False)  # BELOW MARGIN
        assert not in_contact(True, 3, False)  # unknown code
        assert in_contact(True, 2, True)  # forced link

    def test_flag_precedence_absence_is_silence_and_garbage_is_enforce(
        self, tmp_path: Path
    ) -> None:
        """A missing or unreadable flag is ignored; other content enforces unless force-link."""
        assert read_contact_flag("") == (False, False)  # no path configured
        assert read_contact_flag(str(tmp_path / "absent")) == (False, False)
        lit = tmp_path / "link_contact"
        lit.write_text("force-link\nopenc3@bench 2031-05-04T06:15:00\n")
        assert read_contact_flag(str(lit)) == (True, True)
        lit.write_text("enforce\n")
        assert read_contact_flag(str(lit)) == (False, True)
        lit.write_text("banana\n")  # unparsable: enforce
        assert read_contact_flag(str(lit)) == (False, True)
        lit.write_text("")  # empty: enforce
        assert read_contact_flag(str(lit)) == (False, True)
        lit.chmod(0)
        assert read_contact_flag(str(lit)) == (False, False)  # unreadable: ignored


def test_truth_target_rule_is_stable_across_rename_input() -> None:
    """`truth_target` replaces a SAT_ prefix with TRUTH_ and prefixes other names."""
    assert truth_target("SAT_CHIEF") == "TRUTH_CHIEF"
    assert truth_target("SAT_DEPUTY") == "TRUTH_DEPUTY"
    assert truth_target("OBC3") == "TRUTH_OBC3"
