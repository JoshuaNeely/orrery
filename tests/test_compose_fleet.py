"""The compose overlay for vehicles not in compose.yml.

An added vehicle copies chief's services with its name and truth instance; bad names are refused.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from codegen.compose_fleet import (
    REFUSE,
    REPO,
    main,
    overlay_text,
    unknown,
    write_overlay,
)
from sim.fleet import scenario_vehicles

SCENARIOS = REPO / "sim" / "scenarios"


def _scenario(tmp_path: Path, *names: str) -> Path:
    lines = "".join(f'[[spacecraft]]\nname = "{n}"\n\n' for n in names)
    path = tmp_path / "world.toml"
    path.write_text(lines, encoding="utf-8")
    return path


def _overlay_doc(scenario: Path) -> dict:
    """Parse compose.yml plus the overlay as one YAML stream, as docker compose does.

    The overlay uses compose.yml's anchors (`*engine-volumes`, `*engine-env`).
    """
    text = overlay_text(scenario_vehicles(scenario))
    assert text, "expected an overlay for a stranger scenario"
    merged = (REPO / "compose.yml").read_text(encoding="utf-8") + text
    return yaml.safe_load(re.sub(r"\$\{[^}]*\}", "RESOLVED", merged))


def test_canonical_scenarios_gain_no_overlay() -> None:
    """Vehicles that compose.yml already names gain no overlay."""
    for name in ("pair_ops.toml", "chief.toml", "camera_ops.toml"):
        scen = SCENARIOS / name
        assert overlay_text(scenario_vehicles(scen)) == "", f"{name}: gained an overlay"


def test_write_overlay_lands_nothing_for_the_union_fleet(tmp_path: Path) -> None:
    """write_overlay writes nothing for vehicles compose.yml already names."""
    dest = tmp_path / "fleet.yml"
    assert write_overlay(SCENARIOS / "pair_ops.toml", dest) is None
    assert not dest.exists()


def test_a_stranger_gains_exactly_chiefs_shape(tmp_path: Path) -> None:
    """A generated vehicle matches compose.yml's chief services with names substituted."""
    scen = _scenario(tmp_path, "chief", "sparrow")
    doc = _overlay_doc(scen)
    services = doc["services"]
    assert set(services) == {"sparrow", "truth-sparrow"}

    hand = yaml.safe_load((REPO / "compose.yml").read_text(encoding="utf-8"))
    for gen_name, ref_name in (("sparrow", "chief"), ("truth-sparrow", "truth-chief")):
        gen, ref = services[gen_name], hand["services"][ref_name]
        assert set(gen) == set(ref), f"{gen_name}: service keys diverged from {ref_name}"
        assert set(gen["environment"]) == set(ref["environment"]), f"{gen_name}: env rule diverged"
        for key in sorted(set(gen["environment"])):
            # Compare literal values; skip ones interpolated from the launcher's environment.
            mine, theirs = str(gen["environment"][key]), str(ref["environment"][key])
            if "RESOLVED" in mine or "${" in theirs:
                continue
            vehicle = gen_name.removeprefix("truth-")
            assert mine.replace(vehicle, ref_name.removeprefix("truth-")) == theirs, (
                f"{gen_name}.{key}: {mine!r} != {ref_name}'s {theirs!r}"
            )
        for key in ("image", "container_name", "network_mode", "working_dir", "depends_on"):
            gen_v = str(gen[key]).replace("sparrow", "chief")
            assert gen_v == str(ref[key]), f"{gen_name}.{key} != {ref_name}'s"


def test_truth_gateway_gets_the_block_index(tmp_path: Path) -> None:
    """The truth gateway's --instance is the vehicle's index in the scenario."""
    scen = _scenario(tmp_path, "chief", "deputy", "sparrow")
    doc = _overlay_doc(scen)
    cmd = doc["services"]["truth-sparrow"]["command"]
    assert cmd == "/opt/engine/venv/bin/python -m sim.truth_gateway --instance 2 --name sparrow"


def test_the_overlay_names_the_env_the_launcher_exports(tmp_path: Path) -> None:
    """The overlay reads the per-vehicle port variables fleet.sh exports."""
    text = overlay_text(scenario_vehicles(_scenario(tmp_path, "sparrow")))
    for var in ("SPARROW_TLM", "SPARROW_UPLINK", "SPARROW_SENSOR", "SPARROW_CMD"):
        assert f"${{{var}:-}}" in text, f"overlay lost the launcher's {var}"
    assert "ORRERY_BUILD_SPARROW" in text  # per-vehicle build mount, as for chief


@pytest.mark.parametrize(
    ("name", "phrase"),
    [
        ("world", "machinery"),
        ("truth-sparrow", "machinery"),
        ("mission", "machinery"),
        ("Sparrow", "legal service name"),
        ("deputy-shadow", "downlink"),
        ("chief_two", "downlink"),
    ],
)
def test_bad_names_refuse_with_a_sentence(tmp_path: Path, name: str, phrase: str) -> None:
    """Reserved, illegal and colliding names are refused with a reason."""
    scen = _scenario(tmp_path, name)
    with pytest.raises(ValueError, match=phrase):
        unknown(scenario_vehicles(scen))


def test_a_digit_first_name_is_a_legal_vehicle(tmp_path: Path) -> None:
    """`9lives` starts with a digit and is a legal service name."""
    strangers = unknown(scenario_vehicles(_scenario(tmp_path, "9lives")))
    assert [v.name for v in strangers] == ["9lives"]


def test_the_cli_is_a_check_not_a_crash(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    """The CLI exits REFUSE and prints the reason on stderr."""
    scen = _scenario(tmp_path, "world")
    assert main(["--scenario", str(scen)]) == REFUSE
    assert "machinery" in capsys.readouterr().err


def test_a_stranger_alone_still_flies_the_controller(tmp_path: Path) -> None:
    """A single added vehicle is a legal fleet: overlay written, no refusals."""
    scen = _scenario(tmp_path, "sparrow")
    strangers = unknown(scenario_vehicles(scen))
    assert [v.name for v in strangers] == ["sparrow"]
    doc = _overlay_doc(scen)
    assert doc["services"]["sparrow"]["environment"]["ORRERY_VEHICLE"] == "sparrow"
    dest = tmp_path / "out" / "fleet.yml"
    assert write_overlay(scen, dest) == dest
    # A second write is byte-identical.
    before = dest.read_bytes()
    assert write_overlay(scen, dest) == dest
    assert dest.read_bytes() == before
