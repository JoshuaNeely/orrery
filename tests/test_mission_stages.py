"""The scheduled-actions check credits the sequence only with commands the ground did not send."""

from __future__ import annotations

from sim.mission_stages import (
    SEQUENCE_FCS_COMMANDS,
    in_force_frame,
    narrates_gain,
    sequence_commands,
)


def test_the_ground_poll_alone_does_not_pass() -> None:
    """A counter moved only by the ground's NOOP credits the sequence with nothing."""
    assert sequence_commands(10, 11, ground_noops=1) == 0


def test_the_sequence_noop_passes() -> None:
    """The sequence's NOOP plus one ground poll meets the requirement."""
    assert sequence_commands(10, 12, ground_noops=1) == SEQUENCE_FCS_COMMANDS


def test_the_uint8_counter_wraps() -> None:
    """A delta across the uint8 wrap counts forward."""
    assert sequence_commands(254, 1, ground_noops=1) == 2


def test_the_gains_event_names_its_frame_and_gain() -> None:
    """The FCS.Gains event is read for the frame it takes effect and the gain it carries."""
    text = "FCS.Gains in force from frame 412: Kp=+11 +12 +13, CRC 0x1A2B3C4D"
    assert in_force_frame(text) == 412
    assert narrates_gain(text, (11.0, 12.0, 13.0))
    assert not narrates_gain(text, (60.0, 50.0, 45.0))
    assert in_force_frame("FCS.Limits rejected: WheelLimit = -5, need (0, 10000]") == -1
