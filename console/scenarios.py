"""Scenario libraries: the bundled examples and the user's own scenarios.

A scenario is addressed as ``<library>/<stem>``. Every write is atomic and guarded by
an entity tag (the SHA-256 of the file's bytes), so two editors cannot silently
overwrite each other. ``fleet.sh`` names flights and compose overlays by the file stem,
so stems are restricted to characters that are safe in those names.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from console.config import Settings

STEM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
MAX_BYTES = 1 << 20

BLANK_TEMPLATE = """\
[simulation]
name = "{title}"
duration = 300.0

[simulation.dt]
dynamics = 0.1
fsw = 1.0

[world]
central_body = "earth"

[[spacecraft]]
name = "chief"

[spacecraft.hub]
mass = 300.0

[spacecraft.orbit]
type = "rv"

[spacecraft.orbit.rv]
position = [7.0e6, 0.0, 0.0]
velocity = [0.0, 7546.1, 0.0]
"""


class LibraryError(Exception):
    """Base class for scenario library failures; ``status`` is the HTTP status to report."""

    status = 400


class NotFound(LibraryError):
    """No scenario or library by that name."""

    status = 404


class Conflict(LibraryError):
    """The file changed since the caller read it, or the name is taken."""

    status = 409


class ReadOnly(LibraryError):
    """The library cannot be written."""

    status = 403


@dataclass(frozen=True)
class Library:
    """One directory of scenario files."""

    key: str
    title: str
    root: Path
    writable: bool


@dataclass(frozen=True)
class ScenarioFile:
    """A scenario's text and the tag that guards writes to it."""

    library: str
    stem: str
    path: Path
    text: str
    etag: str
    writable: bool

    @property
    def id(self) -> str:
        """The scenario's address, ``<library>/<stem>``."""
        return f"{self.library}/{self.stem}"


def etag_of(data: bytes) -> str:
    """Return the entity tag for file contents."""
    return hashlib.sha256(data).hexdigest()


def summarize(text: str) -> dict[str, Any]:
    """Return the facts a scenario list shows, tolerating text that does not parse."""
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        return {"parse_error": str(exc)}
    sim = doc.get("simulation", {}) if isinstance(doc.get("simulation"), dict) else {}
    spacecraft = [s for s in doc.get("spacecraft", []) if isinstance(s, dict)]
    cameras = [c for c in doc.get("camera", []) if isinstance(c, dict)]
    return {
        "title": sim.get("name"),
        "duration": sim.get("duration"),
        "spacecraft": [str(s.get("name", "?")) for s in spacecraft],
        "cameras": [
            {"camera_id": c.get("camera_id", 1), "parent": c.get("parent")} for c in cameras
        ],
        "ground_stations": len(doc.get("ground_station", []) or []),
    }


class ScenarioStore:
    """Read and write scenarios in the configured libraries."""

    def __init__(self, settings: Settings) -> None:
        """Bind the store to the examples and user libraries in ``settings``."""
        self.libraries = {
            "mine": Library("mine", "My scenarios", settings.library_dir, True),
            "examples": Library(
                "examples", "Examples", settings.examples_dir, settings.examples_writable
            ),
        }

    def library(self, key: str) -> Library:
        """Return a library by key."""
        try:
            return self.libraries[key]
        except KeyError:
            raise NotFound(f"no scenario library {key!r}") from None

    def _path(self, library: Library, stem: str) -> Path:
        if not STEM.match(stem):
            raise LibraryError(
                f"{stem!r} is not a scenario name: use letters, digits, '_' and '-'"
                " (at most 64, starting with a letter or digit)"
            )
        path = (library.root / f"{stem}.toml").resolve()
        if path.parent != library.root.resolve():
            raise LibraryError(f"{stem!r} escapes its library")
        return path

    def summaries(self) -> list[dict[str, Any]]:
        """Return every scenario in every library, user scenarios first."""
        out: list[dict[str, Any]] = []
        for library in self.libraries.values():
            if not library.root.is_dir():
                continue
            for path in sorted(library.root.glob("*.toml")):
                if not STEM.match(path.stem) or not path.is_file():
                    continue
                data = path.read_bytes()
                stat = path.stat()
                out.append(
                    {
                        "id": f"{library.key}/{path.stem}",
                        "library": library.key,
                        "stem": path.stem,
                        "writable": library.writable,
                        "modified": stat.st_mtime,
                        "bytes": stat.st_size,
                        "etag": etag_of(data),
                        **summarize(data.decode("utf-8", errors="replace")),
                    }
                )
        return out

    def read(self, library_key: str, stem: str) -> ScenarioFile:
        """Return one scenario's text and entity tag."""
        library = self.library(library_key)
        path = self._path(library, stem)
        if not path.is_file():
            raise NotFound(f"no scenario {library_key}/{stem}")
        data = path.read_bytes()
        return ScenarioFile(
            library=library.key,
            stem=stem,
            path=path,
            text=data.decode("utf-8"),
            etag=etag_of(data),
            writable=library.writable,
        )

    def write(
        self, library_key: str, stem: str, text: str, *, if_match: str | None, create: bool
    ) -> ScenarioFile:
        """Write a scenario atomically.

        ``create`` refuses an existing name; otherwise ``if_match`` must equal the
        current entity tag.
        """
        library = self.library(library_key)
        if not library.writable:
            raise ReadOnly(f"the {library.title} library is read-only: duplicate it to edit")
        path = self._path(library, stem)
        data = text.encode("utf-8")
        if len(data) > MAX_BYTES:
            raise LibraryError(f"a scenario is limited to {MAX_BYTES} bytes")
        library.root.mkdir(parents=True, exist_ok=True)
        exists = path.exists()
        if create and exists:
            raise Conflict(f"{library_key}/{stem} already exists")
        if not create:
            if not exists:
                raise NotFound(f"no scenario {library_key}/{stem}")
            current = etag_of(path.read_bytes())
            if if_match != current:
                raise Conflict(
                    f"{library_key}/{stem} changed since it was opened: reload it before saving"
                )
        _atomic_write(path, data)
        return ScenarioFile(library.key, stem, path, text, etag_of(data), library.writable)

    def delete(self, library_key: str, stem: str, *, if_match: str | None) -> None:
        """Delete a scenario whose entity tag matches ``if_match``."""
        library = self.library(library_key)
        if not library.writable:
            raise ReadOnly(f"the {library.title} library is read-only")
        path = self._path(library, stem)
        if not path.is_file():
            raise NotFound(f"no scenario {library_key}/{stem}")
        if if_match is not None and etag_of(path.read_bytes()) != if_match:
            raise Conflict(f"{library_key}/{stem} changed since it was opened")
        path.unlink()


def _atomic_write(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
