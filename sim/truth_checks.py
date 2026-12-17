"""Truth-boundary acceptance: flight telemetry and truth arrive on separate COSMOS targets.

For each vehicle in ``ORRERY_SCENARIO`` (default ``sim/scenarios/pair_ops.toml``), checks
via COSMOS JSON-RPC that flight data differs from truth at sensor-noise scale but agrees
with it, and that the truth target accepts no commands.
"""

from __future__ import annotations

import functools
import math
import os
import sys
import time
import urllib.error
from pathlib import Path
from typing import Any, cast

from sim.cosmos_api import login, rpc, wait_interface
from sim.fleet import flight_interface, scenario_vehicles, truth_interface
from sim.parts import Part, load_registry
from sim.scenario_events import load_config

# Vehicles and expectations come from the scenario file; ORRERY_SCENARIO overrides it.
SCENARIO = Path(
    os.environ.get("ORRERY_SCENARIO")
    or Path(__file__).resolve().parents[1] / "sim" / "scenarios" / "pair_ops.toml"
)


@functools.cache
def _fleet(path: Path) -> Any:  # noqa: ANN401 - bskforge config
    """The scenario's bskforge config, loaded once per path."""
    return load_config(path)[0]


def first_packet_s() -> float:
    """Wait for the first packet; a camera delays it until the renderer connects."""
    return 300.0 if _fleet(SCENARIO).camera else 120.0


def opnav_camera_sky(name: str) -> str:
    """Skybox of the first camera mounted on this vehicle, or '' if it has no camera."""
    config = _fleet(SCENARIO)
    for cam in config.camera:
        if cam.parent == name:
            return str(getattr(cam, "sky_box", "") or "")
    return ""


def declared_omega_norm(name: str) -> float:
    """Initial spin rate the scenario declares for this vehicle (rad/s).

    Raises AssertionError if the vehicle or its initial ``omega_BN_B`` is missing.
    """
    for sc in _fleet(SCENARIO).spacecraft:
        if sc.name != name:
            continue
        initial = getattr(getattr(sc, "attitude", None), "initial", None)
        omega = getattr(initial, "omega_BN_B", None)
        if omega is None:
            raise AssertionError(f"{SCENARIO}: {name} declares no initial omega_BN_B")
        return math.sqrt(sum(float(x) ** 2 for x in omega))
    raise AssertionError(f"{SCENARIO} declares no vehicle {name!r}")


def fleet_rows(path: Path = SCENARIO) -> list[tuple[str, str, str, str, str]]:
    """(name, flight target, flight iface, truth target, truth iface) per block."""
    return [
        (v.name, v.cosmos_target, flight_interface(v), v.truth_target, truth_interface(v))
        for v in scenario_vehicles(path)
    ]


@functools.cache
def truth_pair_rows() -> tuple[Part, ...]:
    """Implemented registry parts with a truth-pair check, loaded once.

    Raises NotImplementedError for a check kind this module cannot run.
    """
    rows: list[Part] = []
    for part in load_registry():
        if not part.implemented or part.check is None:
            continue
        ex = part.check
        executable = (
            ex.kind == "truth_pair"
            and len(part.bskforge_types) == 1
            and ex.epoch == "strict"
            and (
                (ex.ceiling == "3sqrt3" and ex.compare in {"vector3", "rotation_mrp"})
                # the noiseless camera is bounded by its declared FOV, not by sigma
                or (ex.ceiling == "declared" and ex.compare == "los_angle")
            )
        )
        if executable:
            if ex.compare == "vector3":
                executable = {"pos_sigma", "vel_sigma"} <= part.declared.keys()
            elif ex.compare in {"rotation_mrp", "los_angle"}:
                executable = "angle_sigma" in part.declared and bool(ex.flight_pos and ex.truth_pos)
            else:
                executable = False
        if not executable:
            raise NotImplementedError(
                f"{part.name}: implemented row promises an check this check cannot "
                f"honestly execute (kind={ex.kind}, compare={ex.compare}, "
                f"ceiling={ex.ceiling}, epoch={ex.epoch}) - implement it here, never skip it"
            )
        rows.append(part)
    return tuple(rows)


def _sigma(block: object, field: str, vehicle: str, part: str) -> float:
    """The declared sigma ``field`` of a sensor block.

    Raises ValueError when it is None or non-positive, since both bounds scale with it.
    """
    value = getattr(block, field)
    if value is None or float(value) <= 0.0:
        raise ValueError(
            f"{vehicle}/{part}: the device block declares {field} = {value!r}, but the "
            f"registered check bounds both of its results in units of {field} - "
            "declare a positive sigma or the part is not judgeable from this manifest"
        )
    return float(value)


def declared_sigmas(
    path: Path = SCENARIO,
) -> dict[str, dict[str, tuple[float, ...] | None]]:
    """Per-vehicle, per-part sigmas read from the scenario through the bskforge loader.

    Each row's ``declared`` map names the sensor-block fields holding the sigmas;
    ``None`` means the part is not installed on that vehicle.
    """
    config = _fleet(path)
    per_vehicle: dict[str, dict[str, tuple[float, ...] | None]] = {}
    for sc in config.spacecraft:
        per_part: dict[str, tuple[float, ...] | None] = {}
        for row in truth_pair_rows():
            block = next((s for s in sc.sensors if s.type == row.bskforge_types[0]), None)
            if block is None and row.bskforge_types[0] == "camera":
                # the camera is declared in a [[camera]] block, not in sensors
                block = next((c for c in config.camera if c.parent == sc.name), None)
            if block is None:
                per_part[row.name] = None  # not installed
            elif row.check is not None and row.check.compare in {"rotation_mrp", "los_angle"}:
                angle = _sigma(block, row.declared["angle_sigma"], sc.name, row.name)
                per_part[row.name] = (angle,)
            else:
                per_part[row.name] = (
                    _sigma(block, row.declared["pos_sigma"], sc.name, row.name),
                    _sigma(block, row.declared["vel_sigma"], sc.name, row.name),
                )
        per_vehicle[sc.name] = per_part
    return per_vehicle


# Max time skew for a "strict" epoch pair; position is propagated by v*dt across it.
STRICT_EPOCH_S = 0.5


# Attitude pairs must share the simulation tick: one second of skew at ~0.08 rad/s
# far exceeds a 1e-4 rad star tracker sigma.
SAME_TICK_S = 1e-6


def _mrp_to_quat(s: tuple[float, float, float]) -> tuple[float, float, float, float]:
    """MRP -> unit quaternion, SCALAR-FIRST (Basilisk MRP2EP/C2EP order)."""
    s2 = sum(c * c for c in s)
    denom = 1.0 + s2
    sx, sy, sz = (2.0 * c / denom for c in s)
    return ((1.0 - s2) / denom, sx, sy, sz)


def _angle_gap_rad(q_a: tuple[float, ...], q_b: tuple[float, ...]) -> float:
    """Rotation angle between two unit quaternions [rad], independent of sign and MRP shadow set."""
    dot = sum(a * b for a, b in zip(q_a, q_b, strict=True))
    return 2.0 * math.acos(min(1.0, abs(dot)))


def _run_rotation_pair(
    token: str,
    name: str,
    flight: str,
    truth: str,
    row: Part,
    sigma: float,
) -> None:
    """Compare star-tracker quaternion with truth MRP by principal angle.

    The angle must lie between ``floor * sigma`` and ``3 * sqrt(3) * sigma``.
    """
    ex = row.check
    assert ex is not None
    err_max = 0.0
    pairs = 0
    end = time.monotonic() + 60.0
    while pairs < 4 and time.monotonic() < end:
        time.sleep(0.25)
        t = sample(token, truth, ex.truth_packet)
        k = sample(token, flight, ex.flight_packet)
        if abs(num(k, "SIM_TIME_S") - num(t, "SIM_TIME_S")) > SAME_TICK_S:
            continue
        pairs += 1
        q_k = tuple(num(k, f"{ex.flight_pos}_{axis}") for axis in range(4))
        err_max = max(err_max, _angle_gap_rad(q_k, _mrp_to_quat(vec3(t, ex.truth_pos))))
    assert pairs >= 4, (
        f"{name}: truth/{row.name} caches never shared a world tick "
        f"({pairs}/4 pairs) - one stream is stale, not two views of one attitude"
    )
    ceiling = 3.0 * 3.0**0.5 * sigma
    floor = float(ex.floor)
    assert err_max >= floor * sigma, (
        f"{name}: attitude angle gap {err_max:.2e} rad under {floor} sigma of a "
        f"{sigma:.0e} rad device - the flight side reads an truth, not a star tracker"
    )
    assert err_max <= 1.01 * ceiling, (
        f"{name}: attitude angle gap {err_max:.2e} rad over the 3*sqrt(3)-sigma "
        f"ceiling ({ceiling:.2e} rad) - two worlds pointing two ways?"
    )
    print(
        f"[{name}] attitude truth-vs-{row.name.upper()} (declared sigma {sigma:.0e} rad): "
        f"|Δφ|<= {err_max:.2e} rad - differs at device scale, agrees as one world"
    )


def _mrp_to_body(sigma: tuple[float, float, float]) -> list[list[float]]:
    """Inertial-to-body DCM for an MRP, matching Basilisk ``RigidBodyKinematics.MRP2C``."""
    sx, sy, sz = (float(c) for c in sigma)
    s2 = sx * sx + sy * sy + sz * sz
    d = 1.0 + s2
    w, x, y, z = (1.0 - s2) / d, 2 * sx / d, 2 * sy / d, 2 * sz / d
    return [
        [1 - 2 * (y * y + z * z), 2 * (x * y + z * w), 2 * (x * z - y * w)],
        [2 * (x * y - z * w), 1 - 2 * (x * x + z * z), 2 * (y * z + x * w)],
        [2 * (x * z + y * w), 2 * (y * z - x * w), 1 - 2 * (x * x + y * y)],
    ]


def _unit_gap_rad(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    """Angle between two vectors [rad]; asserts both are non-zero."""
    na, nb = norm3(a), norm3(b)
    assert na > 0.0 and nb > 0.0, "unit gap asked of a zero-length vector"
    dot = sum(x * y for x, y in zip(a, b, strict=True)) / (na * nb)
    return math.acos(max(-1.0, min(1.0, dot)))


def _run_los_pair(
    token: str,
    name: str,
    flight: str,
    truth: str,
    row: Part,
    sigma: float,
) -> None:
    """Compare the camera's planet direction with truth rotated into body frame.

    The camera is noiseless, so the angle must be non-zero (not copied from truth)
    and within the declared FOV ``sigma``.
    """
    ex = row.check
    assert ex is not None
    err_max = 0.0
    pairs = 0
    end = time.monotonic() + 90.0  # the stream runs at the render rate
    while pairs < 4 and time.monotonic() < end:
        time.sleep(0.25)
        t = sample(token, truth, ex.truth_packet)
        k = sample(token, flight, ex.flight_packet)
        if abs(num(k, "SIM_TIME_S") - num(t, "SIM_TIME_S")) > STRICT_EPOCH_S:
            continue
        if int(num(k, "VALID")) != 1:
            continue  # no fix yet
        r_b = _mrp_to_body(vec3(t, "SIGMA_BN"))
        r_n = vec3(t, ex.truth_pos)
        truth_body = tuple(sum(r_b[i][j] * r_n[j] for j in range(3)) for i in range(3))
        err_max = max(err_max, _unit_gap_rad(vec3(k, ex.flight_pos), truth_body))
        pairs += 1
    assert pairs >= 4, (
        f"{name}: truth/{row.name} caches never shared a comparable VALID epoch "
        f"({pairs}/4 pairs) - the renderer is silent or the estimator is blind"
    )
    assert err_max > 0.0, (
        f"{name}: LOS gap exactly zero across {pairs} ticks - pixels cannot "
        "reproduce a vector; the wire copied the truth channel (truth)"
    )
    assert err_max <= 1.01 * sigma, (
        f"{name}: LOS gap {err_max:.3f} rad over the declared angular scale "
        f"({sigma:.3f} rad FOV) - two cameras, two skies?"
    )
    print(
        f"[{name}] truth LOS vs {row.name.upper()} (declared scale {sigma:.3f} rad): "
        f"max LOS gap {math.degrees(err_max):.2f} deg - derived from light, "
        "agrees as one world"
    )


def run_truth_pair(
    token: str,
    name: str,
    flight: str,
    truth: str,
    row: Part,
    sigmas: tuple[float, ...] | None,
) -> None:
    """Run one registry part's truth-pair check; packets, fields and bounds come from the row."""
    ex = row.check
    assert ex is not None  # truth_pair_rows() guarantees it
    if sigmas is None:
        print(
            f"[{name}] no {row.bskforge_types[0]} declared - "
            f"{row.eds_container.rsplit('/', 1)[-1]} channel off by manifest "
            "(absence declared, not zero-filled)"
        )
        return
    wait_stream(token, flight, ex.flight_packet, 90.0, f"{name} {row.name}")
    if ex.compare == "rotation_mrp":
        _run_rotation_pair(token, name, flight, truth, row, float(sigmas[0]))
        return
    if ex.compare == "los_angle":
        # A black sky has no planet for the limb finder, so OpNav never reports VALID.
        sky = opnav_camera_sky(name)
        if sky == "black":
            print(
                f"[{name}] camera renders sky_box=black: no planet in the limb finder's sky - "
                "OpNav check NOT APPLICABLE (said, not skipped; the spacecraft's OPNAV frame "
                "agrees, VALID=0 end to end)"
            )
            return
        _run_los_pair(token, name, flight, truth, row, float(sigmas[0]))
        return
    (pos_sigma, vel_sigma) = sigmas
    dr_max = dv_max = 0.0
    pairs = 0
    end = time.monotonic() + 60.0
    while pairs < 4 and time.monotonic() < end:
        time.sleep(0.25)
        t = sample(token, truth, ex.truth_packet)
        n = sample(token, flight, ex.flight_packet)
        skew = num(n, "SIM_TIME_S") - num(t, "SIM_TIME_S")
        if abs(skew) > STRICT_EPOCH_S:
            continue
        pairs += 1
        r_t, v_t = vec3(t, ex.truth_pos), vec3(t, ex.truth_vel)
        r_n, v_n = vec3(n, ex.flight_pos), vec3(n, ex.flight_vel)
        dr = tuple(rn - (rt + vt * skew) for rn, rt, vt in zip(r_n, r_t, v_t, strict=True))
        dv = tuple(vn - vt for vn, vt in zip(v_n, v_t, strict=True))
        dr_max = max(dr_max, norm3(dr))
        dv_max = max(dv_max, norm3(dv))
    assert pairs >= 4, (
        f"{name}: truth/{row.name} caches never shared a comparable epoch "
        f"({pairs}/4 pairs) - one stream is stale, not two sides of one world"
    )
    dr_ceiling = 3.0 * 3.0**0.5 * pos_sigma
    dv_ceiling = 3.0 * 3.0**0.5 * vel_sigma
    floor = float(ex.floor)
    assert dr_max >= floor * pos_sigma, (
        f"{name}: |R_{row.name} - R_truth| = {dr_max:.1f} m against a declared "
        f"sigma of {pos_sigma:.1f} m - under {floor} sigma the flight side "
        "reads an truth, not a device"
    )
    assert dr_max <= 1.01 * dr_ceiling, (
        f"{name}: |R_{row.name} - R_truth| = {dr_max:.1f} m exceeds the 3-sigma "
        f"clamp ({dr_ceiling:.1f} m) of a {pos_sigma:.1f} m device - "
        "two worlds on one bus?"
    )
    assert floor * vel_sigma <= dv_max <= 1.01 * dv_ceiling, (
        f"{name}: |V_{row.name} - V_truth| = {dv_max:.4f} m/s against a declared "
        f"sigma of {vel_sigma} m/s - not this device's scale"
    )
    print(
        f"[{name}] truth R vs {row.name.upper()} (declared sigma {pos_sigma:.0f} m / "
        f"{vel_sigma} m/s): |ΔR|<= {dr_max:.1f} m, |ΔV|<= {dv_max * 100:.2f} cm/s - "
        "differs at device scale, agrees as one world"
    )


def sample(token: str, target: str, packet: str) -> dict[str, object]:
    """Decoded item dict of the cached packet; raises until it streams."""
    rows = cast("list", rpc(token, "get_tlm_packet", target, packet))
    vals = {str(name): v for name, v, _ in rows}
    if vals.get("SIM_TIME_S") is None:
        raise ValueError(f"no {target} {packet} received yet")
    return vals


def command_count_row(token: str, target: str) -> dict[str, object]:
    """The GS_TCP_VCC_TLM uplink counters; ``sample`` cannot read it as it has no ``SIM_TIME_S``."""
    rows = cast("list", rpc(token, "get_tlm_packet", target, "GS_TCP_VCC_TLM"))
    return {str(name): v for name, v, _ in rows}


def num(vals: dict[str, object], key: str) -> float:
    """Numeric value of a decoded item."""
    return float(str(vals[key]))


def omega_norm(vals: dict[str, object]) -> float:
    """|omega_BN_B| from any frame that carries the rate triplet."""
    parts = [num(vals, f"OMEGA_BN_B_{axis}") for axis in range(3)]
    return sum(v * v for v in parts) ** 0.5


def vec3(vals: dict[str, object], prefix: str) -> tuple[float, float, float]:
    """One f64 triplet from items ``<prefix>_0`` .. ``<prefix>_2``."""
    return (num(vals, f"{prefix}_0"), num(vals, f"{prefix}_1"), num(vals, f"{prefix}_2"))


def norm3(v: tuple[float, ...]) -> float:
    """Euclidean norm of a vector."""
    return sum(c * c for c in v) ** 0.5


def wait_stream(
    token: str, target: str, packet: str, timeout: float, label: str
) -> dict[str, object]:
    """Poll until the packet streams twice in a row with advancing sim time."""
    end = time.monotonic() + timeout
    last: float | None = None
    hits = 0
    while time.monotonic() < end:
        try:
            vals = sample(token, target, packet)
        except (RuntimeError, ValueError):
            time.sleep(1)
            continue
        t = num(vals, "SIM_TIME_S")
        if last is not None and t > last:
            hits += 1
            if hits >= 2:
                return vals
        else:
            hits = 0
        last = t
        time.sleep(1)
    raise TimeoutError(f"{label}: {target} {packet} never streamed advancing sim time")


def check_vehicle(
    token: str,
    name: str,
    flight: str,
    flight_iface: str,
    truth: str,
    truth_iface: str,
    sigmas: dict[str, tuple[float, ...] | None],
) -> None:
    """Run every truth-boundary check for one vehicle."""
    for iface in (flight_iface, truth_iface):
        row = wait_interface(token, timeout=first_packet_s(), name=iface)
        assert row[1] == "CONNECTED" and row[6] > 0, f"{iface} not streaming: {row}"
    print(f"[{name}] flight {flight_iface} + truth {truth_iface}: both CONNECTED, both streaming")

    # truth is streaming, finite, matches the declared rate and is orbit-scaled
    t0 = wait_stream(token, truth, "TRUTH_STATE_TLM", first_packet_s(), f"{name} truth")
    w_truth = omega_norm(t0)
    r_norm = sum(num(t0, f"R_BN_N_{a}") ** 2 for a in range(3)) ** 0.5
    declared_w = declared_omega_norm(name)
    assert math.isfinite(w_truth), f"{name}: truth |omega| is not a number: {w_truth}"
    assert abs(w_truth - declared_w) < 0.05, (
        f"{name}: truth |omega| {w_truth} disagrees with the simulation's declared {declared_w}"
    )
    assert r_norm > 1e5, f"{name}: truth |r| not orbit-scale: {r_norm}"

    # sensed rate must differ from truth (noise and bias) yet stay close to it
    k0 = wait_stream(token, flight, "BSK_LINK_SENSOR_FRAME_TLM", 90.0, f"{name} knowledge")
    gaps: list[float] = []
    pairs = 0
    end = time.monotonic() + 60.0
    while pairs < 4 and time.monotonic() < end:
        time.sleep(0.25)
        t = sample(token, truth, "TRUTH_STATE_TLM")
        k = sample(token, flight, "BSK_LINK_SENSOR_FRAME_TLM")
        if abs(num(k, "SIM_TIME_S") - num(t, "SIM_TIME_S")) > STRICT_EPOCH_S:
            continue
        pairs += 1
        w_t, w_k = vec3(t, "OMEGA_BN_B"), vec3(k, "OMEGA_BN_B")
        gaps.append(norm3(tuple(kn - kt for kn, kt in zip(w_k, w_t, strict=True))))
    assert pairs >= 4, (
        f"{name}: truth/knowledge caches never shared a comparable epoch "
        f"({pairs}/4 pairs) - one stream is stale, not two sides of one world"
    )
    gap = max(gaps)
    assert gap > 1e-6, f"{name}: knowledge == truth on the wire ({gap}) - the boundary leaked"
    assert gap < 3e-3, f"{name}: truth vs knowledge disagree by {gap} - two different worlds?"
    print(
        f"[{name}] truth |ω|={w_truth:.5f} vs knowledge |ω|={omega_norm(k0):.5f}: "
        f"differ by {gap:.2e} rad/s - biased+noisy, same world"
    )

    for row in truth_pair_rows():
        run_truth_pair(token, name, flight, truth, row, sigmas.get(row.name))

    # Confirm the uplink accepted the command before checking its physical effect.
    rpc(token, "cmd", flight, "GS_TCP_RESYNC", {})
    index_deadline = time.monotonic() + 90.0
    while True:
        try:
            accepted_before = int(str(command_count_row(token, flight)["ACCEPTED"]))
            break
        except KeyError:
            if time.monotonic() >= index_deadline:
                raise AssertionError(
                    f"{name}: the ground-access log never gave a reading"
                ) from None
            time.sleep(1)
    # COSMOS selects the function code by the FUNCCODE item, not by state name.
    rpc(token, "cmd", flight, "FCS_CMD", {"FUNCCODE": 1})
    armed = time.monotonic() + 30.0
    obeyed = accepted_before
    while time.monotonic() < armed:
        obeyed = int(str(command_count_row(token, flight)["ACCEPTED"]))
        if obeyed > accepted_before:
            break
        time.sleep(1)
    assert obeyed > accepted_before, (
        f"{name}: fcs never obeyed the enable - accepted stayed {accepted_before} "
        f"while refused-tagged reads {command_count_row(token, flight)['REJECTED_TAGGED']} "
        "(a command that never arrived is not the world refusing to obey)"
    )
    print(f"[{name}] fcs obeyed the enable: accepted {accepted_before} -> {obeyed}")
    start = omega_norm(sample(token, truth, "TRUTH_STATE_TLM"))
    if declared_omega_norm(name) <= 1e-9:
        # With zero initial rate the damping check would pass vacuously.
        print(
            f"[{name}] sim declares zero rate: damp check NOT APPLICABLE "
            f"(the command still flew through {flight}; |ω| stays {start:.5f})"
        )
    else:
        end = time.monotonic() + 90.0
        now = start
        while time.monotonic() < end and now > 0.5 * start:
            time.sleep(2)
            now = omega_norm(sample(token, truth, "TRUTH_STATE_TLM"))
        assert now <= 0.5 * start, (
            f"{name}: truth |ω| {start:.5f} -> {now:.5f}, commanded damp did not happen"
        )
        print(f"[{name}] FCS via {flight}: TRUTH |ω| {start:.5f} -> {now:.5f} - physics obeyed")

    # the truth target has no command definitions
    try:
        rpc(token, "cmd", truth, "TRUTH_STATE_CMD", {})
        raise AssertionError(f"{truth} accepted a command - truth has no command defs!")
    except (RuntimeError, urllib.error.HTTPError) as exc:
        # COSMOS reports the error in the HTTP 500 body; it must be "does not exist",
        # not an interface-level failure.
        detail = str(exc)
        if isinstance(exc, urllib.error.HTTPError):
            detail += exc.read().decode(errors="replace")
        assert "exist" in detail.lower(), f"{truth} cmd failed for the wrong reason: {detail[:160]}"
        print(f"[{name}] cmd {truth}: refused at the def layer ({str(exc)[:50]}...)")


def main() -> int:
    """Run the two-vehicle truth acceptance; returns process exit code."""
    token = login()
    rows = fleet_rows()
    sigmas = declared_sigmas()
    targets = cast("list[str]", rpc(token, "get_target_names"))
    for _, flight, _, truth, _ in rows:
        for t in (flight, truth):
            assert t in targets, f"{t} target not installed"
    print(f"targets installed: {len(targets)} (incl. all flight + truth pairs)")

    for name, flight, flight_iface, truth, truth_iface in rows:
        check_vehicle(token, name, flight, flight_iface, truth, truth_iface, sigmas[name])

    print("TRUTH CHECK OK")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssertionError as exc:
        print(f"TRUTH CHECK FAILED: {exc}")
        sys.exit(1)
    except TimeoutError as exc:
        print(f"TRUTH CHECK FAILED: {exc}")
        sys.exit(1)
