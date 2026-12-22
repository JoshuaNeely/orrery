"""A run's forward predictions as control keeps them: ``<run>/predictions/<id>/``.

Each directory holds ``prediction.json`` (the world's listing entry: state, snapshot and
summary) and, once the prediction is done, its ``track/`` (``sim/track.py``).
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from sim.predict import PREDICTION_ID, TRACK_DIR

#: The predictions directory, in a run's directory and in its flight record.
PREDICTIONS_DIR = "predictions"
#: The listing entry control keeps for each prediction.
ENTRY_FILE = "prediction.json"
#: A prediction's track is addressed as ``<run id>.<prediction id>``.
TRACK_KEY = re.compile(r"^(?P<run>[^.]+)\.(?P<id>[a-z0-9][a-z0-9_-]{0,63})$")


#: The last id issued for the run, so a deleted prediction's id is never reused.
ISSUED_FILE = "issued"


def next_id(entries: list[dict[str, Any]], run_dir: Path | None = None) -> str:
    """Return the id after every one in ``entries`` and every one issued: ``p1``, ``p2``, ..."""
    ids = [str(e.get("id")) for e in entries]
    issued = run_dir / PREDICTIONS_DIR / ISSUED_FILE if run_dir is not None else None
    if issued is not None and issued.is_file():
        ids.append(issued.read_text(encoding="utf-8").strip())
    numbers = [int(i[1:]) for i in ids if re.fullmatch(r"p\d+", i)]
    return f"p{max(numbers, default=0) + 1}"


def issue(run_dir: Path, ident: str) -> None:
    """Record ``ident`` as issued for the run."""
    root = run_dir / PREDICTIONS_DIR
    root.mkdir(parents=True, exist_ok=True)
    (root / ISSUED_FILE).write_text(ident + "\n", encoding="utf-8")


def delete(run_dir: Path, ident: str) -> list[str]:
    """Delete a kept prediction and every kept plan based on it; return their ids."""
    entries = {str(e["id"]): e for e in read_entries(run_dir)}
    if ident not in entries:
        return []
    doomed = [ident, *sorted(i for i, e in entries.items() if e.get("base") == ident)]
    for name in doomed:
        shutil.rmtree(directory(run_dir, name), ignore_errors=True)
    return doomed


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
