"""The MuJoCo model library: checked by loading, laid out for the preview, pinned per run."""

from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi.testclient import TestClient

from console.validation import validate_text
from control.api import create_app
from control.backend import ServicesBackend
from control.plan import PlanError, plan_scenario
from services import mjcf, world
from services.agent import HttpError, Process, Request

REPO = Path(__file__).resolve().parents[1]
SCENARIOS = REPO / "sim" / "scenarios"
ARMS = REPO / "sim" / "mujoco_examples" / "thruster_arms.xml"
#: A rod turned 45 deg about +y with a ball at its +x end, and a child turned 90 deg about +z.
ROD = b"""<mujoco>
  <worldbody>
    <body name="rod" pos="0 0 1">
      <freejoint/>
      <geom type="box" size="0.6 0.04 0.04" axisangle="0 1 0 45" rgba="0.2 0.6 0.9 1"/>
      <geom type="sphere" size="0.08" pos="0.4243 0 -0.4243" rgba="0.9 0.2 0.2 1"/>
      <body name="arm" pos="1 0 0" axisangle="0 0 1 90">
        <joint name="swing" type="hinge" axis="0 0 1"/>
        <geom type="capsule" size="0.05 0.5" pos="0.5 0 0" euler="0 90 0"/>
      </body>
    </body>
  </worldbody>
  <actuator><motor name="drive" joint="swing"/></actuator>
</mujoco>
"""
MUJOCO_SECTION = """
[[mujoco]]
name = "arms"
model = "{model}"

[[mujoco.bodies]]
name = "hub"

[mujoco.bodies.orbit]
type = "rv"

[mujoco.bodies.orbit.rv]
position = [7.0e6, 0.0, 20.0]
velocity = [0.0, 7546.1, 0.0]

[[mujoco.bodies]]
name = "station"

[mujoco.bodies.orbit]
type = "rv"

[mujoco.bodies.orbit.rv]
position = [7.0e6, 0.0, 25.0]
velocity = [0.0, 7546.1, 0.0]
"""


def _store(tmp_path: Path) -> mjcf.MjcfStore:
    return mjcf.MjcfStore(tmp_path / "mujoco")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (b"<mujoco><include file='arm.xml'/></mujoco>", "has an <include>"),
        (b"<mujoco><asset><mesh file='a.stl'/></asset></mujoco>", "<mesh file='a.stl'>"),
        (b"<robot/>", "root element is <mujoco>, not <robot>"),
        (b"<!DOCTYPE m [<!ENTITY a 'b'>]><mujoco/>", "DOCTYPE or entities"),
        (b"mujoco", "not XML"),
        (b"<mujoco>" + b" " * mjcf.MAX_BYTES + b"</mujoco>", "the most the store keeps"),
    ],
)
def test_a_model_a_run_cannot_carry_is_refused_before_loading(text: bytes, expected: str) -> None:
    """Includes, other files, other roots, entities, non-XML and oversized files are refused."""
    problems = mjcf.check_text(text)
    assert any(expected in p for p in problems), problems


def test_the_layout_places_every_geom_in_the_model_frame(tmp_path: Path) -> None:
    """Geom offsets and turns compose with their body's pose, nested bodies included."""
    model = tmp_path / "rod.xml"
    model.write_bytes(ROD)
    layout = mjcf.load_layout(model)
    geoms = layout["geoms"]
    assert [(g["body"], g["type"]) for g in geoms] == [
        ("rod", "box"),
        ("rod", "sphere"),
        ("arm", "capsule"),
    ], geoms
    half = math.sqrt(0.5)
    box, ball, capsule = geoms
    assert box["position"] == pytest.approx([0.0, 0.0, 1.0], abs=1e-6)
    turn = math.radians(22.5)
    assert box["quaternion"] == pytest.approx([math.cos(turn), 0, math.sin(turn), 0], abs=1e-4)
    assert ball["position"] == pytest.approx([0.4243, 0.0, 1.0 - 0.4243], abs=1e-4)
    assert ball["rgba"] == pytest.approx([0.9, 0.2, 0.2, 1.0], abs=1e-6)
    # The arm is turned 90 deg about +z, so its body +x is the model's +y.
    assert capsule["position"] == pytest.approx([1.0, 0.5, 1.0], abs=1e-6), capsule
    assert all(g["drawn"] for g in geoms)
    assert {b["name"]: b["parent"] for b in layout["bodies"]} == {"rod": "world", "arm": "rod"}
    arm = next(b for b in layout["bodies"] if b["name"] == "arm")
    assert arm["quaternion"] == pytest.approx([half, 0, 0, half], abs=1e-6), arm
    assert layout["joints"] == ["swing"] and layout["actuators"] == ["drive"]


def test_a_model_mujoco_refuses_comes_back_with_its_error(tmp_path: Path) -> None:
    """MuJoCo's own message is the refusal; nothing is stored."""
    store = _store(tmp_path)
    bad = b"<mujoco><worldbody><body><joint type='bogus'/></body></worldbody></mujoco>"
    with pytest.raises(HttpError) as refused:
        store.put("bogus", bad)
    assert refused.value.status == 422
    assert "MuJoCo cannot load it" in refused.value.message
    assert "invalid keyword: 'bogus'" in refused.value.message, refused.value.message
    assert [m["name"] for m in store.entries()] == ["thruster_arms"]


def test_the_library_lists_uploads_then_examples_with_their_summary(tmp_path: Path) -> None:
    """An upload is listed before the examples, with its bodies, names and extent."""
    store = _store(tmp_path)
    stored = store.put("rod", ROD)
    assert stored["sha256"] == hashlib.sha256(ROD).hexdigest()
    entries = store.entries()
    assert [(m["name"], m["library"]) for m in entries] == [
        ("rod", "mine"),
        ("thruster_arms", "examples"),
    ]
    rod = entries[0]["summary"]
    assert rod["bodies"] == ["rod", "arm"] and rod["drawn"] == 3, rod
    assert rod["actuators"] == ["drive"] and rod["joints"] == ["swing"]
    assert len(rod["size_m"]) == 3 and all(v > 0 for v in rod["size_m"]), rod
    arms = entries[1]["summary"]
    assert "station" in arms["bodies"] and "thrust_1" in arms["actuators"], arms
    assert store.layout("rod")["geoms"][0]["type"] == "box"
    assert store.file("thruster_arms") == ARMS


def test_geoms_the_renderer_never_draws_are_warned_of(tmp_path: Path) -> None:
    """A plane on the world body is not drawn and a capsule loses its ends; the upload says so."""
    store = _store(tmp_path)
    plane = ROD.replace(
        b'<body name="rod"', b'<geom type="plane" size="1 1 0.1"/>\n    <body name="rod"'
    )
    stored = store.put("floor", plane)
    expected = "1 geom (plane on the world body) is not drawn in camera images"
    capsules = "capsules are drawn as cylinders, without their rounded ends, in camera images"
    assert stored["warnings"] == [expected, capsules], stored


def test_replacing_and_deleting_an_upload_keep_only_named_sets(tmp_path: Path) -> None:
    """A replaced or deleted upload's set is removed; an example cannot be either."""
    store = _store(tmp_path)
    first = store.put("rod", ROD)["sha256"]
    second = store.put("rod", ROD.replace(b"0.08", b"0.09"))["sha256"]
    sets = tmp_path / "mujoco" / "sets"
    assert sorted(p.name for p in sets.iterdir()) == [second], first
    store.delete("rod")
    assert list(sets.iterdir()) == []
    for change in (lambda: store.put("thruster_arms", ROD), lambda: store.delete("thruster_arms")):
        with pytest.raises(HttpError) as refused:
            change()
        assert refused.value.status == 409


def test_resolving_a_name_the_library_lacks_names_it(tmp_path: Path) -> None:
    """A run naming a missing model is refused with every missing name."""
    with pytest.raises(HttpError) as refused:
        _store(tmp_path).resolve(["thruster_arms", "ghost", "spectre"])
    assert refused.value.status == 422
    assert "ghost, spectre" in refused.value.message, refused.value.message


class Sleeper(Process):
    """A Process that sleeps whatever it was asked to run."""

    def __init__(self, name: str, argv: list[str], **kwargs: Any) -> None:  # noqa: ANN401
        """Run a sleeper in place of ``argv``."""
        super().__init__(name, [sys.executable, "-c", "import time; time.sleep(60)"], **kwargs)


def _world(tmp_path: Path) -> world.World:
    return world.World(world.Settings(work=tmp_path / "world", host="127.0.0.1", port=0))


def test_a_run_copies_its_models_beside_its_scenario(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each named model lands as ``<name>.xml`` next to the scenario, pinned by hash."""
    monkeypatch.setattr(world, "Process", Sleeper)
    host = _world(tmp_path)
    host.mujoco.put("rod", ROD)
    models = ["rod", "thruster_arms"]
    body = {"stem": "arms", "scenario": "", "vehicles": [], "mujoco_models": models}
    try:
        state = host.start("r1", body)
        root = tmp_path / "world" / "runs" / "r1"
        assert (root / "rod.xml").read_bytes() == ROD
        assert (root / "thruster_arms.xml").read_bytes() == ARMS.read_bytes()
        assert state["mujoco"] == {
            "rod": {"library": "mine", "sha256": hashlib.sha256(ROD).hexdigest()},
            "thruster_arms": {
                "library": "examples",
                "sha256": hashlib.sha256(ARMS.read_bytes()).hexdigest(),
            },
        }
    finally:
        host.reset()


def test_a_run_naming_a_missing_model_starts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``PUT /runs/<id>`` answers 422 naming the model, before any process starts."""
    monkeypatch.setattr(world, "Process", Sleeper)
    host = _world(tmp_path)
    body = json.dumps({"stem": "arms", "scenario": "", "vehicles": [], "mujoco_models": ["ghost"]})
    reply = world.build_server(host).dispatch(Request("PUT", "/runs/r1", {}, {}, body.encode(), {}))
    assert reply.status == 422 and "ghost" in reply.json["error"], reply.json
    assert host.runs == {}


def _scenario(tmp_path: Path, model: str) -> Path:
    path = tmp_path / "arms.toml"
    text = (SCENARIOS / "chief.toml").read_text(encoding="utf-8")
    path.write_text(text + MUJOCO_SECTION.format(model=model), encoding="utf-8")
    return path


def test_the_plan_names_each_scene_model_once(tmp_path: Path) -> None:
    """``model = "<name>.xml"`` puts the library name in the plan for the world to pin."""
    assert plan_scenario(_scenario(tmp_path, "thruster_arms.xml")).mujoco_models == [
        "thruster_arms"
    ]


@pytest.mark.parametrize("model", ["models/thruster_arms.xml", "/srv/arms.xml", "Arms.xml"])
def test_a_scene_model_given_as_a_path_does_not_plan(tmp_path: Path, model: str) -> None:
    """A path or a name outside the library's rule is refused with the form it takes."""
    with pytest.raises(PlanError, match=r'named as "<name>\.xml"'):
        plan_scenario(_scenario(tmp_path, model))


def test_the_console_marks_a_scene_model_given_as_a_path(tmp_path: Path) -> None:
    """The editor shows the refusal on the scene's ``model`` field."""
    text = _scenario(tmp_path, "models/arms.xml").read_text(encoding="utf-8")
    report = validate_text(text, stem="arms", scratch=tmp_path / "scratch")
    marked = [d for d in report.diagnostics if d.path == ["mujoco", 0, "model"]]
    assert marked and 'named as "<name>.xml"' in marked[0].message, report.diagnostics
    clean = validate_text(
        _scenario(tmp_path, "thruster_arms.xml").read_text(encoding="utf-8"),
        stem="arms",
        scratch=tmp_path / "scratch",
    )
    assert not [d for d in clean.diagnostics if d.path and d.path[0] == "mujoco"], clean


def test_control_relays_the_library_to_the_world_service(tmp_path: Path) -> None:
    """An upload, a listing, a layout, the XML and a refusal pass through control as sent."""
    from tests.test_control_api import FakeBackend, _settings

    server = world.build_server(_world(tmp_path))

    def handle(request: httpx.Request) -> httpx.Response:
        reply = server.dispatch(
            Request(request.method, request.url.path, {}, {}, request.read(), {})
        )
        content = reply.file.read_bytes() if reply.file is not None else json.dumps(reply.json)
        return httpx.Response(
            reply.status, content=content, headers={"content-type": reply.content_type}
        )

    app = create_app(_settings(tmp_path), cast(ServicesBackend, FakeBackend()))
    app.state.mujoco_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handle), base_url="http://world.invalid"
    )
    with TestClient(app) as client:
        stored = client.put("/api/mujoco/rod", json={"xml": ROD.decode()})
        assert stored.status_code == 200, stored.text
        names = [m["name"] for m in client.get("/api/mujoco").json()["models"]]
        assert names == ["rod", "thruster_arms"], names
        layout = client.get("/api/mujoco/rod/layout").json()
        assert [g["type"] for g in layout["geoms"]] == ["box", "sphere", "capsule"]
        xml = client.get("/api/mujoco/rod/model.xml")
        assert xml.content == ROD and xml.headers["content-type"] == "application/xml"
        refused = client.put("/api/mujoco/thruster_arms", json={"xml": ROD.decode()})
        assert refused.status_code == 409 and "example" in refused.json()["detail"]
        assert client.delete("/api/mujoco/rod").status_code == 200
