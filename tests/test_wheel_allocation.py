"""Body torque reaches the wheels along their spin axes, for any wheel set the wire carries."""

from __future__ import annotations

import numpy as np
import pytest

from sim.forge_scenario.effectors import wheel_allocation
from sim.parts import load_registry, max_wheels, wire_sizes

C, S = 0.816497, 0.577350
PYRAMID = [[C, 0.0, S], [0.0, C, S], [-C, 0.0, S], [0.0, -C, S]]


def test_axis_aligned_wheels_take_the_negated_torque_exactly() -> None:
    """Three body-axis wheels get ``-T`` bit for bit, so existing runs keep their digests."""
    torque = np.array([0.123456789, -1.5e-3, 2.0])
    motor = wheel_allocation([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]) @ torque
    assert motor.tolist() == (-torque).tolist()


def test_a_pyramid_delivers_the_requested_torque_with_least_effort() -> None:
    """Four canted wheels produce exactly ``T`` on the body (``-Gs u``) with minimum-norm ``u``."""
    torque = np.array([0.4, -0.2, 0.7])
    alloc = wheel_allocation(PYRAMID)
    motor = alloc @ torque
    gs = np.array(PYRAMID).T / np.linalg.norm(PYRAMID[0])
    assert -gs @ motor == pytest.approx(torque, abs=1e-12)
    assert motor == pytest.approx(-np.linalg.pinv(gs) @ torque, abs=1e-12)
    assert alloc.shape == (4, 3)


def test_a_planar_set_uses_the_pseudo_inverse() -> None:
    """Two wheels span a plane: the out-of-plane request is dropped, the rest delivered."""
    alloc = wheel_allocation([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
    assert (alloc @ np.array([1.0, 2.0, 3.0])).tolist() == pytest.approx([-1.0, -2.0])


def test_the_wire_carries_a_pyramid_and_spares() -> None:
    """The registry's wheel slots hold at least a four-wheel pyramid."""
    assert max_wheels() >= 4
    assert wire_sizes(load_registry()) == {"BSK_LINK_MAX_WHEELS": max_wheels()}
