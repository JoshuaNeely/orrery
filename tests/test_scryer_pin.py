"""scryer.lock is the only record of the renderer version, as a full 40-hex commit.

scryer publishes no tags, so a commit is the only stable version. Checks: the lock is valid,
no build file copies the commit, the image build takes the pin as build args and verifies the
checkout, and the renderer defaults to the container image.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
LOCK = REPO / "scryer.lock"
DOCKERFILE = REPO / "docker" / "render.Dockerfile"
IMAGE_SH = REPO / "scripts" / "image.sh"
RENDERER_SH = REPO / "scripts" / "renderer.sh"
FLEET_SH = REPO / "scripts" / "fleet.sh"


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


def test_neither_build_file_copies_the_commit() -> None:
    """Neither the Dockerfile nor image.sh hard-codes a commit."""
    for path in (DOCKERFILE, IMAGE_SH):
        cited = re.findall(r"\b[0-9a-f]{40}\b", path.read_text(encoding="utf-8"))
        assert not cited, f"{path.name} hard-codes {cited[0]}: scryer.lock is the version"


def test_the_build_takes_the_pin_as_args_and_checks_the_checkout() -> None:
    """image.sh passes the pin as a build arg; the Dockerfile verifies the checkout and paths."""
    image = IMAGE_SH.read_text(encoding="utf-8")
    assert "scryer_pin commit" in image, "the build reads the commit from scryer.lock"
    assert '--build-arg "SCRYER_REV=$scryer_rev"' in image, "the lock reaches the build"
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    assert re.search(r"^ARG SCRYER_REV$", dockerfile, re.MULTILINE), (
        "an ARG default here is a pin that survives an edited lock"
    )
    assert 'rev-parse HEAD)" = "$SCRYER_REV"' in dockerfile, "a checkout off the pin is a failure"
    for path in _required_paths():
        assert path in dockerfile, f"scryer.lock requires {path}; the build never looks for it"


# --- default renderer backend ------------------------------------------------


def test_the_image_is_the_default_generator_and_the_host_build_is_named() -> None:
    """renderer.sh defaults to the container backend; fleet.sh selects the host build explicitly."""
    renderer = RENDERER_SH.read_text(encoding="utf-8")
    assert 'BACKEND="${RENDERER_BACKEND:-container}"' in renderer, (
        "the default backend must be the one the image carries"
    )
    assert 'RENDER_IMAGE="${RENDER_IMAGE:-orrery-render:dev}"' in renderer
    assert "up -d render" in renderer, "the fleet starts the generator as the composed service"
    assert '"backend":"container"' in renderer and '"device":"%s"' in renderer, (
        "a flight record says which generator and which device drew it"
    )

    fleet = FLEET_SH.read_text(encoding="utf-8")
    assert "scryer | scryer-host)" in fleet, "a seat's own build is a named choice, not a fallback"
    assert "export RENDERER_BACKEND=host" in fleet, "and it reaches the stage through the backend"
