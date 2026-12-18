"""The flight computer's hardware watchdog, timed in simulated seconds.

HS sets, enables and services it through ``orrery_watchdog.c``; bsk_link reports that state
ahead of every step ack on topic ``WATCHDOG``. An enabled watchdog left unserviced for longer
than its timeout expires once; the next service, or the first report of a new boot, re-arms it.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

TOPIC_WATCHDOG = b"WATCHDOG"
#: ORRERY_WatchdogState_t: enabled, timeout [ms], services since boot.
WATCHDOG_FMT = "<III"


@dataclass(frozen=True)
class WatchdogReport:
    """One bsk_link report of the watchdog state HS set."""

    enabled: bool
    timeout_s: float
    services: int


def decode_watchdog(body: bytes) -> WatchdogReport:
    """Unpack a ``WATCHDOG`` frame; raises ValueError on a wrong size."""
    if len(body) != struct.calcsize(WATCHDOG_FMT):
        raise ValueError(f"watchdog report is {len(body)} B, not {struct.calcsize(WATCHDOG_FMT)}")
    enabled, timeout_ms, services = struct.unpack(WATCHDOG_FMT, body)
    return WatchdogReport(bool(enabled), timeout_ms / 1000.0, services)


@dataclass
class Watchdog:
    """The world's copy of one flight computer's watchdog."""

    report: WatchdogReport | None = None
    serviced_s: float = 0.0
    expired: bool = False
    expiries: int = 0

    def note(self, report: WatchdogReport, sim_time_s: float) -> None:
        """Take a report received at ``sim_time_s``; a service or a new boot re-arms the timer."""
        last = self.report
        if last is None or report.services != last.services or report.enabled != last.enabled:
            self.serviced_s = sim_time_s
            self.expired = False
        self.report = report

    def expires(self, sim_time_s: float) -> bool:
        """True once when an enabled watchdog has gone unserviced past its timeout."""
        report = self.report
        if report is None or not report.enabled or report.timeout_s <= 0.0 or self.expired:
            return False
        if sim_time_s - self.serviced_s <= report.timeout_s + 1e-9:
            return False
        self.expired = True
        self.expiries += 1
        return True
