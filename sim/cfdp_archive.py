"""The ground station's file archive: rebuild every file a spacecraft sends over CFDP.

The link emulator feeds it each cf_tcp segment it delivers to the ground. Metadata names a
transaction's source file and size, file data fills it in at its offset (a retransmission
writes the same bytes again), and the ground's Finished PDU decides whether it is kept, unless
bytes of the file never crossed the link. A kept file is written under the archive directory
by the name of its source file, with ``<n>-`` in front when an earlier transfer used that name.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

#: cf_tcp framing ahead of the PDU: 4-byte length and 4-byte stream id.
SEGMENT_HEAD = 8
#: CFDP file directive codes.
DIRECTIVE_EOF = 0x04
DIRECTIVE_FINISHED = 0x05
DIRECTIVE_METADATA = 0x07


@dataclass(frozen=True)
class Pdu:
    """One CFDP PDU's header facts and its data field."""

    file_data: bool
    large: bool
    source: int
    seq: int
    data: bytes


def parse(segment: bytes) -> Pdu | None:
    """Return the PDU inside a cf_tcp segment, or None when it is too short to read."""
    pdu = segment[SEGMENT_HEAD:]
    if len(pdu) < 4:
        return None
    flags = pdu[0]
    length = (pdu[1] << 8) | pdu[2]
    eid_len = ((pdu[3] >> 4) & 0x07) + 1
    seq_len = (pdu[3] & 0x07) + 1
    head = 4 + 2 * eid_len + seq_len
    if len(pdu) < head + length:
        return None
    data = pdu[head : head + length]
    if flags & 0x02:
        data = data[:-2]
    return Pdu(
        file_data=bool(flags & 0x10),
        large=bool(flags & 0x01),
        source=int.from_bytes(pdu[4 : 4 + eid_len], "big"),
        seq=int.from_bytes(pdu[4 + eid_len : 4 + eid_len + seq_len], "big"),
        data=data,
    )


def _lv(data: bytes, at: int) -> tuple[str, int]:
    size = data[at] if at < len(data) else 0
    return data[at + 1 : at + 1 + size].decode(errors="replace"), at + 1 + size


@dataclass
class Transfer:
    """One transaction's file as far as the ground has it."""

    source_name: str = ""
    dest_name: str = ""
    size: int | None = None
    content: bytearray = field(default_factory=bytearray)
    spans: list[tuple[int, int]] = field(default_factory=list)

    def received(self) -> int:
        """Distinct bytes of the file that crossed the link."""
        total, reach = 0, 0
        for start, end in sorted(self.spans):
            if end > reach:
                total += end - max(start, reach)
                reach = end
        return total

    def complete(self) -> bool:
        """Whether every byte the metadata announced crossed the link; True without metadata."""
        return self.size is None or self.received() >= self.size


class Archive:
    """Every file transfer seen in one direction, kept when the receiver finishes it cleanly."""

    def __init__(self, root: Path | None) -> None:
        """``root`` is where kept files go; None keeps nothing on disk."""
        self.root = root
        self.transfers: dict[tuple[int, int], Transfer] = {}
        self.kept: list[Path] = []

    def outbound(self, segment: bytes) -> None:
        """Take one segment the sender wrote: metadata and file data."""
        pdu = parse(segment)
        if pdu is None:
            return
        transfer = self.transfers.setdefault((pdu.source, pdu.seq), Transfer())
        if pdu.file_data:
            width = 8 if pdu.large else 4
            if len(pdu.data) < width:
                return
            offset = int.from_bytes(pdu.data[:width], "big")
            chunk = pdu.data[width:]
            end = offset + len(chunk)
            if len(transfer.content) < end:
                transfer.content.extend(b"\0" * (end - len(transfer.content)))
            transfer.content[offset:end] = chunk
            transfer.spans.append((offset, end))
        elif pdu.data[:1] == bytes([DIRECTIVE_METADATA]):
            width = 8 if pdu.large else 4
            transfer.size = int.from_bytes(pdu.data[2 : 2 + width], "big")
            transfer.source_name, at = _lv(pdu.data, 2 + width)
            transfer.dest_name, _ = _lv(pdu.data, at)

    def finished(self, segment: bytes, ok: bool) -> tuple[Transfer, Path | None] | None:
        """Close the transaction a Finished PDU names; returns it and where it was kept.

        A file the ground reports complete is kept only when all of it crossed the link.
        """
        pdu = parse(segment)
        if pdu is None:
            return None
        transfer = self.transfers.pop((pdu.source, pdu.seq), None)
        if transfer is None:
            return None
        if not ok or not transfer.complete() or self.root is None or not transfer.source_name:
            return transfer, None
        if transfer.size is not None:
            del transfer.content[transfer.size :]
        self.root.mkdir(parents=True, exist_ok=True)
        name = Path(transfer.source_name).name or f"transaction-{pdu.source}-{pdu.seq}"
        path = self.root / name
        n = 1
        while path.exists():
            path = self.root / f"{n}-{name}"
            n += 1
        path.write_bytes(bytes(transfer.content))
        self.kept.append(path)
        return transfer, path
