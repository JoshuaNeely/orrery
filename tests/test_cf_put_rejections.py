"""CFDP PUT destinations the spacecraft cannot store are refused before the transfer starts.

The flight side discards an unstorable file only after the whole transfer completes.
"""

from __future__ import annotations

import subprocess

import pytest

from sim import cf_put
from sim.cf_put import (
    REFUSAL_CASES,
    SANCTIONED_VOLUMES,
    CfPutError,
    check_destination,
    check_stage_key,
    is_good,
    name_rules,
    page_continuation,
    page_records,
    refusal_result,
    shipped,
)

# CFDP Transaction-Finished indications.
LANDED: dict[str, object] = {
    "indication_type": "Transaction-Finished",
    "condition_code": "NO_ERROR",
    "file_status": "FILESTORE_SUCCESS",
    "delivery_code": "DATA_COMPLETE",
}
STORE_REFUSED: dict[str, object] = {  # complete file, name the spacecraft cannot store (-104)
    "indication_type": "Transaction-Finished",
    "condition_code": "FILESTORE_REJECTION",
    "file_status": "FILESTORE_REJECTION",
    "delivery_code": "DATA_COMPLETE",
}
STARVED: dict[str, object] = {  # the bearer overran CF and the temp file was discarded
    "indication_type": "Transaction-Finished",
    "condition_code": "INACTIVITY_DETECTED",
    "file_status": "FILE_DISCARDED",
    "delivery_code": "DATA_INCOMPLETE",
}
ABANDONED_WITHOUT_ERROR: dict[str, object] = {  # an abandoned put reports NO_ERROR
    "indication_type": "Transaction-Finished",
    "condition_code": "NO_ERROR",
    "file_status": "FILE_DISCARDED",
    "delivery_code": "DATA_INCOMPLETE",
}


def test_the_rules_come_from_the_mission_config() -> None:
    """Name length limits come from the mission's EDS config."""
    rules = name_rules()
    assert (rules.max_file_len, rules.max_path_len) == (20, 64)
    # OSAL counts the NUL: the check is a NUL within OS_MAX_FILE_NAME bytes.
    assert rules.max_file_name == 19
    assert rules.max_path == 63


@pytest.mark.parametrize(("dest", "want"), REFUSAL_CASES)
def test_every_measured_shape_refuses_as_measured(dest: str, want: str) -> None:
    """Each destination shape in the refusal table gets its expected result."""
    assert refusal_result(dest) == want


def test_the_spacecraft_keeps_exactly_nineteen_characters() -> None:
    """A 19-character file name is accepted and a 20-character one is refused."""
    assert check_destination("/cf/" + "x" * 15 + ".tbl")  # 19 characters
    with pytest.raises(CfPutError, match="OS_MAX_FILE_NAME"):
        check_destination("/cf/" + "x" * 16 + ".tbl")  # 20: -104 on the spacecraft


def test_the_path_rule_is_checked_before_the_name_rule() -> None:
    """A name over both limits is refused as OS_FS_ERR_PATH_TOO_LONG, as OSAL reports it."""
    with pytest.raises(CfPutError, match="OS_FS_ERR_PATH_TOO_LONG"):
        check_destination("/cf/" + "y" * 60)


def test_a_volume_the_mission_does_not_name_is_refused() -> None:
    """A destination outside the mission's allowed volumes is refused; CF itself enforces none."""
    assert SANCTIONED_VOLUMES == ("/cf",)
    for volume in ("/ram", "/tmp", "/cfe"):
        with pytest.raises(CfPutError, match="anywhere OSAL mounts"):
            check_destination(f"{volume}/table.tbl")


def test_only_the_absolute_path_is_a_destination() -> None:
    """CF joins dest_dir and the file name; a relative path is not a destination."""
    for dest in ("cf/table.tbl", "table.tbl", ""):
        with pytest.raises(CfPutError):
            check_destination(dest)


def test_a_stage_key_is_exactly_one_name() -> None:
    """A PUT's source is a bucket key, so it cannot carry a path."""
    assert check_stage_key("sc_ats_tbl1.tbl") == "sc_ats_tbl1.tbl"
    for name in ("", ".", "..", "nested/sc_ats_tbl1.tbl", "/etc/passwd"):
        with pytest.raises(CfPutError):
            check_stage_key(name)


HOSTILE_NAMES = (
    "a;touch x",
    "$(id)",
    "`id`",
    "a b",
    "a|b",
    "a&b",
    "a>b",
    "-rf",
    ".hidden",
    "a\nb",
)


@pytest.mark.parametrize("name", HOSTILE_NAMES)
def test_a_stage_key_refuses_shell_and_option_characters(name: str) -> None:
    """A stage key with shell metacharacters, whitespace or a leading dash is refused."""
    with pytest.raises(CfPutError):
        check_stage_key(name)


@pytest.mark.parametrize("name", HOSTILE_NAMES)
def test_stage_and_unstage_never_run_a_hostile_name(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`stage` and `unstage` refuse a hostile name before running any command."""
    calls: list[list[str]] = []
    monkeypatch.setattr(cf_put.subprocess, "run", lambda argv, **_: calls.append(argv))
    with pytest.raises(CfPutError):
        cf_put.stage(name, b"x")
    with pytest.raises(CfPutError):
        cf_put.unstage(name)
    assert calls == [], f"expected no command for {name!r}, ran {calls}"


def test_stage_and_unstage_pass_the_path_as_one_argument(monkeypatch: pytest.MonkeyPatch) -> None:
    """The staged path reaches the container as a single argv entry, with no shell."""
    calls: list[list[str]] = []

    def run(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(cf_put.subprocess, "run", run)
    cf_put.stage("sc_ats_tbl1.tbl", b"x")
    cf_put.unstage("sc_ats_tbl1.tbl")
    path = f"{cf_put.BUCKET_DIR}/sc_ats_tbl1.tbl"
    assert all("sh" not in argv for argv in calls), f"expected no shell, ran {calls}"
    assert f"of={path}" in calls[1], f"expected dd of={path}, ran {calls[1]}"
    assert calls[2][-1] == path, f"expected rm of {path}, ran {calls[2]}"


def test_only_the_landing_combination_is_a_success() -> None:
    """Success requires all three result fields to indicate success."""
    assert is_good(LANDED)
    starved: tuple[dict[str, object], ...] = (STORE_REFUSED, STARVED, ABANDONED_WITHOUT_ERROR)
    for result in starved:
        assert not is_good(result)


def test_condition_code_alone_is_not_a_result() -> None:
    """An abandoned transfer reports NO_ERROR, so condition_code alone is not success."""
    assert ABANDONED_WITHOUT_ERROR["condition_code"] == "NO_ERROR"
    assert not is_good(ABANDONED_WITHOUT_ERROR)


def test_a_perfect_result_can_describe_an_empty_file() -> None:
    """`shipped` checks the byte count, since an empty transfer can report full success."""
    empty_transfer: dict[str, object] = {
        "id": "23__34",
        "state": "FINISHED",
        "transaction_status": "TERMINATED",
        "progress": 0,
        "condition_code": "NO_ERROR",
        "source_file_name": "cfdp/q900869.bin",
        "destination_file_name": "/cf/q900869b.txt",
    }
    full_transfer: dict[str, object] = {**empty_transfer, "id": "23__33", "progress": 4096}
    assert shipped(full_transfer, 4096)
    assert not shipped(empty_transfer, 4096)
    assert not shipped(None, 4096)  # a transaction the engine has already forgotten


def test_the_station_pages_indications_by_continuation() -> None:
    """Indication pages use `indications` and a `continuation` cursor; transactions are a list."""
    page: dict[str, object] = {"continuation": "1795901149089-0", "indications": [LANDED]}
    assert page_records(page) == [LANDED]
    assert page_continuation(page, "0-0") == "1795901149089-0"
    assert page_records([LANDED]) == [LANDED]  # /cfdp/transactions answers a bare list
    assert page_records({"refused": 400, "body": "continuation required"}) == []
    # a page with no cursor of its own leaves the caller where it was
    assert page_continuation({"indications": []}, "1795901149089-0") == "1795901149089-0"
