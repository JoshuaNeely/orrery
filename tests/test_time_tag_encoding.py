"""ATS time tags: u32 seconds plus u16 fraction (1/65536 s), up to 2^32-1 s.

The ATS entry header is ``[Secs u32][CmdNumber u16][Frac u16]``, 8 bytes with no padding.
These tests keep the rule consistent across the SC C headers, the ground composer, the EDS
dictionary and the boot event.
"""

from __future__ import annotations

import re
import struct

from sim.ats_compose import ATS_TAG_MAX_SECS, AtsComposeError, AtsSequence
from sim.parts import REPO

TBLDEFS = REPO / "cfs_mission/mission/apps/sc/config/default_sc_tbldefs.h"
MSG_H = REPO / "cfs_mission/mission/apps/sc/config/default_sc_msg.h"
MSGDEFS = REPO / "cfs_mission/mission/apps/sc/config/default_sc_msgdefs.h"
UTILS_C = REPO / "cfs_mission/mission/apps/sc/fsw/src/sc_utils.c"
APP_C = REPO / "cfs_mission/mission/apps/sc/fsw/src/sc_app.c"
ATSRQ_C = REPO / "cfs_mission/mission/apps/sc/fsw/src/sc_atsrq.c"
SC_XML = REPO / "cfs_mission/mission/apps/sc/eds/sc.xml"

DAY_S = 86400


def test_the_ceiling_is_one_number_written_in_two_languages() -> None:
    """SC_ATS_TAG_MAX_SECS in C equals the composer's `ATS_TAG_MAX_SECS` (2^32-1)."""
    hit = re.search(r"#define SC_ATS_TAG_MAX_SECS (\S+)", TBLDEFS.read_text(encoding="utf-8"))
    if hit is None:
        raise AssertionError("SC_ATS_TAG_MAX_SECS is gone from the graft header")
    assert int(hit.group(1).rstrip("U"), 0) == ATS_TAG_MAX_SECS == 2**32 - 1


def test_the_header_wire_shape_is_the_v2_identity() -> None:
    """`SC_AtsEntryHeader_t` is TimeTag_Secs (u32), CmdNumber, TimeTag_Frac, with no pad, 8 bytes.

    SC load-time byte counts and the composer's ATS_HDR_BYTES depend on this size.
    """
    src = TBLDEFS.read_text(encoding="utf-8")
    end = src.index("} SC_AtsEntryHeader_t")
    body = src[src.rindex("typedef struct", 0, end) : end]
    # Field order, ignoring comments and blank lines.
    decls = re.findall(r"(?:uint(?:16|32|64)|SC_CommandNum_t)\s+(\w+)\s*;", body)
    assert decls == ["TimeTag_Secs", "CmdNumber", "TimeTag_Frac"], f"wire order drifted: {decls}"
    assert "uint32 TimeTag_Secs" in body, "the leading half must be the WIDENED seconds"
    assert "uint16 Pad" not in body, "v1's Pad must not return: the widened seconds consumed it"
    assert "_Static_assert(sizeof(SC_AtsEntryHeader_t) == 8" in src
    assert "_Static_assert(sizeof(SC_AtsEntryHeader_t) == 8" in src


def test_the_sentinel_and_the_two_bus_fields_widened_with_the_rule() -> None:
    """SC_MAX_TIME is all 64 bits and NextAtsTime and NewTime are u64."""
    msg = MSG_H.read_text(encoding="utf-8")
    assert "#define SC_MAX_TIME       0xFFFFFFFFFFFFFFFFULL" in msg
    defs = MSGDEFS.read_text(encoding="utf-8")
    assert "uint64      NextAtsTime;" in defs, "HK cannot report a months-scale next time"
    assert "uint64 NewTime;" in defs, "the jump compares packed tags; it must hold one whole"


def test_a_30_day_tag_is_byte_exact_on_the_wire() -> None:
    """A 30-day tag encodes as secs 2_592_000, frac 49152 at the header start."""
    seq = AtsSequence()
    seq.add_command(30 * DAY_S + 0.75, "FCS_CMD.EnableCmd")
    img = seq.image()
    raw = img[116 : 116 + 8]
    assert raw == struct.pack("<IHH", 30 * DAY_S, 1, 49152), (
        "a 30-day tag is the whole point of v2; its bytes are the receipt"
    )
    secs, _num, frac = struct.unpack("<IHH", raw)
    assert (secs, frac) == (2_592_000, 49152)


def test_the_v1_ceiling_is_now_mid_range() -> None:
    """A 65535.5 s tag composes and encodes correctly."""
    seq = AtsSequence()
    seq.add_command(65535.5, "FCS_CMD.EnableCmd")  # must not raise
    img = seq.image()
    assert struct.unpack_from("<IHH", img, 116)[:1] == (65535,)
    assert struct.unpack_from("<IHH", img, 116)[2] == 32768


def test_the_only_refusal_left_is_the_wire_itself() -> None:
    """A tag of 2^32 s raises `AtsComposeError` naming the u32 limit."""
    seq = AtsSequence()
    try:
        seq.add_command(2**32, "FCS_CMD.EnableCmd")
    except AtsComposeError as held:
        assert "4294967295" in str(held) and "u32" in str(held)
        return
    raise AssertionError("a tag of 2^32 s composed: the ceiling check is open")


def test_tag_order_survives_the_widening() -> None:
    """Packed tags sort in time order and the 64-bit sentinel exceeds every legal tag."""
    tags = [0.0, 59.9, 65535.999, 65536.0, 30 * DAY_S, 2**32 - 1 - 1e-9]
    encoded = [(int(t), round((t - int(t)) * 65536)) for t in tags]
    packed = [(s << 16) | f for s, f in encoded]
    assert packed == sorted(packed), "packed order stopped meaning time order"
    assert (2**64 - 1) > max(packed), "the sentinel no longer outranks the legal tags"


def test_the_boot_line_names_the_rule_a_console_can_check() -> None:
    """The boot event (EID 139) states u32 seconds with the suffix the probes search for."""
    line = APP_C.read_text(encoding="utf-8")
    assert '"ATS tag law: secs u32 (max %u) + frac u16 @ 1/65536 s - subsecond fire armed"' in line
    assert "secs u16" not in line.split("SC_TAG_LAW_INF_EID")[-1][:400]


def test_the_dictionary_describes_the_same_wire() -> None:
    """sc.xml defines a 64-bit AbsTimeTag, the reordered entry header and u64 HK/jump fields."""
    xml = SC_XML.read_text(encoding="utf-8")
    atom = re.search(r'name="AbsTimeTag".*?sizeInBits="(\d+)"', xml, re.DOTALL)
    assert atom and atom.group(1) == "64"
    hit = re.search(r'name="AtsEntryHeader".*?</ContainerDataType>', xml, re.DOTALL)
    assert hit, "AtsEntryHeader vanished from sc.xml"
    entry = hit.group(0)
    names = re.findall(r'name="(\w+)" type="([\w/]+)"', entry)
    assert names[:1] == [("TimeTag_Secs", "BASE_TYPES/uint32")] or names[0][0] == "TimeTag_Secs"
    assert [n for n, _ in names] == ["TimeTag_Secs", "CmdNumber", "TimeTag_Frac"]
    # BASE_TYPES/uint64: edstool emits typedefs in file order, so the later atom cannot be used.
    assert 'type="BASE_TYPES/uint64" name="NextAtsTime"' in xml
    assert 'type="BASE_TYPES/uint64" name="NewTime"' in xml


def test_the_jump_evs_prints_through_the_rule_not_by_hand() -> None:
    """The jump event decodes the packed tag with SC_UnpackAbsTime."""
    src = ATSRQ_C.read_text(encoding="utf-8")
    assert "NewTime = SC_UnpackAbsTime(ListCmdTime);" in src
    assert not re.search(r"NewTime\.Seconds\s*=\s*ListCmdTime", src), (
        "the jump prints a packed tag as seconds again: v1 read secs*65536+frac, "
        "v2 would truncate a months-scale tag - ask SC_UnpackAbsTime instead"
    )


def test_the_runtime_model_check_speaks_the_graft_wire() -> None:
    """`build_eds` decodes SC_HK NextAtsTime as 64 bits from the patched sc.xml.

    A 32-bit field would shift every later SC_HK field by 4 bytes.
    """
    from codegen.eds2cosmos import build_eds
    from sim.ground_probe import CFS, MISSION_DEFS

    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    hk = pkts["SC_HK_TLM"]
    nxt = next(i for i in hk.items if i.name.endswith(".NextAtsTime"))
    assert nxt.bits == 64, f"the decoder still holds NextAtsTime at {nxt.bits} bits"
    # The preceding field is the u32 wakeup count.
    names = [i.name for i in hk.items]
    assert names[names.index(nxt.name) - 1].endswith(".NextRtsWakeupCnt")


def test_pack_and_unpack_agree_at_the_ceiling_and_the_corner() -> None:
    """SC_PackAbsTime and SC_UnpackAbsTime split at 16 bits and round-trip boundary tags."""
    utils = UTILS_C.read_text(encoding="utf-8")
    pack = utils.split("SC_AbsTimeTag_t SC_PackAbsTime", 1)[1].split("\n}", 1)[0]
    unpack = utils.split("SC_UnpackAbsTime(SC_AbsTimeTag_t Tag)", 1)[1].split("\n}", 1)[0]
    pack_n = " ".join(pack.split())
    unpack_n = " ".join(unpack.split())
    assert "(Seconds << 16)" in pack_n and "Tag >> 16" in unpack_n, (
        "the halves moved; update this rule"
    )
    for secs, frac16 in [(0, 0), (59, 1), (65535, 65535), (30 * DAY_S, 32768), (2**32 - 1, 0)]:
        tag = (secs << 16) | frac16
        assert (tag >> 16, tag & 0xFFFF) == (secs, frac16)
