"""End-to-end mission test: one spacecraft, every feature, one PASS/FAIL report.

Flies ``sim/scenarios/camera_downlink.toml``. Features run in order of how much
they disturb the spacecraft: read-only first, the reboot last.

    boot identity        FSW boots, the simulation publishes, housekeeping answers
    attitude control     torque appears only after the controller is enabled, with
                         the expected gain
    command check         a numbered command is accepted; unnumbered, replayed and
                         skipped numbers are rejected
    commanded imaging    a snapshot command is counted and a frame is recorded
    store inventory      the store manifest agrees with the frame counters
    file downlink        a requested file arrives byte-identical
    scheduled actions    a stored ATS command executes on schedule
    comms recovery       the ground link is cut and restored without a restart
    scope                exactly one vehicle is on the wire
    reboot recovery      the spacecraft reboots and accepts commands again

Evidence is written to a JSON bundle even when a feature fails; re-print it with:

    uv run python -m sim.mission --grade-only

A feature with no evidence is a FAIL, not a skip.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import struct
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from codegen.eds2cosmos import build_eds  # noqa: E402
from codegen.eds_model import Leaf  # noqa: E402
from control.cli import Client, CliError  # noqa: E402
from sim import gcc_link, mission_stages  # noqa: E402
from sim.cam_probe import set_config as cam_set_config  # noqa: E402
from sim.cam_probe import snap as cam_snap  # noqa: E402
from sim.command_count import FCS_ENABLE_FC, FCS_NOOP_FC, FcsCounters  # noqa: E402
from sim.fcs_probe import FrameLog, wire_float  # noqa: E402
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd  # noqa: E402
from sim.scheduled_flight import ScHk  # noqa: E402

SEND_VCC_FC = 1  # gs_tcp.xml: request a command-counter telemetry row
CAM_SEND_HK_FC = 0  # cam_app.xml: request camera housekeeping
#: The ground CFDP engine's entity id; PDUs addressed elsewhere are dropped silently.
GROUND_ENTITY = int(os.environ.get("ORRERY_CFDP_GROUND_ENTITY", "23"))
#: CF class numbering, 0 = class 1, 1 = class 2. Class 2 (acknowledged) is the default
#: because the ground engine never closes a class-1 file over 64 segments.
DOWNLINK_CLASS = int(os.environ.get("ORRERY_CFDP_CLASS", "1"))
BUCKET = "cosmos-openc3-buckets-1"
BUCKET_DIR = "/data/config/DEFAULT/targets_modified/CFDP/tmp"
EOT_WAIT_S = 45  # CF channel timer (30 s) plus margin
BOOT_TIMEOUT_S = 150


def sh(*args: str) -> subprocess.CompletedProcess[str]:
    """Run one host command, capturing output, without raising on a nonzero exit."""
    return subprocess.run(args, capture_output=True, text=True, check=False)


class Mission:
    """Ground session, collected telemetry and results for one mission run."""

    def __init__(self, control: str, slot: int, out: Path, runtime: str = "docker") -> None:
        """Bind to one spacecraft's slot through control, its EDS model, and the evidence."""
        self.control = Client(control)
        self.slot = slot
        self.runtime = runtime
        self.out = out
        self.out.mkdir(parents=True, exist_ok=True)
        self.pkts = {p.name: p for p in build_eds(CFS, MISSION_DEFS).packets()}
        self.log = FrameLog(self.pkts)
        self.client: GroundClient | None = None
        self.results: list[dict[str, object]] = []
        self.prefix = f"mission_{int(time.time())}_"
        # Newest packet of each type a feature checks, plus every camera HK packet seen.
        self._vcc_pkt: bytes | None = None
        self._cam_pkt: bytes | None = None
        self._fcs_pkt: bytes | None = None
        self._sc_pkt: bytes | None = None
        self._cam_seen: list[bytes] = []
        self._manifest_rows: list[str] = []
        self.started = time.monotonic()

    # --- ground session, telemetry, FSW console
    # ----------------
    def session(self) -> GroundClient:
        """Open a new ground session; it resyncs the command counter on connect."""
        if self.client is not None:
            self.client.close()
        self.client = GroundClient(
            tlm_port=5050, cmd_port=5051, resync_msgid=self.pkts["GS_TCP_RESYNC"].msgid
        )
        return self.client

    @property
    def ground(self) -> GroundClient:
        """The open ground session; raises if none is open."""
        if self.client is None:
            raise AssertionError("no ground session open: main() opens it before any feature")
        return self.client

    def send(self, packet: bytes) -> None:
        """Send one command on the ground session."""
        self.ground.send_packet(packet)

    def drain(self, seconds: float, want: int = 0) -> int:
        """Collect telemetry for a while; stop early once `want` new rows landed."""
        deadline = time.monotonic() + seconds
        got = 0
        while time.monotonic() < deadline:
            pkt = self.ground.recv_packet(deadline)
            if pkt is None:
                continue
            self.log.feed(int.from_bytes(pkt[:2], "big"), pkt)
            got += 1
            if want and got >= want:
                break
        return got

    def _slot(self, method: str, rest: str = "") -> dict[str, Any]:
        return self.control.call(method, f"/api/slots/{self.slot}{rest}")

    def console_since(self, mark: str) -> str:
        """Return the flight software's log from line ``mark`` on."""
        return "\n".join(self._slot("GET", f"/log?since={int(mark)}")["lines"])

    def console(self) -> str:
        """Return the flight software's recent log output."""
        return self.console_since("0")

    def started_at(self) -> str:
        """Return the core's boot count, which a restart advances."""
        return str(self._slot("GET")["boots"])

    def wait_console_after(
        self, mark: str, patterns: list[str], timeout: float
    ) -> tuple[bool, float]:
        """Wait for every pattern to appear in the log after ``mark``; return (found, seconds)."""
        began = time.monotonic()
        while time.monotonic() - began < timeout:
            log = self.console_since(mark)
            if all(re.search(p, log) for p in patterns):
                return True, time.monotonic() - began
            time.sleep(1.0)
        return False, time.monotonic() - began

    def boot_stamp_now(self) -> str:
        """Return the number of the next log line, a mark for ``console_since``."""
        return str(self._slot("GET", "/log?since=999999999")["next"])

    def restart(self) -> None:
        """Power-cycle the spacecraft's core; its store and CDS survive."""
        self._slot("POST", "/restart")

    def hash_in_spacecraft(self, path: str) -> str:
        """Return the sha256 of a ``/cf`` file onboard, or "" if unreadable.

        Hash before requesting the file: the store is a ring and evicts old images.
        """
        try:
            return str(self._slot("GET", f"/sha256?path={urllib.parse.quote(path)}")["sha256"])
        except CliError:
            return ""

    def ask_hk(self) -> None:
        """Ask for fresh instrument and flight-software housekeeping."""
        self.send(build_cmd(self.pkts["CAM_SEND_HK"].msgid, CAM_SEND_HK_FC))
        self.send(build_cmd(self.pkts["FCS_CMD"].msgid, 0))  # FCS NOOP also sends its HK

    def ask_vcc(self) -> None:
        """Request a command-counter telemetry row from gs_tcp."""
        self.send(build_cmd(self.pkts["GS_TCP_CMD"].msgid, SEND_VCC_FC))

    def vcc_row(self) -> dict[str, int]:
        """The latest gs_tcp command counters, or {} if none was received."""
        m = self.pkts["GS_TCP_VCC_TLM"]
        if self._vcc_pkt is None:
            return {}
        pkt = self._vcc_pkt
        return {
            name: int(m.wire_get(pkt, f".{name}"))
            for name in ("Vcc", "Accepted", "RejectedTagged", "RejectedBare", "Resyncs")
        }

    def cam_hk(self) -> dict[str, int]:
        """The latest camera housekeeping counters, or {} if none was received."""
        m = self.pkts["CAM_HK_TLM"]
        if self._cam_pkt is None:
            return {}
        pkt = self._cam_pkt
        return {
            name: int(m.wire_get(pkt, f".{name}"))
            for name in ("FramesRecorded", "FramesStored", "FramesTransferred", "SnapshotCmds")
        }

    def fcs_count(self) -> int | None:
        """The fcs command counter from the latest HK packet."""
        if self._fcs_pkt is None:
            return None
        return FcsCounters(self._fcs_pkt, self.pkts["FCS_HK_TLM"]).command

    def ats_count(self) -> int | None:
        """The SC ``AtsCmdCtr`` from the latest HK packet (counts executed ATS commands).

        The HK packet may predate the latest command, so a delta of 0 is not conclusive.
        """
        if self._sc_pkt is None:
            return None
        return ScHk(self._sc_pkt, self.pkts["SC_HK_TLM"]).ats

    def fcs_value(self, field: str) -> int | float | None:
        """One scalar FCS_HK_TLM field from the latest packet, or None before any arrived."""
        if self._fcs_pkt is None:
            return None
        hk = self.pkts["FCS_HK_TLM"]
        leaf = next(i for i in hk.items if isinstance(i, Leaf) and i.name.endswith(f".{field}"))
        if leaf.cbase == "float":
            return wire_float(self._fcs_pkt, hk.byte_offset(f".{field}"))
        return int(hk.wire_get(self._fcs_pkt, f".{field}"))

    def fcs_vector(self, field: str) -> list[float]:
        """A 3-element float FCS_HK_TLM field from the latest packet, or [] before any arrived."""
        if self._fcs_pkt is None:
            return []
        hk = self.pkts["FCS_HK_TLM"]
        return [wire_float(self._fcs_pkt, hk.byte_offset(f".{field}_{i}")) for i in range(3)]

    def fcs_kp(self) -> tuple[float, float, float] | None:
        """The gain fcs reports in its HK; usable after the rate has damped out."""
        if self._fcs_pkt is None:
            return None
        hk = self.pkts["FCS_HK_TLM"]
        kx, ky, kz = (wire_float(self._fcs_pkt, hk.byte_offset(f".Kp_{i}")) for i in range(3))
        return kx, ky, kz

    def watch_telemetry(self, seconds: float) -> int:
        """Collect telemetry for a while, keeping the newest packet of each checked type."""
        want = {
            self.pkts["GS_TCP_VCC_TLM"].msgid: "_vcc_pkt",
            self.pkts["CAM_HK_TLM"].msgid: "_cam_pkt",
            self.pkts["FCS_HK_TLM"].msgid: "_fcs_pkt",
            self.pkts["SC_HK_TLM"].msgid: "_sc_pkt",
        }
        deadline = time.monotonic() + seconds
        seen = 0
        while time.monotonic() < deadline:
            pkt = self.ground.recv_packet(deadline)
            if pkt is None:
                continue
            mid = int.from_bytes(pkt[:2], "big")
            self.log.feed(mid, pkt)
            seen += 1
            attr = want.get(mid)
            if attr:
                setattr(self, attr, pkt)
            if mid == self.pkts["CAM_HK_TLM"].msgid:
                self._cam_seen.append(pkt)
        return seen

    def wait_event(self, seconds: float, needle: str) -> tuple[bool, float]:
        """Collect telemetry until an event message after this call contains `needle`."""
        mark = len(self.log.evs_events)
        began = time.monotonic()
        deadline = began + seconds
        while time.monotonic() < deadline:
            pkt = self.ground.recv_packet(deadline)
            if pkt is None:
                continue
            self.log.feed(int.from_bytes(pkt[:2], "big"), pkt)
            if any(needle in text for _n, _e, text in self.log.evs_events[mark:]):
                return True, time.monotonic() - began
        return False, time.monotonic() - began

    # --- ground station file storage
    # ------------------------------------
    def bucket(self, *args: str) -> str:
        """Run a command in the ground station's file storage container."""
        return sh(self.runtime, "exec", BUCKET, *args).stdout

    def bucket_bytes(self, name: str) -> bytes:
        """The bytes of a downlinked file in the ground station's file storage."""
        proc = subprocess.run(
            [self.runtime, "exec", BUCKET, "cat", f"{BUCKET_DIR}/{name}"],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            raise ValueError(f"no {name} on the ground: {proc.stderr.decode().strip()}")
        return proc.stdout

    def request(self, src: str, dst: str) -> dict[str, object]:
        """Request a file downlink; return the FSW end-of-transfer status and the ground's.

        The FSW status only means the bytes were sent, so the ground engine's status is
        included.
        """
        # FcsCfdpDown_Payload_t: entity, class, 3 pad bytes, two 64-byte paths. The FSW
        # ignores a command of any other length.
        payload = (
            struct.pack("<IB3x", GROUND_ENTITY, DOWNLINK_CLASS)
            + src.encode().ljust(64, b"\0")
            + dst.encode().ljust(64, b"\0")
        )
        self.send(build_cmd(self.pkts["FCS_CFDP_DOWN"].msgid, 0, payload))
        eot = self.pkts["CF_EOT_TLM"].msgid
        deadline = time.monotonic() + EOT_WAIT_S
        while time.monotonic() < deadline:
            pkt = self.ground.recv_packet(deadline)
            if pkt is None:
                continue
            mid = int.from_bytes(pkt[:2], "big")
            self.log.feed(mid, pkt)
            if mid == eot and len(pkt) > 52 and dst.encode() in pkt:
                w = [int.from_bytes(pkt[16 + 4 * i : 20 + 4 * i], "little") for i in range(9)]
                return {
                    "state": w[3],
                    "txn_stat": w[4],
                    "fsize": w[7],
                    **self.ground_result(dst),
                }
        return {"error": "no end-of-transfer result", **self.ground_result(dst)}

    def ground_result(self, dst: str, tries: int = 5, wait_s: float = 1.5) -> dict[str, object]:
        """Return the ground CFDP engine's status for one destination file.

        FINISHED: written. ACTIVE: all bytes arrived but no close. No row: refused (wrong
        entity, or a transaction id reused after an FSW restart).
        """
        try:
            from sim.cf_put import _cfdp_get
            from sim.cosmos_api import login
        except ImportError as exc:
            return {"ground": f"station api unavailable ({exc})"}
        try:
            token = login()
        except Exception as exc:
            return {"ground": f"engine not asked ({exc})"}
        found: dict[str, object] | None = None
        for _ in range(tries):
            try:
                rows = _cfdp_get(token, "/cfdp/transactions")
            except Exception as exc:
                return {"ground": f"engine not asked ({exc})"}
            if not isinstance(rows, list):
                return {"ground": f"engine answered {rows!r}"}
            matches = [
                r for r in rows if isinstance(r, dict) and r.get("destination_file_name") == dst
            ]
            if matches:
                found = matches[-1]
                break
            time.sleep(wait_s)
        if found is None:
            return {"ground": f"the engine has no row for {dst}"}
        state, code = found.get("state"), found.get("condition_code")
        # Byte count only when the transfer did not finish cleanly.
        detail = "" if (state, code) == ("FINISHED", "NO_ERROR") else f" {found.get('progress')} B"
        return {
            "ground": f"engine {found.get('id')} {state}{detail} {code}",
            "ground_state": state,
        }

    def ensure_link(self) -> None:
        """Connect the ground CFDP interface if needed and print its state."""
        try:
            from sim.cosmos_api import login, rpc
        except ImportError as exc:
            print(f"  link: cannot reach the station api ({exc}); file features will fail")
            return
        tok = login()
        rows = cast("list[list]", rpc(tok, "get_all_interface_info"))
        state = next((r[1] for r in rows if r[0] == "CFDP_INT"), "ABSENT")
        if state != "CONNECTED":
            rpc(tok, "connect_interface", "CFDP_INT")
            state = "CONNECTED (asked)"
        print(f"  transfer interface CFDP_INT: {state}")

    # --- reporting
    # ---------------------------------------------------------------
    def record(self, feature: str, ok: bool, evidence: str, why: str = "") -> None:
        """Record and print one feature result with its evidence."""
        self.results.append(
            {
                "feature": feature,
                "result": "PASS" if ok else "FAIL",
                "evidence": evidence,
                "why": why,
            }
        )
        print(f"  {'PASS' if ok else 'FAIL'}  {feature:<20} {evidence[:96]}", flush=True)

    def report(self) -> int:
        """Print the report, write the evidence bundle and history, return the exit code."""
        failed = [r for r in self.results if r["result"] == "FAIL"]
        wall = time.monotonic() - self.started
        print("\n" + "=" * 78)
        n_ok, n_all = len(self.results) - len(failed), len(self.results)
        print(
            f"MISSION REPORT   {n_ok}/{n_all} features passed   "
            f"wall {int(wall // 60)}m{int(wall % 60):02d}s"
        )
        print("=" * 78)
        for r in self.results:
            mark = "ok  " if r["result"] == "PASS" else "FAIL"
            print(f"  {mark} {r['feature']:<20} {r['evidence']}")
            if r["why"]:
                print(f"       └─ {r['why']}")
        bundle = self.out / "bundle.json"
        bundle.write_text(
            json.dumps({"wall_s": round(wall, 1), "results": self.results}, indent=2),
            encoding="utf-8",
        )
        # bundle.json holds only the latest run; history.jsonl keeps one line per run.
        history = self.out / "history.jsonl"
        summary = {
            "utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "wall_s": round(wall, 1),
            "passed": n_ok,
            "of": n_all,
            "subset": n_all < len(FEATURES),
            "failed": [r["feature"] for r in failed],
        }
        with history.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(summary) + "\n")
        print(f"\n  evidence bundle: {bundle}")
        return 1 if failed else 0


# --- features, in run order
# --------------------------------------------
def f_boot_identity(m: Mission) -> None:
    """Check that FSW booted, the simulation publishes, and housekeeping answers."""
    markers = [
        r"gs_tcp downlink :5050 uplink :5051",
        r"FCS App Initialized",
        r"CAM App Initialized",
    ]
    log = m.console()
    seen = [p for p in markers if re.search(p, log)]
    m.watch_telemetry(6)
    frames = m.log.sensor_count
    m.ask_hk()
    m.watch_telemetry(6)
    hk = m.cam_hk()
    ok = len(seen) == 3 and frames >= 3 and bool(hk)
    m.record(
        "boot identity",
        ok,
        f"boot markers {len(seen)}/3, {frames} sensor frames, "
        f"camera hk read: recorded={hk.get('FramesRecorded')} stored={hk.get('FramesStored')}",
        "" if ok else "the spacecraft never booted clean, or the world never published",
    )


def f_command_check(m: Mission) -> None:
    """Check the next command number is accepted; unnumbered, replayed, skipped ones are refused."""
    m.session()
    m.ask_vcc()
    m.watch_telemetry(4)
    base = m.vcc_row()
    if not base:
        m.record(
            "command check",
            False,
            "the spacecraft never answered with its count log",
            "without a baseline row nothing here can be graded",
        )
        return
    # One accepted command, so the rejections below are not a blanket refusal.
    m.send(build_cmd(m.pkts["FCS_CMD"].msgid, FCS_ENABLE_FC))
    m.watch_telemetry(4)
    m.ask_vcc()
    m.watch_telemetry(4)
    enabled = m.vcc_row()

    # Rejections: no number, a replayed number, a skipped number.
    m.ground.send_unstamped(build_cmd(m.pkts["FCS_CMD"].msgid, FCS_NOOP_FC))
    m.watch_telemetry(4)
    m.ask_vcc()
    m.watch_telemetry(4)
    after_bare = m.vcc_row()

    frame = build_cmd(m.pkts["FCS_CMD"].msgid, FCS_NOOP_FC)
    stamped_at = m.ground.gcc
    m.ground.send_packet(frame)
    m.watch_telemetry(3)
    m.ground.send_replay(frame, stamped_at)  # same bytes, same number
    m.watch_telemetry(4)
    m.ask_vcc()
    m.watch_telemetry(4)
    after_replay = m.vcc_row()

    gap_target = m.ground.gcc + 2  # skip one number
    m.ground.cmd.sendall(gcc_link.stamp(gap_target) + frame)
    m.ground.gcc = gap_target
    m.watch_telemetry(4)
    m.ask_vcc()
    m.watch_telemetry(4)
    after_gap = m.vcc_row()

    m.ground.resync(m.pkts["GS_TCP_RESYNC"].msgid)
    m.watch_telemetry(4)
    m.ask_vcc()
    m.watch_telemetry(4)
    after_resync = m.vcc_row()
    obeyed = after_resync["Accepted"] > base["Accepted"]

    bare_ok = after_bare["RejectedBare"] >= base["RejectedBare"] + 1
    tag_ok = after_gap["RejectedTagged"] >= after_replay["RejectedTagged"] + 1
    replay_ok = after_replay["RejectedTagged"] >= after_bare["RejectedTagged"] + 1
    resync_ok = after_resync["Resyncs"] >= base["Resyncs"] + 1
    ok = bare_ok and replay_ok and tag_ok and resync_ok and obeyed
    # A check that rejected everything would otherwise pass.
    ok = ok and enabled["Accepted"] > base["Accepted"]
    m.record(
        "command check",
        ok,
        f"accepted {base['Accepted']}->{after_resync['Accepted']}, bare refused "
        f"{base['RejectedBare']}->{after_bare['RejectedBare']}, tagged refused "
        f"{after_bare['RejectedTagged']}->{after_gap['RejectedTagged']}, resyncs "
        f"{base['Resyncs']}->{after_resync['Resyncs']}, obeyed-after-resync={obeyed}",
        "" if ok else f"bare={bare_ok} replay={replay_ok} gap={tag_ok} resync={resync_ok}",
    )


def f_commanded_imaging(m: Mission) -> None:
    """Check that snapshot commands are counted and frames are recorded."""
    m.ask_hk()
    m.watch_telemetry(5)
    before = m.cam_hk()
    # Configure the camera first (shutter 0|1, positive rate): FSW refuses snapshots
    # until a valid config has been accepted.
    m.send(cam_set_config(m.pkts["CAM_SET_CONFIG"], seq=1, shutter=1, camera_id=1, rate_s=2.0))
    m.watch_telemetry(3)
    for i in (2, 3):
        m.send(cam_snap(m.pkts["CAM_CMD"], seq=i))
        m.watch_telemetry(3)
    m.ask_hk()
    m.watch_telemetry(6)
    after = m.cam_hk()
    snaps = after["SnapshotCmds"] - before["SnapshotCmds"]
    grew = after["FramesRecorded"] > before["FramesRecorded"]
    ok = snaps >= 2 and grew
    m.record(
        "commanded imaging",
        ok,
        f"capture triggers counted {before['SnapshotCmds']}->{after['SnapshotCmds']}, frames "
        f"recorded {before['FramesRecorded']}->{after['FramesRecorded']}",
        "" if ok else "the pulse was not counted, or no frame followed it",
    )


def f_store_inventory(m: Mission) -> None:
    """Check that the store manifest's file count lies within the FramesStored counters."""
    m.ask_hk()
    m.watch_telemetry(4)
    low = m.cam_hk().get("FramesStored", 0)
    dst = f"{m.prefix}manifest.txt"
    eot = m.request("/cf/manifest.txt", dst)
    landed = m.bucket("cat", f"{BUCKET_DIR}/{dst}")
    rows = [ln for ln in landed.splitlines()[1:] if ln.strip()]
    m.ask_hk()
    m.watch_telemetry(4)
    high = m.cam_hk().get("FramesStored", 0)
    ok = (
        "error" not in eot
        and eot.get("txn_stat") == 0
        and len(rows) >= 1
        and low <= len(rows) <= high + 1
    )
    m.record(
        "store inventory",
        ok,
        f"manifest lists {len(rows)} file(s) against counters {low}..{high}, "
        f"txn_stat={eot.get('txn_stat')}",
        "" if ok else f"manifest vs counters disagrees: {eot}",
    )
    m._manifest_rows = rows


def f_file_downlink(m: Mission) -> None:
    """Check that a requested file arrives byte-identical and the FSW reports success."""
    rows = m._manifest_rows
    if not rows:
        # Rows come from f_store_inventory, which may not have run under --only.
        m.record(
            "file downlink", False, "no manifest rows to pick from", "store inventory fills them"
        )
        return
    # Newest file: the store is a ring and may evict the oldest before the request.
    src = rows[-1].split(",")[0].strip()
    source_hash = m.hash_in_spacecraft(src)
    dst = f"{m.prefix}{Path(src).name}"
    eot = m.request(src, dst)
    if "error" in eot:
        m.record("file downlink", False, str(eot), "the spacecraft never gave a transfer result")
        return
    landed = m.bucket("sha256sum", f"{BUCKET_DIR}/{dst}").split()
    ok = bool(landed) and bool(source_hash) and eot["txn_stat"] == 0 and landed[0] == source_hash
    ground = str(eot.get("ground", "engine not asked"))
    m.record(
        "file downlink",
        ok,
        f"{Path(src).name}: {eot['fsize']} B sha {'identical' if ok else 'DIFFERENT'}, "
        f"{ground}, spacecraft txn_stat={eot['txn_stat']}",
        ""
        if ok
        else f"spacecraft state={eot.get('state')}/{eot.get('txn_stat')}, "
        f"spacecraft {source_hash[:12] or 'unreadable'} / ground {(landed or ['none'])[0][:12]}",
    )


def f_comms_recovery(m: Mission) -> None:
    """Disconnect and reconnect the ground CFDP link, then check a file request succeeds."""
    try:
        from sim.cosmos_api import login, rpc
    except ImportError as exc:  # pragma: no cover
        m.record("comms recovery", False, f"cannot reach the station api: {exc}", "")
        return
    tok = login()
    rpc(tok, "disconnect_interface", "CFDP_INT")
    time.sleep(5)
    m.request("/cf/manifest.txt", f"{m.prefix}cut.txt")  # expected not to land
    rpc(tok, "connect_interface", "CFDP_INT")
    back = False
    for _ in range(30):
        rows = cast("list[list]", rpc(tok, "get_all_interface_info"))
        if any(r[0] == "CFDP_INT" and r[1] == "CONNECTED" for r in rows):
            back = True
            break
        time.sleep(2)
    eot = (
        m.request("/cf/manifest.txt", f"{m.prefix}after.txt")
        if back
        else {"error": "link never returned"}
    )
    ok = back and "error" not in eot and eot.get("txn_stat") == 0
    m.record(
        "comms recovery",
        ok,
        f"link re-dialled={back}, next request txn_stat={eot.get('txn_stat')}, "
        f"spacecraft restarted={'no' if 'shutdown' not in m.console()[-2000:].lower() else 'yes'}",
        "" if ok else f"recovery result: {eot}",
    )


def f_scope(m: Mission) -> None:
    """Check that exactly one vehicle is declared and named in the FSW console."""
    declared = re.findall(
        r'name\s*=\s*"(chief|deputy)"',
        (REPO / "sim/scenarios/camera_downlink.toml").read_text(encoding="utf-8"),
    )
    # CameraId 0 is the unconfigured default, not a camera.
    cams = {
        n for n in (int(m.pkts["CAM_HK_TLM"].wire_get(p, ".CameraId")) for p in m._cam_seen) if n
    }
    hk = m.cam_hk()
    log = m.console()
    named = set(re.findall(r"vehicle[= ](chief|deputy)", log))
    one_only = declared == ["chief"] and named in (set(), {"chief"})
    ok = one_only and bool(hk)
    m.record(
        "scope",
        ok,
        f"sim declares {declared}, console names {sorted(named) or 'chief by table'}, "
        f"camera ids seen on the wire={sorted(cams) or 'none'}",
        "" if ok else f"a second vehicle appeared: {named}",
    )


def f_reboot_recovery(m: Mission) -> None:
    """Restart the spacecraft's core and check it accepts commands again."""
    boot = m.started_at()
    floor = m.boot_stamp_now()
    m.restart()
    up, took = m.wait_console_after(
        floor, [r"gs_tcp downlink", r"CAM App Initialized"], BOOT_TIMEOUT_S
    )
    if up and m.started_at() == boot:
        up = False  # the core did not actually restart
    if not up:
        m.record(
            "reboot recovery", False, f"spacecraft never came back within {BOOT_TIMEOUT_S}s", ""
        )
        return
    time.sleep(5)
    m.session()
    m.send(build_cmd(m.pkts["FCS_CMD"].msgid, FCS_ENABLE_FC))
    m.watch_telemetry(6)
    m.ask_vcc()
    m.ask_hk()
    m.watch_telemetry(8)
    row = m.vcc_row()
    hk = m.cam_hk()
    ok = bool(row) and row.get("Accepted", 0) >= 1 and bool(hk)
    m.record(
        "reboot recovery",
        ok,
        f"back in {int(took)}s on a NEW boot stamp, accepted={row.get('Accepted')}, "
        f"camera hk={bool(hk)}",
        "" if ok else "the spacecraft came back but would not obey, or went silent",
    )


FEATURES = [
    ("boot identity", f_boot_identity),
    # Before "command check", which enables the controller: this check expects no torque yet.
    ("attitude control", mission_stages.f_attitude),
    # Before "command check": the trip drill needs the loop attitude control enabled.
    ("table management", mission_stages.f_tables),
    ("command check", f_command_check),
    ("commanded imaging", f_commanded_imaging),
    ("store inventory", f_store_inventory),
    ("file downlink", f_file_downlink),
    ("scheduled actions", mission_stages.f_scheduled_actions),
    ("comms recovery", f_comms_recovery),
    ("scope", f_scope),
    ("reboot recovery", f_reboot_recovery),
]


def main(argv: list[str] | None = None) -> int:
    """Run the mission, or re-print the last run's report."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--control",
        default=os.environ.get("ORRERY_CONTROL_URL", "http://localhost:8400"),
        help="the control service, through which the spacecraft's log and files are read",
    )
    ap.add_argument("--slot", type=int, default=0, help="the spacecraft's flight slot")
    ap.add_argument("--runtime", default="docker", help="runs the ground station's commands")
    ap.add_argument("--out", default=str(REPO / "state" / "mission"))
    ap.add_argument("--only", default="", help="comma list of feature names to run (debugging)")
    ap.add_argument(
        "--grade-only", action="store_true", help="print the last run's report, fly nothing"
    )
    args = ap.parse_args(argv)

    out = Path(args.out)
    if args.grade_only:
        bundle = out / "bundle.json"
        if not bundle.exists():
            print(f"no evidence bundle at {bundle}: fly the mission first")
            return 2
        data = json.loads(bundle.read_text(encoding="utf-8"))
        print(f"MISSION REPORT (re-read of {bundle})   wall {data['wall_s']:.0f}s")
        bad = 0
        for r in data["results"]:
            mark = "ok  " if r["result"] == "PASS" else "FAIL"
            bad += r["result"] == "FAIL"
            print(f"  {mark} {r['feature']:<20} {r['evidence']}")
            if r["why"]:
                print(f"       └─ {r['why']}")
        return 1 if bad else 0

    wanted = [f.strip() for f in args.only.split(",") if f.strip()]
    unmet = [w for w in wanted if not any(w in name for name, _fn in FEATURES)]
    if unmet:
        print(
            f"sim.mission: --only names nothing to run: {', '.join(unmet)}\n"
            f"  features: {', '.join(name for name, _fn in FEATURES)}"
        )
        return 2
    m = Mission(args.control, args.slot, out, args.runtime)
    up, took = m.wait_console_after(
        "0", [r"gs_tcp downlink", r"FCS App Initialized", r"CAM App Initialized"], BOOT_TIMEOUT_S
    )
    if not up:
        print(f"sim.mission: the spacecraft did not finish booting within {BOOT_TIMEOUT_S}s")
        return 1
    print(f"spacecraft up ({took:.0f}s)")
    m.session()
    m.ensure_link()
    print(f"\n=== ONE MISSION: one satellite, {len(FEATURES)} features, one report ===")
    for name, fn in FEATURES:
        if wanted and not any(w in name for w in wanted):
            continue
        print(f"\n--- {name}")
        try:
            fn(m)
        except Exception as exc:  # record the crash and keep running other features
            m.record(
                name,
                False,
                f"crashed: {type(exc).__name__}: {exc}",
                "graded as FAIL, never skipped",
            )
    if m.client is not None:
        m.ground.close()
    m.bucket("sh", "-c", f"rm -f {BUCKET_DIR}/{m.prefix}*")
    return m.report()


if __name__ == "__main__":
    sys.exit(main())
