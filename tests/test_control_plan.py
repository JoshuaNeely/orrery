"""Control's run plan: slots in block order, port blocks, apps, tables and world options."""

from __future__ import annotations

from pathlib import Path

import pytest

from control.plan import PlanError, plan_scenario
from sim.fleet import ports

SCENARIOS = Path(__file__).resolve().parent.parent / "sim" / "scenarios"


def test_spacecraft_fly_in_block_order_on_their_slot_s_ports() -> None:
    """Spacecraft n flies in slot n with port block n; gs_tcp takes the radio ports."""
    plan = plan_scenario(SCENARIOS / "pair_cam.toml")
    assert [(v.name, v.slot) for v in plan.vehicles] == [("chief", 0), ("deputy", 1)]
    for v in plan.vehicles:
        assert v.ports == ports(v.slot)
        env = v.core_env("world")
        assert env["ORRERY_TLM_PORT"] == str(ports(v.slot).radio_downlink)
        assert env["ORRERY_CMD_PORT"] == str(ports(v.slot).radio_uplink)
        assert env["ORRERY_CF_PORT"] == str(ports(v.slot).radio_cfdp)
        assert env["ORRERY_ZMQ_SENSOR_ENDPOINT"] == f"tcp://world:{ports(v.slot).sensor}"


def test_each_spacecraft_gets_its_own_apps_and_one_shared_store_header() -> None:
    """The camera spacecraft wakes cam and the other does not; the header covers the scenario."""
    plan = plan_scenario(SCENARIOS / "pair_cam.toml")
    apps = {v.name: v.apps for v in plan.vehicles}
    assert "cam" in apps["chief"] and "cam" not in apps["deputy"]
    for v in plan.vehicles:
        assert "ORRERY_SCENARIO_APPLIST" in v.applist and "fcs" in v.applist
        assert "CFE_APP" in v.startup_table
    assert "ORRERY_STORE_H" in plan.store_header
    assert plan.cameras == 1


def test_a_scenario_without_cameras_needs_no_renderer() -> None:
    """chief_contact draws no frames, so control starts no renderer for it."""
    assert plan_scenario(SCENARIOS / "chief_contact.toml").cameras == 0


def test_lunar_pair_carries_its_pointing_option() -> None:
    """The world option a scenario needs travels with its plan."""
    assert plan_scenario(SCENARIOS / "lunar_pair.toml").world_options == {
        "pointing": "deputy:chief:0"
    }
    assert plan_scenario(SCENARIOS / "pair_ops.toml").world_options == {}


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("[simulation]\nduration = 1\n", r"no \[\[spacecraft\]\]"),
        ('[[spacecraft]]\nname = "Bad Name"\n', "lowercase"),
    ],
)
def test_an_unflyable_scenario_is_refused_with_the_reason(
    tmp_path: Path, text: str, why: str
) -> None:
    """A scenario with no spacecraft, or a name unsafe for a workspace, does not plan."""
    path = tmp_path / "x.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(PlanError, match=why):
        plan_scenario(path)


def test_a_lesson_plans_and_an_event_naming_a_missing_part_is_refused(tmp_path: Path) -> None:
    """The lesson scenario plans; an event on a wheel the spacecraft lacks names the wheels."""
    assert plan_scenario(SCENARIOS / "lesson_wheel_failure.toml").vehicles[0].name == "chief"
    path = tmp_path / "bad_lesson.toml"
    path.write_text(
        (SCENARIOS / "chief.toml").read_text(encoding="utf-8")
        + '\n[[events]]\nat = 5.0\n\n[events.action]\nkind = "fault"\n'
        'vehicle = "chief"\ncomponent = "rw4"\nfault = "fail"\n',
        encoding="utf-8",
    )
    with pytest.raises(PlanError, match="event 1: chief has no component 'rw4'; it has rw1"):
        plan_scenario(path)


@pytest.mark.parametrize(
    ("action", "why"),
    [
        ('packet = "FCS_NO_SUCH_CMD"\n', "no command packet 'FCS_NO_SUCH_CMD'"),
        ('packet = "DS_CMD"\nfc = 99\n', "DS_CMD has no function code 99"),
        ('packet = "PAYLOAD_COLLECT"\n\n[events.action.args]\nTargt = 1\n', "no payload field"),
    ],
)
def test_an_uplink_event_misnaming_its_command_is_refused_at_plan_time(
    tmp_path: Path, action: str, why: str
) -> None:
    """A packet, function code or field the mission EDS lacks stops the plan, not the run."""
    path = tmp_path / "bad_uplink.toml"
    path.write_text(
        (SCENARIOS / "chief.toml").read_text(encoding="utf-8")
        + '\n[[events]]\nat = 5.0\n\n[events.action]\nkind = "uplink"\nvehicle = "chief"\n'
        + action,
        encoding="utf-8",
    )
    with pytest.raises(PlanError, match=f"event 1: .*{why}"):
        plan_scenario(path)


def test_the_ds_close_all_command_is_in_the_dictionary() -> None:
    """DS CloseAllCmd (function code 18) is a DS_CMD code despite its place in the upstream EDS."""
    from sim.ground_commands import packets

    assert packets()["DS_CMD"].function_codes["CloseAllCmd"] == 18
