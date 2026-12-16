"""compose.yml service contract.

Covers container names, host ids, init dependencies, volumes, host networking and no COSMOS.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
DOC = yaml.safe_load((REPO / "compose.yml").read_text())
SERVICES = DOC["services"]
ENGINE = {"sync", "truth-chief", "truth-deputy", "world"}
# compose.yml requires the host ids, so real-parser calls pass them as scripts/fleet.sh does.
IDS = {**os.environ, "ORRERY_UID": str(os.getuid()), "ORRERY_GID": str(os.getgid())}
NO_IDS = {k: v for k, v in os.environ.items() if k not in ("ORRERY_UID", "ORRERY_GID")}


def _compose_available() -> bool:
    """Whether ``docker compose`` runs on this host."""
    if shutil.which("docker") is None:
        return False
    probe = subprocess.run(
        ["docker", "compose", "version"], capture_output=True, check=False, timeout=30
    )
    return probe.returncode == 0


needs_compose = pytest.mark.skipif(
    not _compose_available(), reason="docker compose is not available on this host"
)


def requires_host_ids(user: str) -> bool:
    """Return whether a service `user` requires the host ids with no root fallback."""
    return ":?" in user and ":-0" not in user


def test_the_shipped_services_are_the_pair_stack() -> None:
    """compose.yml defines two init services, chief/deputy pairs, the world and the renderer."""
    assert set(SERVICES) == {
        "mission",
        "sync",
        "chief",
        "deputy",
        "truth-chief",
        "truth-deputy",
        "world",
        "render",
    }


def test_the_cold_start_lives_in_this_document() -> None:
    """Both images build from their Dockerfiles and both init services finish first."""
    assert SERVICES["mission"]["build"]["dockerfile"] == "cfs.Dockerfile"
    assert SERVICES["sync"]["build"]["dockerfile"] == "basilisk.Dockerfile"
    mission_cmd = SERVICES["mission"]["command"]
    assert mission_cmd[:2] == ["bash", "-c"] and len(mission_cmd) == 3
    for step in ("scripts/fetch_cfs.sh", "./build.sh"):
        assert step in mission_cmd[2]
    done = {"condition": "service_completed_successfully"}
    for name in ("chief", "deputy"):
        assert SERVICES[name]["depends_on"] == {"mission": done}, name
    for name in ("truth-chief", "truth-deputy", "world"):
        assert SERVICES[name]["depends_on"] == {"sync": done}, name
    # The mission build writes into the checkout, so it runs as the host user.
    assert requires_host_ids(SERVICES["mission"]["user"]), "a root mission build is root-owned"


def test_container_names_follow_the_convention_the_stack_sweeps_on() -> None:
    """Every container the fleet owns is named orrery-*."""
    for svc in SERVICES.values():
        assert str(svc["container_name"]).startswith("orrery-")
    assert SERVICES["world"]["container_name"] == "orrery-world"


def test_the_resolver_is_the_only_root_and_its_chain_reaches_bash_whole() -> None:
    """Only sync runs as root, as one `bash -c` script; every other service requires host ids.

    A string command on an image without ENTRYPOINT is argv, so an `a && b` chain would not run.
    """
    sync = SERVICES["sync"]
    assert sync["user"] == "0:0"
    assert "depends_on" not in sync
    cmd = sync["command"]
    assert isinstance(cmd, list) and cmd[:2] == ["bash", "-c"] and len(cmd) == 3
    for step in ("uv sync --frozen", "edslink/build.sh", "chown -R"):
        assert step in cmd[2]
    for name in set(SERVICES) - {"sync"}:
        assert requires_host_ids(SERVICES[name]["user"]), name
    for name in ENGINE - {"sync"}:
        assert SERVICES[name]["depends_on"] == {
            "sync": {"condition": "service_completed_successfully"}
        }, name


def test_ports_arrive_through_the_environment_with_stock_defaults() -> None:
    """fleet.sh exports the derived port numbers; the file defaults to pair_ops."""
    env = SERVICES["chief"]["environment"]
    assert env["ORRERY_TLM_PORT"] == "${CHIEF_TLM:-5050}"
    assert env["ORRERY_ZMQ_SENSOR_ENDPOINT"] == "tcp://127.0.0.1:${CHIEF_SENSOR:-5580}"
    env = SERVICES["deputy"]["environment"]
    assert env["ORRERY_TLM_PORT"] == "${DEPUTY_TLM:-5052}"
    assert env["ORRERY_ZMQ_CMD_ENDPOINT"] == "tcp://127.0.0.1:${DEPUTY_CMD:-5601}"


def test_the_world_takes_scenario_duration_and_equipment_knobs_from_the_environment() -> None:
    """The world command takes scenario, duration, pace and equipment args from the environment."""
    cmd = SERVICES["world"]["command"]
    assert "${ORRERY_SCENARIO:-/work/sim/scenarios/pair_ops.toml}" in cmd
    assert "--duration ${ORRERY_DURATION:-600}" in cmd
    # Unset means 1x pace; empty runs unpaced (scripts/mission.sh).
    # `${VAR:-x}` would treat empty as unset.
    assert "--zmq ${ORRERY_PACE_ARG---pace}" in cmd
    assert "${ORRERY_EQUIPMENT_ARGS:-}" in cmd


def test_the_scene_generator_is_composed_from_the_pin() -> None:
    """`render` builds from render.Dockerfile, binds the scene socket, and nothing depends on it."""
    render = SERVICES["render"]
    assert render["image"] == "orrery-render:dev"
    assert render["build"]["dockerfile"] == "render.Dockerfile"
    assert render["network_mode"] == "host"
    assert "depends_on" not in render, "the fleet stages the generator; nothing waits on its bind"
    assert "profiles" not in render, (
        "a camera world asks for the service, it is not hidden behind one"
    )
    assert render["command"][:2] == ["--bind", "tcp://127.0.0.1:${CHIEF_VIZ:-5556}"]
    assert render["command"][2:] == ["--assets", "/opt/scryer/assets"]
    assert any(v.endswith(":/state") for v in render["volumes"]), (
        "a harness that asks for the frames it was served reads them back from /state"
    )
    text = (REPO / "compose.yml").read_text()
    # No Vizard image, X server or profile.
    for retired in ("orrery-viz", "viz.Dockerfile", "xvfb-run", "Xvfb", "profiles:"):
        assert retired not in text, f"{retired} belongs to the renderer that used to live here"
    world = SERVICES["world"]["environment"]
    assert world["ORRERY_RENDERER_RECORD"] == "${ORRERY_RENDERER_RECORD:-}"


def test_the_render_image_builds_the_generator_the_lock_pins() -> None:
    """render.Dockerfile is two-stage, ships the Vulkan loader and Mesa ICD; GPUs use overlays."""
    text = (REPO / "docker" / "render.Dockerfile").read_text()
    assert text.count("FROM ") == 2, "the Rust toolchain stays out of the layer every seat pulls"
    assert "mesa-vulkan-drivers" in text, "no GPU is a working configuration, not a refusal"
    assert "libvulkan1" in text, "the loader is what makes the binary runnable at all"
    assert "cargo build --release --locked" in text, "the crate's own Cargo.lock is the build"
    assert 'ENTRYPOINT ["/usr/local/bin/scryer"]' in text
    for device in ("docker/render-dri.yml", "docker/render-nvidia.yml"):
        assert (REPO / device).is_file(), f"{device} is how a seat asks for its own GPU"


def test_the_staged_renderer_is_swept_whatever_runs_it() -> None:
    """scripts/renderer.sh stages and tears down the renderer for both host and container backends.

    Readiness comes from `ss -tln`, because a probe connection would be taken as the world.
    """
    script = (REPO / "scripts" / "renderer.sh").read_text()
    assert r"\[\[camera\]\]" in script, "a world without a camera stages no renderer"
    assert "already has a listener" in script, "a squatter on the scene socket is refused"
    assert "/dev/tcp" not in script, "no probe connection: the socket is OURS to bind"
    assert "ss -tln" in script, "readiness is our own bind, read from the socket table"
    assert "fleet_${stem}_renderer.pid" in script, "orrery owns the pid it starts"
    assert "fleet_${stem}_renderer.json" in script, "what ran is written where /state reaches it"
    assert "${file%.pid}.json" in script, "the cleanup removes a record whose renderer exited"
    assert "cargo build --release -p scryer" in script, "a cold machine gets the fixing command"
    assert '--bind "tcp://127.0.0.1:$PORT"' in script, "the URI is colon-form"
    assert "--assets" in script, "bodies and maps come from the generator's own assets"
    assert "VK_ICD_FILENAMES" in script, "a box with no GPU is told what a box with no GPU needs"

    # Container backend.
    assert "$COMPOSE stop render" in script, "a container renderer is swept on `down` too"
    assert "fleet_*_renderer.json" in script, "a container record is swept with its container"
    assert 'command -v "${COMPOSE%% *}"' in script, (
        "a seat with no runtime still clears its records"
    )
    assert "logs --tail" in script, "a generator that binds nothing says why in its own words"
    assert "org.opencontainers.image.revision" in script, "the record names the commit it drew from"

    fleet = (REPO / "scripts" / "fleet.sh").read_text()
    assert 'RENDERER="${RENDERER:-scryer}"' in fleet, "the scene socket has one answerer"
    assert 'bash "$REPO/scripts/renderer.sh" stage' in fleet, (
        "the launcher stages the scene generator with the world"
    )
    assert 'bash "$REPO/scripts/renderer.sh" down' in fleet, "and takes it down with the world"
    assert "COMPOSE_PROFILES" not in fleet, "there is no profile left to attach for a camera"


def test_volumes_are_declared_and_name_pinned() -> None:
    """Volumes are declared with pinned names so projects share one engine venv."""
    for vol in ("orrery-bsk-venv", "orrery-bsk-eds"):
        assert DOC["volumes"][vol]["name"] == vol


def test_the_kernel_cache_is_warmed_where_every_engine_reads_it() -> None:
    """Sync fetches ephemeris kernels into the venv volume that every engine service reads.

    Those containers run with ``HOME=/tmp``, so pooch's default cache would not persist.
    """
    sync = SERVICES["sync"]
    assert "sim.kernels" in " ".join(sync["command"]), "sync no longer warms the kernels"
    cache = "/opt/engine/support_data"
    assert sync["environment"]["BSK_SUPPORT_DATA_CACHE"] == cache
    readers = [
        (name, svc)
        for name, svc in SERVICES.items()
        if "/opt/engine/venv/bin/python" in " ".join(map(str, svc.get("command") or []))
    ]
    assert readers, "no service runs the engine's python"
    for name, svc in readers:
        env = svc.get("environment") or {}
        assert env.get("BSK_SUPPORT_DATA_CACHE") == cache, f"{name} reads another cache"
        assert any("/opt/engine" in str(v) for v in svc.get("volumes", [])), f"{name} cannot see it"


def test_every_service_shares_the_host_network_like_the_launcher_did() -> None:
    """Every service uses host networking."""
    for svc in SERVICES.values():
        assert svc["network_mode"] == "host"


def test_cosmos_is_absent_from_the_stack_document() -> None:
    """COSMOS is not a compose service; it is pinned by cosmos.lock."""
    text = (REPO / "compose.yml").read_text().lower()
    for svc in SERVICES.values():
        assert "cosmos" not in str(svc).lower()
        assert "openc3" not in str(svc).lower()
    assert "image:" in text  # sanity: services exist to inspect


@needs_compose
def test_compose_itself_accepts_the_document() -> None:
    """Docker compose accepts compose.yml with host ids set and refuses it without them."""
    subprocess.run(
        ["docker", "compose", "-f", str(REPO / "compose.yml"), "config", "--quiet"],
        check=True,
        capture_output=True,
        timeout=60,
        env=IDS,
    )
    refused = subprocess.run(
        ["docker", "compose", "-f", str(REPO / "compose.yml"), "config", "--quiet"],
        capture_output=True,
        text=True,
        timeout=60,
        env=NO_IDS,
    )
    assert refused.returncode != 0, "compose.yml defaulted the host ids"
    assert "ORRERY_UID" in refused.stderr + refused.stdout


@needs_compose
def test_bash_actually_sees_the_loop_compose_does_not_eat_it() -> None:
    """The mission loop variable survives compose interpolation as `$$v`."""
    out = subprocess.run(
        ["docker", "compose", "-f", str(REPO / "compose.yml"), "config", "--format", "json"],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
        env={**IDS, "ORRERY_VEHICLES": "sparrow"},
    )
    assert 'The "v" variable is not set' not in out.stderr
    doc = json.loads(out.stdout)
    script = doc["services"]["mission"]["command"][2]
    assert "for v in $$ORRERY_VEHICLES" in script
    assert 'ORRERY_VEHICLE="$$v"' in script


def test_the_init_builds_named_fleet_firmware_and_each_vehicle_mounts_its_own() -> None:
    """The mission init builds each named vehicle, and each vehicle mounts its own build directory.

    ``${ORRERY_BUILD_<NAME>}`` is mounted over the shared build path.
    """
    mission = SERVICES["mission"]
    assert mission["environment"]["ORRERY_VEHICLES"] == "${ORRERY_VEHICLES:-}"
    script = mission["command"][2]
    assert "for v in $$ORRERY_VEHICLES" in script
    assert 'ORRERY_VEHICLE="$$v"' in script
    assert "./build.sh all" in script
    for vehicle in ("chief", "deputy"):
        vols = SERVICES[vehicle]["volumes"]
        assert "${ORRERY_REPO:-.}:/work" in vols, f"{vehicle} lost the repo mount"
        build = next(v for v in vols if v.endswith(":/work/cfs_mission/mission/build"))
        assert build.startswith(
            f"${{ORRERY_BUILD_{vehicle.upper()}:-./cfs_mission/mission/build-{vehicle}}}"
        ), f"{vehicle} would mount a build no one built for it"


@needs_compose
def test_an_unnamed_vehicle_list_refuses_instead_of_building_the_all_parts_build() -> None:
    """An empty ORRERY_VEHICLES makes the mission init fail and point at scripts/fleet.sh."""
    out = subprocess.run(
        ["docker", "compose", "-f", str(REPO / "compose.yml"), "config", "--format", "json"],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
        env={**IDS, "ORRERY_VEHICLES": ""},
    )
    script = json.loads(out.stdout)["services"]["mission"]["command"][2].replace("$$", "$")
    done = subprocess.run(
        ["bash", "-c", script[script.index("if [") :]],
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "ORRERY_VEHICLES": ""},
    )
    assert done.returncode != 0, "an empty list built something"
    assert "names no vehicle" in done.stderr
    assert "scripts/fleet.sh" in done.stderr, "the refusal names no cure"
    assert "[firmware]" not in done.stdout, "the loop ran anyway"
