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
    """Where the console reads and writes, and how it is served.

    ``state_dir`` must be the directory ``scripts/fleet.sh`` uses (``STATE_DIR``), because
    run snapshots and frame dumps live under it and the containers mount it as ``/state``.
    """

    repo: Path
    state_dir: Path
    library_dir: Path
    examples_dir: Path
    examples_writable: bool
    host: str
    port: int
    web_dist: Path

    @property
    def console_dir(self) -> Path:
        """Root of everything the console itself writes."""
        return self.state_dir / "console"

    @property
    def runs_dir(self) -> Path:
        """One directory per run: snapshot, log, record and frames."""
        return self.console_dir / "runs"

    @property
    def scratch_dir(self) -> Path:
        """Short-lived files for validating unsaved text."""
        return self.console_dir / "scratch"

    @classmethod
    def from_env(cls) -> Settings:
        """Read settings from ``ORRERY_CONSOLE_*`` and ``STATE_DIR``."""
        repo = Path(os.environ.get("ORRERY_CONSOLE_REPO", REPO)).resolve()
        state = Path(os.environ.get("STATE_DIR", repo / "state")).resolve()
        library = Path(
            os.environ.get("ORRERY_CONSOLE_LIBRARY", state / "console" / "scenarios")
        ).resolve()
        return cls(
            repo=repo,
            state_dir=state,
            library_dir=library,
            examples_dir=repo / "sim" / "scenarios",
            examples_writable=_flag("ORRERY_CONSOLE_EXAMPLES_WRITABLE"),
            host=os.environ.get("ORRERY_CONSOLE_HOST", "127.0.0.1"),
            port=int(os.environ.get("ORRERY_CONSOLE_PORT", "8470")),
            web_dist=Path(
                os.environ.get("ORRERY_CONSOLE_WEB", repo / "console" / "web" / "dist")
            ).resolve(),
        )

    def ensure_dirs(self) -> None:
        """Create the directories the console writes into."""
        for path in (self.library_dir, self.runs_dir, self.scratch_dir):
            path.mkdir(parents=True, exist_ok=True)
