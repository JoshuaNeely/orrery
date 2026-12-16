"""Scheduled-execution acceptance: ATS commands fire on the simulation's frame clock.

Composes an ATS image (sim/ats_compose), uploads it to /cf over CFDP (sim/cf_put),
loads it with CFE_TBL LOAD/VALIDATE/ACTIVATE and starts it with SC START_ATS. Checks:
a malformed image is refused at VALIDATE, a past entry is skipped, no torque precedes
the ENABLE frame, the ENABLE-to-SET_GAIN effect spacing equals the schedule spacing,
and FCS refuses an unknown function code at fire time. ATS tags are absolute sim seconds.
"""

from __future__ import annotations

import argparse
import math
import struct
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from codegen.eds2cosmos import build_eds
from codegen.eds_model import Packet
from sim import cf_put
from sim.ats_compose import ATS_BUFF_BYTES, AtsSequence
from sim.fcs_probe import FrameLog
from sim.fleet import ports
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd

T_NOOP = 1  # already past when the ATS starts, so SC skips it
T_ENABLE = 60  # sim second the scheduled FCS ENABLE is due at
T_GAIN = 95  # sim second the scheduled FCS SET_GAIN is due at
T_BOGUS = 120  # well-formed command that FCS refuses at fire time
BOGUS_FC = 200  # no such FCS function code exists
NEW_KP = (25.0, 25.0, 25.0)
DEFAULT_KP = (60.0, 50.0, 45.0)  # FCS_DEFAULT_KP in fcs_app.c

ATS_NAME = "SC.ATS_TBL1"
ATS_ENTRIES = 4  # past NOOP, ENABLE, SET_GAIN, unknown FC
ATS_FIRES = ATS_ENTRIES - 1  # the past entry is skipped, never sent
# SC_ATS_SKIPPED_ROWS_INF_EID from orrery's sc_events.h patch (tests/test_sc_skip_event.py).
EID_SC_ATS_SKIPPED = 140
GAP = 1.0  # s between commands, so the bus is not flooded
STEP_WAIT = 25.0  # s for a table step's event; the table service runs every 4.8 s
START_WAIT = 15.0  # s for SC's response to START_ATS
GOOD_FILE = "sc_ats_fly.tbl"
BAD_FILE = "sc_ats_broken.tbl"


def bad_ats_image() -> bytes:
    """A valid CFE table file whose single ATS entry has out-of-range command number 7000.

    SC_VerifyAtsEntry accepts only 1..SC_MAX_ATS_CMDS (1000), so SC fails it at VALIDATE.
    """
    entry = struct.pack("<IHH", 10, 7000, 0) + build_cmd(0x18C8, 0)  # orrery v2 entry layout
    body = entry + b"\x00" * (ATS_BUFF_BYTES - len(entry))
    head = struct.pack(">8I", 0x63464531, 8, 64, 66, 1, 0, 0, 0)
    head += b"bench malformed ATS".ljust(32, b"\x00")
    tbl = struct.pack(">3I", 0, 0, ATS_BUFF_BYTES) + ATS_NAME.encode().ljust(40, b"\x00")
    return head + tbl + body


def tbl_load(tbl_cmd: Packet, filename: str) -> bytes:
    """CFE_TBL LOAD: LoadFilename[64], the path as the flight OSAL sees it."""
    return build_cmd(tbl_cmd.msgid, 2, filename.encode().ljust(64, b"\x00"))


def tbl_validate(tbl_cmd: Packet, name: str) -> bytes:
    """CFE_TBL VALIDATE: BufferSelect u16 (0 = the inactive buffer just loaded) + name[40]."""
    return build_cmd(tbl_cmd.msgid, 4, struct.pack("<H", 0) + name.encode().ljust(40, b"\x00"))


def tbl_activate(tbl_cmd: Packet, name: str) -> bytes:
    """CFE_TBL ACTIVATE: TableName[40], the fully qualified SC.ATS_TBL1."""
    return build_cmd(tbl_cmd.msgid, 5, name.encode().ljust(40, b"\x00"))


def tbl_abort(tbl_cmd: Packet, name: str) -> bytes:
    """CFE_TBL ABORT: withdraw a pending load (TableName[40]).

    A load that fails validation stays pending and blocks the next LOAD until aborted.
    """
    return build_cmd(tbl_cmd.msgid, 9, name.encode().ljust(40, b"\x00"))


def sc_start_ats(sc_cmd: Packet, ats_num: int = 1) -> bytes:
    """SC START_ATS for one ATS (1 = A, 2 = B): AtsNum u16 LE plus u16 pad."""
    return build_cmd(sc_cmd.msgid, 2, struct.pack("<HH", ats_num, 0))


class FcsCounters:
    """FCS_HK_TLM command counters."""

    def __init__(self, pkt: bytes, model: Packet) -> None:
        """Read the two counters off one housekeeping packet."""
        self.command = model.wire_get(pkt, ".CommandCounter")
        self.error = model.wire_get(pkt, ".CommandErrorCounter")


class ScHk:
    """SC_HK_TLM ground-command and ATS-command counters."""

    def __init__(self, pkt: bytes, model: Packet) -> None:
        """Read the counters off one housekeeping packet.

        AtsCmdCtr counts stored entries SC sent; skipped entries are not counted.
        """
        self.cmd = model.wire_get(pkt, ".CmdCtr")
        self.err = model.wire_get(pkt, ".CmdErrCtr")
        self.ats = model.wire_get(pkt, ".AtsCmdCtr")
        self.ats_err = model.wire_get(pkt, ".AtsCmdErrCtr")

    def __str__(self) -> str:
        """One-line summary for the report."""
        return (
            f"sc hk: CmdCtr={self.cmd} CmdErrCtr={self.err} "
            f"AtsCmdCtr={self.ats} AtsCmdErrCtr={self.ats_err}"
        )


@dataclass
class Sequence:
    """Progress through the table-upload sequence.

    ``due_at`` is the earliest time the next command may be sent (SB drops bursts);
    ``mark`` is the event index after the last command, so older events never match.
    """

    stage: str = "idle"  # see SEQUENCE below; ends at "live" or "stuck"
    due_at: float = math.inf
    deadline: float = math.inf
    wait: float = math.inf  # s allowed for the current stage's event
    mark: int = 0
    starts: int = 0  # START_ATS commands sent, including refused ones
    refusals: int = 0  # STARTs refused because the table was not yet active
    reloads: int = 0  # LOADs refused because a pending load had not cleared
    started_at: int = -1  # sim frame of the "Execution Started" event


@dataclass(frozen=True)
class Step:
    """One table-upload step: its command, the events that complete it, and the next step.

    START_ATS must wait for ACTIVATE's "Successfully Updated", or SC rejects it as not loaded.
    """

    name: str
    command: str  # command sent on entering this step
    words: tuple[str, ...]  # any of these event texts completes the step
    after: str  # the next step
    refusal: str  # failure text if no completing event arrives
    stuck_word: str = ""  # event text that means "abort and retry the load"


SEQUENCE: dict[str, Step] = {
    r.name: r
    for r in (
        Step(
            "load-bad",
            "load-bad",
            ("Successful load into working buffer",),
            "result",
            "the table service said nothing about an image whose arrival CFDP already proved",
            "already in progress",
        ),
        Step(
            "result",
            "validate",
            ("Verify ATS Table error",),
            "abort",
            "the spacecraft's validator accepted a malformed ATS: the refusal rule has no teeth",
        ),
        Step(
            "abort",
            "abort",
            ("Table Load Aborted for", "No load started"),
            "load-good",
            "the refused load could not be withdrawn, so no honest image can land",
        ),
        Step(
            "load-good",
            "load-good",
            ("Successful load into working buffer",),
            "verified",
            "the honest image never landed in a working buffer",
            "in progress",
        ),
        Step(
            "verified",
            "validate",
            ("Verify ATS Table: command count",),
            "updated",
            "sc refused the honest image: the composer wrote bytes sc will not run",
        ),
        Step(
            "updated",
            "activate",
            ("Successfully Updated",),
            "start",
            "the validated image never became sc's active ATS",
        ),
    )
}


def said(log: FrameLog, needle: str, mark: int, app: str | None = None) -> str | None:
    """Newest EVS text since ``mark`` containing ``needle``, from any app unless ``app`` is set."""
    for name, _eid, text in reversed(log.evs_events[mark:]):
        if needle in text and (app is None or name == app):
            return text
    return None


def go(log: FrameLog, lad: Sequence, stage: str, now: float, gap: float, wait: float) -> None:
    """Move to ``stage``: send nothing before now+gap and expect its event by +wait."""
    lad.stage = stage
    lad.due_at = now + gap
    lad.deadline = now + gap + wait
    lad.wait = wait
    lad.mark = len(log.evs_events)


def event_digest(log: FrameLog, limit: int = 24) -> list[str]:
    """One line per (app, event id) with a repeat count and the newest full text."""
    counts: dict[tuple[str, int], int] = {}
    newest: dict[tuple[str, int], str] = {}
    order: list[tuple[str, int]] = []
    for app, eid, text in log.evs_events:
        key = (app, eid)
        if key not in counts:
            order.append(key)
        counts[key] = counts.get(key, 0) + 1
        newest[key] = text
    return [f"{app}/{eid}x{counts[(app, eid)]}: {newest[(app, eid)]}" for app, eid in order[:limit]]


def main(argv: list[str] | None = None) -> int:
    """Run the ATS scheduled-execution acceptance; returns process exit code."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to address")
    ap.add_argument(
        "--duration",
        type=float,
        default=185.0,
        help="wall seconds to observe (the paced sim runs ~SIM_DURATION sim-s)",
    )
    args = ap.parse_args(argv)
    block = ports(args.instance)

    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    tbl_cmd = pkts["CFE_TBL_CMD"]
    fcs_cmd = pkts["FCS_CMD"]
    sc_cmd = pkts["SC_CMD"]
    sc_hk = pkts["SC_HK_TLM"]
    fcs_hk = pkts["FCS_HK_TLM"]

    client = GroundClient(tlm_port=block.downlink, cmd_port=block.uplink)
    log = FrameLog(pkts)
    fcs_ctr: FcsCounters | None = None
    sc_base: ScHk | None = None
    sc_last: ScHk | None = None

    def send(data: bytes) -> None:
        """Inject one command on the uplink."""
        client.send_packet(data)

    steps = {
        "load-bad": tbl_load(tbl_cmd, f"/cf/{BAD_FILE}"),
        "validate": tbl_validate(tbl_cmd, ATS_NAME),
        "abort": tbl_abort(tbl_cmd, ATS_NAME),
        "load-good": tbl_load(tbl_cmd, f"/cf/{GOOD_FILE}"),
        "activate": tbl_activate(tbl_cmd, ATS_NAME),
        "start": sc_start_ats(sc_cmd),
    }

    def climb(stage: str) -> None:
        """Send the command for ``stage`` and wait for its event."""
        if stage == "start":
            # START is not a table step; its retries are handled in the "running" branch.
            lad.starts += 1
            send(steps["start"])
            go(log, lad, "running", time.monotonic(), GAP, START_WAIT)
            return
        step = SEQUENCE[stage]
        send(steps[step.command])
        go(log, lad, stage, time.monotonic(), GAP, STEP_WAIT)

    print(
        f"connected; CFE_TBL_CMD=0x{tbl_cmd.msgid:04X} FCS_CMD=0x{fcs_cmd.msgid:04X} "
        f"SC_CMD=0x{sc_cmd.msgid:04X} SC_HK_TLM=0x{sc_hk.msgid:04X}"
    )

    ok = False
    reason = "deadline expired"
    lad = Sequence()
    bad_refused = False
    deadline = time.monotonic() + args.duration

    try:
        while time.monotonic() < deadline:
            pkt = client.recv_packet(min(deadline, time.monotonic() + 0.5))
            if pkt is None:
                continue
            msgid = int.from_bytes(pkt[:2], "big")
            log.feed(msgid, pkt)
            if msgid == fcs_hk.msgid:
                fcs_ctr = FcsCounters(pkt, fcs_hk)
            elif msgid == sc_hk.msgid:
                sc_last = ScHk(pkt, sc_hk)
                if sc_base is None:
                    sc_base = sc_last

            now = time.monotonic()
            if lad.stage == "idle" and log.sensor_count >= 3:
                # Upload both images over CFDP, then load the malformed one first.
                seq = AtsSequence()
                seq.add_command(T_NOOP, "FCS_CMD.NoopCmd")  # past at START: skipped
                seq.add_command(T_ENABLE, "FCS_CMD.EnableCmd")
                gains = {"Kp_0": NEW_KP[0], "Kp_1": NEW_KP[1], "Kp_2": NEW_KP[2]}
                seq.add_command(T_GAIN, "FCS_SET_GAIN", gains)
                seq.add(T_BOGUS, build_cmd(fcs_cmd.msgid, BOGUS_FC))  # raw: unknown function code

                images = (
                    (BAD_FILE, bad_ats_image()),
                    (GOOD_FILE, seq.image(description="orrery scheduled flight ATS")),
                )
                try:
                    token = cf_put.login()
                    with tempfile.TemporaryDirectory(prefix="ats_uplink_") as ground:
                        for name, data in images:
                            src = Path(ground) / name
                            src.write_bytes(data)
                            result = cf_put.put(src, f"/cf/{name}", token=token)
                            print(
                                f"{name}: CFDP txn {result.get('transaction_id')} landed "
                                f"{len(data)} bytes ({result.get('condition_code')}/"
                                f"{result.get('file_status')}/{result.get('delivery_code')})"
                            )
                except (cf_put.CfPutError, cf_put.SpacecraftRefused) as held:
                    reason = f"the airgap held: {held}"
                    break
                print(
                    f"ATS uplinked into /cf at sim t~{log.max_frame}: "
                    f"T={T_NOOP} (past -> skip), {T_ENABLE}, {T_GAIN}, {T_BOGUS} (bogus FC); "
                    "malformed table offered first"
                )
                climb("load-bad")

            elif lad.stage in SEQUENCE and now >= lad.due_at:
                step = SEQUENCE[lad.stage]
                words = next((w for w in step.words if said(log, w, lad.mark) is not None), None)
                stuck = said(log, step.stuck_word, lad.mark, app=None) if step.stuck_word else None
                if words:
                    print(f"{lad.stage}: {said(log, words, lad.mark)!r}")
                    if lad.stage == "result":
                        bad_refused = True
                    climb(step.after)
                elif stuck and lad.reloads < 3:
                    lad.reloads += 1
                    print(
                        f"{lad.stage}: {stuck!r} - withdrawing and offering again ({lad.reloads}/3)"
                    )
                    climb("abort")
                elif stuck:
                    print(
                        f"{lad.stage}: refused three times over ({stuck!r}) - the table service "
                        "will not take this image, and climbing on would only hide that"
                    )
                    lad.stage = "stuck"
                elif now >= lad.deadline:
                    print(
                        f"{lad.stage}: the spacecraft never said {' or '.join(step.words)!r} "
                        f"within {lad.wait:.0f} s - {step.refusal}"
                    )
                    lad.stage = "stuck"

            elif lad.stage == "running" and now >= lad.due_at:
                words = said(log, "Execution Started", lad.mark)
                refusal = said(log, "Not Loaded", lad.mark)
                if words:
                    # No more ground commands; the ATS runs the rest.
                    lad.stage = "live"
                    lad.started_at = log.max_frame
                    print(f"{words!r} at sim t~{lad.started_at}, {lad.starts} START send(s)")
                elif refusal:
                    lad.refusals += 1
                    if lad.starts < 5:
                        print(
                            f"start refused at sim t~{log.max_frame}: {refusal!r} - the "
                            "activated image has not reached sc's memory yet, asking again"
                        )
                        climb("start")
                    else:
                        print(
                            "ATS never started after 5 asks: the activated table never "
                            "became sc's ATS"
                        )
                        lad.stage = "stuck"
                elif now >= lad.deadline:
                    print(
                        f"no answer to START_ATS within {START_WAIT:.0f} s at sim "
                        f"t~{log.max_frame}: sc said neither word, which is its own refusal"
                    )
                    lad.stage = "stuck"

            if lad.started_at >= 0 and log.max_frame >= T_BOGUS + 8 and fcs_ctr and sc_last:
                reason = _verify(log, fcs_ctr, sc_base, sc_last, bad_refused, lad)
                ok = reason is None
                break
    finally:
        client.close()

    if not ok:
        print(
            f"sequence: stage={lad.stage} starts={lad.starts} refusals={lad.refusals} "
            f"started_at={lad.started_at} frames_seen={log.max_frame}"
        )
        print(f"events (distinct, with counts): {event_digest(log)}")
        table_words = [
            f"{app}/{eid}:{text}"
            for app, eid, text in log.evs_events
            if "ATS_TBL1" in text or "Tbl" in text or "Table" in text
        ]
        print(f"table service's own words: {table_words[-8:]}")
        print(f"torque keys head: {sorted(log.torque_by_frame)[:5]}")
        if log.last_hk:
            hk = log.last_hk
            print(
                f"fcs hk: mode={hk.mode} frames={hk.sensor_frames} torques={hk.torque_issued} "
                f"kp={tuple(round(k, 1) for k in hk.kp)}"
            )
        if fcs_ctr:
            print(f"fcs counters: command={fcs_ctr.command} error={fcs_ctr.error}")
        if sc_last:
            print(sc_last)
        print(f"SCHEDULED RUN FAILED: {reason}")
        return 1
    print("SCHEDULED RUN OK")
    return 0


def _verify(
    log: FrameLog,
    fcs_ctr: FcsCounters,
    sc_base: ScHk | None,
    sc_last: ScHk,
    bad_refused: bool,
    lad: Sequence,
) -> str | None:
    """Check the run's telemetry; returns None on success, else the first failure.

    Torque onset may lag the fire by one or two frames depending on the host, but the
    spacing between two scheduled effects must equal the schedule spacing exactly.
    """
    if not bad_refused:
        return "the malformed ATS table was never refused by SC (no verify error event)"

    # SC's boot-time RTS autostart rejection can land after the first HK packet, so it
    # is counted from EVS rather than assumed into the baseline.
    base = sc_base.cmd if sc_base else 0
    if sc_last.cmd - base != 1:
        return f"SC CmdCtr delta {sc_last.cmd - base}: expected 1 (START_ATS)"
    base_err = sc_base.err if sc_base else 0
    boot_refusals = sum(
        1 for app, _eid, text in log.evs_events if app == "SC" and "Rejected: RTS Disabled" in text
    )
    if sc_last.err - base_err != lad.refusals + boot_refusals:
        return (
            f"SC CmdErrCtr delta {sc_last.err - base_err}: expected {lad.refusals + boot_refusals} "
            f"({boot_refusals} boot RTS-autostart refusals + {lad.refusals} refused STARTs of the "
            f"{lad.starts} the bench sent); an error with no monitor on EVS means the sequencer "
            "was unhappy on its own"
        )

    # Three of four entries are sent; the FC-200 entry is sent by SC and refused by FCS.
    if sc_last.ats != ATS_FIRES:
        return (
            f"SC AtsCmdCtr {sc_last.ats}: expected {ATS_FIRES} ({ATS_ENTRIES} entries, 1 skipped)"
        )
    if sc_last.ats_err:
        return f"SC AtsCmdErrCtr {sc_last.ats_err}: a stored entry failed to distribute"

    # orrery's SC patch reports skipped entries at INFORMATION level (stock SC uses DEBUG);
    # expect one such event per START.
    events = [t for a, eid, t in log.evs_events if a == "SC" and eid == EID_SC_ATS_SKIPPED]
    if len(events) != lad.starts:
        return (
            f"{len(events)} skip event(s) on EVS for {lad.starts} START send(s): the log "
            f"skipped {ATS_ENTRIES - ATS_FIRES} row(s) and the bus must carry that decision"
        )
    if events and not ("overtaken by the clock" in events[0] and "SKIPPED" in events[0]):
        return f"the skip event does not name what it skipped: {events[0]!r}"

    if any(f <= T_ENABLE for f in log.torque_by_frame):
        return "torque before the scheduled ENABLE could have acted"
    frames = sorted(log.torque_by_frame)
    if not frames:
        return "no torque ever: the scheduled ENABLE never actuated"
    onset = frames[0] - T_ENABLE
    if onset not in (1, 2):
        return (
            f"torque onset is {onset} frames after the fire: expected 1 (prompt wake) "
            "or 2 (poll-cycle host)"
        )
    missing = [f for f in range(frames[0], frames[-1] + 1) if f not in log.torque_by_frame]
    if missing:
        return f"frames without a torque answer: {missing[:5]}"

    # Exactly one gain set must fit each frame's torque; the new gains must start
    # T_GAIN - T_ENABLE frames after torque onset.
    def _fits(frame: int, kp: tuple[float, float, float]) -> bool:
        """True when that frame's torque is exactly -kp . omega for the given gains."""
        omega = log.sensor_omega.get(frame)
        if omega is None:
            return False
        return all(
            abs(tau - (-k * w)) <= 1e-9
            for tau, k, w in zip(log.torque_by_frame[frame], kp, omega, strict=True)
        )

    switch: int | None = None
    for frame in frames:
        equipment_default = _fits(frame, DEFAULT_KP)
        equipment_new = _fits(frame, NEW_KP)
        if not equipment_default and not equipment_new:
            omega = log.sensor_omega.get(frame)
            return f"frame {frame}: torque matches neither gain rule (omega={omega})"
        if equipment_default and equipment_new:
            return f"frame {frame}: torque ambiguous between gains (model drift?)"
        if equipment_new and switch is None:
            switch = frame
    if switch is None:
        return "the scheduled SET_GAIN never took effect on the torque stream"
    if switch - frames[0] != T_GAIN - T_ENABLE:
        return (
            f"effect spacing {switch - frames[0]} != schedule spacing {T_GAIN - T_ENABLE} "
            "(fires are frame-exact; effects must keep the distance)"
        )

    # FCS accepted ENABLE and SET_GAIN and refused FC 200 once.
    counters = [
        (fcs_ctr.command, 2, "FCS CommandCounter (ENABLE + SET_GAIN; the NOOP was skipped)"),
        (fcs_ctr.error, 1, "FCS CommandErrorCounter (the FC-200 refusal at the fire)"),
    ]
    for got, want, label in counters:
        if got != want:
            return f"{label}: {got} != {want}"

    skips = [t for a, _e, t in log.evs_events if a == "SC" and "skipped" in t]
    print(f"ATS skip evidence on EVS: {skips or '(debug event filtered; the counters prove it)'}")
    print(f"fcs counters: command={fcs_ctr.command} error={fcs_ctr.error}; {sc_last}")
    print(
        f"table refused before it could fly: malformed ATS -> SC verify error; torque onset "
        f"{frames[0]} (fire+{onset}), gain effect {switch} "
        f"(spacing {switch - frames[0]} == schedule spacing {T_GAIN - T_ENABLE})"
    )
    return None


if __name__ == "__main__":
    raise SystemExit(main())
