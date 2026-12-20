"""The MuJoCo model store: single-file MJCF models, checked by loading them, kept by hash.

A model is one XML file naming no other file, because a run copies it alone beside its
scenario. Uploads live under ``sets/<sha256>`` with the layout MuJoCo gave them;
``library.json`` maps names to them. A scenario names a model as ``<name>.xml``.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Any

from services.agent import HttpError
from services.models import NAME

#: Largest model file the store keeps.
MAX_BYTES = 4 * 1024 * 1024
#: Wall seconds MuJoCo gets to load a model before the upload is refused.
LOAD_TIMEOUT_S = 120
#: The read-only example models in orrery's tree.
EXAMPLES = Path(__file__).resolve().parents[1] / "sim" / "mujoco_examples"
MODEL_FILE = "model.xml"
LAYOUT_FILE = "layout.json"


@dataclass(frozen=True)
class Resolved:
    """Where a run finds one model, and what its flight record keeps of it."""

    name: str
    library: str
    sha256: str
    path: Path

    def record(self) -> dict[str, str]:
        """Return the library and hash the flight record keeps."""
        return {"library": self.library, "sha256": self.sha256}


def check_text(data: bytes) -> list[str]:
    """Refusals for an upload before MuJoCo reads it: size, XML, and files it would need."""
    if len(data) > MAX_BYTES:
        return [f"the model is {len(data)} bytes; the most the store keeps is {MAX_BYTES}"]
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        return ["a model may not declare a DOCTYPE or entities"]
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        return [f"the file is not XML: {exc}"]
    if root.tag != "mujoco":
        return [f"a MuJoCo model's root element is <mujoco>, not <{root.tag}>"]
    problems = []
    if any(True for _ in root.iter("include")):
        problems.append("the model has an <include>; upload one file holding the whole model")
    named = sorted({f"<{e.tag} file={e.get('file')!r}>" for e in root.iter() if e.get("file")})
    if named:
        problems.append(
            "the model names other files, which a run does not carry: " + ", ".join(named)
        )
    return problems


def load_layout(path: Path) -> dict[str, Any]:
    """Load the model at ``path`` with MuJoCo in a child process; 422 with MuJoCo's error."""
    with tempfile.TemporaryDirectory(prefix="orrery-mjcf-") as scratch:
        out = Path(scratch) / LAYOUT_FILE
        try:
            done = subprocess.run(
                [sys.executable, "-m", "sim.mjcf_layout", str(path), "--out", str(out)],
                capture_output=True,
                text=True,
                timeout=LOAD_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise HttpError(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                f"MuJoCo did not load the model within {LOAD_TIMEOUT_S} s",
            ) from exc
        if done.returncode < 0:
            raise HttpError(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                f"MuJoCo crashed reading the model (signal {-done.returncode}), as the world "
                "would; check each element's attributes, such as every geom's size",
            )
        if done.returncode != 0 or not out.is_file():
            lines = [line for line in done.stderr.splitlines() if line.strip()]
            reason = lines[-1] if lines else f"the loader exited with status {done.returncode}"
            raise HttpError(HTTPStatus.UNPROCESSABLE_ENTITY, f"MuJoCo cannot load it: {reason}")
        return json.loads(out.read_text(encoding="utf-8"))


def _reach(geom: dict[str, Any]) -> float:
    """The radius of a sphere about a geom's centre that holds it."""
    size = geom["size"]
    kind = geom["type"]
    if kind == "sphere":
        return size[0]
    if kind == "capsule":
        return size[0] + size[1]
    if kind == "cylinder":
        return math.hypot(size[0], size[1])
    return math.sqrt(sum(v * v for v in size[:3]))


def summarize(layout: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """What the Models page shows of a layout, and the warnings for it."""
    geoms = layout["geoms"]
    drawn = [g for g in geoms if g["drawn"]]
    summary: dict[str, Any] = {
        "bodies": [b["name"] for b in layout["bodies"]],
        "geoms": len(geoms),
        "drawn": len(drawn),
        "joints": layout["joints"],
        "actuators": layout["actuators"],
        "sites": layout["sites"],
    }
    if drawn:
        low = [min(g["position"][i] - _reach(g) for g in drawn) for i in range(3)]
        high = [max(g["position"][i] + _reach(g) for g in drawn) for i in range(3)]
        summary["size_m"] = [round(h - lo, 4) for lo, h in zip(low, high, strict=True)]
    warnings = []
    world = layout.get("world_geoms", [])
    hidden = sorted({g["type"] for g in geoms if not g["drawn"]})
    hidden += [f"{kind} on the world body" for kind in sorted(set(world))]
    if hidden:
        count = len(geoms) - len(drawn) + len(world)
        verb = "is" if count == 1 else "are"
        warnings.append(
            f"{count} geom{'s' if count != 1 else ''} ({', '.join(hidden)}) {verb} "
            "not drawn in camera images"
        )
    if any(g["type"] == "capsule" for g in drawn):
        warnings.append(
            "capsules are drawn as cylinders, without their rounded ends, in camera images"
        )
    if not geoms and not world:
        warnings.append("the model has no geoms; cameras see nothing of it")
    return summary, warnings


class MjcfStore:
    """Uploaded models under ``root``, beside the examples in orrery's tree."""

    def __init__(self, root: Path, examples: Path = EXAMPLES) -> None:
        """Keep uploads under ``root``; read examples from ``examples``."""
        self.root = root
        self.examples = examples
        self.lock = threading.Lock()

    @property
    def _library_path(self) -> Path:
        return self.root / "library.json"

    def _library(self) -> dict[str, dict[str, Any]]:
        path = self._library_path
        if not path.is_file():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def _write_library(self, library: dict[str, dict[str, Any]]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", dir=self.root, suffix=".tmp", delete=False, encoding="utf-8"
        ) as out:
            json.dump(library, out, indent=2, sort_keys=True)
        os.replace(out.name, self._library_path)

    def _example_files(self) -> dict[str, Path]:
        if not self.examples.is_dir():
            return {}
        return {p.stem: p for p in sorted(self.examples.glob("*.xml")) if NAME.match(p.stem)}

    def _example_layout(self, path: Path) -> tuple[str, dict[str, Any]]:
        """An example's hash and layout, loaded once per content and cached under ``root``."""
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        cached = self.root / "examples" / f"{digest}.json"
        if cached.is_file():
            return digest, json.loads(cached.read_text(encoding="utf-8"))
        layout = load_layout(path)
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_text(json.dumps(layout), encoding="utf-8")
        return digest, layout

    def _example(self, name: str, path: Path) -> dict[str, Any]:
        try:
            digest, layout = self._example_layout(path)
        except HttpError as exc:
            return {
                "name": name,
                "library": "examples",
                "writable": False,
                "sha256": "",
                "summary": {},
                "warnings": [exc.message],
            }
        summary, warnings = summarize(layout)
        return {
            "name": name,
            "library": "examples",
            "writable": False,
            "sha256": digest,
            "summary": summary,
            "warnings": warnings,
        }

    def entries(self) -> list[dict[str, Any]]:
        """Return every model a scenario may name: uploads, then examples."""
        with self.lock:
            library = self._library()
        mine = [{"name": n, **library[n]} for n in sorted(library)]
        examples = [self._example(n, p) for n, p in self._example_files().items()]
        return mine + examples

    def _locate(self, name: str) -> tuple[str, str, Path]:
        """Return a model's library, hash and directory or file, refusing 404 when none."""
        with self.lock:
            library = self._library()
        if name in library:
            digest = library[name]["sha256"]
            return "mine", digest, self.root / "sets" / digest / MODEL_FILE
        examples = self._example_files()
        if name in examples:
            path = examples[name]
            return "examples", hashlib.sha256(path.read_bytes()).hexdigest(), path
        raise HttpError(HTTPStatus.NOT_FOUND, f"no MuJoCo model named {name!r}")

    def get(self, name: str) -> dict[str, Any]:
        """Return one model's description."""
        for model in self.entries():
            if model["name"] == name:
                return model
        raise HttpError(HTTPStatus.NOT_FOUND, f"no MuJoCo model named {name!r}")

    def file(self, name: str) -> Path:
        """Return the path of a model's XML."""
        return self._locate(name)[2]

    def layout(self, name: str) -> dict[str, Any]:
        """Return a model's layout at its starting pose, for the preview."""
        library, _, path = self._locate(name)
        if library == "examples":
            return self._example_layout(path)[1]
        return json.loads((path.parent / LAYOUT_FILE).read_text(encoding="utf-8"))

    def put(self, name: str, data: bytes) -> dict[str, Any]:
        """Check and store a model under ``name``, replacing any upload of that name."""
        if not NAME.match(name):
            raise HttpError(
                HTTPStatus.BAD_REQUEST,
                f"{name!r}: a model name is lower-case letters, digits, '_' and '-',"
                " starting with a letter",
            )
        if name in self._example_files():
            raise HttpError(HTTPStatus.CONFLICT, f"{name} is an example model; pick another name")
        problems = check_text(data)
        if problems:
            raise HttpError(HTTPStatus.UNPROCESSABLE_ENTITY, "; ".join(problems))
        digest = hashlib.sha256(data).hexdigest()
        self.root.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(dir=self.root, prefix=".set-"))
        try:
            (staging / MODEL_FILE).write_bytes(data)
            layout = load_layout(staging / MODEL_FILE)
            (staging / LAYOUT_FILE).write_text(json.dumps(layout), encoding="utf-8")
            summary, warnings = summarize(layout)
            with self.lock:
                target = self.root / "sets" / digest
                if not target.is_dir():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(staging, target)
                library = self._library()
                library[name] = {
                    "library": "mine",
                    "writable": True,
                    "sha256": digest,
                    "uploaded": time.time(),
                    "summary": summary,
                    "warnings": warnings,
                }
                self._write_library(library)
                self._collect(library)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        return {"name": name, **library[name]}

    def delete(self, name: str) -> None:
        """Remove an upload; examples are refused."""
        with self.lock:
            library = self._library()
            if name not in library:
                if name in self._example_files():
                    raise HttpError(HTTPStatus.CONFLICT, f"{name} is an example and stays")
                raise HttpError(HTTPStatus.NOT_FOUND, f"no MuJoCo model named {name!r}")
            del library[name]
            self._write_library(library)
            self._collect(library)

    def _collect(self, library: dict[str, dict[str, Any]]) -> None:
        """Remove sets no name points at; runs copy theirs, so none is in use."""
        sets = self.root / "sets"
        if not sets.is_dir():
            return
        kept = {entry["sha256"] for entry in library.values()}
        for directory in sets.iterdir():
            if directory.name not in kept:
                shutil.rmtree(directory, ignore_errors=True)

    def resolve(self, names: list[str]) -> list[Resolved]:
        """Return where each named model comes from, refusing 422 for names none has."""
        found, missing = [], []
        for name in dict.fromkeys(names):
            try:
                library, digest, path = self._locate(name)
            except HttpError:
                missing.append(name)
                continue
            found.append(Resolved(name, library, digest, path))
        if missing:
            raise HttpError(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                "no MuJoCo model named "
                + ", ".join(missing)
                + " in the model library; upload it on the Models page first",
            )
        return found
