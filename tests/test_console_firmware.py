"""The console's firmware plan: what launching a scenario builds, asked of the firmware service."""

from __future__ import annotations

import json
from collections.abc import Set as AbstractSet
from pathlib import Path

import httpx

from console.firmware import FirmwarePlanner
from services.firmware import applist_apps

REPO = Path(__file__).resolve().parent.parent
PAIR_CAM = (REPO / "sim" / "scenarios" / "pair_cam.toml").read_text(encoding="utf-8")
PIN = "088b2fa828db9ff7e00733f1908e0eeb59f66ce3"


class FakeFirmware:
    """A firmware service whose store holds the builds named in ``stored`` and ``last``."""

    def __init__(self, *, stored: AbstractSet[str] = frozenset(), last: dict | None = None) -> None:
        """``stored`` lists vehicles whose current inputs are built; ``last`` their newest build."""
        self.stored = stored
        self.last = last or {}
        self.asked: list[dict[str, str]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        """Answer /health and /stamps."""
        if request.url.path == "/health":
            return httpx.Response(200, json={"ok": True, "cfs_pin": PIN})
        body = json.loads(request.content)
        self.asked.append(body)
        vehicle = body["vehicle"]
        return httpx.Response(
            200,
            json={
                "vehicle": vehicle,
                "stamp": f"{len(applist_apps(body['applist'])):064x}",
                "stored": vehicle in self.stored,
                "apps": applist_apps(body["applist"]),
                "last": self.last.get(vehicle),
            },
        )


def _planner(service: FakeFirmware) -> FirmwarePlanner:
    client = httpx.Client(transport=httpx.MockTransport(service.handle))
    return FirmwarePlanner("http://firmware.invalid:8480", client)


def test_a_stored_build_is_current(tmp_path: Path) -> None:
    """A spacecraft whose inputs the store already holds builds nothing at launch."""
    plan = _planner(FakeFirmware(stored={"chief", "deputy"})).plan(PAIR_CAM, "pair_cam", tmp_path)
    assert [v.status for v in plan.vehicles] == ["current", "current"]
    assert not plan.needs_build
    assert plan.cfs_pin == PIN and plan.core_fetched


def test_a_spacecraft_never_built_plans_a_first_build(tmp_path: Path) -> None:
    """With no earlier build of the spacecraft, the plan is a build, not a rebuild."""
    plan = _planner(FakeFirmware(stored={"chief"})).plan(PAIR_CAM, "pair_cam", tmp_path)
    by_name = {v.vehicle: v for v in plan.vehicles}
    assert by_name["deputy"].status == "build", by_name["deputy"]
    assert by_name["deputy"].reasons == ["never built"]
    assert plan.needs_build


def test_adding_a_camera_names_the_woken_app(tmp_path: Path) -> None:
    """A camera on a spacecraft whose last build lacked cam explains the rebuild as '+cam'."""
    last = {"chief": {"stamp": "0" * 64, "apps": ["fcs", "gs_tcp", "bsk_link"]}}
    plan = _planner(FakeFirmware(last=last)).plan(PAIR_CAM, "pair_cam", tmp_path)
    chief = next(v for v in plan.vehicles if v.vehicle == "chief")
    assert chief.status == "rebuild", chief
    assert "cam" in chief.apps_added
    assert chief.stamped == "0" * 64


def test_the_service_hears_each_spacecraft_s_own_inputs(tmp_path: Path) -> None:
    """Each spacecraft is asked about with its own app list and the scenario's store header."""
    service = FakeFirmware()
    _planner(service).plan(PAIR_CAM, "pair_cam", tmp_path)
    by_name = {body["vehicle"]: body for body in service.asked}
    assert set(by_name) == {"chief", "deputy"}
    assert "cam" in applist_apps(by_name["chief"]["applist"])
    assert "cam" not in applist_apps(by_name["deputy"]["applist"])
    assert by_name["chief"]["store_header"] == by_name["deputy"]["store_header"]


def test_no_firmware_service_blocks_every_spacecraft_and_says_why(tmp_path: Path) -> None:
    """When the service does not answer, the plan blocks rather than guessing."""

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    planner = FirmwarePlanner(
        "http://firmware.invalid:8480", httpx.Client(transport=httpx.MockTransport(refuse))
    )
    plan = planner.plan(PAIR_CAM, "pair_cam", tmp_path)
    assert {v.status for v in plan.vehicles} == {"blocked"}
    assert any("does not answer" in note for note in plan.notes), plan.notes
