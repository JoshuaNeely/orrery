"""SC reports skipped ATS commands with SC_ATS_SKIPPED_ROWS_INF_EID at INFORMATION level.

Stock SC logs only a count at DEBUG. The orrery patch names the ATS, the count and the first and
last skipped tags (cfs_mission/.../sc/fsw/inc/sc_events.h). These checks are offline; the
scheduled-sequence stage of the mission run verifies the event live.
"""

from __future__ import annotations

import re

from sim.parts import REPO

EVENTS_H = REPO / "cfs_mission" / "mission" / "apps" / "sc" / "fsw" / "inc" / "sc_events.h"
ATSRQ_C = REPO / "cfs_mission" / "mission" / "apps" / "sc" / "fsw" / "src" / "sc_atsrq.c"
CLIENT = REPO / "sim" / "scheduled_flight.py"


def _header_eid(name: str) -> int:
    hit = re.search(rf"#define {name} (\d+)", EVENTS_H.read_text(encoding="utf-8"))
    assert hit, f"{name} is not defined in sc_events.h"
    return int(hit.group(1))


def test_the_skip_event_id_agrees_across_header_and_bench() -> None:
    """The event id in sc_events.h matches `EID_SC_ATS_SKIPPED` in the client."""
    from sim.scheduled_flight import EID_SC_ATS_SKIPPED

    assert _header_eid("SC_ATS_SKIPPED_ROWS_INF_EID") == EID_SC_ATS_SKIPPED


def test_the_skip_event_id_is_unique() -> None:
    """No two SC event ids share a number."""
    ids = re.findall(r"#define (SC_\w+_EID) (\d+)", EVENTS_H.read_text(encoding="utf-8"))
    seen: dict[int, list[str]] = {}
    for name, value in ids:
        seen.setdefault(int(value), []).append(name)
    dupes = {num: names for num, names in seen.items() if len(names) > 1}
    assert not dupes, f"sc_events.h numbers these events twice: {dupes}"


def test_both_skip_paths_speak_at_a_delivered_level() -> None:
    """Both the ATS-start and JUMPCMD skip paths send the event at INFORMATION."""
    src = ATSRQ_C.read_text(encoding="utf-8")
    sites = re.findall(r"CFE_EVS_SendEvent\(\s*SC_ATS_SKIPPED_ROWS_INF_EID,\s*(CFE_EVS_\w+)", src)
    assert len(sites) == 2, (
        f"expected the skip event at the ATS-start and jump skip paths, found {len(sites)}"
    )
    assert set(sites) == {"CFE_EVS_EventType_INFORMATION"}, (
        "an overtaken tag is the plan meeting the clock, not a fault: INFORMATION - "
        "and never DEBUG, which is the silence this event exists to replace"
    )


def test_the_event_names_tags_through_the_tag_rule() -> None:
    """The skip event decodes tags with SC_UnpackAbsTime and reports the last skipped tag."""
    src = ATSRQ_C.read_text(encoding="utf-8")
    event_spans = re.findall(
        r"CFE_EVS_SendEvent\(\s*SC_ATS_SKIPPED_ROWS_INF_EID.*?\);", src, re.DOTALL
    )
    assert len(event_spans) == 2
    for span in event_spans:
        assert "SC_UnpackAbsTime" in span, (
            f"skip event re-derives the tag rule by hand: {span[:80]}"
        )
        assert ".Seconds" in span and ".Subseconds" in span
        # ListCmdTime is the first command that was not skipped, so it cannot end the range.
        assert "LastSkippedTag" in span, "the skip event has no honest tail for its range"
        assert "ListCmdTime" not in span, f"skip event names a survivor as skipped: {span[:60]}"


def test_the_live_bench_grades_the_event_against_the_log() -> None:
    """scheduled_flight checks the skip event against its own expected count."""
    src = CLIENT.read_text(encoding="utf-8")
    assert "EID_SC_ATS_SKIPPED" in src and "log.evs_events" in src, (
        "scheduled_flight must cross-check the skip event against its own log: "
        "ATS_ENTRIES - ATS_FIRES rows are skipped every flight and the bus must carry it"
    )
