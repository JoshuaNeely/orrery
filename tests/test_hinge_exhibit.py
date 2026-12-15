"""``[[spacecraft.hinge]]`` on the wire: one frame per joint, in degrees, or no frame at all.

The row's pair is thinner than the thermal one: a joint has no instrument, so the frame
carries a simulation state rather than a measurement, and what acceptance can hold it to is
that the state arrived intact and belongs to the craft that declared it. That is still
everything a frame can get wrong on the way - units, instance ids, presence, the cap the
registry legislates - and one seat here is not plumbing at all: the bus's rate rides the
truth channel and a declared joint moves it by ``I_panel * thetaDot / I_yy``, so the
frame's rate and the bus's wobble are two readings of one momentum and must close.

The bench is held pointed at its reference with no rate, and the joint is stiff
(k = 0.05 N*m/rad, I = 1 kg*m^2): released at 10 deg it beats every 28.1 s and reaches
2.236 deg/s a quarter period later, which is 70 of the bench's 0.1 s steps.
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from bskforge import load_scenario

from sim import eds_link
from sim import forge_scenario as fz
from sim.parts import fit_bit

BURN_TOML = fz.DEFAULT_SCENARIO.parent / "burn.toml"

MASS_KG = 2.0
STIFFNESS = 0.05
ANGLE_DEG = 10.0
IYY = 620.0

# Released from rest: the rate peaks at a quarter of the 28.1 s beat.
QUARTER_PERIOD_STEPS = 70
PEAK_RATE_DPS = ANGLE_DEG * math.sqrt(STIFFNESS / 1.0)


def _joint_block(name: str, angle_deg: float) -> str:
    """TOML for one declared joint at a given start angle."""
    return (
        "\n[[spacecraft.hinge]]\n"
        f'name = "{name}"\n'
        f"mass_kg = {MASS_KG}\n"
        "inertia_kg_m2 = [1.0, 1.0, 1.0]\n"
        f"stiffness_Nm_per_rad = {STIFFNESS}\n"
        f"angle_init_deg = {angle_deg}\n"
    )


def _held(tmp_path: Path, label: str, blocks: str) -> Path:
    """The bench, pointed at its reference and not turning, with the joints appended."""
    text = BURN_TOML.read_text()
    for declared, still in (
        ("sigma_BN = [0.05, -0.08, 0.11]", "sigma_BN = [0.0, 0.0, 0.0]"),
        ("omega_BN_B = [0.05, -0.04, 0.03]", "omega_BN_B = [0.0, 0.0, 0.0]"),
    ):
        assert declared in text, f"the bench must declare {declared.split()[0]}"
        text = text.replace(declared, still, 1)
    path = tmp_path / f"burn_{label}.toml"
    path.write_text(text + blocks)
    return path


class _Rig:
    """A held bench with a joint, its bus rate, and its hinge provider."""

    def __init__(self, tmp_path: Path, label: str, blocks: str) -> None:
        config = load_scenario(_held(tmp_path, label, blocks))
        (sc_cfg,) = config.spacecraft
        self.context = fz.ScenarioRunner(config).build().context
        self.body = fz.ForgeBody(
            self.context, sc_cfg, control_period_s=float(config.simulation.dt.fsw)
        )
        self._state = self.context.bundles[sc_cfg.name].sc.scStateOutMsg.addSubscriber()
        self.context.sim.InitializeSimulation()
        self.frames = fz.plant_observers(
            self.body, lambda: (self.context.sim.TotalSim.CurrentNanos * 1e-9, 0)
        )

    def step(self) -> None:
        """One world step."""
        self.context.sim.TotalSim.SingleStepProcesses()

    def hinge_frames(self) -> list[bytes]:
        """This tick's HINGESTATE frames."""
        packed = self.frames["HINGESTATE"]()
        assert isinstance(packed, list), "a joint row packs a list of frames, one per joint"
        return packed

    def bus_wobble(self) -> float:
        """The bus's body-frame rate about the hinge axis [rad/s]."""
        return float(self._state().omega_BN_B[1])


@pytest.mark.skipif(not eds_link.available(), reason="run edslink/build.sh")
def test_a_joint_is_reported_in_degrees_and_not_in_radians(tmp_path: Path) -> None:
    """The module keeps radians; the wire is what an operator reads."""
    rig = _Rig(tmp_path, "units", _joint_block("array", ANGLE_DEG))
    assert "HINGESTATE" in rig.frames, "a declared joint ships no frame"
    frames = rig.hinge_frames()
    assert isinstance(frames, list) and len(frames) == 1, "one joint packs one frame per tick"
    decoded = eds_link.decode_hinge_state(frames[0])
    assert decoded.hinge_id == 1, "joints are counted from one"
    assert abs(decoded.angle_deg - ANGLE_DEG) <= 0.02, (
        f"the frame opens at {decoded.angle_deg:.5f}: the declared start is {ANGLE_DEG} deg "
        f"and {math.radians(ANGLE_DEG):.5f} rad, so this frame is not in the unit it names"
    )
    assert abs(decoded.angle_rate_dps) <= 0.01, (
        f"a joint released from rest reports {decoded.angle_rate_dps:.5f} deg/s"
    )


@pytest.mark.skipif(not eds_link.available(), reason="run edslink/build.sh")
def test_the_frames_rate_reaches_the_swing_its_numbers_promise(tmp_path: Path) -> None:
    """A quarter period in: the rate is the peak the stiffness and inertia set."""
    rig = _Rig(tmp_path, "peak", _joint_block("array", ANGLE_DEG))
    for _ in range(QUARTER_PERIOD_STEPS):
        rig.step()
    decoded = eds_link.decode_hinge_state(rig.hinge_frames()[0])
    assert abs(abs(decoded.angle_rate_dps) - PEAK_RATE_DPS) <= 0.02 * PEAK_RATE_DPS, (
        f"the frame reports {decoded.angle_rate_dps:+.4f} deg/s at a quarter period, "
        f"where the swing reaches {PEAK_RATE_DPS:.4f}"
    )
    assert abs(decoded.angle_deg) <= 0.5, "at the rate peak the joint should be crossing rest"


@pytest.mark.skipif(not eds_link.available(), reason="run edslink/build.sh")
def test_the_declared_joint_claims_its_presence_bit(tmp_path: Path) -> None:
    """The world says it has a joint, in the same mask the firmware reads.

    The frame and the presence byte are two halves of one claim: a joint that streams
    without the bit is the alarm the fit verdict names (streamed and denied), and a bit
    with no frame is the absence the yard refuses to zero-fill.
    """
    rig = _Rig(tmp_path, "claim", _joint_block("array", ANGLE_DEG))
    assert rig.body.declared_fit() & fit_bit("hinge"), "a declared joint is not in the mask"
    assert "hinge" in rig.body.fitted_types, "a declared joint is not declared hardware"
    assert rig.hinge_frames(), "the presence claim is not backed by a frame"


@pytest.mark.skipif(not eds_link.available(), reason="run edslink/build.sh")
def test_two_joints_stream_two_frames_that_know_which_is_which(tmp_path: Path) -> None:
    """``HingeId`` is the declaration index, so a pair is not two copies of one joint."""
    rig = _Rig(tmp_path, "pair", _joint_block("port", 10.0) + _joint_block("starboard", -4.0))
    frames = rig.hinge_frames()
    assert len(frames) == 2, "two declared joints packed the wrong number of frames"
    decoded = [eds_link.decode_hinge_state(frame) for frame in frames]
    assert [item.hinge_id for item in decoded] == [1, 2], "joints are counted from one"
    assert abs(decoded[0].angle_deg - decoded[1].angle_deg) >= 5.0, (
        f"both frames report {decoded[0].angle_deg:.3f} deg: one joint is being shipped twice"
    )


def test_a_third_joint_is_refused_by_the_rows_own_law(tmp_path: Path) -> None:
    """The cap is enforced at world build, so no plant reports more joints than the wire holds."""
    blocks = (
        _joint_block("port", 6.0) + _joint_block("starboard", -6.0) + _joint_block("nadir", 3.0)
    )
    config = load_scenario(_held(tmp_path, "three", blocks))
    (sc_cfg,) = config.spacecraft
    built = fz.ScenarioRunner(config).build()
    with pytest.raises(fz.ForgeError, match="hinge"):
        fz.ForgeBody(built.context, sc_cfg, control_period_s=float(config.simulation.dt.fsw))


def test_a_rigid_vehicle_ships_no_hinge_frame_and_claims_no_bit(tmp_path: Path) -> None:
    """No ``[[spacecraft.hinge]]``, no joint: absence declared, never a frame of zeros."""
    rig = _Rig(tmp_path, "rigid", "")
    assert "HINGESTATE" not in rig.frames, "a rigid vehicle packed a hinge frame"
    assert not rig.body.declared_fit() & fit_bit("hinge"), "a rigid vehicle claimed a joint"
    assert "hinge" not in rig.body.fitted_types


@pytest.mark.skipif(not eds_link.available(), reason="run edslink/build.sh")
def test_the_frames_rate_and_the_bus_wobble_are_one_joint(tmp_path: Path) -> None:
    """Momentum closes between the two channels: the frame is the joint that shook the bus.

    The bus's counter-rate is shipped as truth and the joint's rate as HINGESTATE. They
    are sampled on the same step here and never compared on the wire, and this is the
    seat that says neither is a stray copy: ``I_yy * omega_y`` tracks
    ``I_panel * thetaDot`` to within two percent, with the opposite sign, all the way
    through the swing.
    """
    rig = _Rig(tmp_path, "tie", _joint_block("array", ANGLE_DEG))
    samples: list[tuple[float, float]] = []
    for _ in range(160):
        rig.step()
        decoded = eds_link.decode_hinge_state(rig.hinge_frames()[0])
        samples.append((decoded.angle_rate_dps, rig.bus_wobble()))
    paired = [(rate, wobble) for rate, wobble in samples if abs(rate) > 0.5]
    assert len(paired) >= 40, "the swing never reached a rate worth comparing"
    ratios = [abs(wobble) / (math.radians(abs(rate)) / IYY) for rate, wobble in paired]
    assert min(ratios) >= 0.98 and max(ratios) <= 1.02, (
        f"bus momentum spans {min(ratios):.4f} to {max(ratios):.4f} of the frame's over the "
        "swing: one of these two is not the joint the plant integrated"
    )
    assert all(rate * wobble < 0.0 for rate, wobble in paired), (
        "the bus rides with the joint instead of against it"
    )
