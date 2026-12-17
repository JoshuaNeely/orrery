"""Mission stages that wait on simulation time: attitude control, tables, scheduled actions.

Each checks observed effects (torque telemetry, FSW events, dumped files), not command
acceptance.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

from sim.ats_compose import AtsSequence
from sim.cf_put import is_good
from sim.cf_put import put as cf_put
from sim.command_count import FCS_ENABLE_FC
from sim.fsw_tables import GAINS, LIMITS, Values, build_image, read_file
from sim.ground_probe import build_cmd
from sim.scheduled_flight import tbl_abort, tbl_activate, tbl_dump, tbl_load, tbl_validate

if TYPE_CHECKING:
    from sim.mission import Mission

# The FCS.Gains default (sim/fsw_tables.py).
DEFAULT_KP = (60.0, 50.0, 45.0)
# Gains activated by the ground and by the ATS; they differ so a scheduled change is
# distinguishable from the direct one.
GROUNDED_KP = (11.0, 12.0, 13.0)
SCHEDULED_KP = (21.0, 22.0, 23.0)
ATS_IMAGE = "/cf/sc_mission.ats"
ATS_NAME = "SC.ATS_TBL1"
GAINS_IMAGE = "/cf/fcs_gains_up.tbl"
LIMITS_IMAGE = "/cf/fcs_limits_up.tbl"
GAINS_DUMP = "/cf/fcs_gains_dmp.tbl"
#: Seconds allowed for a table step's event; table services answer within a few seconds.
TABLE_WAIT_S = 35.0
#: Seconds allowed for an FCS housekeeping packet to reflect a command.
HK_WAIT_S = 30.0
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
    """Whether an FSW event reports an FCS.Gains table with gain ``want`` in force."""
    return "FCS.Gains in force" in text and f"Kp={kp_in_words(want)}" in text


def in_force_frame(text: str) -> int:
    """The frame an ``FCS.<table> in force from frame N`` event names, or -1."""
    found = re.search(r"in force from frame (\d+)", text)
    return int(found.group(1)) if found else -1


def wait_for(m: Mission, seconds: float, *needles: str) -> str:
    """Collect telemetry until a new event contains any of ``needles``; return its text or ""."""
    mark = len(m.log.evs_events)
    deadline = time.monotonic() + seconds
    while True:
        for _n, _e, text in m.log.evs_events[mark:]:
            if any(needle in text for needle in needles):
                return text
        if time.monotonic() >= deadline:
            return ""
        m.watch_telemetry(min(1.0, max(0.0, deadline - time.monotonic())))


def load_table(
    m: Mission, name: str, values: Values, dest: str, *, checked: bool = True
) -> tuple[list[str], str]:
    """Upload a table image over CFDP, LOAD it and VALIDATE it; return steps and the verdict.

    The verdict is the validation event text, or "" when none arrived.
    """
    image = build_image(name, values, checked=checked, description="mission ground load")
    local = m.out / Path(dest).name
    local.write_bytes(image)
    result = cf_put(local, dest)
    if not is_good(result):
        return [f"put:{str(result.get('condition_code')).lower()}"], ""
    tbl_cmd = m.pkts["CFE_TBL_CMD"]
    words = ["put:ok"]
    m.send(tbl_load(tbl_cmd, dest))
    loaded = wait_for(m, TABLE_WAIT_S, "Successful load into working buffer", "already in progress")
    words.append(f"load:{'ok' if 'Successful' in loaded else 'SILENT' if not loaded else 'busy'}")
    if "Successful" not in loaded:
        return words, ""
    m.send(tbl_validate(tbl_cmd, name))
    verdict = wait_for(m, TABLE_WAIT_S, f"validation successful for inactive '{name}'", "rejected:")
    words.append(
        f"validate:{'ok' if 'successful' in verdict else 'refused' if verdict else 'SILENT'}"
    )
    return words, verdict


def activate_table(m: Mission, name: str) -> str:
    """ACTIVATE a validated table; return the app's ``in force`` event text, or ""."""
    m.send(tbl_activate(m.pkts["CFE_TBL_CMD"], name))
    return wait_for(m, TABLE_WAIT_S, f"{name} in force")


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

    rows_before = measured(m)
    crc_before, updates_before = m.fcs_value("GainsCrc"), m.fcs_value("GainsUpdates")
    steps, verdict = load_table(m, GAINS.name, {"Kp": list(GROUNDED_KP)}, GAINS_IMAGE)
    said = activate_table(m, GAINS.name) if "successful" in verdict else ""
    if said:
        steps.append("activate:ok")
    force_at = in_force_frame(said)
    m.watch_telemetry(10)
    m.ask_hk()
    m.watch_telemetry(4)
    rows = measured(m)
    earlier = [g for f, g in rows if f < force_at]
    later = [g for f, g in rows if f >= force_at]
    held = bool(earlier) and all(fits(g, DEFAULT_KP) for g in earlier)
    moved = [g for g in later if fits(g, GROUNDED_KP)]
    # Implied gains vanish once the rate damps out, so the HK gain is what confirms it.
    declared = m.fcs_kp()
    took = declared is not None and fits(declared, GROUNDED_KP)
    crc_after, updates_after = m.fcs_value("GainsCrc"), m.fcs_value("GainsUpdates")
    identified = (
        crc_after is not None
        and crc_after != crc_before
        and updates_before is not None
        and updates_after == updates_before + 1
    )
    trips = [t for _n, _e, t in m.log.evs_events if "ENABLED->SAFE" in t]
    tripped = trips[-1] if trips else ""

    ok = (
        before_rows == 0
        and after_rows > 0
        and bool(born)
        and held
        and took
        and narrates_gain(said, GROUNDED_KP)
        and identified
        and force_at > (rows_before[-1][0] if rows_before else 0)
    )
    m.record(
        "attitude control",
        ok,
        f"torque rows {before_rows} before authority, {after_rows} after enabling; loop ran "
        f"Kp {say_kp(DEFAULT_KP)} ({len(born)} frames agree); FCS.Gains Kp "
        f"{say_kp(GROUNDED_KP)} {' '.join(steps)}: {len(earlier)} frames held the default "
        f"before frame {force_at}, HK declares {say_kp(declared) if declared else 'nothing'} "
        f"({len(moved)} inferred frames agree), GainsCrc 0x{crc_before or 0:08X} -> "
        f"0x{crc_after or 0:08X}, GainsUpdates {updates_before} -> {updates_after}; "
        f"spacecraft: {tripped or said or verdict or 'silent'}",
        ""
        if ok
        else f"rows={before_rows}->{after_rows} born_default={len(born)} held_old={held} "
        f"({len(earlier)} frames) force_at={force_at} took={took} identified={identified} "
        f"steps={steps} declared={say_kp(declared) if declared else 'none'}"
        f"{f'; supervisor trip: {tripped}' if tripped else ''}; newest measurement frame "
        f"{rows[-1][0] if rows else '-'} ran {say_kp(rows[-1][1]) if rows else 'nothing'} "
        f"(max sensor frame {m.log.max_frame})",
    )


def f_tables(m: Mission) -> None:
    """Check FCS table management: a refused image, a dump, and a limit that moves the trip.

    * a Limits image with a negative WheelLimit fails VALIDATE, naming the field and value;
    * a DUMP of the active FCS.Gains, downlinked over CFDP, decodes to the gains HK reports;
    * a WheelLimit below the wheels' speed trips the enabled loop to SAFE, and the default
      limits plus ENABLE recover it.
    """
    tbl_cmd = m.pkts["CFE_TBL_CMD"]
    m.ask_hk()
    m.watch_telemetry(4)
    rejects_before = m.fcs_value("TableRejects")
    bad = {**LIMITS.defaults(), "WheelLimit": -5.0}
    bad_steps, refusal = load_table(m, LIMITS.name, bad, LIMITS_IMAGE, checked=False)
    m.send(tbl_abort(tbl_cmd, LIMITS.name))
    wait_for(m, TABLE_WAIT_S, "Table Load Aborted", "No load started")
    named = "FCS.Limits rejected: WheelLimit = -5" in refusal

    m.send(tbl_dump(tbl_cmd, GAINS.name, GAINS_DUMP))
    dumped = wait_for(m, TABLE_WAIT_S, "Successfully dumped", "Error")
    ground_name = f"{m.prefix}fcs_gains_dump.tbl"
    transfer = m.request(GAINS_DUMP, ground_name) if "Successfully" in dumped else {}
    dump_values: dict[str, object] = {}
    try:
        dump_values = dict(read_file(m.bucket_bytes(ground_name)).values)
    except ValueError as exc:
        dump_values = {"error": str(exc)}
    m.ask_hk()
    m.watch_telemetry(4)
    declared = m.fcs_kp()
    dump_kp = dump_values.get("Kp")
    dump_ok = isinstance(dump_kp, list) and declared is not None and fits(tuple(dump_kp), declared)

    wheels = int(m.fcs_value("WheelCount") or 0)
    speeds = [abs(v) for v in m.fcs_vector("WheelSpeeds", wheels)]
    worst = max(speeds) if speeds else 0.0
    limit = worst / 2
    trip_steps: list[str] = []
    tripped = recovered = ""
    restore = {**LIMITS.defaults(), "WheelLimit": m.fcs_value("WheelLimit") or 596.6}
    if limit > 0.0 and m.fcs_value("Mode") == 1:
        trip_steps, verdict = load_table(
            m, LIMITS.name, {**restore, "WheelLimit": limit}, LIMITS_IMAGE
        )
        mark = len(m.log.evs_events)
        if "successful" in verdict and activate_table(m, LIMITS.name):
            trip_steps.append("activate:ok")
            trips = [t for _n, _e, t in m.log.evs_events[mark:] if "ENABLED->SAFE" in t]
            tripped = trips[0] if trips else wait_for(m, 15.0, "ENABLED->SAFE")
        load_table(m, LIMITS.name, restore, LIMITS_IMAGE)
        if activate_table(m, LIMITS.name):
            m.send(build_cmd(m.pkts["FCS_CMD"].msgid, FCS_ENABLE_FC))
            recovered = wait_for(m, 15.0, "control loop ENABLED", "ENABLE refused")
    m.ask_hk()
    m.watch_telemetry(4)
    rejects_after = m.fcs_value("TableRejects")
    trip_ok = "ENABLED->SAFE" in tripped and "ENABLED" in recovered and "refused" not in recovered

    ok = (
        named
        and rejects_before is not None
        and rejects_after is not None
        and rejects_after > rejects_before
        and dump_ok
        and trip_ok
    )
    m.record(
        "table management",
        ok,
        f"bad Limits image {' '.join(bad_steps)}: {refusal or 'no verdict'}; TableRejects "
        f"{rejects_before} -> {rejects_after}; dump {dumped or 'silent'}, downlinked "
        f"{transfer.get('ground', 'not sent')}, holds Kp {dump_kp} (HK "
        f"{say_kp(declared) if declared else 'nothing'}); WheelLimit {limit:.3g} under the worst "
        f"wheel {worst:.1f} rad/s {' '.join(trip_steps)}: {tripped or 'no trip'}; "
        f"recovery: {recovered or 'none'}",
        ""
        if ok
        else f"named={named} dump_ok={dump_ok} dump={dump_values} trip_ok={trip_ok} "
        f"mode={m.fcs_value('Mode')} worst_wheel={worst:.1f}",
    )


#: FCS commands in the scheduled sequence: a NOOP (its other entry is a table activation).
SEQUENCE_FCS_COMMANDS = 1


def sequence_commands(before: int, after: int, ground_noops: int) -> int:
    """FCS commands the sequence ran: the counter delta minus the ground's own NOOPs.

    The counter is a wrapping uint8, as FCS HK reports it.
    """
    return (after - before) % 256 - ground_noops


def f_scheduled_actions(m: Mission) -> None:
    """Upload an ATS table over CFDP, start it, and check its commands execute unattended.

    The sequence holds an FCS NOOP and a CFE_TBL ACTIVATE of an FCS.Gains image the ground
    loaded and validated first. Passes when the ATS loads, validates, activates and starts,
    the fcs command counter moves by the NOOP beyond the ground's own polls, and FSW reports
    the scheduled gain in force. A calibration upload with already-expired entries first
    measures how many frames an upload takes, so the real entries are scheduled after the
    table arrives. Times are in simulation frames, which FSW MET follows.
    """
    from sim.scheduled_flight import sc_start_ats

    def build(noop_at: float, gain_at: float | None) -> bytes:
        """Build an ATS image: a NOOP and an optional FCS.Gains ACTIVATE at absolute MET times."""
        seq = AtsSequence()
        seq.add_command(noop_at, "FCS_CMD.NoopCmd")
        if gain_at is not None:
            seq.add_command(gain_at, "CFE_TBL_CMD.ActivateCmd", {"TableName": GAINS.name})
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
    cal_steps, _read, _skip, cal_cost_raw = run_steps(build(1.0, None))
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

    # The scheduled ACTIVATE commits a table the ground has already validated.
    staged, verdict = load_table(m, GAINS.name, {"Kp": list(SCHEDULED_KP)}, GAINS_IMAGE)
    if "successful" not in verdict:
        m.record(
            "scheduled actions",
            False,
            f"the FCS.Gains image the sequence activates never validated: {' '.join(staged)}",
            verdict or "table services said nothing about the load",
        )
        return

    # Schedule entries twice the measured upload cost ahead.
    base = m.log.max_frame
    noop_at = base + 2 * cal_cost + ATS_FIRE_GRACE_S
    gain_at = noop_at + ATS_FIRE_GRACE_S
    step_words, _read2, skipped, chain_cost = run_steps(build(noop_at, gain_at))
    landed = m.hash_in_spacecraft(ATS_IMAGE)

    moved_by, gain_rows, sequence_words, ran = 0, [], [], False
    # None means no SC HK was received, which is different from a delta of zero.
    ats_by: int | None = None
    before_fcs, before_ats = m.fcs_count(), m.ats_count()
    if any("start:ok" in w for w in step_words):
        # Baselines are read above, before the entries can run.
        ran, _took = m.wait_event(
            chain_cost + 4 * ATS_FIRE_GRACE_S, f"Kp={kp_in_words(SCHEDULED_KP)}, CRC"
        )
        # Wait for the ATS to finish before reading the counters.
        m.wait_event(2 * ATS_FIRE_GRACE_S + 15.0, "Execution Completed")
        m.ask_hk()  # its FCS NOOP lands before `counted` is read
        # FCS HK arrives on its own cadence, so read it until it shows both NOOPs or time runs out.
        hk_deadline = time.monotonic() + HK_WAIT_S
        m.watch_telemetry(5)
        counted = m.fcs_count()
        while time.monotonic() < hk_deadline and (
            before_fcs is None
            or counted is None
            or sequence_commands(before_fcs, counted, ground_noops=1) < SEQUENCE_FCS_COMMANDS
        ):
            m.watch_telemetry(1)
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
    image_bytes = len(build(noop_at, gain_at))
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
    "table management": f_tables,
    "scheduled actions": f_scheduled_actions,
}
