"""cosmos.lock pins both the COSMOS checkout commit and its image tag, via scripts/get_cosmos.sh.

The checkout and the images in its `.env` (`OPENC3_TAG`) must match, so `--verify` reports
every mismatch at once and `--force` only repairs a checkout of the pinned repository.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
GET = REPO / "scripts" / "get_cosmos.sh"
LOCK = REPO / "cosmos.lock"

FIELDS = ("repository", "tag", "commit", "image_tag", "checkout")


def _lock_field(field: str) -> str:
    text = LOCK.read_text(encoding="utf-8")
    match = re.search(rf'^{field}\s*=\s*"([^"]*)"', text, re.MULTILINE)
    assert match, f"{field} is not a quoted key in cosmos.lock"
    return match.group(1)


def _get_cosmos(
    *args: str, home: Path | None = None, lock: Path | None = None
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.pop("COSMOS_HOME", None)
    env.pop("COSMOS_LOCK", None)
    if home is not None:
        env["COSMOS_HOME"] = str(home)
    if lock is not None:
        env["COSMOS_LOCK"] = str(lock)
    return subprocess.run(
        ["bash", str(GET), *args],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", "safe.directory=*", *args],
        cwd=repo if repo.is_dir() else repo.parent,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _make_release(dir_: Path, message: str) -> str:
    """Commit a minimal COSMOS-shaped tree and return its sha."""
    (dir_ / "openc3").mkdir(parents=True, exist_ok=True)
    (dir_ / "openc3.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (dir_ / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    (dir_ / "openc3" / "Gemfile").write_text("gem 'openc3'\n", encoding="utf-8")
    (dir_ / ".env").write_text("OPENC3_TAG=latest\n", encoding="utf-8")
    _git(dir_, "add", "-A")
    _git(dir_, "commit", "-qm", message)
    return _git(dir_, "rev-parse", "HEAD")


@pytest.fixture()
def scratch_cosmos(tmp_path: Path) -> tuple[Path, Path]:
    """A local COSMOS-shaped remote and a cosmos.lock pinning it."""
    remote = tmp_path / "remote"
    remote.mkdir()
    _git(remote, "init", "-q", "-b", "main")
    _git(remote, "config", "user.email", "t@t")
    _git(remote, "config", "user.name", "t")
    sha = _make_release(remote, "release")
    _git(remote, "tag", "v9.9.9")
    lock = tmp_path / "cosmos.lock"
    lock.write_text(
        "[cosmos]\n"
        f'repository = "file://{remote}"\n'
        'tag = "v9.9.9"\n'
        f'commit = "{sha}"\n'
        'image_tag = "9.9.9"\n'
        "renames_from = [\n"
        '    "file:///old-name-of-this-project",\n'
        "]\n\n"
        "[verify]\n"
        "required_paths = [\n"
        '    "openc3.sh",\n'
        '    ".env",\n'
        '    "compose.yaml",\n'
        '    "openc3/Gemfile",\n'
        "]\n",
        encoding="utf-8",
    )
    return remote, lock


# --- the lock file itself -----------------------------------------------------


def test_the_lock_names_a_peeled_commit_and_agrees_with_its_tag() -> None:
    """cosmos.lock pins a full peeled commit sha, and image_tag matches the tag."""
    values = {field: _lock_field(field) for field in FIELDS}
    assert re.fullmatch(r"[0-9a-f]{40}", values["commit"]), "a short pin is a moving pin"
    assert values["tag"].startswith("v") and values["image_tag"] == values["tag"].lstrip("v")
    assert values["repository"].startswith("https://github.com/"), (
        "the repository moved once already (COSMOS/OpenC3 -> openc3/openc3); pin the current home"
    )


def test_print_agrees_with_the_lock() -> None:
    """`--print` reports the same values as cosmos.lock."""
    result = _get_cosmos("--print")
    assert result.returncode == 0, result.stderr
    for field in FIELDS:
        value = _lock_field(field)
        if field == "checkout":
            # --print expands the lock's "~".
            value = value.replace("~", str(Path.home()), 1)
        assert f"{field:<10} = {value}" in result.stdout, f"--print contradicts the lock on {field}"


# --- mismatches ----------------------------------------------------------------


def test_an_absent_checkout_names_the_command_that_fixes_it(tmp_path: Path) -> None:
    """A missing checkout reports the command that fetches it."""
    result = _get_cosmos("--verify", home=tmp_path / "nowhere")
    assert result.returncode != 0
    assert "scripts/get_cosmos.sh" in result.stderr


def test_the_hybrid_stack_is_reported_as_one_full_diagnosis(tmp_path: Path) -> None:
    """A wrong commit and `OPENC3_TAG=latest` are reported together."""
    home = tmp_path / "hybrid"
    home.mkdir()
    _git(home, "init", "-q", "-b", "main")
    _git(home, "config", "user.email", "t@t")
    _git(home, "config", "user.name", "t")
    _make_release(home, "v6.4-era checkout")  # .env has OPENC3_TAG=latest

    result = _get_cosmos("--verify", home=home)
    assert result.returncode != 0
    assert "checked out" in result.stderr and "the pin is" in result.stderr
    assert "OPENC3_TAG=latest" in result.stderr


def test_force_refuses_a_foreign_checkout_even_when_it_is_clean(tmp_path: Path) -> None:
    """`--force` refuses a clean checkout of a different repository."""
    home = tmp_path / "someone-elses"
    home.mkdir()
    _git(home, "init", "-q", "-b", "main")
    _git(home, "config", "user.email", "t@t")
    _git(home, "config", "user.name", "t")
    _make_release(home, "different repository, same filenames")

    result = _get_cosmos("--force", home=home)
    assert result.returncode != 0
    assert "not this pin's checkout" in result.stderr


# --- fetch and repair ----------------------------------------------------------


def test_fetch_clones_tags_the_env_and_verifies_idempotently(
    scratch_cosmos: tuple[Path, Path], tmp_path: Path
) -> None:
    """Fetch clones the pinned commit, sets the image tag, and then verifies."""
    _remote, lock = scratch_cosmos
    home = tmp_path / "clone"

    first = _get_cosmos("fetch", home=home, lock=lock)
    assert first.returncode == 0, first.stderr + first.stdout
    assert _git(home, "rev-parse", "HEAD") == _lock_field_lock(lock, "commit")
    assert "OPENC3_TAG=9.9.9" in (home / ".env").read_text(encoding="utf-8"), (
        "the pin must own the image tag"
    )

    again = _get_cosmos("--verify", home=home, lock=lock)
    assert again.returncode == 0, again.stderr


def test_drift_of_the_image_tag_is_refused_and_force_repairs_only_that(
    scratch_cosmos: tuple[Path, Path], tmp_path: Path
) -> None:
    """`--verify` refuses `OPENC3_TAG=latest` and `--force` repairs it."""
    _remote, lock = scratch_cosmos
    home = tmp_path / "clone"
    assert _get_cosmos("fetch", home=home, lock=lock).returncode == 0

    (home / ".env").write_text(
        "OPENC3_TAG=latest\n", encoding="utf-8"
    )  # operator "upgrades" to latest
    assert _get_cosmos("--verify", home=home, lock=lock).returncode != 0

    repaired = _get_cosmos("--force", home=home, lock=lock)
    assert repaired.returncode == 0, repaired.stderr


def test_force_moves_a_right_origin_with_a_wrong_head(
    scratch_cosmos: tuple[Path, Path], tmp_path: Path
) -> None:
    """`--force` moves a pinned-repository checkout whose HEAD is off the pin back to it."""
    remote, lock = scratch_cosmos
    home = tmp_path / "clone"
    assert _get_cosmos("fetch", home=home, lock=lock).returncode == 0

    # Move HEAD ahead of the pin.
    _git(home, "config", "user.email", "t@t")
    _git(home, "config", "user.name", "t")
    (home / "openc3.sh").write_text("#!/bin/sh\necho newer\n", encoding="utf-8")
    _git(home, "add", "-A")
    _git(home, "commit", "-qm", "ran ahead of the pin")
    assert _get_cosmos("--verify", home=home, lock=lock).returncode != 0

    moved = _get_cosmos("--force", home=home, lock=lock)
    assert moved.returncode == 0, moved.stderr
    assert _git(home, "rev-parse", "HEAD") == _lock_field_lock(lock, "commit")
    # The remote is unchanged.
    assert _git(remote, "rev-parse", "v9.9.9") == _lock_field_lock(lock, "commit")


def test_force_accepts_a_recorded_rename_of_the_repository(
    scratch_cosmos: tuple[Path, Path], tmp_path: Path
) -> None:
    """`--force` accepts an origin listed in `renames_from`."""
    remote, lock = scratch_cosmos
    home = tmp_path / "old-name-clone"
    assert _get_cosmos("fetch", home=home, lock=lock).returncode == 0

    # Origin uses a former repository name, and HEAD is off the pin.
    _git(home, "remote", "set-url", "origin", "file:///old-name-of-this-project")
    _git(home, "config", "user.email", "t@t")
    _git(home, "config", "user.name", "t")
    (home / "openc3.sh").write_text("#!/bin/sh\necho newer\n", encoding="utf-8")
    _git(home, "add", "-A")
    _git(home, "commit", "-qm", "ran ahead under the old name")

    moved = _get_cosmos("--force", home=home, lock=lock)
    assert moved.returncode == 0, moved.stderr
    assert _git(home, "rev-parse", "HEAD") == _lock_field_lock(lock, "commit")
    assert _git(remote, "rev-parse", "v9.9.9") == _lock_field_lock(lock, "commit")


def test_force_still_refuses_an_origin_the_lock_has_never_seen(
    scratch_cosmos: tuple[Path, Path], tmp_path: Path
) -> None:
    """`--force` refuses an origin not listed in the lock."""
    _remote, lock = scratch_cosmos
    home = tmp_path / "who-are-you"
    assert _get_cosmos("fetch", home=home, lock=lock).returncode == 0

    _git(home, "remote", "set-url", "origin", "file:///never-recorded-anywhere")
    refused = _get_cosmos("--force", home=home, lock=lock)
    assert refused.returncode != 0
    assert "not this pin's checkout" in refused.stderr


def _lock_field_lock(lock: Path, field: str) -> str:
    match = re.search(rf'^{field}\s*=\s*"([^"]*)"', lock.read_text(encoding="utf-8"), re.MULTILINE)
    assert match
    return match.group(1)
