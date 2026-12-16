"""The ATS upload ladder waits only on event text the cFS source can emit.

The rung graph must be a path that ends at START.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sim.ground_probe import build_cmd
from sim.scheduled_flight import ATS_NAME, BAD_FILE, LADDER, Rung, bad_ats_image

CFS = Path(__file__).resolve().parents[1] / "cfs_mission/cFS"


def _core_words() -> str:
    """Concatenated C source of the pinned cFS tree."""
    return "\n".join(path.read_text(errors="replace") for path in CFS.rglob("*.c"))


@pytest.fixture(scope="module")
def haystack() -> str:
    """The pinned cFS C source, read once per module."""
    return _core_words()


def test_the_ladder_waits_only_for_measured_words(haystack: str) -> None:
    """Each rung's expected words appear literally in the cFS source."""
    assert CFS.is_dir(), f"pinned core not where the tripwire expects: {CFS}"
    for rung in LADDER.values():
        for word in rung.words:
            assert word in haystack, f"rung {rung.name} waits on words no source can say: {word!r}"
        if rung.stuck_word:
            assert rung.stuck_word in haystack, f"rung {rung.name}: stuck word {rung.stuck_word!r}"


def test_start_and_the_app_names_are_not_invented(haystack: str) -> None:
    """The terminal rung's event text and the CFE_TBL app name exist in the cFS source."""
    assert "Execution Started" in haystack  # sc_atsrq.c: "ATS %c Execution Started"
    assert "Not Loaded" in haystack
    assert "CFE_TBL" in haystack or "CFE_TBL" in ATS_NAME


def test_the_ladder_is_a_path_that_ends_at_start() -> None:
    """Each rung names a command, waits on words, and leads to a successor, ending at START."""
    assert set(LADDER) == {
        "load-bad",
        "verdict",
        "abort",
        "load-good",
        "verified",
        "updated",
    }
    seen = []
    stage = "load-bad"
    while stage in LADDER:
        rung: Rung = LADDER[stage]
        assert rung.command, f"rung {stage} sends no command"
        assert rung.words, f"rung {stage} waits for nothing at all"
        assert rung.refusal, f"rung {stage} cannot explain its own silence"
        seen.append(stage)
        assert stage not in seen[:-1], f"rung graph loops at {stage}"
        stage = rung.after
    assert stage == "start", f"ladder ends at {stage}, not at START_ATS"
    assert len(seen) == len(LADDER), "a rung is unreachable from the first step"


def test_the_malformed_image_dies_on_form_not_on_bytes() -> None:
    """The malformed image has a valid header and checksum, so SC's validator refuses it."""
    image = bad_ats_image()
    assert image[:4] == b"cFE1"  # the loader's file magic: the load itself must succeed
    assert b"SC.ATS_TBL1" in image[64:116]  # the table it claims to be
    entry_len = 8 + 8  # ATS entry header (8 B) + an 8-byte command image
    entry = image[116 : 116 + entry_len]
    # Entry layout: [Secs u32][CmdNumber u16][Frac u16].
    assert int.from_bytes(entry[0:4], "little") == 10  # the valid tag (secs, frac 0)
    cmd_number = int.from_bytes(entry[4:6], "little")
    assert cmd_number == 7000  # outside sc's 1..1000: the one invalid field
    fold = 0xFF
    for byte in entry[8:]:
        fold ^= byte
    assert fold == 0  # the command image inside the bad table is itself valid
    assert entry[8:] == build_cmd(0x18C8, 0)


def test_the_broken_filename_is_what_the_bench_stages() -> None:
    """The malformed image is offered under the file name the ladder loads."""
    assert BAD_FILE.endswith(".tbl")
    assert ATS_NAME == "SC.ATS_TBL1"  # sc's first ATS, the one START_ATS starts
