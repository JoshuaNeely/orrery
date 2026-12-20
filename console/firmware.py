"""Predict, before launch, which spacecraft firmware a scenario needs built and why.

The firmware service is the authority on stamps: the console derives each spacecraft's
generated inputs (``control/plan.py``) and asks the service whether its store holds a
build for them, and what it last built for that spacecraft.
"""

from __future__ import annotations

import tempfile
import tomllib
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import httpx

from codegen.emit_applist import render as render_applist
from codegen.emit_applist import vehicle_apps
from codegen.emit_startup import StartupTableError, load_apps
from codegen.emit_store import StoreConfigError, store_rows
from codegen.emit_store import render as render_store
from codegen.emit_tables import vehicle_header
from sim.fsw_tables import TableError
from sim.pack_section import PackSectionError
from sim.pack_section import sections as pack_sections
from sim.parts import load_registry

Status = Literal["current", "rebuild", "build", "blocked"]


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
    """Ask the firmware service what launching scenario text would build."""

    def __init__(self, firmware_url: str, client: httpx.Client | None = None) -> None:
        """Ask the service at ``firmware_url``."""
        self.url = firmware_url.rstrip("/")
        self.client = client or httpx.Client(timeout=30)

    def _health(self) -> dict[str, Any] | None:
        try:
            response = self.client.get(f"{self.url}/health", timeout=5)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError):
            return None

    def plan(self, text: str, stem: str, scratch: Path) -> FirmwarePlan:
        """Return the firmware plan for scenario text launched as ``<stem>.toml``."""
        doc = tomllib.loads(text)
        names = [str(s.get("name")) for s in doc.get("spacecraft", []) if isinstance(s, Mapping)]
        scratch.mkdir(parents=True, exist_ok=True)
        notes: list[str] = []
        health = self._health()
        if health is None:
            notes.append(f"the firmware service does not answer at {self.url}")
        elif not health.get("ok"):
            notes.append("the firmware service's cFS core is not the pinned one")
        with tempfile.TemporaryDirectory(prefix="plan-", dir=scratch) as tmp:
            path = Path(tmp) / f"{stem}.toml"
            path.write_text(text, encoding="utf-8")
            parts = load_registry()
            registry = load_apps()
            rows: list[tuple[str, str, int, int]] = []
            try:
                rows = store_rows(path, parts)
                header: str | None = render_store(rows, path.name)
            except StoreConfigError as exc:
                header = None
                notes.append(f"store sizes: {exc}")
            vehicles = []
            try:
                packs = pack_sections(doc)
            except PackSectionError as exc:
                packs = {}
                notes.append(str(exc))
            for name in names:
                if name in packs:
                    vehicles.append(
                        VehiclePlan(name, "current", [], None, None, [f"flies pack {packs[name]}"])
                    )
                    continue
                try:
                    apps = vehicle_apps(registry, parts, path, name)
                except StartupTableError as exc:
                    vehicles.append(VehiclePlan(name, "blocked", [], None, None, [str(exc)]))
                    continue
                if header is None:
                    vehicles.append(
                        VehiclePlan(name, "blocked", apps, None, None, ["store sizes are invalid"])
                    )
                    continue
                try:
                    tables = vehicle_header(path, name)
                except TableError as exc:
                    vehicles.append(VehiclePlan(name, "blocked", apps, None, None, [str(exc)]))
                    continue
                vehicles.append(self._vehicle(name, apps, header, tables, health is not None))
        if len(names) > 1 and rows:
            notes.append(
                "the store header lists every spacecraft's [[store]] rows, so a store change"
                " on one spacecraft rebuilds them all"
            )
        return FirmwarePlan(
            vehicles=vehicles,
            cfs_pin=health.get("cfs_pin") if health else None,
            core_fetched=bool(health and health.get("ok")),
            notes=notes,
        )

    def _vehicle(
        self, name: str, apps: list[str], header: str, tables: str, reachable: bool
    ) -> VehiclePlan:
        if not reachable:
            return VehiclePlan(name, "blocked", apps, None, None, ["no firmware service"])
        body = {
            "vehicle": name,
            "applist": render_applist(apps, name),
            "store_header": header,
            "tables_header": tables,
        }
        try:
            response = self.client.post(f"{self.url}/stamps", json=body)
            response.raise_for_status()
            answer = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            return VehiclePlan(name, "blocked", apps, None, None, [f"firmware service: {exc}"])
        last = answer.get("last") or {}
        plan = VehiclePlan(name, "current", apps, answer["stamp"], last.get("stamp"))
        if answer.get("stored"):
            return plan
        if not last:
            plan.status = "build"
            plan.reasons.append("never built")
            return plan
        plan.status = "rebuild"
        built, wanted = set(last.get("apps", [])), set(apps)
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
