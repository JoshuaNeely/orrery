"""Index camera frames on disk: scryer's live dumps and the onboard stores a flight record keeps.

scryer's ``--dump-images`` names files ``<n>-t<sim seconds>-cam<id>.png`` with one counter
across all cameras, and ``<n>-cam<id>.png`` when it carries no time; a flight record's store
holds ``cam_store_<id>_<suffix>/<sim seconds>.png``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_DUMP = re.compile(r"^(\d+)(?:-t(\d+(?:\.\d+)?))?-cam(-?\d+)\.png$")
#: The suffix is ``mkdtemp``'s, which may hold underscores; the camera id is a whole number.
_STORE_DIR = re.compile(r"^cam_store_(-?\d+)_\w+$")
_STORE_FILE = re.compile(r"^(\d+(?:\.\d+)?)\.png$")


@dataclass(frozen=True)
class Frame:
    """One image: its camera, its order within the camera, and where it lives."""

    camera: str
    order: float
    name: str
    sim_time: float | None

    def to_json(self) -> dict[str, object]:
        """Return the frame as JSON-ready data."""
        return {"camera": self.camera, "name": self.name, "sim_time": self.sim_time}


def dump_frames(root: Path) -> dict[str, list[Frame]]:
    """Return scryer dump frames under ``root`` by camera, oldest first."""
    cameras: dict[str, list[Frame]] = {}
    if not root.is_dir():
        return cameras
    for entry in root.iterdir():
        match = _DUMP.match(entry.name)
        if match is None:
            continue
        seconds = float(match.group(2)) if match.group(2) is not None else None
        frame = Frame(match.group(3), float(match.group(1)), entry.name, seconds)
        cameras.setdefault(frame.camera, []).append(frame)
    for frames in cameras.values():
        frames.sort(key=lambda f: f.order)
    return cameras


def store_frames(root: Path) -> dict[str, list[Frame]]:
    """Return onboard-store frames under a flight record's ``store`` directory by camera."""
    cameras: dict[str, list[Frame]] = {}
    if not root.is_dir():
        return cameras
    for store in root.iterdir():
        dir_match = _STORE_DIR.match(store.name)
        if dir_match is None or not store.is_dir():
            continue
        camera = dir_match.group(1)
        for entry in store.iterdir():
            file_match = _STORE_FILE.match(entry.name)
            if file_match is None:
                continue
            seconds = float(file_match.group(1))
            cameras.setdefault(camera, []).append(
                Frame(camera, seconds, f"{store.name}/{entry.name}", seconds)
            )
    for frames in cameras.values():
        frames.sort(key=lambda f: f.order)
    return cameras


def resolve_frame(root: Path, name: str) -> Path | None:
    """Return the file for a frame name under ``root``, or None if it is not a frame there."""
    parts = name.split("/")
    if len(parts) == 1 and _DUMP.match(parts[0]) is None:
        return None
    if len(parts) == 2 and (
        _STORE_DIR.match(parts[0]) is None or _STORE_FILE.match(parts[1]) is None
    ):
        return None
    if len(parts) > 2:
        return None
    path = (root / name).resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError:
        return None
    return path if path.is_file() else None
