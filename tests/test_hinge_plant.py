"""A hinged appendage: what the declared numbers do, and the one that does nothing.

``[[spacecraft.hinge]]`` gives the dynamics two states the hub does not own - angle and
rate about the hinge frame's ``s2`` axis - and the joint exchanges angular momentum with
the bus it is bolted to. Every seat below compares the plant against the arithmetic the
declaration itself contains, on the bench held pointed at its reference with no rate, so
the swing is the only thing moving anything.

``theta`` and ``thetaDot`` on ``hingedRigidBodyOutMsg`` are the whole interface: the
appendage's state is truth, not a measurement, so there is no flight-versus-truth gap to
grade here. The row it feeds is therefore a shipper of truth with no verdict, in the
class of ``fuel`` and ``power`` - which is the thing these seats exist to establish
before the wire is cut.

The bench's hub inertia is diag(750, 620, 540) kg*m^2. A hinge declared with default
``sigma_HB`` swings about the body's y axis, so the bus's counter-rate is the panel's
momentum over ``iyy``.
"""

from __future__ import annotations

import math
from pathlib import Path

from bskforge import load_scenario

from sim import forge_scenario as fz

BURN_TOML = fz.DEFAULT_SCENARIO.parent / "burn.toml"

DT = 0.1
STEPS = 3000

# The joint every seat below declares, and the two numbers its motion is made of.
MASS_KG = 2.0
INERTIA = [1.0, 1.0, 1.0]
STIFFNESS = 0.05
DAMPING = 0.02

# The hinge swings about the hinge frame's s2 axis: the body's y axis by default.
IYY = 620.0

# Period of a lossless joint, and the time constant of the damped one.
PROMISED_PERIOD_S = 2.0 * math.pi * math.sqrt(INERTIA[1] / STIFFNESS)
PROMISED_TAU_S = 2.0 * INERTIA[1] / DAMPING


def _hinge_block(**fields: object) -> str:
    """TOML for one declared hinge, at rest or given an initial condition."""
    lines = ["", "[[spacecraft.hinge]]", 'name = "array"']
    lines += [f"{key} = {value}" for key, value in fields.items()]
    return "\n".join(lines) + "\n"


def _fly_held(
    tmp_path: Path, label: str, block: str, steps: int = STEPS
) -> tuple[list[float], list[float], list[list[float]]]:
    """Fly the bench, held, with the declared hinge.

    Args:
        tmp_path: Directory to write the variant scenario into.
        label: Name for the variant file.
        block: TOML declaring the hinge; empty for a vehicle with no structure.
        steps: Number of integration steps.

    Returns:
        ``(theta_deg, theta_dot_dps, hub_rate)``: the appendage's angle and rate, and
        the bus's body-frame angular rate, one record per step.
    """
    text = BURN_TOML.read_text()
    for declared, held in (
        ("sigma_BN = [0.05, -0.08, 0.11]", "sigma_BN = [0.0, 0.0, 0.0]"),
        ("omega_BN_B = [0.05, -0.04, 0.03]", "omega_BN_B = [0.0, 0.0, 0.0]"),
    ):
        assert declared in text, f"the bench must declare {declared.split()[0]}"
        text = text.replace(declared, held, 1)
    path = tmp_path / f"burn_hinge_{label}.toml"
    path.write_text(text + block)
    config = load_scenario(path)
    (sc_cfg,) = config.spacecraft
    built = fz.ScenarioRunner(config).build()
    ctx = built.context
    report = ctx.bundles[sc_cfg.name].hinge_msgs["hinge_array"][0].addSubscriber()
    state = ctx.bundles[sc_cfg.name].sc.scStateOutMsg.addSubscriber()
    fz.ForgeBody(ctx, sc_cfg, control_period_s=float(config.simulation.dt.fsw))
    ctx.sim.InitializeSimulation()
    theta: list[float] = []
    theta_dot: list[float] = []
    hub: list[list[float]] = []
    for _ in range(steps):
        ctx.sim.TotalSim.SingleStepProcesses()
        seen = report()
        theta.append(math.degrees(float(seen.theta)))
        theta_dot.append(math.degrees(float(seen.thetaDot)))
        hub.append([float(value) for value in state().omega_BN_B])
    return theta, theta_dot, hub


def _crossings(series: list[float]) -> list[float]:
    """Times of upward zero crossings [s]: the swing's beats."""
    return [i * DT for i in range(1, len(series)) if series[i - 1] < 0.0 <= series[i]]


def _envelope(series: list[float], floor_deg: float = 0.05) -> list[tuple[float, float]]:
    """Local maxima of |angle| above a floor, as ``(time, magnitude)`` pairs."""
    return [
        (i * DT, abs(series[i]))
        for i in range(1, len(series) - 1)
        if abs(series[i]) >= floor_deg
        and abs(series[i]) >= abs(series[i - 1])
        and abs(series[i]) > abs(series[i + 1])
    ]


def test_a_declared_hinge_adds_exactly_one_module(tmp_path: Path) -> None:
    """One row, one module, no company: the absence law in the plant.

    The hinge is a state effector, so unlike a thermal panel it asks nothing of the
    world - no eclipse message, no gravity body - and the module set is the only thing
    it touches.
    """
    plain = fz.ScenarioRunner(load_scenario(BURN_TOML)).build().context.modules_by_tag
    path = tmp_path / "burn_hinge_one.toml"
    path.write_text(BURN_TOML.read_text() + _hinge_block(mass_kg=MASS_KG, angle_init_deg=10.0))
    built = fz.ScenarioRunner(load_scenario(path)).build()
    added = set(built.context.modules_by_tag) - set(plain)
    assert added == {"burn_array"}, sorted(added)


def test_a_joint_with_no_stiffness_keeps_the_rate_it_was_given(tmp_path: Path) -> None:
    """``stiffness_Nm_per_rad = 0`` is the schema's word for free: nothing slows it down.

    Given 1 deg/s and no restoring term, the appendage has turned through the whole
    horizon's worth of angle at the end of it. A yard scenario that declares a free
    joint is declaring an appendage that keeps rotating, which no pointing budget
    survives: the stiffness is the thing that makes a hinge a structure.
    """
    block = _hinge_block(
        mass_kg=MASS_KG, inertia_kg_m2=INERTIA, angle_rate_init_dps=1.0, stiffness_Nm_per_rad=0.0
    )
    theta, theta_dot, _hub = _fly_held(tmp_path, "free", block)
    expected = 1.0 * STEPS * DT
    assert abs(theta[-1] - expected) <= 0.005 * expected, (
        f"a free joint given 1 deg/s ends at {theta[-1]:.3f} deg, not {expected:.3f}"
    )
    spread = max(abs(rate - 1.0) for rate in theta_dot)
    assert spread <= 1.0e-3, (
        f"a free joint's rate strayed {spread:.3e} deg/s from the 1 deg/s it was given"
    )


def test_a_stiff_joint_swings_at_the_period_its_numbers_promise(tmp_path: Path) -> None:
    """2*pi*sqrt(I/k) over the measured beat, and the amplitude is good to 5 %.

    At the default ``com_distance_m`` of zero: with an offset mass the joint carries a
    second term, seated below.
    """
    block = _hinge_block(
        mass_kg=MASS_KG,
        inertia_kg_m2=INERTIA,
        angle_init_deg=10.0,
        stiffness_Nm_per_rad=STIFFNESS,
    )
    theta, _rate, _hub = _fly_held(tmp_path, "spring", block)
    beats = _crossings(theta)
    assert len(beats) >= 5, f"the swing did not complete enough cycles to time: {len(beats)}"
    measured = (beats[-1] - beats[0]) / (len(beats) - 1)
    assert abs(measured - PROMISED_PERIOD_S) <= 0.01 * PROMISED_PERIOD_S, (
        f"the joint beats every {measured:.3f} s against the promised {PROMISED_PERIOD_S:.3f} s"
    )
    peaks = _envelope(theta)
    assert peaks, "the swing never reached a peak"
    assert peaks[-1][1] >= 0.95 * peaks[0][1], (
        f"a lossless joint lost amplitude: {peaks[0][1]:.3f} deg to {peaks[-1][1]:.3f} deg"
    )


def test_declared_damping_decays_the_swing_at_the_promised_time_constant(
    tmp_path: Path,
) -> None:
    """``2I/c`` is the envelope's e-folding time, and the plant agrees to 5 %."""
    block = _hinge_block(
        mass_kg=MASS_KG,
        inertia_kg_m2=INERTIA,
        angle_init_deg=10.0,
        stiffness_Nm_per_rad=STIFFNESS,
        damping_Nm_s_per_rad=DAMPING,
    )
    theta, _rate, _hub = _fly_held(tmp_path, "damped", block)
    peaks = _envelope(theta)
    assert len(peaks) >= 6, f"the damped swing peaked too few times to fit: {len(peaks)}"
    first, last = peaks[1], peaks[-1]
    measured_tau = (last[0] - first[0]) / math.log(first[1] / last[1])
    assert abs(measured_tau - PROMISED_TAU_S) <= 0.05 * PROMISED_TAU_S, (
        f"the envelope falls with time constant {measured_tau:.1f} s against the "
        f"promised {PROMISED_TAU_S:.1f} s"
    )
    assert abs(theta[-1]) <= 0.05 * abs(peaks[0][1]), (
        f"the swing is still {theta[-1]:.3f} deg after {STEPS * DT:.0f} s of damping"
    )


def test_the_bus_shows_the_swing_at_the_size_the_inertia_ratio_promises(
    tmp_path: Path,
) -> None:
    """The appendage's momentum has to go somewhere: the bus shows 6e-5 rad/s of it.

    Peak counter-rate against ``I_panel * thetaDot / I_yy``, and the sign is opposite
    the panel's own rate: this is the reason a declared hinge is not only a number on a
    stream. The yard already ships the bus's attitude truth, so an appendage is
    inferable from data the ground has, at a magnitude the declaration sets - and a
    hinge row that ships the angle and rate lets the ground check the two against each
    other.
    """
    block = _hinge_block(
        mass_kg=MASS_KG,
        inertia_kg_m2=INERTIA,
        angle_init_deg=10.0,
        stiffness_Nm_per_rad=STIFFNESS,
    )
    _theta, theta_dot, hub = _fly_held(tmp_path, "momentum", block)
    at = max(range(len(theta_dot)), key=lambda i: abs(theta_dot[i]))
    promised = math.radians(abs(theta_dot[at])) * INERTIA[1] / IYY
    measured = hub[at][1]
    assert abs(measured) >= 0.98 * promised, (
        f"the bus moves at {measured:.3e} rad/s against the momentum-conserving "
        f"{promised:.3e}: the joint does not push on the vehicle"
    )
    assert abs(measured) <= 1.02 * promised, (
        f"the bus moves at {measured:.3e} rad/s, over the momentum-conserving "
        f"{promised:.3e}: the joint gives back more than it is handed"
    )
    assert measured * theta_dot[at] < 0.0, (
        f"bus rate {measured:+.3e} rides with panel rate {theta_dot[at]:+.3e}, not against it"
    )
    for axis in (0, 2):
        assert max(abs(row[axis]) for row in hub) == 0.0, (
            f"axis {axis} moves with a joint on axis 1 and no other torque declared"
        )


def test_the_offset_mass_adds_its_parallel_axis_term_to_the_beat(tmp_path: Path) -> None:
    """The beat is ``2*pi*sqrt((I + m*d^2)/k)``: the declared inertia is about the panel itself.

    ``inertia_kg_m2`` names the array's own inertia and the mass standing ``d`` metres
    out from the root adds ``m*d^2`` to what the spring has to turn. Measured at
    ``com_distance_m`` of 0 and 1.0 with the same spring and the same array, the period
    ratio is sqrt(3) to within three percent. A reader who takes the field as inertia
    about the hinge designs a joint twice as stiff as intended, so this is seated and not
    footnoted.
    """

    def block(distance: float) -> str:
        return _hinge_block(
            mass_kg=MASS_KG,
            inertia_kg_m2=INERTIA,
            angle_init_deg=10.0,
            stiffness_Nm_per_rad=STIFFNESS,
            com_distance_m=distance,
        )

    root, _root_rate, _root_hub = _fly_held(tmp_path, "root", block(0.0))
    tip, _tip_rate, _tip_hub = _fly_held(tmp_path, "tip", block(1.0))
    root_beats, tip_beats = _crossings(root), _crossings(tip)
    assert len(root_beats) >= 4 and len(tip_beats) >= 3, "neither swing completed enough beats"
    root_period = (root_beats[-1] - root_beats[0]) / (len(root_beats) - 1)
    tip_period = (tip_beats[-1] - tip_beats[0]) / (len(tip_beats) - 1)
    promised = math.sqrt((INERTIA[1] + MASS_KG * 1.0**2) / INERTIA[1])
    measured = tip_period / root_period
    assert abs(measured - promised) <= 0.03 * promised, (
        f"moving the array to 1 m changed the beat by {measured:.4f}x, not the "
        f"{promised:.4f}x that m*d^2 adds to {INERTIA[1]} kg*m^2"
    )


def test_the_declared_reference_angle_moves_nothing(tmp_path: Path) -> None:
    """``angle_ref_deg`` is inert here, and the row must not promise a holding stage.

    Two flights that differ only in the declared reference are identical: the builder
    hands the value to Basilisk's effector, whose own dynamics never read it, and no
    ``hingedRigidBodyMotor`` is built - the module that pulls a stage toward the
    reference. Until one is, a scenario that declares a reference angle has written a
    number the plant ignores, and no hinge verdict may cite it.
    """
    quiet = _hinge_block(mass_kg=MASS_KG, angle_init_deg=10.0, angle_ref_deg=0.0)
    far = _hinge_block(mass_kg=MASS_KG, angle_init_deg=10.0, angle_ref_deg=45.0)
    held, _held_rate, _held_hub = _fly_held(tmp_path, "ref_held", quiet)
    pulled, _pulled_rate, _pulled_hub = _fly_held(tmp_path, "ref_far", far)
    gap = max(abs(pulled[i] - held[i]) for i in range(len(held)))
    assert gap == 0.0, (
        f"a declared reference of 45 deg moved the swing by {gap:.3e} deg: this seat "
        "exists to be deleted when a motor stage is built"
    )
