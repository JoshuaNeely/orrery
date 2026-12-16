"""Scenarios must declare hardware by type; bskforge's ``profile="audited"`` rejects raw wiring.

orrery tests that :func:`sim.fleet_policy.load_fleet` is the only loader call and that
its error explains the allowed route. bskforge tests the audit itself
(``bskforge/tests/test_profiles.py``).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from sim.fleet_policy import FleetPolicyError, load_fleet

REPO = Path(__file__).resolve().parent.parent
FLEETS = sorted((REPO / "sim" / "scenarios").glob("*.toml"))
PRODUCTION = (REPO / "sim", REPO / "codegen", REPO / "scripts")
LOADER_CALL = re.compile(r"\b(load|validate)_scenario\(")

# An incomplete scenario: the audit runs before validation, so failures come from the audit.
BODY = """
[simulation]
name = "policy probe"
duration = 30.0

[[spacecraft]]
name = "probe"

[[spacecraft.sensors]]
type = "imuSensor"
rate = 1.0
"""

OFFENDERS = {
    "a root escape hatch": '[custom]\n[[custom.modules]]\nmodule = "spacecraft"\n',
    "an empty escape hatch (intent is still wiring)": "[custom]\n",
    "wiring on a task": '[[custom.tasks]]\nname = "extra"\nrate = 0.01\n',
    "a nested parameter table": """
[[spacecraft.effectors]]
type = "reactionWheels"

[spacecraft.effectors.params]
someBasiliskKnob = 0.01
""",
    "a sensor reaching past its schema": """
[spacecraft.sensors.params]
writeToDynamics = true
""",
}


def _write(tmp_path: Path, extra: str = "", body: str = BODY) -> Path:
    path = tmp_path / "probe.toml"
    path.write_text(f"{body}\n{extra}", encoding="utf-8")
    return path


def test_the_fleets_we_fly_load_through_the_audited_check() -> None:
    """Every checked-in scenario loads through the audited loader."""
    assert FLEETS, "no fleet files found - this test would pass vacuously"
    for fleet in FLEETS:
        config = load_fleet(fleet)
        assert config.spacecraft, f"{fleet} loads with no vehicles"


@pytest.mark.parametrize("why", list(OFFENDERS), ids=list(OFFENDERS))
def test_wiring_is_refused_at_every_depth(tmp_path: Path, why: str) -> None:
    """Root `[custom]`, nested custom tables and device `params` are all refused."""
    with pytest.raises(FleetPolicyError):
        load_fleet(_write(tmp_path, OFFENDERS[why]))


def test_the_failure_names_the_path_a_human_must_edit(tmp_path: Path) -> None:
    """The error names the file and the offending document path."""
    path = _write(
        tmp_path,
        """
[[spacecraft.effectors]]
type = "reactionWheels"

[spacecraft.effectors.params]
someBasiliskKnob = 0.01
""",
    )
    with pytest.raises(FleetPolicyError) as exc:
        load_fleet(path)

    message = str(exc.value)
    assert "spacecraft[0].effectors[0].params" in message, message
    assert "probe.toml" in message, message


def test_the_failure_teaches_instead_of_only_forbidding(tmp_path: Path) -> None:
    """The error explains the supported route: `gpsReceiver`, bskforge and the sensor guide."""
    path = _write(tmp_path, '[custom]\n[[custom.modules]]\nmodule = "spacecraft"\n')
    with pytest.raises(FleetPolicyError) as exc:
        load_fleet(path)

    message = str(exc.value)
    for taught in ("equipment manifest", "gpsReceiver", "bskforge", "docs/adding_a_sensor.md"):
        assert taught in message, f"{taught!r} missing from the lesson:\n{message}"


def test_no_manifest_enters_a_world_without_the_audit() -> None:
    """Only sim/fleet_policy.py calls the bskforge loader, and it requests the audited profile."""
    callers = {
        str(path.relative_to(REPO))
        for folder in PRODUCTION
        for path in folder.rglob("*")
        if path.suffix in {".py", ".sh"}
        and path.is_file()
        and LOADER_CALL.search(path.read_text(encoding="utf-8"))
    }
    assert callers == {"sim/fleet_policy.py"}, f"paths into the loader: {sorted(callers)}"

    policy = (REPO / "sim" / "fleet_policy.py").read_text(encoding="utf-8")
    assert "profile=AUDITED" in policy, "the policy must ask for the audited profile"


def test_the_sim_refuses_before_it_builds_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ForgeScenario and ForgeFleet refuse a bad scenario before building anything."""
    import sim.forge_scenario as forge
    import sim.forge_scenario.world as world

    def _bomb(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a simulation was built from an unaudited manifest")

    monkeypatch.setattr(world, "ScenarioRunner", _bomb)
    path = _write(tmp_path, "[custom]\n")
    for build in (forge.ForgeScenario, forge.ForgeFleet):
        with pytest.raises(FleetPolicyError):
            build(path)


def test_acceptance_refuses_to_grade_a_smuggled_world(tmp_path: Path) -> None:
    """`declared_sigmas` loads scenarios through the audited loader too."""
    from sim.truth_checks import declared_sigmas

    path = _write(
        tmp_path,
        """
[spacecraft.sensors.params]
writeToDynamics = true
""",
    )
    with pytest.raises(FleetPolicyError):
        declared_sigmas(path)


def test_truth_checks_imports_without_reading_the_scenario(tmp_path: Path) -> None:
    """Importing sim.truth_checks reads no scenario, so a missing one fails only when used."""
    import subprocess
    import sys

    missing = tmp_path / "absent.toml"
    done = subprocess.run(
        [sys.executable, "-c", "import sim.truth_checks"],
        env={**os.environ, "ORRERY_SCENARIO": str(missing)},
        capture_output=True,
        text=True,
        check=False,
        cwd=Path(__file__).resolve().parent.parent,
    )
    assert done.returncode == 0, f"import read {missing}: {done.stderr[-400:]}"
