"""`eds2cosmos --scope-scenario` limits a COSMOS dictionary to the apps a scenario starts.

A vehicle with a camera gets the shipped dictionary unchanged; one without gets no CAM commands.
"""

from __future__ import annotations

import functools

import pytest

from codegen.eds2cosmos import (
    Packet,
    build_eds,
    emit_cosmos,
    mission_packets,
    scope_packets,
    woken_app_names,
)
from codegen.emit_startup import StartupTableError
from sim.parts import REPO

CFS = REPO / "cfs_mission" / "cFS"
MISSION_DEFS = REPO / "cfs_mission" / "mission" / "orrery_defs" / "eds"
SCENARIOS = REPO / "sim" / "scenarios"
SHIPPED = REPO / "cosmos_plugin" / "targets" / "SAT_CHIEF" / "cmd_tlm"


@functools.lru_cache(maxsize=1)
def _packets() -> tuple[Packet, ...]:
    return tuple(mission_packets(build_eds(CFS, MISSION_DEFS).packets()))


def _scope(scenario: str, vehicle: str) -> tuple[str, str]:
    woken = woken_app_names(SCENARIOS / scenario, vehicle)
    return emit_cosmos(scope_packets(list(_packets()), woken), target=f"SAT_{vehicle.upper()}")


# --- camera-equipped vehicle -------------------------------------------------


def test_a_declared_camera_scopes_to_exactly_the_shipped_dictionary() -> None:
    """Scoping a camera-equipped vehicle reproduces the committed COSMOS definitions exactly."""
    cmd_text, tlm_text = _scope("camera_ops.toml", "chief")
    assert cmd_text == (SHIPPED / "sat_chief_cmd_def.txt").read_text(encoding="utf-8")
    assert tlm_text == (SHIPPED / "sat_chief_tlm_def.txt").read_text(encoding="utf-8")


# --- vehicle without a camera --------------------------------------------------

CAM_COMMANDS = ("CAM_CMD", "CAM_SET_CONFIG", "CAM_SEND_HK")


def test_the_undeclared_vehicle_loses_exactly_the_camera_authority() -> None:
    """A vehicle without a camera loses exactly CAM's three commands and its HK packet.

    Generic bsk_link frames such as CamState stay defined.
    """
    catalog_cmd, catalog_tlm = emit_cosmos(list(_packets()))
    bare_cmd, bare_tlm = _scope("chief.toml", "chief")
    for name in CAM_COMMANDS:
        assert f"COMMAND SAT_CHIEF {name} " in catalog_cmd
        assert f"COMMAND SAT_CHIEF {name} " not in bare_cmd
    assert "TELEMETRY SAT_CHIEF CAM_HK_TLM " in catalog_tlm
    assert "TELEMETRY SAT_CHIEF CAM_HK_TLM " not in bare_tlm
    assert catalog_cmd.count("\nCOMMAND ") - bare_cmd.count("\nCOMMAND ") == 3
    assert catalog_tlm.count("\nTELEMETRY ") - bare_tlm.count("\nTELEMETRY ") == 1
    assert "TELEMETRY SAT_CHIEF BSK_LINK_CAM_STATE_TLM " in bare_tlm
    assert "TELEMETRY SAT_CHIEF CAM_HK_TLM " in _scope("camera_record.toml", "chief")[1]


def test_both_pair_vehicles_scope_alike_and_core_survives() -> None:
    """Both pair vehicles keep CAM and core cFE commands."""
    for vehicle in ("chief", "deputy"):
        cmd_text, tlm_text = _scope("pair_ops.toml", vehicle)
        target = f"SAT_{vehicle.upper()}"
        # Both GEO vehicles carry a camera.
        assert f"COMMAND {target} CAM_CMD " in cmd_text
        assert f"COMMAND {target} CFE_ES" in cmd_text
        assert "APPEND_ID_ITEM PKTID" in tlm_text


# --- package ownership --------------------------------------------------------


def test_every_packet_app_is_owned_by_someone() -> None:
    """Every non-cFE EDS package is claimed by an app in the startup registry."""
    from codegen.emit_startup import load_apps

    owned = {pkg for row in load_apps() for pkg in row.eds_packages}
    orphans = (
        {p.target_app for p in _packets()}
        - owned
        - {p.target_app for p in _packets() if p.target_app.startswith("CFE_")}
    )
    assert not orphans, f"EDS packages no app claims (add eds_packages): {sorted(orphans)}"


def test_scope_refuses_a_package_no_app_claims() -> None:
    """Scoping rejects a packet whose package no app claims."""
    ghost = Packet(
        target_app="GHOST_PKG",
        name="GHOST_TLM",
        msgid=0x09FF,
        direction="tlm",
        description="a packet from nowhere",
        items=[],
        function_codes={},
    )
    with pytest.raises(StartupTableError, match="no owning app"):
        scope_packets([ghost], {"cam"})


def test_woken_names_come_from_the_check_itself() -> None:
    """`woken_app_names` returns the apps the startup generator starts."""
    assert "cam" not in woken_app_names(SCENARIOS / "chief.toml", "chief")
    assert "cam" in woken_app_names(SCENARIOS / "camera_downlink.toml", "chief")
    assert "bsk_link" in woken_app_names(SCENARIOS / "chief.toml", "chief")
