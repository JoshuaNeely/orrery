"""bsk_link's onboard store catalog (/cf/img/.catalog): hidden, verified, persisted before eviction.

* The catalog is a dot name, so the boot walk and the ground inventory never list it.
* Boot verifies each catalog line against the file on disk before keeping a delivery receipt.
* A receipt is persisted before eviction, so a restart cannot lose it.
The ground inventory CSV has three columns; the receipt column stays in the internal catalog.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
APP_H = REPO / "cfs_mission" / "mission" / "apps" / "bsk_link" / "fsw" / "src" / "bsk_link_app.h"
LINK_C = REPO / "cfs_mission" / "mission" / "apps" / "bsk_link" / "fsw" / "src" / "bsk_link.c"
CAM_C = REPO / "cfs_mission" / "mission" / "apps" / "cam" / "fsw" / "src" / "cam_app.c"


def test_the_catalog_hides_behind_a_dot_name() -> None:
    """The catalog and its staging file are dot names under the store directory."""
    header = APP_H.read_text()
    match = re.search(r'#define\s+BSK_LINK_STORE_CATALOG\s+BSK_LINK_STORE_DIR\s+"([^"]+)"', header)
    assert match, "the catalog path no longer derives from the store directory"
    name = match.group(1)
    assert name.startswith("/."), f"catalog name {name} is visible to the walks"
    part = re.search(
        r'#define\s+BSK_LINK_STORE_CATALOG_PART\s+BSK_LINK_STORE_DIR\s+"([^"]+)"', header
    )
    assert part and part.group(1).startswith("/."), "the staging file must hide too"


def test_both_walks_skip_store_internals() -> None:
    """Both bsk_link store walks skip dot names, and cam has no store walk."""
    guard = "Name[0] == '\\0' || Name[0] == '.'"
    assert LINK_C.read_text().count(guard) >= 2, "a store walk lost its blindness to dot names"
    assert CAM_C.read_text().count(guard) == 0, (
        "cam walks the store again - the clerk was not retired"
    )


def test_the_receipt_is_written_before_the_delete() -> None:
    """The EOT handler writes the catalog before evicting a file."""
    text = LINK_C.read_text()
    start = text.index("static void BSK_Link_WitnessEot")
    body = text[start : text.index("\nstatic ", start + 10)]
    wrote = body.find("BSK_Link_CatalogWrite()")
    evicted = body.find("BSK_Link_StoreEvictOne()")
    assert wrote != -1 and evicted != -1, "the EOT witness no longer persists or spends receipts"
    assert wrote < evicted, "a receipt deleted before it was written can survive nothing"


def test_the_inventory_speaks_no_receipts() -> None:
    """bsk_link writes the three-column inventory header and the four-column catalog header."""
    assert '"path,size_bytes,created_utc\\n"' in LINK_C.read_text()
    assert '"path,size_bytes,created_utc,proven\\n"' in LINK_C.read_text()


def test_cam_holds_no_clerk_left_to_wake() -> None:
    """The cam app contains no manifest-writing code."""
    text = CAM_C.read_text() + "\n" + CAM_C.with_suffix(".h").read_text()
    for residue in ("CAM_MANIFEST", "ManifestWrite", "HandleManifest", "FormatUtc"):
        assert residue not in text, f"the retired clerk left {residue} behind in cam"


def test_the_fleet_check_boots_every_world_on_an_empty_store() -> None:
    """fleet.sh clears each vehicle's store directory during `up` via scripts/store_stage.sh.

    The store directory lives in the host build tree and survives `fleet down`, so a new scenario
    would otherwise inherit old files. test_store_stage.py covers the sweep itself.
    """
    fleet = (REPO / "scripts" / "fleet.sh").read_text(encoding="utf-8")
    assert '--stage "cfs_mission/mission/build-$_v/exe/cpu1/cf"' in fleet, (
        "the sweep is not aimed at each bird's own plane"
    )
    assert re.search(r"store_stage\.sh sweep", fleet), (
        "fleet.sh no longer sweeps the store stage inside up"
    )
