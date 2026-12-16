"""``CamStorage`` layout agrees across the C struct, bsk_link.xml and edslink/verify.py.

The C static assert and verify.py only run during a build; this test catches drift on a bare
checkout. COSMOS defs are generated from the XML.
"""

from __future__ import annotations

import importlib.util
import re
import struct
import xml.etree.ElementTree as ET
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
XML = REPO / "cfs_mission" / "mission" / "orrery_defs" / "eds" / "bsk_link.xml"
HEADER = REPO / "cfs_mission" / "mission" / "orrery_defs" / "inc" / "orrery_bus_msg.h"
VERIFY = REPO / "edslink" / "verify.py"


def _verify_case() -> tuple[str, list[str]]:
    spec = importlib.util.spec_from_file_location("orrery_eds_verify", VERIFY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # EdsLib loads only in main()
    fmt, values = module.CASES["CamStorage"]
    return fmt, list(values)


def _xml_entries() -> list[str]:
    ns = "{http://www.ccsds.org/schema/sois/seds}"
    root = ET.parse(XML).getroot()
    for container in root.iter(f"{ns}ContainerDataType"):
        if container.get("name") == "CamStorage":
            entries = container.find(f"{ns}EntryList")
            assert entries is not None, "CamStorage lost its EntryList"
            return [e.get("name") or "" for e in entries.findall(f"{ns}Entry")]
    raise AssertionError("CamStorage container vanished from bsk_link.xml")


def test_the_c_pair_is_sized_like_the_packed_wire() -> None:
    """The C size assert matches `struct.calcsize` of verify.py's format."""
    fmt, _ = _verify_case()
    pinned = re.search(r"sizeof\(BskCamStorage_Payload_t\) == (\d+)", HEADER.read_text())
    assert pinned is not None, "the CamStorage size pin vanished from the mirror header"
    assert int(pinned.group(1)) == struct.calcsize(fmt), (
        "the C mirror and verify.py's struct format disagree: one of the four "
        "owners of this wire moved alone"
    )


def test_the_eds_lists_what_the_ground_packs() -> None:
    """bsk_link.xml and verify.py list the same fields in the same order."""
    _, fields = _verify_case()
    assert _xml_entries() == fields, (
        "bsk_link.xml and verify.py describe different field lists; the defs "
        "are generated from the XML and decoded with the bytes - they must be "
        "the same list"
    )
