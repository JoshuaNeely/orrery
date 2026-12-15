"""The two chapters that need more than a session: the loop and the ladder.

Kept apart from sim/mission.py because each one waits on the WORLD rather than on
the ground: the attitude chapter waits for a sensor frame number, the scheduled
chapter waits for sim seconds to pass. Both grade physical consequences - what the
torque rows say, what the craft said - never the fact that a command was accepted.
"""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

from sim.ats_compose import AtsSequence, build_command
from sim.cf_put import is_good
from sim.cf_put import put as cf_put
from sim.command_count import FCS_ENABLE_FC
from sim.ground_probe import build_cmd

if TYPE_CHECKING:
    from sim.mission import Mission

# FCS_DEFAULT_KP in fcs_app.c: the gain the loop is born with.
DEFAULT_KP = (60.0, 50.0, 45.0)
# The gain this mission commands from the ground, and the DIFFERENT gain its ladder
# carries. They must not match: a scheduled entry that never fired would otherwise be
# indistinguishable from the ground command that ran earlier, and "+21 +22 +23" in the
# craft's mouth is only evidence because no ground command ever said those numbers.
GROUNDED_KP = (11.0, 12.0, 13.0)
SCHEDULED_KP = (21.0, 22.0, 23.0)
ATS_IMAGE = "/cf/sc_mission.ats"
ATS_NAME = "SC.ATS_TBL1"
#: Extra craft seconds between an entry's due time and the wait for its narration,
#: and between the ladder's two entries. The chain's own cost is not a constant: it
#: is measured per bench by the ladder's calibration pass.
ATS_FIRE_GRACE_S = 20


def implied_kp(m: Mission, frames: list[int]) -> list[tuple[int, tuple[float, ...]]]:
    """Per frame, the gain the loop was actually running: torque / (-omega).

    The claim is exact, not approximate: fcs applies -Kp * omega of the sensor frame
    with the SAME frame number, so a frame carries its own verdict on which gain was
    in force. Frames whose rate is too small to divide by are skipped, never guessed -
    and a closed loop drives the rate toward zero, so late in a flight this record
    thins out. That is why the ladder's verdict does not rest on it.
    """
    out = []
    for f in frames:
        t, w = m.log.torque_by_frame[f], m.log.sensor_omega[f]
        if any(abs(x) < 1e-9 for x in w):
            continue
        out.append((f, tuple(t[i] / -w[i] for i in range(3))))
    return out


def measured(m: Mission) -> list[tuple[int, tuple[float, ...]]]:
    """The frames where both a rate row and a torque row exist."""
    return implied_kp(m, sorted(set(m.log.torque_by_frame) & set(m.log.sensor_omega)))


def fits(got: tuple[float, ...], want: tuple[float, ...], tol: float = 0.02) -> bool:
    """Does a measured gain triple agree with the one that was commanded?"""
    return all(abs(g - w) <= tol * max(abs(w), 1e-9) for g, w in zip(got, want, strict=True))


def kp_in_words(v: tuple[float, ...]) -> str:
    """The triple as the CRAFT says it: `%+.3g` per axis, space separated."""
    return " ".join(f"{x:+.3g}" for x in v)


def narrates_gain(text: str, want: tuple[float, ...]) -> bool:
    """Does the craft claim THIS gain, however it entered force?

    Two sentences mean the same thing: a stamp in the future stages the rule
    (``staged gain in force from frame N``), a stamp already past applies it on
    arrival (``gain set``). Only the numbers decide whose gain it was.
    """
    return ("staged gain in force" in text or "gain set" in text) and (kp_in_words(want) in text)


def say_kp(v: tuple[float, ...]) -> str:
    """One readable triple for the report's evidence column."""
    return "/".join(f"{x:.1f}" for x in v)


def f_attitude(m: Mission) -> None:
    """The loop: who is in charge, what gain it runs, and when a change lands.

    Three claims, all read off frames rather than off an acknowledgement:

    * the world publishes NO torque rows until the flight software is given
      authority - before that the sim's own rate model is what moves;
    * the rows that then arrive obey torque = -Kp * omega with the SHIPPED gain;
    * a gain carrying a frame stamp in its future enters force on that frame, not on
      its arrival, which is the ordering rule that keeps a rate change from landing
      mid-frame and kicking the vehicle.

    The first run is why this chapter runs BEFORE anything else that commands the
    controller. Measured on a craft an earlier chapter had already enabled, 13 torque
    rows arrive "before we sent anything"; measured first, it is 0 at boot and 16 after
    the enabling command. The same words mean opposite things depending on what ran
    earlier, so the order is part of the claim, not a detail of it.
    """
    torque_id = m.pkts["BSK_LINK_TORQUE_COMMAND_TLM"].msgid
    before_rows = 0
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:  # no FCS command sent by us yet
        pkt = m.ground.recv_packet(deadline)
        if pkt is None:
            continue
        mid = int.from_bytes(pkt[:2], "big")
        m.log.feed(mid, pkt)
        if mid == torque_id:
            before_rows += 1

    m.send(build_cmd(m.pkts["FCS_CMD"].msgid, FCS_ENABLE_FC))
    m.watch_telemetry(8)
    after_rows = len(m.log.torque_by_frame)
    m.ask_hk()
    m.watch_telemetry(4)
    born = [g for _f, g in measured(m) if fits(g, DEFAULT_KP)]

    # Propagation decides whether a stamp is future or past by the time it lands: the
    # uplink needs tens of frames, and a stamp taken from the last measurable frame is
    # history on arrival. Either way the craft says which frame its gain took force -
    # ``staged gain in force from frame N``, or ``gain applied on arrival`` with the
    # frame it was already at - and THAT frame, not the one we asked for, is the time
    # this claim is made about. Frames before it must still be running the old gain;
    # the craft's own declared Kp says the new one took.
    rows_before = measured(m)
    apply_at = (max(f for f, _g in rows_before) if rows_before else 0) + 8
    m.send(
        build_command(
            "FCS_SET_GAIN",
            {
                "Kp_0": GROUNDED_KP[0],
                "Kp_1": GROUNDED_KP[1],
                "Kp_2": GROUNDED_KP[2],
                "ApplyFrame": apply_at,
            },
        )
    )
    m.watch_telemetry(18)
    rows = measured(m)
    # The frame the craft itself names as when its gain took force: staged rules say
    # "from frame N", applied-on-arrival rules name the frame they were already at.
    words = [t for _n, _e, t in m.log.evs_events if narrates_gain(t, GROUNDED_KP)]
    said = words[-1] if words else ""
    # The frame may be named by the companion sentence ("already past (last frame
    # N)") rather than by the gain line itself, so take it from the whole stream.
    frames_said = [
        int(n)
        for t in (_t for _n, _e, _t in m.log.evs_events)
        for n in re.findall(r"frame (\d+)", t)
    ]
    force_at = max(frames_said) if frames_said else -1
    earlier = [g for f, g in rows if f < force_at]
    later = [g for f, g in rows if f >= force_at]
    held = bool(earlier) and all(fits(g, DEFAULT_KP) for g in earlier)
    moved = [g for g in later if fits(g, GROUNDED_KP)]
    # The inferred gain dies with the rate: a loop that has done its job leaves
    # nothing to divide by, so the frames that could carry the new gain run out. The
    # craft's own declared Kp does not need a rate, and its sentence places the change
    # in time - together they say WHICH rule the loop obeys, damped or not.
    declared = m.fcs_kp()
    took = declared is not None and fits(declared, GROUNDED_KP)
    # A supervisor trip stops the torque publisher and kills the staged rule by design,
    # so its absence is explained by the trip, not by the command: the craft's sentence
    # is the reason and must reach the report rather than read as "silent".
    trips = [t for _n, _e, t in m.log.evs_events if "ENABLED->SAFE" in t]
    tripped = trips[-1] if trips else ""

    ok = (
        before_rows == 0
        and after_rows > 0
        and bool(born)
        and held
        and took
        and bool(said)
        and force_at > (rows_before[-1][0] if rows_before else 0)
    )
    m.record(
        "attitude control",
        ok,
        f"torque rows {before_rows} before authority, {after_rows} after enabling; loop ran "
        f"Kp {say_kp(DEFAULT_KP)} ({len(born)} frames agree); asked for Kp "
        f"{say_kp(GROUNDED_KP)} at frame {apply_at}: {len(earlier)} frames held the default "
        f"before the craft's frame {force_at}, and it now declares "
        f"{say_kp(declared) if declared else 'nothing'} ({len(moved)} inferred frames agree); "
        f"craft: {tripped or (said or 'silent')}",
        ""
        if ok
        else f"rows={before_rows}->{after_rows} born_default={len(born)} held_old={held} "
        f"({len(earlier)} frames) force_at={force_at} asked_at={apply_at} took={took} "
        f"declared={say_kp(declared) if declared else 'none'} said={bool(said)}"
        f"{f'; supervisor trip: {tripped}' if tripped else ''}; newest measurement frame "
        f"{rows[-1][0] if rows else '-'} ran {say_kp(rows[-1][1]) if rows else 'nothing'} "
        f"(max sensor frame {m.log.max_frame})",
    )


def f_scheduled_actions(m: Mission) -> None:
    """The ladder: a table the ground composed, PUT over the air, fired unattended.

    This is the project's central mechanism, so the verdict is physical rather than
    procedural: the image must land and pass the craft's own validator, the four rungs
    must each be spoken for by the craft, and then - with the ground silent except for
    one housekeeping poll - two independent records must appear:

    * the command counter moves by MORE than that single poll explains, so stored
      entries executed on the craft's own initiative;
    * the craft narrates a gain the ground never asked for (``staged gain in force``,
      or ``gain set`` when its stamp was already past on arrival).

    A rate-based verdict fails on a ladder that did fire: a closed loop drives the
    rate to zero, so late in a flight there is nothing left to divide by. The frame
    agreement is reported when measurable and required never.

    An entry cannot be due before the image carrying it arrives, and the world keeps
    advancing while the chain carries it: the tag axis is the world's frame, which the
    craft's MET mirrors, and the first pass carries no entry worth firing so that its
    skip measures what one upload costs on THIS bench. The console's `Set MET` line is
    not that clock: it stops being printed after boot while the craft sails on, so a
    schedule written from it fires or expires by luck.
    """
    from sim.scheduled_flight import sc_start_ats, tbl_activate, tbl_load, tbl_validate

    def build(noop_at: float, gain_at: float | None, frame_now: int) -> bytes:
        """One ladder image: a NOOP and a SET_GAIN at absolute MET tags."""
        seq = AtsSequence()
        seq.add_command(noop_at, "FCS_CMD.NoopCmd")
        if gain_at is not None:
            seq.add_command(
                gain_at,
                "FCS_SET_GAIN",
                {
                    "Kp_0": SCHEDULED_KP[0],
                    "Kp_1": SCHEDULED_KP[1],
                    "Kp_2": SCHEDULED_KP[2],
                    # The frame belongs to the world and MET to the craft's own clock:
                    # no offset converts one into the other, so the stamp is a few
                    # frames out and the rule applies when the entry can run at all.
                    "ApplyFrame": frame_now + 10,
                },
            )
        return seq.image()

    def run_rungs(image: bytes) -> tuple[list[str], int, str, int]:
        """PUT the image, work the four rungs, report them on the frame axis.

        Returns the rung words, the world frame before the upload, the craft's own
        explanation for a start that did not run, and the chain cost: frames the world
        advanced from that reading to the ``ATS`` answer. The schedule rides this axis,
        not the console's `Set MET` line (docs/what_the_scenario_rules.md).
        """
        read_at = m.log.max_frame
        stage = m.out / "sc_mission.ats"
        stage.write_bytes(image)
        verdict = cf_put(stage, ATS_IMAGE)
        if not is_good(verdict):
            return [f"put:{str(verdict.get('condition_code')).lower()}"], read_at, "", -1
        tbl_cmd = m.pkts["CFE_TBL_CMD"]
        words: list[str] = []
        for rung, packet, needle in (
            ("load", tbl_load(tbl_cmd, ATS_IMAGE), "Successful load into working buffer"),
            ("validate", tbl_validate(tbl_cmd, ATS_NAME), "Verify ATS Table: command count"),
            ("activate", tbl_activate(tbl_cmd, ATS_NAME), "Successfully Updated"),
            # Either answer counts: listening only for success turns a late
            # `All ATS commands were skipped` into the craft's silence.
            ("start", sc_start_ats(m.pkts["SC_CMD"]), "ATS "),
        ):
            m.send(packet)
            found, took = m.wait_event(35.0, needle)
            words.append(f"{rung}:{'ok' if found else 'SILENT'}@{int(took)}s")
            if not found:
                break
        cost = m.log.max_frame - read_at
        skip = [t for _n, _e, t in m.log.evs_events if "were skipped" in t]
        return words, read_at, (skip[-1] if skip else ""), cost

    # The ladder is tagged in the world's frames and the ground learns that clock only
    # from the beacon, so a chapter run alone must wait for frames rather than borrow
    # another chapter's.
    for _ in range(12):
        if m.log.max_frame > 0:
            break
        m.watch_telemetry(5.0)
    if m.log.max_frame <= 0:
        m.record(
            "scheduled actions",
            False,
            "no sensor frame had reached the craft in 60 s",
            "the ladder's entries are absolute seconds of the world's clock, and the"
            " ground learns that clock only from the frames the craft reports",
        )
        return

    # Calibration pass: every entry tagged long past. The craft's answer -
    # `All ATS commands were skipped` - is the measurement, and its validator and all
    # four rungs are proven on the way to it.
    cal_rungs, _read, _skip, cal_cost_raw = run_rungs(build(1.0, None, m.log.max_frame))
    cal_cost = max(cal_cost_raw, 0)
    if not any("start:ok" in w for w in cal_rungs):
        m.record(
            "scheduled actions",
            False,
            f"the calibration ladder never started: {' '.join(cal_rungs)}",
            "an entry cannot be due before its image lands, and the chain's cost is"
            " measured here: with no answer there is no schedule to write",
        )
        return

    # Real pass: entries due past the chain this bench has just cost, twice over -
    # the second upload pays the same toll while the craft waits for its entries.
    base = m.log.max_frame
    noop_at = base + 2 * cal_cost + ATS_FIRE_GRACE_S
    gain_at = noop_at + ATS_FIRE_GRACE_S
    rung_words, _read2, skipped, chain_cost = run_rungs(build(noop_at, gain_at, base))
    landed = m.hash_in_craft(ATS_IMAGE)

    moved_by, gain_rows, ladder_words, ran = 0, [], [], False
    # None means NO RECEIPT WAS READ, which is not the same claim as zero: a bare 0
    # would blame the sequencer for a packet the ground never captured.
    ats_by: int | None = None
    before_fcs, before_ats = m.fcs_count(), m.ats_count()
    if any("start:ok" in w for w in rung_words):
        # Baselines are taken before the wait: the entries run while the ground waits
        # for the narration, so a counter read only after it shows the poll that
        # followed the ladder, not the ladder.
        ran, _took = m.wait_event(
            chain_cost + 4 * ATS_FIRE_GRACE_S, f"Kp={kp_in_words(SCHEDULED_KP)}"
        )
        # Read the counters only once the ladder is over: the entry that sets the gain
        # is itself a stored command, and a poll beaten to it counts one less.
        m.wait_event(2 * ATS_FIRE_GRACE_S + 15.0, "Execution Completed")
        m.ask_hk()  # read the counters, then leave the ground silent
        m.watch_telemetry(5)
        counted = m.fcs_count()
        counted_ats = m.ats_count()
        m.watch_telemetry(55.0)
        m.ask_hk()  # the ONLY command sent in the silent window
        m.watch_telemetry(6)
        if before_fcs is not None and counted is not None:
            moved_by = counted - before_fcs
        if before_ats is not None and counted_ats is not None:
            ats_by = counted_ats - before_ats
        gain_rows = [g for _f, g in measured(m) if fits(g, SCHEDULED_KP)]
    ladder_words = [t for _n, _e, t in m.log.evs_events if narrates_gain(t, SCHEDULED_KP)]
    skip = [t for _n, _e, t in m.log.evs_events if "were skipped" in t]
    skipped = skip[-1] if skip else skipped

    verdict_ok = (
        bool(landed)
        and len(rung_words) == 4
        and all("ok" in w for w in rung_words)
        and moved_by >= 1
        and bool(ladder_words)
    )
    image_bytes = len(build(noop_at, gain_at, m.log.max_frame))
    receipt = (
        f"the sequencer's own counter moved by {ats_by}"
        if ats_by is not None
        else "no SC_HK_TLM row was read, so the sequencer's counter is unknown"
    )
    m.record(
        "scheduled actions",
        verdict_ok,
        f"{image_bytes} B image PUT to {ATS_IMAGE} (sha {landed[:12] or 'unreadable'}), "
        f"rungs {' '.join(rung_words)}; entries {noop_at:.0f} and {gain_at:.0f} "
        f"(scheduled from frame {base}, chain cost {chain_cost} frames, calibrated "
        f"{cal_cost}), "
        f"ground silent except one poll: FCS took {moved_by} more commands, {receipt}, "
        f"craft said "
        f"{ladder_words[-1] if ladder_words else skipped or 'nothing about the gain'}"
        f"; {len(gain_rows)} frames also ran the ladder's gain {say_kp(SCHEDULED_KP)}",
        ""
        if verdict_ok
        else f"landed={bool(landed)} rungs={rung_words} counter_moved={moved_by} "
        f"narrated={bool(ladder_words)} ran={ran} fcs_moved={moved_by} "
        f"ats_moved={'unread' if ats_by is None else ats_by} "
        f"scheduled_from={base} "
        f"chain_cost={chain_cost}f calibrated={cal_cost}f "
        f"entries={noop_at:.0f}/{gain_at:.0f}"
        f"{f' craft said: {skipped}' if skipped else ''}",
    )
    (m.out / "sc_mission.ats").unlink(missing_ok=True)


CHAPTERS = {
    "attitude control": f_attitude,
    "scheduled actions": f_scheduled_actions,
}
