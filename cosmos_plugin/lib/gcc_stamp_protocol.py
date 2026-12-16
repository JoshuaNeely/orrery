"""COSMOS write protocol that prefixes each command with the ground command count.

The vehicle accepts a command only if gcc == vcc + 1. The prefix format matches
sim/gcc_link.py (checked in tests/test_gcc_stamp.py): four bytes, big-endian,
leading nibble 0xA, 28-bit counter.

This protocol must be declared after length_protocol in plugin.txt, so the
length field does not count the prefix; tests/test_gcc_stamp.py checks the order.
The counter is per interface (per vehicle) and not persisted: after a COSMOS
restart, resync with GCC_SYNC.
"""

try:  # openc3 exists in the COSMOS container, not in offline tests
    from openc3.interfaces.protocols.protocol import Protocol
except ImportError:  # pragma: no cover - test host fallback
    from typing import Any

    Protocol: Any = object

TAG_NIBBLE = 0xA
PREFIX_BYTES = 4
GCC_MAX = 0x0FFFFFFF  # 28-bit window; mirrors GS_TCP_GCC_MAX in gs_tcp_app.h


def stamp(counter: int) -> bytes:
    """Return the 4-byte prefix for ``counter``: big-endian, tag in the leading nibble."""
    return ((TAG_NIBBLE << 28) | (counter & GCC_MAX)).to_bytes(PREFIX_BYTES, "big")


class GccStampProtocol(Protocol):
    """Prepend the ground command count to every frame this interface writes.

    The counter advances on every write, accepted or not. ``protocol_cmd("GCC_SYNC",
    count)`` sets it to the vehicle's reported VCC so the next command carries
    count + 1. There is no option to send without a count.
    """

    def __init__(self) -> None:
        """Start at count 0 so the first frame carries 1."""
        super().__init__()
        self.counter = 0
        self.syncs = 0

    def write_data(self, data: bytes, extra: object = None) -> tuple[bytes, object]:
        """Prefix the next count to the frame."""
        self.counter = (self.counter + 1) & GCC_MAX
        return stamp(self.counter) + data, extra

    def protocol_cmd(self, cmd_name: str, *cmd_args: object) -> object:
        """Handle GCC_SYNC <count> and GCC_STATUS."""
        if cmd_name == "GCC_SYNC":
            if len(cmd_args) != 1:
                raise ValueError("GCC_SYNC takes exactly one count")
            self.counter = int(str(cmd_args[0])) & GCC_MAX
            self.syncs += 1
            return True
        if cmd_name == "GCC_STATUS":
            return str({"counter": self.counter, "syncs": self.syncs})
        return False  # not handled by this protocol

    def write_details(self) -> dict[str, object]:
        """Return the current counter for the COSMOS interface details view."""
        return {"name": self.__class__.__name__, "counter": self.counter, "syncs": self.syncs}
