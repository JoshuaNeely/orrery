"""scryer.lock is the only record of the renderer version, as a full 40-hex commit.

scryer publishes no tags, so a commit is the only stable version. Checks: the lock is valid,
the Dockerfile copies no commit, the image build reads the pin from the lock and verifies the
checkout, and the render service records the identity of the scryer it runs.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
LOCK = REPO / "scryer.lock"
DOCKERFILE = REPO / "docker" / "render.Dockerfile"
RENDER_SERVICE = REPO / "services" / "render.py"


def _lock_field(field: str) -> str:
    match = re.search(rf'^{field}\s*=\s*"([^"]*)"', LOCK.read_text(encoding="utf-8"), re.MULTILINE)
    assert match, f"{field} is not a quoted key in scryer.lock"
    return match.group(1)


def _required_paths() -> list[str]:
    text = LOCK.read_text(encoding="utf-8")
    block = text.split("[verify]", 1)
    assert len(block) == 2, "scryer.lock names no [verify] paths: the pin would build anything"
    return re.findall(r'^\s*"([^"]+)",$', block[1], re.MULTILINE)


# --- the lock file itself -----------------------------------------------------


def test_the_lock_names_a_full_commit_at_an_https_home() -> None:
    """The lock names a full 40-hex commit and an https GitHub repository."""
    assert re.fullmatch(r"[0-9a-f]{40}", _lock_field("commit")), "a short pin is a moving pin"
    assert _lock_field("repository").startswith("https://github.com/"), (
        "a pin a fresh machine cannot clone unattended is not a pin"
    )


def test_the_required_paths_are_a_generator_and_its_assets() -> None:
    """The lock's [verify] paths include Cargo.lock, the binary source and the asset manifest."""
    paths = _required_paths()
    assert "Cargo.lock" in paths, "an unlocked build resolves dependencies the stack never ran"
    assert "crates/scryer/src/main.rs" in paths, "the lock's binary must be in the tree"
    assert "assets/MANIFEST" in paths, "a generator with no bodies draws a blank sky"


# --- the pin lives only in scryer.lock -----------------------------------------


def test_the_dockerfile_copies_no_commit() -> None:
    """The Dockerfile hard-codes no commit."""
    cited = re.findall(r"\b[0-9a-f]{40}\b", DOCKERFILE.read_text(encoding="utf-8"))
    assert not cited, f"render.Dockerfile hard-codes {cited[0]}: scryer.lock is the version"


def test_the_build_reads_the_lock_and_checks_the_checkout() -> None:
    """The Dockerfile reads the pin from scryer.lock, then verifies the checkout and paths."""
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    assert "COPY scryer.lock" in dockerfile, "the build reads the commit from scryer.lock"
    assert not re.search(r"^ARG SCRYER_REV", dockerfile, re.MULTILINE), (
        "a build argument is a second place the version could come from"
    )
    assert 'rev-parse HEAD)" = "$rev"' in dockerfile, "a checkout off the pin is a failure"
    for path in _required_paths():
        assert path in dockerfile, f"scryer.lock requires {path}; the build never looks for it"


# --- the renderer's identity in the flight record -------------------------------


def test_the_render_service_records_which_scryer_drew_the_frames() -> None:
    """The render service reports scryer's version, commit, binary hash and device."""
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    assert "> /opt/scryer-VERSION" in dockerfile, "the image records the commit it built"
    service = RENDER_SERVICE.read_text(encoding="utf-8")
    for key in ('"version"', '"commit"', '"sha256"', '"device"'):
        assert key in service, f"the renderer record lacks {key}"
