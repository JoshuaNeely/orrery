"""A run's forward predictions as control keeps them: ``<run>/predictions/<id>/``.

Each directory holds ``prediction.json`` (the world's listing entry: state, snapshot and
summary) and, once the prediction is done, its ``track/`` (``sim/track.py``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from sim.predict import PREDICTION_ID, TRACK_DIR

#: The predictions directory, in a run's directory and in its flight record.
PREDICTIONS_DIR = "predictions"
#: The listing entry control keeps for each prediction.
ENTRY_FILE = "prediction.json"
#: A prediction's track is addressed as ``<run id>.<prediction id>``.
TRACK_KEY = re.compile(r"^(?P<run>[^.]+)\.(?P<id>[a-z0-9][a-z0-9_-]{0,63})$")


def next_id(entries: list[dict[str, Any]]) -> str:
    """Return the id after every one in ``entries``: ``p1``, ``p2``, ..."""
    numbers = [int(e["id"][1:]) for e in entries if re.fullmatch(r"p\d+", str(e.get("id")))]
    return f"p{max(numbers, default=0) + 1}"


def directory(run_dir: Path, ident: str) -> Path:
    """Where control keeps prediction ``ident`` of the run in ``run_dir``."""
    if not PREDICTION_ID.match(ident):
        raise ValueError(f"{ident!r} is not a prediction id")
    return run_dir / PREDICTIONS_DIR / ident


def track_dir(run_dir: Path, ident: str) -> Path:
    """Prediction ``ident``'s track directory."""
    return directory(run_dir, ident) / TRACK_DIR


def write_entry(run_dir: Path, entry: dict[str, Any]) -> None:
    """Keep the world's listing entry for one prediction."""
    target = directory(run_dir, str(entry["id"]))
    target.mkdir(parents=True, exist_ok=True)
    (target / ENTRY_FILE).write_text(json.dumps(entry) + "\n", encoding="utf-8")


def read_entries(run_dir: Path) -> list[dict[str, Any]]:
    """Every prediction control kept for the run, in id order."""
    root = run_dir / PREDICTIONS_DIR
    entries = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in root.glob(f"*/{ENTRY_FILE}")
        if path.is_file()
    ]
    return sorted(entries, key=lambda e: (len(str(e["id"])), str(e["id"])))
