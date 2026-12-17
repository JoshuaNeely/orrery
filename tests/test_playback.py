"""The ground's file archive and the decoding of recorded DS files."""

from __future__ import annotations

import struct
from pathlib import Path

from sim.cfdp_archive import DIRECTIVE_METADATA, Archive, parse
from sim.playback import (
    CFE_FS_HDR_BYTES,
    CFE_MAGIC,
    DS_HDR_FIXED,
    DS_SUBTYPE,
    catalogue,
    decode,
    decode_files,
    ds_packets,
    recorded,
    summary,
)


def _pdu(file_data: bool, seq: int, data: bytes) -> bytes:
    """One cf_tcp segment around a CFDP PDU from entity 1 with 1-byte ids and sequence."""
    head = bytes([0x20 | (0x10 if file_data else 0), len(data) >> 8, len(data) & 0xFF, 0x00])
    pdu = head + bytes([1, seq, 2]) + data
    return (len(pdu) + 4).to_bytes(4, "big") + (1).to_bytes(4, "big") + pdu


def _metadata(seq: int, size: int, src: str, dst: str) -> bytes:
    body = bytes([DIRECTIVE_METADATA, 0]) + size.to_bytes(4, "big")
    body += bytes([len(src)]) + src.encode() + bytes([len(dst)]) + dst.encode()
    return _pdu(False, seq, body)


def _data(seq: int, offset: int, chunk: bytes) -> bytes:
    return _pdu(True, seq, offset.to_bytes(4, "big") + chunk)


def test_a_pdu_header_names_its_transaction() -> None:
    """The source entity and sequence number come from the PDU header."""
    pdu = parse(_data(7, 0, b"abc"))
    assert pdu is not None
    assert (pdu.file_data, pdu.source, pdu.seq, pdu.data[4:]) == (True, 1, 7, b"abc")


def test_the_archive_keeps_a_finished_file_by_its_source_name(tmp_path: Path) -> None:
    """File data out of order and repeated rebuilds the file; a clash gets a numbered name."""
    archive = Archive(tmp_path)
    for seq in (3, 4):
        archive.outbound(_metadata(seq, 6, "/cf/down/hk00000001.rec", "hk.rec"))
        archive.outbound(_data(seq, 3, b"def"))
        archive.outbound(_data(seq, 0, b"abc"))
        archive.outbound(_data(seq, 3, b"def"))
    first = archive.finished(_pdu(False, 3, b"\x05\x00"), ok=True)
    second = archive.finished(_pdu(False, 4, b"\x05\x00"), ok=True)
    assert first is not None and second is not None
    assert first[1] == tmp_path / "hk00000001.rec"
    assert second[1] == tmp_path / "1-hk00000001.rec"
    assert first[1].read_bytes() == b"abcdef"


def test_the_archive_keeps_nothing_from_a_failed_transfer(tmp_path: Path) -> None:
    """A Finished PDU that reports failure closes the transaction without writing a file."""
    archive = Archive(tmp_path)
    archive.outbound(_metadata(5, 3, "/cf/down/a.rec", "a.rec"))
    archive.outbound(_data(5, 0, b"abc"))
    closed = archive.finished(_pdu(False, 5, b"\x05\x00"), ok=False)
    assert closed is not None and closed[1] is None
    assert list(tmp_path.iterdir()) == []


def test_a_file_reported_complete_with_bytes_missing_is_not_kept(tmp_path: Path) -> None:
    """A Finished PDU cannot vouch for bytes that never crossed the link."""
    archive = Archive(tmp_path)
    archive.outbound(_metadata(6, 9, "/cf/products/c.img", "c.img"))
    archive.outbound(_data(6, 0, b"abc"))
    archive.outbound(_data(6, 0, b"abc"))
    archive.outbound(_data(6, 6, b"ghi"))
    closed = archive.finished(_pdu(False, 6, b"\x05\x00"), ok=True)
    assert closed is not None and closed[1] is None
    transfer = closed[0]
    assert transfer.received() == 6 and not transfer.complete(), transfer.spans
    assert list(tmp_path.iterdir()) == []


def _tick_sch_hk(seconds: int, frames: int) -> bytes:
    """A TICK_SCH_HK_TLM packet at onboard time ``seconds`` reporting ``frames``."""
    msgid = next(m for m, p in catalogue()[0].items() if p.name == "TICK_SCH_HK_TLM")
    payload = struct.pack("<BBBBIIIId", 0, 0, 3, 0, frames, 0, 0, 0, float(seconds))
    body = struct.pack(">IH", seconds, 0x8000) + b"\0" * 4 + payload
    return msgid.to_bytes(2, "big") + b"\xc0\x00" + (len(body) - 1).to_bytes(2, "big") + body


def _ds_file(packets: list[bytes]) -> bytes:
    _, name_bytes = catalogue()
    head = struct.pack(">II", CFE_MAGIC, DS_SUBTYPE).ljust(CFE_FS_HDR_BYTES, b"\0")
    return head + b"\0" * (DS_HDR_FIXED + name_bytes) + b"".join(packets)


def test_a_recorded_packet_decodes_to_its_eds_fields() -> None:
    """A packet decodes to its EDS name, onboard time and payload fields."""
    row = decode(_tick_sch_hk(42, 420))
    assert row is not None
    assert (row["packet"], row["t"]) == ("TICK_SCH_HK_TLM", 42.5)
    assert row["fields"]["MajorFrames"] == 420
    assert row["fields"]["LastSimTimeS"] == 42.0


def test_a_ds_file_splits_into_whole_packets() -> None:
    """Packets after the DS header split by their CCSDS lengths; a cut packet is left out."""
    packets = [_tick_sch_hk(1, 10), _tick_sch_hk(2, 20)]
    data = _ds_file(packets)
    assert ds_packets(data) == packets
    assert ds_packets(data[:-3]) == packets[:1]


def test_a_flight_record_plays_back_each_vehicles_files_in_time_order(tmp_path: Path) -> None:
    """Files under downlink/<vehicle>/ decode into rows sorted by onboard time."""
    root = tmp_path / "downlink" / "chief"
    root.mkdir(parents=True)
    (root / "hk00000002.rec").write_bytes(_ds_file([_tick_sch_hk(30, 300)]))
    (root / "hk00000001.rec").write_bytes(_ds_file([_tick_sch_hk(10, 100), _tick_sch_hk(20, 200)]))
    (root / "product.img").write_bytes(b"not a DS file")
    rows = recorded(tmp_path)["chief"]
    assert [r["t"] for r in rows] == [10.5, 20.5, 30.5]
    facts = summary(rows)
    assert facts["packets"] == {"TICK_SCH_HK_TLM": 3}
    assert facts["files"] == ["hk00000001.rec", "hk00000002.rec"]
    assert decode_files([]) == []
