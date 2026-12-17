"""`scripts/verify.sh`, the check runner: properties the runner itself must keep.

Each check runs in a child shell (`timeout … bash -c "$cmd"`), so a check command cannot use
shell functions or variables from the runner. `--list` has no side effects, which keeps these
tests cheap.
"""

from __future__ import annotations

import fcntl
import os
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
RUNNER = REPO / "scripts" / "verify.sh"
TEXT = RUNNER.read_text(encoding="utf-8")

# A CHECKS row: "tier|name|proves|cmd|tag".
ALLOWED_ENTRY = re.compile(r'^\s*"(?P<entry>(?:offline|build|live|census)\|[^"]*)"\s*$')

# The runner's default lock path, in either quoting style.
DEFAULT_LOCK = re.compile(r"""state['"]?\s*/\s*['"]?verify[.]lock""")


def check_entries() -> list[dict[str, str]]:
    """Parse the CHECKS table from the shell source so the tests never keep their own copy."""
    rows: list[dict[str, str]] = []
    for line in TEXT.splitlines():
        match = ALLOWED_ENTRY.match(line)
        if not match:
            continue
        fields = match.group("entry").split("|")
        assert len(fields) == 5, f"a check row must be tier|name|proves|cmd|tag: {line}"
        tier, name, proves, cmd, tag = fields
        rows.append({"tier": tier, "name": name, "proves": proves, "cmd": cmd, "tag": tag})
    return rows


def test_the_table_is_not_empty_or_hollow() -> None:
    """CHECKS has at least eight entries with descriptions, in offline/build/live tiers.

    The live tier is exactly `smoke` (short unpaced flights and a graded lesson), `mission`
    (one vehicle through all capabilities) and `fleet-firmware` (each vehicle boots its own
    binary).
    """
    checks = check_entries()
    assert len(checks) >= 8, f"the sequence lost entries: {len(checks)} checks"
    for check in checks:
        assert check["proves"], f"{check['name']}: a check that proves nothing is a sleep"
        assert check["cmd"], f"{check['name']}: no command"
    assert {g["tier"] for g in checks} == {"offline", "build", "live"}, (
        "the sequence schedules in exactly three tiers; a fifth would be work that no "
        "test knows to run and no map knows to owe"
    )
    live = [g["name"] for g in checks if g["tier"] == "live"]
    assert live == ["smoke", "mission", "fleet-firmware"], (
        f"the live tier is the smoke, mission and fleet-firmware checks, found {live}"
    )


def test_no_check_depends_on_the_runners_own_environment() -> None:
    """No check command contains `$` or a backtick; the child shell lacks the runner's variables."""
    offenders = [g["name"] for g in check_entries() if "$" in g["cmd"] or "`" in g["cmd"]]
    assert not offenders, (
        f"check commands must be literal argv or script paths (the child shell has "
        f"none of this file's variables): {offenders}"
    )


def test_no_check_is_a_shell_function() -> None:
    """The runner does not use `export -f`; `bash -c` cannot see shell functions."""
    assert "export -f" not in TEXT, (
        "a check that is a shell function is invisible to `bash -c` (rc=127) - "
        "give it a script, which is also what a human would type"
    )


def test_every_check_target_exists() -> None:
    """Every script path a check names exists and its first word resolves in a child shell."""
    for check in check_entries():
        for target in re.findall(r"(?:scripts|edslink|cfs_mission)/[\w./-]+", check["cmd"]):
            path = REPO / target
            assert path.exists(), f"{check['name']}: {target} does not exist"
        first = check["cmd"].split()[0]
        assert subprocess.run(
            ["bash", "-c", 'command -v "$1"', "bash", first],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip(), f"{check['name']}: child shell cannot resolve {first!r}"


def test_the_blocked_rule_runs_before_any_run_is_stopped() -> None:
    """The live tier reports BLOCKED for a broken build before stopping the flying run."""
    blocked = TEXT.index('"BLOCKED"')
    teardown = TEXT.index("stopping any run")
    assert blocked < teardown, "the live-tier BLOCKED check must precede stopping the run"
    assert "BUILD_BROKEN" in TEXT


def test_tiers_are_cumulative_and_cheap_to_inspect() -> None:
    """Each tier includes the tiers below it, shown by `--list`.

    The live tier runs the already-built container-start, so it must also run the build.
    """

    def tiers(*args: str) -> set[str]:
        result = subprocess.run(
            ["bash", str(RUNNER), *args],
            cwd=REPO,
            env={**os.environ, "GIT_DIR": ""},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return set(re.findall(r"\[(offline|build|live)\s*\]", result))

    assert tiers("--tier", "offline", "--list") == {"offline"}
    assert tiers("--tier", "build", "--list") == {"offline", "build"}
    assert tiers("--list") == {"offline", "build", "live"}, "live must imply build"


def _listed(*args: str) -> str:
    """Return the runner's `--list` output for the given arguments."""
    result = subprocess.run(
        ["bash", str(RUNNER), "--list", *args],
        cwd=REPO,
        env={**os.environ, "GIT_DIR": ""},
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def test_only_accepts_a_list_so_a_targeted_reflight_costs_one_sweep() -> None:
    """``--only`` accepts a comma-separated list and selects nothing for an unknown name."""
    single = _listed("--only", "mission")
    assert "] mission" in single, single
    assert "] ruff" not in single, "a single fragment matched beyond its name"

    listed = _listed("--only", "mission,ruff")
    assert "] ruff" in listed, f"--only list dropped ruff: {listed}"
    assert "] mission" in listed, f"--only list dropped mission: {listed}"

    assert _listed("--tier", "offline").count("[offline]") == 4, "the offline tier changed shape"
    assert not [
        ln for ln in _listed("--only", "no_such_check").splitlines() if ln.startswith("  [")
    ], "a fragment that names nothing selected something"


def test_an_unknown_tier_is_refused_rather_than_flying_everything() -> None:
    """An unknown tier exits 2 with an error."""
    result = subprocess.run(
        ["bash", str(RUNNER), "--tier", "liv"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "no such tier" in result.stderr


def test_every_live_check_names_the_driver_it_runs() -> None:
    """Every live check runs a script under scripts/."""
    for check in check_entries():
        if check["tier"] == "live":
            assert check["cmd"].startswith("bash scripts/"), (
                f"{check['name']}: live checks run a driver script, not an inline blob"
            )


def test_a_second_sequence_is_refused_before_it_runs_anything(
    tmp_path: Path,
) -> None:
    """A second runner exits 2 while another holds the lock, naming the lock file.

    The test uses its own `VERIFY_LOCK` because it may run inside a live-tier run that holds
    the default lock.
    """
    lock = tmp_path / "verify.lock"
    fd = os.open(lock, os.O_CREAT | os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        done = subprocess.run(
            ["bash", str(RUNNER), "--tier", "offline", "--only", "format"],
            capture_output=True,
            text=True,
            timeout=120,
            env={**os.environ, "VERIFY_LOCK": str(lock)},
        )
        assert done.returncode == 2, f"a second sequence ran anyway: {done.stdout[:200]}"
        assert "another sequence" in done.stderr, done.stderr[:200]
        assert str(lock) in done.stderr, "the refusal names a different lock than it holds"
        assert "=== orrery checks" not in done.stdout, "the refused sequence reached the plan"
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_no_mirror_reaches_for_the_running_sequences_lock() -> None:
    """No test references the runner's default lock path.

    A live-tier run holds that lock while running the test suite, so a test taking it would hang.
    """
    offenders = [
        f"{path.name}:{number}"
        for path in sorted((REPO / "tests").glob("test_*.py"))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if DEFAULT_LOCK.search(line)
    ]
    assert not offenders, f"a mirror would queue behind the sequence running it: {offenders}"
