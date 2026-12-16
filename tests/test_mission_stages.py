"""The scheduled-actions check credits the sequence only with commands the ground did not send."""

from __future__ import annotations

from sim.mission_stages import SEQUENCE_FCS_COMMANDS, sequence_commands


def test_the_ground_poll_alone_does_not_pass() -> None:
    """A counter moved only by the ground's NOOP credits the sequence with nothing."""
    assert sequence_commands(10, 11, ground_noops=1) == 0


def test_both_sequence_commands_pass() -> None:
    """The sequence's NOOP and SET_GAIN plus one ground poll meet the requirement."""
    assert sequence_commands(10, 13, ground_noops=1) == SEQUENCE_FCS_COMMANDS


def test_the_uint8_counter_wraps() -> None:
    """A delta across the uint8 wrap counts forward."""
    assert sequence_commands(254, 1, ground_noops=1) == 2
