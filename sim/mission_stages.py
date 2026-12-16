"""Mission stages that wait on simulation time: attitude control and scheduled actions.

Both check observed effects (torque telemetry, FSW events), not command acceptance.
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

# FCS_DEFAULT_KP in fcs_app.c.
DEFAULT_KP = (60.0, 50.0, 45.0)
# Gains commanded directly and by the ATS; they differ so a scheduled change is
# distinguishable from the direct one.
GROUNDED_KP = (11.0, 12.0, 13.0)
SCHEDULED_KP = (21.0, 22.0, 23.0)
ATS_IMAGE = "/cf/sc_mission.ats"
ATS_NAME = "SC.ATS_TBL1"
#: Margin in seconds after an ATS entry is due, and between the two entries.
ATS_FIRE_GRACE_S = 20


def implied_kp(m: Mission, frames: list[int]) -> list[tuple[int, tuple[float, ...]]]:
    """Per frame, the gain fcs applied: torque / (-omega) for the same frame number.

    Frames with a near-zero rate component are skipped, so a damped loop yields few rows.
    """
    out = []
    for f in frames:
        t, w = m.log.torque_by_frame[f], m.log.sensor_omega[f]
        if any(abs(x) < 1e-9 for x in w):
            continue
        out.append((f, tuple(t[i] / -w[i] for i in range(3))))
    return out


def measured(m: Mission) -> list[tuple[int, tuple[float, ...]]]:
    """Implied gains for every frame with both a rate and a torque record."""
    return implied_kp(m, sorted(set(m.log.torque_by_frame) & set(m.log.sensor_omega)))


def fits(got: tuple[float, ...], want: tuple[float, ...], tol: float = 0.02) -> bool:
    """Whether a measured gain triple matches ``want`` within relative ``tol``."""
    return all(abs(g - w) <= tol * max(abs(w), 1e-9) for g, w in zip(got, want, strict=True))


def kp_in_words(v: tuple[float, ...]) -> str:
    """Format a gain triple as FSW events print it: `%+.3g` per axis, space separated."""
    return " ".join(f"{x:+.3g}" for x in v)


def narrates_gain(text: str, want: tuple[float, ...]) -> bool:
    """Whether an FSW event reports gain ``want`` as staged or applied."""
    return ("staged gain in force" in text or "gain set" in text) and (kp_in_words(want) in text)


def say_kp(v: tuple[float, ...]) -> str:
    """Format a gain triple for the report."""
    return "/".join(f"{x:.1f}" for x in v)


def f_attitude(m: Mission) -> None:
    """Check attitude control from torque telemetry.

    * no torque before the controller is enabled (so this must run before anything
      that enables it);
    * torque = -Kp * omega with the default gain once enabled;
    * a gain change stamped for a future frame takes effect on that frame.
    """
    torque_id = m.pkts["BSK_LINK_TORQUE_COMMAND_TLM"].msgid
    before_rows = 0
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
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

    # The uplink can take longer than the requested frame, so the check uses the frame
    # the FSW reports the gain took effect on, not the requested one.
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
    words = [t for _n, _e, t in m.log.evs_events if narrates_gain(t, GROUNDED_KP)]
    said = words[-1] if words else ""
    # The frame number may be in a separate event, so search every event.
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
    # Implied gains vanish once the rate damps out, so the HK gain is what confirms it.
    declared = m.fcs_kp()
    took = declared is not None and fits(declared, GROUNDED_KP)
    # A safe-mode trip cancels the staged gain; report it so the failure is explained.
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
        f"before the spacecraft's frame {force_at}, and it now declares "
        f"{say_kp(declared) if declared else 'nothing'} ({len(moved)} inferred frames agree); "
        f"spacecraft: {tripped or (said or 'silent')}",
        ""
        if ok
        else f"rows={before_rows}->{after_rows} born_default={len(born)} held_old={held} "
        f"({len(earlier)} frames) force_at={force_at} asked_at={apply_at} took={took} "
        f"declared={say_kp(declared) if declared else 'none'} said={bool(said)}"
        f"{f'; supervisor trip: {tripped}' if tripped else ''}; newest measurement frame "
        f"{rows[-1][0] if rows else '-'} ran {say_kp(rows[-1][1]) if rows else 'nothing'} "
        f"(max sensor frame {m.log.max_frame})",
    )


#: FCS commands in the scheduled sequence: a NOOP and a SET_GAIN.
SEQUENCE_FCS_COMMANDS = 2


def sequence_commands(before: int, after: int, ground_noops: int) -> int:
    """FCS commands the sequence ran: the counter delta minus the ground's own NOOPs.

    The counter is a wrapping uint8, as FCS HK reports it.
    """
    return (after - before) % 256 - ground_noops


def f_scheduled_actions(m: Mission) -> None:
    """Upload an ATS table over CFDP, start it, and check its commands execute unattended.

    Passes when the table loads, validates, activates and starts, the fcs command counter
    moves by both sequence commands beyond the ground's own polls, and FSW reports the
    scheduled gain. A
    calibration upload with already-expired entries first measures how many frames an
    upload takes, so the real entries are scheduled after the table arrives. Times are
    in simulation frames, which FSW MET follows.
    """
    from sim.scheduled_flight import sc_start_ats, tbl_activate, tbl_load, tbl_validate

    def build(noop_at: float, gain_at: float | None, frame_now: int) -> bytes:
        """Build an ATS image: a NOOP and an optional SET_GAIN at absolute MET times."""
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
                    # MET and frame number are not exactly convertible, so stamp a few
                    # frames ahead.
                    "ApplyFrame": frame_now + 10,
                },
            )
        return seq.image()

    def run_steps(image: bytes) -> tuple[list[str], int, str, int]:
        """Upload the image and send load, validate, activate and start.

        Returns (per-step results, frame before upload, last "skipped" event, frames
        elapsed from upload to the ATS start response).
        """
        read_at = m.log.max_frame
        stage = m.out / "sc_mission.ats"
        stage.write_bytes(image)
        result = cf_put(stage, ATS_IMAGE)
        if not is_good(result):
            return [f"put:{str(result.get('condition_code')).lower()}"], read_at, "", -1
        tbl_cmd = m.pkts["CFE_TBL_CMD"]
        words: list[str] = []
        for step, packet, needle in (
            ("load", tbl_load(tbl_cmd, ATS_IMAGE), "Successful load into working buffer"),
            ("validate", tbl_validate(tbl_cmd, ATS_NAME), "Verify ATS Table: command count"),
            ("activate", tbl_activate(tbl_cmd, ATS_NAME), "Successfully Updated"),
            # Match any ATS response, including `All ATS commands were skipped`.
            ("start", sc_start_ats(m.pkts["SC_CMD"]), "ATS "),
        ):
            m.send(packet)
            found, took = m.wait_event(35.0, needle)
            words.append(f"{step}:{'ok' if found else 'SILENT'}@{int(took)}s")
            if not found:
                break
        cost = m.log.max_frame - read_at
        skip = [t for _n, _e, t in m.log.evs_events if "were skipped" in t]
        return words, read_at, (skip[-1] if skip else ""), cost

    # Wait for a sensor frame number in telemetry; the schedule is based on it.
    for _ in range(12):
        if m.log.max_frame > 0:
            break
        m.watch_telemetry(5.0)
    if m.log.max_frame <= 0:
        m.record(
            "scheduled actions",
            False,
            "no sensor frame had reached the spacecraft in 60 s",
            "the sequence's entries are absolute seconds of the world's clock, and the"
            " ground learns that clock only from the frames the spacecraft reports",
        )
        return

    # Calibration upload: entries already expired, so FSW skips them; measures upload cost.
    cal_steps, _read, _skip, cal_cost_raw = run_steps(build(1.0, None, m.log.max_frame))
    cal_cost = max(cal_cost_raw, 0)
    if not any("start:ok" in w for w in cal_steps):
        m.record(
            "scheduled actions",
            False,
            f"the calibration sequence never started: {' '.join(cal_steps)}",
            "an entry cannot be due before its image lands, and the chain's cost is"
            " measured here: with no answer there is no schedule to write",
        )
        return

    # Schedule entries twice the measured upload cost ahead.
    base = m.log.max_frame
    noop_at = base + 2 * cal_cost + ATS_FIRE_GRACE_S
    gain_at = noop_at + ATS_FIRE_GRACE_S
    step_words, _read2, skipped, chain_cost = run_steps(build(noop_at, gain_at, base))
    landed = m.hash_in_spacecraft(ATS_IMAGE)

    moved_by, gain_rows, sequence_words, ran = 0, [], [], False
    # None means no SC HK was received, which is different from a delta of zero.
    ats_by: int | None = None
    before_fcs, before_ats = m.fcs_count(), m.ats_count()
    if any("start:ok" in w for w in step_words):
        # Baselines are read above, before the entries can run.
        ran, _took = m.wait_event(
            chain_cost + 4 * ATS_FIRE_GRACE_S, f"Kp={kp_in_words(SCHEDULED_KP)}"
        )
        # Wait for the ATS to finish before reading the counters.
        m.wait_event(2 * ATS_FIRE_GRACE_S + 15.0, "Execution Completed")
        m.ask_hk()  # its FCS NOOP lands before `counted` is read
        m.watch_telemetry(5)
        counted = m.fcs_count()
        counted_ats = m.ats_count()
        m.watch_telemetry(55.0)
        m.ask_hk()  # the only ground command in this window
        m.watch_telemetry(6)
        if before_fcs is not None and counted is not None:
            moved_by = sequence_commands(before_fcs, counted, ground_noops=1)
        if before_ats is not None and counted_ats is not None:
            ats_by = counted_ats - before_ats
        gain_rows = [g for _f, g in measured(m) if fits(g, SCHEDULED_KP)]
    sequence_words = [t for _n, _e, t in m.log.evs_events if narrates_gain(t, SCHEDULED_KP)]
    skip = [t for _n, _e, t in m.log.evs_events if "were skipped" in t]
    skipped = skip[-1] if skip else skipped

    result_ok = (
        bool(landed)
        and len(step_words) == 4
        and all("ok" in w for w in step_words)
        and moved_by >= SEQUENCE_FCS_COMMANDS
        and bool(sequence_words)
    )
    image_bytes = len(build(noop_at, gain_at, m.log.max_frame))
    report = (
        f"the sequencer's own counter moved by {ats_by}"
        if ats_by is not None
        else "no SC_HK_TLM row was read, so the sequencer's counter is unknown"
    )
    m.record(
        "scheduled actions",
        result_ok,
        f"{image_bytes} B image PUT to {ATS_IMAGE} (sha {landed[:12] or 'unreadable'}), "
        f"steps {' '.join(step_words)}; entries {noop_at:.0f} and {gain_at:.0f} "
        f"(scheduled from frame {base}, chain cost {chain_cost} frames, calibrated "
        f"{cal_cost}), "
        f"ground silent except its polls: FCS took {moved_by} commands from the sequence, "
        f"{report}, "
        f"spacecraft said "
        f"{sequence_words[-1] if sequence_words else skipped or 'nothing about the gain'}"
        f"; {len(gain_rows)} frames also ran the sequence's gain {say_kp(SCHEDULED_KP)}",
        ""
        if result_ok
        else f"landed={bool(landed)} steps={step_words} "
        f"narrated={bool(sequence_words)} ran={ran} fcs_moved={moved_by} "
        f"ats_moved={'unread' if ats_by is None else ats_by} "
        f"scheduled_from={base} "
        f"chain_cost={chain_cost}f calibrated={cal_cost}f "
        f"entries={noop_at:.0f}/{gain_at:.0f}"
        f"{f' spacecraft said: {skipped}' if skipped else ''}",
    )
    (m.out / "sc_mission.ats").unlink(missing_ok=True)


STAGES = {
    "attitude control": f_attitude,
    "scheduled actions": f_scheduled_actions,
}
