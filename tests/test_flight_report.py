"""`sim/flight_report.py`: parsing the world's closing log lines and writing the run report.

The canned log matches ``sim.forge_scenario`` output; ``build_report`` is what the control
service writes into each flight record.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sim.flight_report import (
    build_report,
    healthy_for,
    main,
    parse_closing,
    run_status_for,
    split_run_log,
    summary_line,
    write_report,
)

FLEET_LOG = """\
chief: camera0 store outlet ON (every 20th capture -> /tmp/cam_store_0_Zk9AbCdE)
deputy: camera1 store outlet ON (every capture -> /tmp/cam_store_1_ffff0000)
MSG_ERROR cannot resolve a plate
[deputy] store: capture 12 [12.000000.png] -> 2012 B
pace: declared 3x, achieved 2.91 sim-s per wall-s over 2700 s of world time
link: stale=0 foreign=0 bad=0 retransmits=4 (stale/foreign/bad must be 0 in a healthy run)
chief trajectory sha256 1111111111111111111111111111111111111111111111111111111111111111
deputy trajectory sha256 2222222222222222222222222222222222222222222222222222222222222222
FLEET RUN OK
"""


def test_the_closing_lines_become_facts() -> None:
    """parse_closing extracts link counters, digests, markers, pace and MSG_ERROR count."""
    facts = parse_closing(FLEET_LOG)
    assert facts["link"] == {"stale": 0, "foreign": 0, "bad": 0, "retransmits": 4}
    assert facts["digests"] == {"chief": "1" * 64, "deputy": "2" * 64}
    assert facts["markers"] == ["FLEET RUN OK"]
    assert facts["pace"] == {"declared": "3x", "achieved": "2.91"}
    assert facts["msg_error_lines"] == 1


def test_an_unpaced_run_reports_no_pace() -> None:
    """An unpaced run reports pace and sim time as None."""
    facts = parse_closing("link: stale=0 foreign=0 bad=0 retransmits=0\nFLEET RUN OK\n")
    assert facts["pace"] is None
    assert facts["sim_time_s"] is None
    assert facts["stores"] == []


def test_the_store_path_keeps_the_letters_mkdtemp_chose() -> None:
    """Store paths keep mixed-case mkdtemp suffixes intact."""
    stores = parse_closing(FLEET_LOG)["stores"]
    assert [s["source"] for s in stores] == [
        "/tmp/cam_store_0_Zk9AbCdE",
        "/tmp/cam_store_1_ffff0000",
    ]
    assert [s["camera"] for s in stores] == ["0", "1"]


def test_a_perpetual_stop_carries_the_sim_time_it_reached() -> None:
    """A perpetual-run stop line provides the sim time reached."""
    facts = parse_closing("perpetual: stopped on request at sim time 604 s\n")
    assert facts["sim_time_s"] == 604


def test_the_declared_duration_is_the_one_the_world_was_told(tmp_path: Path) -> None:
    """The report carries the duration and world facts control passes in."""
    sim = tmp_path / "x.toml"
    sim.write_text('[[spacecraft]]\nname = "chief"\n', encoding="utf-8")
    payload = build_report(scenario=sim, world=_END, log=FLEET_LOG, stores=[], spacecraft=[])
    assert payload["flight"]["declared_duration"] == "2700"
    assert payload["flight"]["world_id"] == "cafe1234beef"
    assert payload["flight"]["exit_code"] == 0


def test_a_stale_frame_leaves_the_log_unhealthy_though_the_world_exited_clean() -> None:
    """A clean exit with nonzero stale or foreign counters is unhealthy."""
    clean = {"stale": 0, "foreign": 0, "bad": 0, "retransmits": 4}
    assert healthy_for("ok", clean) is True
    assert healthy_for("ok", {**clean, "stale": 1}) is False
    assert healthy_for("ok", {**clean, "foreign": 2}) is False
    assert healthy_for("failed", clean) is False
    assert healthy_for("ok", None) is None


def test_the_summary_refuses_to_call_a_stale_run_clean() -> None:
    """The summary line says UNHEALTHY when the run is unhealthy."""
    payload = _payload()
    payload["flight"]["healthy"] = False
    assert "UNHEALTHY" in summary_line(payload)
    payload["flight"]["healthy"] = True
    assert "UNHEALTHY" not in summary_line(payload)


def test_a_stall_is_never_called_a_finish() -> None:
    """run_status_for maps exit code and markers to ok, stalled or failed."""
    assert run_status_for(0, ["FLEET RUN OK"]) == "ok"
    assert run_status_for(2, ["LOCKSTEP STALL"]) == "stalled"
    assert run_status_for(2, []) == "failed"
    assert run_status_for(None, []) == "failed"


def test_the_summary_says_frames_only_when_there_are_frames() -> None:
    """The summary line omits the frame count when no store was copied."""
    payload = {
        "flight": {"exit_code": 0, "run_status": "ok", "sim_time_s": None},
        "world": {
            "link": {"stale": 0, "foreign": 0, "bad": 0, "retransmits": 0},
            "digests": {"chief": "1" * 64},
        },
        "store": [],
    }
    line = summary_line(payload)
    assert "frames" not in line
    assert "run_status=ok" in line and "stale=0" in line and "digests=1" in line


def test_show_reads_a_written_report_back(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    """The CLI prints the summary of a written report."""
    side = write_report(tmp_path, _payload())
    assert main([str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "run_status=ok" in out and "stale=0" in out and str(side) in out


def test_a_failed_write_leaves_the_previous_report_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write that fails midway leaves the existing report.json untouched."""
    side = write_report(tmp_path, _payload())
    before = side.read_text(encoding="utf-8")

    def broken(self: Path, text: str, encoding: str | None = None) -> int:
        self.open("w", encoding=encoding).write(text[:10])
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_text", broken)
    with pytest.raises(OSError):
        write_report(tmp_path, {**_payload(), "run_status": "changed"})
    monkeypatch.undo()
    assert side.read_text(encoding="utf-8") == before, "a failed write truncated report.json"


def test_show_names_the_directory_when_the_report_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """The CLI on a directory with no report exits 2 and names the missing file."""
    assert main([str(tmp_path)]) == 2
    assert "no report.json" in capsys.readouterr().err


def test_a_report_records_a_lost_frame_store_rather_than_hiding_it(tmp_path: Path) -> None:
    """A store control could not fetch stays in the report with its error."""
    sim = tmp_path / "sim.toml"
    sim.write_text('[[spacecraft]]\nname = "chief"\n', encoding="utf-8")
    lost = [{"camera": "0", "source": "/tmp/cam_store_0_ABC", "error": "no such store"}]

    payload = build_report(scenario=sim, world=_END, log=FLEET_LOG, stores=lost, spacecraft=[])

    assert payload["flight"]["run_status"] == "ok"
    assert payload["flight"]["sim_sha256"] and len(payload["flight"]["sim_sha256"]) == 64
    assert payload["store"] == lost
    assert payload["world"]["digests"]["chief"] == "1" * 64
    written = json.loads(write_report(tmp_path, payload).read_text(encoding="utf-8"))
    assert written["store"][0]["error"] == "no such store"


_END = {
    "id": "cafe1234beef",
    "exit_code": 0,
    "finished_utc": "2026-12-11T17:05:12Z",
    "declared_duration": "2700",
}


def _payload() -> dict[str, Any]:
    return {
        "flight": {
            "exit_code": 0,
            "run_status": "ok",
            "sim_time_s": 2700,
            "finished_utc": "2026-12-11T17:05:12Z",
        },
        "world": {
            "link": {"stale": 0, "foreign": 0, "bad": 0, "retransmits": 0},
            "digests": {"chief": "1" * 64},
        },
        "store": [{"camera": "0", "files": 135, "bytes": 424_000}],
    }


def test_the_summary_shows_the_grade_apart_from_the_run_status() -> None:
    """A graded report's summary names the grade separately from the run status."""
    payload = _payload()
    assert "grade" not in summary_line(payload)
    payload["grade"] = {"met": 2, "total": 3, "score": 50.0, "passed": False}
    line = summary_line(payload)
    assert "run_status=ok" in line and "grade=FAILED(2/3)" in line, line


def test_the_run_log_splits_into_onboard_and_link_logs(tmp_path: Path) -> None:
    """Each spacecraft's flight software and link lines land in their own record files."""
    run_log = tmp_path / "run.log"
    run_log.write_text(
        "world\tworld line\nchief\tEVS Port1 fsw line\nlink-chief\tlink line\n"
        "deputy\tother craft\n",
        encoding="utf-8",
    )
    split_run_log(run_log, tmp_path, ["chief"])
    assert (tmp_path / "onboard" / "chief.log").read_text() == "EVS Port1 fsw line\n"
    assert (tmp_path / "link" / "chief.log").read_text() == "link line\n"
