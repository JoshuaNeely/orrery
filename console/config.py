"""Console settings, read once from the environment."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    """Where the console keeps scenarios, where control and firmware answer, how it is served."""

    repo: Path
    data_dir: Path
    library_dir: Path
    examples_dir: Path
    examples_writable: bool
    control_url: str
    firmware_url: str
    host: str
    port: int
    web_dist: Path

    @property
    def scratch_dir(self) -> Path:
        """Short-lived files for validating unsaved text."""
        return self.data_dir / "scratch"

    @classmethod
    def from_env(cls) -> Settings:
        """Read settings from ``ORRERY_CONSOLE_*``, ``ORRERY_CONTROL_URL`` and friends."""
        repo = Path(os.environ.get("ORRERY_CONSOLE_REPO", REPO)).resolve()
        data = Path(os.environ.get("ORRERY_CONSOLE_DATA", repo / "state" / "console")).resolve()
        library = Path(os.environ.get("ORRERY_CONSOLE_LIBRARY", data / "scenarios")).resolve()
        return cls(
            repo=repo,
            data_dir=data,
            library_dir=library,
            examples_dir=repo / "sim" / "scenarios",
            examples_writable=_flag("ORRERY_CONSOLE_EXAMPLES_WRITABLE"),
            control_url=os.environ.get("ORRERY_CONTROL_URL", "http://localhost:8400").rstrip("/"),
            firmware_url=os.environ.get("ORRERY_FIRMWARE_URL", "http://localhost:8480").rstrip("/"),
            host=os.environ.get("ORRERY_CONSOLE_HOST", "127.0.0.1"),
            port=int(os.environ.get("ORRERY_CONSOLE_PORT", "8470")),
            web_dist=Path(
                os.environ.get("ORRERY_CONSOLE_WEB", repo / "console" / "web" / "dist")
            ).resolve(),
        )

    def ensure_dirs(self) -> None:
        """Create the directories the console writes into."""
        for path in (self.library_dir, self.scratch_dir):
            path.mkdir(parents=True, exist_ok=True)
