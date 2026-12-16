"""Pointing control: steer a body's -Z boresight at another body using simulation truth.

Attitude and error are MRPs (truth ``sigma_BN``); the PD torque is clamped to
the wheel limit and engages at a planned absolute sim time
(``sim.rendezvous_ats.pointing_engage_s``).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from sim.forge_scenario import ForgeBody

#: Earth gravitational parameter [m^3 s^-2], Basilisk's value, shared with sim.rendezvous_ats.
MU = 398600.4415e9

#: torque limit (N m) of the 2 N m reaction wheels every spacecraft here carries.
TORQUE_MAX = 2.0

#: PD gains: with ``sddot = u/(4I)``, omega_n = sqrt(KP/4I) and zeta = KD/(2 I omega_n);
#: KP 16 / KD 80 gives zeta ~ 1.03 and ~90 s settling from a 90-degree offset.
KP = 16.0
KD = 80.0

#: camera boresight in the body frame.
BORESIGHT_B = np.array([0.0, 0.0, -1.0])

#: a 3-vector as a tuple or ndarray; converted with np.asarray.
Vec = Sequence[float] | np.ndarray


# ------------------------------------------------------------------ quaternions


def mrp_to_q(sigma: Vec) -> np.ndarray:
    """Convert MRP ``sigma_BN`` to the ``[BN]`` quaternion ``[e1, e2, e3, eta]``."""
    s = np.asarray(sigma[:3], dtype=float)  # the truth field is 4 wide with padding
    s2 = float(s @ s)
    return np.append(2.0 * s / (1.0 + s2), (1.0 - s2) / (1.0 + s2))


def as_q(attitude: Vec) -> np.ndarray:
    """Normalize an attitude to the ``[BN]`` quaternion ``[e1, e2, e3, eta]``.

    Accepts an MRP ``sigma_BN`` (3 elements, or 4 with padding) or a 4-element quaternion.
    """
    a = np.asarray(attitude, dtype=float)
    return mrp_to_q(a) if a.size == 3 else a


def q_to_matrix(q: Vec) -> np.ndarray:
    """Return the ``[BN]`` direction-cosine matrix of ``q = [e1, e2, e3, eta]``.

    Same convention as ``RigidBodyKinematics.EP2C``: ``v_B = C(q) v_N``.
    """
    e1, e2, e3, eta = (float(c) for c in q)
    return np.array(
        [
            [1 - 2 * (e2 * e2 + e3 * e3), 2 * (e1 * e2 + e3 * eta), 2 * (e1 * e3 - e2 * eta)],
            [2 * (e1 * e2 - e3 * eta), 1 - 2 * (e1 * e1 + e3 * e3), 2 * (e2 * e3 + e1 * eta)],
            [2 * (e1 * e3 + e2 * eta), 2 * (e2 * e3 - e1 * eta), 1 - 2 * (e1 * e1 + e2 * e2)],
        ]
    )


def matrix_to_q(c_bn: np.ndarray) -> np.ndarray:
    """Return the unit quaternion ``[e1, e2, e3, eta]`` of a ``[BN]`` matrix.

    Inverse of :func:`q_to_matrix`. In this convention ``e1 = (C12 - C21) / 4 eta``;
    near 180 degrees the largest-diagonal branch is used.
    """
    c = np.asarray(c_bn, dtype=float)
    trace = float(np.trace(c))
    if trace > -1.0 + 1e-12:
        s = math.sqrt(trace + 1.0) * 2.0  # s = 4 * eta
        q = np.array(
            [
                (c[1, 2] - c[2, 1]) / s,
                (c[2, 0] - c[0, 2]) / s,
                (c[0, 1] - c[1, 0]) / s,
                0.25 * s,
            ]
        )
    else:  # near 180 degrees: eta ~ 0, use the largest diagonal
        i = int(np.argmax(np.diag(c)))
        j, k = (i + 1) % 3, (i + 2) % 3
        e = np.zeros(3)
        e[i] = 0.5 * math.sqrt(max(0.0, 1.0 + c[i, i] - c[j, j] - c[k, k]))
        e[j] = c[j, i] / (4.0 * e[i]) if e[i] > 1e-12 else 0.0
        e[k] = c[k, i] / (4.0 * e[i]) if e[i] > 1e-12 else 0.0
        q = np.append(e, 0.0)
    q /= np.linalg.norm(q)
    if not np.allclose(q_to_matrix(q), c, atol=1e-8):
        q = -q  # q and -q are the same rotation
    return q


def boresight_in_n(attitude: Vec) -> np.ndarray:
    """Return the camera axis ``-Z_B`` in the inertial frame."""
    return q_to_matrix(as_q(attitude)).T @ BORESIGHT_B


def pointing_angle_rad(attitude: Vec, r_chaser: Vec, r_target: Vec) -> float:
    """Return the angle between the boresight and the true line of sight [rad]."""
    los = np.asarray(r_target, dtype=float) - np.asarray(r_chaser, dtype=float)
    los /= np.linalg.norm(los)
    axis = boresight_in_n(attitude)
    return float(np.arccos(np.clip(np.dot(axis, los), -1.0, 1.0)))


# ------------------------------------------------------------------ control


def mrp_error(sigma_cur: Vec, q_des: Vec) -> np.ndarray:
    """Return the tracking error MRP ``sigma_CR`` (current relative to desired).

    Computed as ``C_CR = C_cur C_des^T`` and switched to the shadow set so ``|sigma| <= 1``.
    """
    c_cur = q_to_matrix(as_q(sigma_cur))
    c_des = q_to_matrix(q_des)
    c_cr = c_cur @ c_des.T  # [CR] = [CN][NR]
    s = _dcm_to_mrp(c_cr)
    if float(np.linalg.norm(s)) > 1.0:  # shadow set: shortest rotation
        s = -s / float(s @ s)
    return s


def _dcm_to_mrp(c: np.ndarray) -> np.ndarray:
    """Return the MRP of a ``[BN]`` matrix (Schaub-Haubold 3.115)."""
    e = matrix_to_q(c)
    if e[3] < 0.0:
        e = -e  # shortest rotation
    denom = 1.0 + e[3]
    if denom < 1e-12:  # 180 degrees: MRP is singular; use the shadow set
        return np.array([1e-12, 0.0, 0.0])
    return e[:3] / denom


def bmat_mrp(sigma: np.ndarray) -> np.ndarray:
    """Return ``B(sigma)^T`` from Basilisk's ``sigma_dot = 1/4 B(sigma)^T omega_bn_B``."""
    s = np.asarray(sigma, dtype=float)
    x, y, z = float(s[0]), float(s[1]), float(s[2])
    ss = x * x + y * y + z * z
    return np.array(
        [
            [1 - ss, -2.0 * z, 2.0 * y],
            [2.0 * z, 1 - ss, -2.0 * x],
            [-2.0 * y, 2.0 * x, 1 - ss],
        ]
    )


def desired_q(r_chaser: Vec, v_chaser: Vec, los_n: Vec) -> np.ndarray:
    """Return the attitude that points -Z_B along ``los_n``, with roll set by the orbit normal.

    ``z_B = -los``, ``y_B`` is the orbit normal projected off the LOS, and
    ``x_B = y_B x z_B``. The LOS is nearly along velocity at arrival, so velocity cannot set roll.
    """
    z_b = -np.asarray(los_n, dtype=float)
    z_b /= np.linalg.norm(z_b)
    h = np.cross(np.asarray(r_chaser, dtype=float), np.asarray(v_chaser, dtype=float))
    y_b = h - float(np.dot(h, z_b)) * z_b
    n = np.linalg.norm(y_b)
    if n < 1e-9:  # LOS along the orbit normal
        helper = np.array([0.0, 0.0, 1.0]) if abs(z_b[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
        y_b = helper - float(np.dot(helper, z_b)) * z_b
        n = np.linalg.norm(y_b)
    y_b /= n
    x_b = np.cross(y_b, z_b)  # right-handed; checked by det() below
    r_nb = np.column_stack([x_b, y_b, z_b])  # body axes as columns
    assert np.linalg.det(r_nb) > 0.999, "the desired frame must be right-handed"
    return matrix_to_q(r_nb.T)  # matrix_to_q takes [BN]


def desired_rate(
    r_chaser: Vec,
    v_chaser: Vec,
    r_target: Vec,
    v_target: Vec,
    q_des: np.ndarray,
    eps: float = 1.0,
) -> np.ndarray:
    """Return the rate ``[rad/s]`` at which ``q_des`` turns.

    Propagates both bodies ``eps`` seconds under two-body gravity and
    differences the two desired frames.
    """
    r = np.asarray(r_chaser, dtype=float)
    v = np.asarray(v_chaser, dtype=float)
    rt = np.asarray(r_target, dtype=float)
    vt = np.asarray(v_target, dtype=float)
    a = -MU * r / float(np.linalg.norm(r)) ** 3
    at = -MU * rt / float(np.linalg.norm(rt)) ** 3
    r1 = r + eps * v + 0.5 * eps * eps * a
    v1 = v + eps * a
    rt1 = rt + eps * vt + 0.5 * eps * eps * at
    los1 = rt1 - r1
    los1 /= np.linalg.norm(los1)
    q1 = desired_q(r1, v1, los1)
    # The inertial rate is the vector of the skew matrix (d1 - d0) d0^T / eps.
    d1 = q_to_matrix(q1).T  # desired body axes at t+eps, in inertial
    d0 = q_to_matrix(q_des).T
    skew = (d1 - d0) @ d0.T / eps
    omega_n = 0.5 * np.array(
        [skew[2, 1] - skew[1, 2], skew[0, 2] - skew[2, 0], skew[1, 0] - skew[0, 1]]
    )
    return q_to_matrix(q_des) @ omega_n  # in the desired body frame


def pointing_torque(
    attitude: Vec,
    omega_bn_b: Vec,
    r_chaser: Vec,
    v_chaser: Vec,
    r_target: Vec,
    v_target: Vec,
) -> np.ndarray:
    """Return the body-frame torque [N m] that steers -Z_B toward the target.

    PD on the MRP error with damping on ``omega - omega_des``, so tracking a
    turning target leaves no steady offset; clamped to ``TORQUE_MAX``.
    """
    los = np.asarray(r_target, dtype=float) - np.asarray(r_chaser, dtype=float)
    los /= np.linalg.norm(los)
    q_des = desired_q(r_chaser, v_chaser, los)
    s = mrp_error(attitude, q_des)
    omega_des = desired_rate(r_chaser, v_chaser, r_target, v_target, q_des)
    # Rotate omega_des from the desired frame into the current body frame.
    omega_des = omega_des + np.cross(s, omega_des)
    u = -KP * s - KD * (np.asarray(omega_bn_b, dtype=float) - omega_des)
    norm = float(np.linalg.norm(u))
    if norm > TORQUE_MAX:
        u *= TORQUE_MAX / norm
    return u


def pointing_wrap(
    base: Callable[[np.ndarray], None],  # the channel's apply_torque
    chaser: ForgeBody,  # the pointing vehicle
    target: ForgeBody,  # the vehicle it points at
    engage_s: float,
) -> Callable[[np.ndarray], None]:
    """Wrap apply_torque so the pointing torque is added from sim time ``engage_s``.

    The commanded torque (FCS answer or zero) passes through unchanged.
    """

    def apply(torque: np.ndarray) -> None:
        extra = np.zeros(3)
        t = chaser.truth()
        if t.sim_time_s >= engage_s:
            tt = target.truth()
            extra = pointing_torque(
                t.sigma_bn,
                t.omega_bn_b,
                t.r_bn_n,
                t.v_bn_n,
                tt.r_bn_n,
                tt.v_bn_n,
            )
        base(np.asarray(torque, dtype=float) + extra)

    return apply
