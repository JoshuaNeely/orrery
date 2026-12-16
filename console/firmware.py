"""Predict, before launch, which spacecraft firmware a scenario needs rebuilt and why.

The prediction reproduces the provenance hash of ``scripts/firmware.sh`` with the
generated build inputs supplied as text, so it writes nothing into the tree a running
fleet uses. ``tests/test_console_firmware.py`` pins the two implementations together.

Hash, as ``firmware.sh`` computes it: sha256 over ``"<sha256>  <path>"`` lines for the
tracked ``cfs_mission/`` files (minus ``*.md`` and ``cfs.lock``) plus the vehicle's
app-list fragment, the store header and the build's app-list marker, sorted by path,
followed by ``cfs-pin <commit>``.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
import tempfile
import tomllib
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from codegen.emit_applist import render as render_applist
from codegen.emit_applist import vehicle_apps
from codegen.emit_startup import AppRow, StartupTableError, load_apps
from codegen.emit_store import StoreConfigError, store_rows
from codegen.emit_store import render as render_store
from sim.parts import Part, load_registry

DEFS = "cfs_mission/mission/orrery_defs"
STORE_HEADER = f"{DEFS}/inc/orrery_store.h"
_PIN = re.compile(r'^\s*commit\s*=\s*"([^"]*)"', re.MULTILINE)
_CHECKOUT = re.compile(r'^\s*checkout\s*=\s*"([^"]*)"', re.MULTILINE)

Status = Literal["current", "cached", "rebuild", "build", "blocked"]


class FirmwareError(RuntimeError):
    """The tree cannot be hashed: not a git checkout, or the cFS pin is unreadable."""


@dataclass
class VehiclePlan:
    """What launching one spacecraft will do to its firmware."""

    vehicle: str
    status: Status
    apps: list[str]
    predicted: str | None
    stamped: str | None
    reasons: list[str] = field(default_factory=list)
    apps_added: list[str] = field(default_factory=list)
    apps_removed: list[str] = field(default_factory=list)


@dataclass
class FirmwarePlan:
    """The firmware outlook for a whole scenario."""

    vehicles: list[VehiclePlan]
    cfs_pin: str | None
    core_fetched: bool
    notes: list[str] = field(default_factory=list)

    @property
    def needs_build(self) -> bool:
        """True when any spacecraft will compile before it boots."""
        return any(v.status in ("rebuild", "build") for v in self.vehicles)

    def to_json(self) -> dict[str, Any]:
        """Return the plan as JSON-ready data."""
        return {
            "vehicles": [asdict(v) for v in self.vehicles],
            "cfs_pin": self.cfs_pin,
            "core_fetched": self.core_fetched,
            "needs_build": self.needs_build,
            "notes": self.notes,
        }


class FirmwarePlanner:
    """Compute firmware provenance for scenario text against one orrery checkout."""

    def __init__(self, repo: Path) -> None:
        """Plan against the checkout at ``repo``."""
        self.repo = repo
        self._digests: dict[str, tuple[int, int, str]] = {}

    # ---- the provenance hash ---------------------------------------------------------

    def cfs_pin(self) -> str:
        """Return the pinned cFS commit from ``cfs.lock``."""
        lock = (self.repo / "cfs_mission" / "cfs.lock").read_text(encoding="utf-8")
        match = _PIN.search(lock)
        if match is None or len(match.group(1)) != 40:
            raise FirmwareError("cfs_mission/cfs.lock has no 40-character commit")
        return match.group(1)

    def tracked_inputs(self) -> list[str]:
        """Return the tracked ``cfs_mission/`` files the stamp covers."""
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(self.repo),
                "-c",
                "safe.directory=*",
                "ls-files",
                "-z",
                "--",
                "cfs_mission",
            ],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            raise FirmwareError(f"git ls-files failed: {proc.stderr.decode().strip()}")
        names = [n.decode() for n in proc.stdout.split(b"\0") if n]
        return [n for n in names if not n.endswith(".md") and n != "cfs_mission/cfs.lock"]

    def _file_digest(self, rel: str) -> str:
        path = self.repo / rel
        stat = path.stat()
        cached = self._digests.get(rel)
        if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
            return cached[2]
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        self._digests[rel] = (stat.st_mtime_ns, stat.st_size, digest)
        return digest

    def provenance(self, generated: Mapping[str, str]) -> str:
        """Return the stamp hash with ``generated`` (path -> text) standing in for files."""
        digests = {rel: self._file_digest(rel) for rel in self.tracked_inputs()}
        for rel, text in generated.items():
            digests[rel] = hashlib.sha256(text.encode("utf-8")).hexdigest()
        lines = [f"{digests[rel]}  {rel}" for rel in sorted(digests)]
        payload = "\n".join(lines) + "\n" + f"cfs-pin {self.cfs_pin()}\n"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def generated_inputs(vehicle: str, apps: list[str], store_header: str) -> dict[str, str]:
        """Return the generated files one vehicle's build hashes, as ``fleet.sh up`` writes them."""
        fragment = f"mission_applist_{vehicle}.cmake"
        return {
            f"{DEFS}/{fragment}": render_applist(apps, vehicle),
            STORE_HEADER: store_header,
            f"cfs_mission/mission/build-{vehicle}/orrery_applist_choice": f"{fragment}\n",
        }

    # ---- what is on disk -----------------------------------------------------------

    def build_dir(self, vehicle: str) -> Path:
        """Return the directory ``fleet.sh`` builds and mounts for ``vehicle``."""
        return self.repo / "cfs_mission" / "mission" / f"build-{vehicle}"

    def cache_dir(self, vehicle: str) -> Path:
        """Return where ``scripts/firmware_cache.sh`` keeps the vehicle's earlier builds."""
        return self.repo / "cfs_mission" / "mission" / "firmware-cache" / vehicle

    def stamped(self, vehicle: str) -> str | None:
        """Return the stamp of the vehicle's existing build, or None when it has none."""
        return self._stamp_of(self.build_dir(vehicle))

    def cached(self, vehicle: str, stamp: str) -> bool:
        """True when a finished build with ``stamp`` waits in the vehicle's cache."""
        return self._stamp_of(self.cache_dir(vehicle) / stamp) == stamp

    @staticmethod
    def _stamp_of(build: Path) -> str | None:
        stamp = build / "orrery_firmware.sha"
        if not (build / "exe" / "cpu1" / "core-cpu1").is_file() or not stamp.is_file():
            return None
        return stamp.read_text(encoding="utf-8").split("\n", 1)[0].strip() or None

    def mission_apps(self) -> set[str]:
        """Return the orrery-owned apps, the only ones a build prunes when they leave its list."""
        root = self.repo / "cfs_mission" / "mission" / "apps"
        return {p.name for p in root.iterdir() if p.is_dir()} if root.is_dir() else set()

    def built_apps(self, vehicle: str) -> set[str] | None:
        """Return the orrery apps compiled into the vehicle's build, or None if unknown."""
        apps_dir = self.build_dir(vehicle) / "native" / "default_cpu1" / "apps"
        if not apps_dir.is_dir():
            return None
        mission_apps = self.mission_apps()
        return {p.name for p in apps_dir.iterdir() if p.is_dir() and p.name in mission_apps}

    def core_fetched(self) -> bool:
        """True when the cFS core on disk is checked out at the pin."""
        lock = (self.repo / "cfs_mission" / "cfs.lock").read_text(encoding="utf-8")
        match = _CHECKOUT.search(lock)
        checkout = self.repo / (match.group(1) if match else "cfs_mission/cFS")
        proc = subprocess.run(
            ["git", "-C", str(checkout), "-c", "safe.directory=*", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
        try:
            return proc.returncode == 0 and proc.stdout.strip() == self.cfs_pin()
        except FirmwareError:
            return False

    # ---- the plan ------------------------------------------------------------------

    def plan(self, text: str, stem: str, scratch: Path) -> FirmwarePlan:
        """Return the firmware plan for scenario text launched as ``<stem>.toml``."""
        doc = tomllib.loads(text)
        names = [str(s.get("name")) for s in doc.get("spacecraft", []) if isinstance(s, Mapping)]
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="plan-", dir=scratch) as tmp:
            path = Path(tmp) / f"{stem}.toml"
            path.write_text(text, encoding="utf-8")
            parts = load_registry()
            apps_registry = load_apps()
            notes: list[str] = []
            rows: list[tuple[str, str, int, int]] = []
            try:
                rows = store_rows(path, parts)
                header: str | None = render_store(rows, path.name)
            except StoreConfigError as exc:
                header = None
                notes.append(f"store sizes: {exc}")
            vehicles: list[VehiclePlan] = []
            for vehicle in names:
                vehicles.append(self._vehicle_plan(vehicle, path, apps_registry, parts, header))
        pin: str | None
        try:
            pin = self.cfs_pin()
        except FirmwareError as exc:
            pin = None
            notes.append(str(exc))
        core = self.core_fetched()
        if not core:
            notes.append("the pinned cFS core is not fetched yet: the first build fetches it")
        if len(names) > 1 and rows:
            notes.append(
                "the store header lists every spacecraft's [[store]] rows, so a store change"
                " on one spacecraft rebuilds them all"
            )
        return FirmwarePlan(vehicles=vehicles, cfs_pin=pin, core_fetched=core, notes=notes)

    def _vehicle_plan(
        self,
        vehicle: str,
        path: Path,
        apps_registry: list[AppRow],
        parts: list[Part],
        header: str | None,
    ) -> VehiclePlan:
        try:
            apps = vehicle_apps(apps_registry, parts, path, vehicle)
        except StartupTableError as exc:
            return VehiclePlan(vehicle, "blocked", [], None, None, [str(exc)])
        if header is None:
            return VehiclePlan(vehicle, "blocked", apps, None, None, ["store sizes are invalid"])
        predicted = self.provenance(self.generated_inputs(vehicle, apps, header))
        stamped = self.stamped(vehicle)
        plan = VehiclePlan(vehicle, "current", apps, predicted, stamped)
        if stamped != predicted and self.cached(vehicle, predicted):
            plan.status = "cached"
            plan.reasons.append("built for these inputs before: launching swaps that build in")
            return plan
        if stamped is None:
            plan.status = "build"
            plan.reasons.append("never built on this machine")
            return plan
        if stamped == predicted:
            return plan
        plan.status = "rebuild"
        built = self.built_apps(vehicle)
        wanted = set(apps) & self.mission_apps()
        if built is not None:
            plan.apps_added = sorted(wanted - built)
            plan.apps_removed = sorted(built - wanted)
        if plan.apps_added or plan.apps_removed:
            change = ", ".join(
                [f"+{a}" for a in plan.apps_added] + [f"-{a}" for a in plan.apps_removed]
            )
            plan.reasons.append(f"app set changes ({change})")
        else:
            plan.reasons.append(
                "store sizes, the scenario file name or flight-software sources differ from"
                " the last build"
            )
        return plan
