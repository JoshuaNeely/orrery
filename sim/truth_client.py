"""Operator reader for the truth TCP stream: whole frames only, with a named cause on failure.

Frames are ``[id][reserved][u16 BE length][payload]`` and are returned only when
complete. This is a host-side debug view of truth; operators use COSMOS telemetry.
Receiving nothing raises an error that names the likely cause: the link emulator's
state frame (id 3) shows the link as the emulator sees it, a refused connect means the
simulation is down, and a timeout names the silent port.
"""

from __future__ import annotations

import argparse
import math
import socket
import struct
import sys
import time
from dataclasses import dataclass

from codegen.eds2cosmos import (
    TRUTH_CONTACT_PACKET_ID,
    TRUTH_LINK_PACKET_ID,
    TRUTH_PACKET_ID,
)
from sim.eds_link import _lib, entry
from sim.fleet import ports, scenario_vehicles
from sim.link_emulator import LINK_STATE_FMT, MODES

_HEADER = struct.Struct(">BBH")


class TruthClientError(RuntimeError):
    """Truth stream failure naming the cause: connect, silence, or bad framing."""


@dataclass(frozen=True)
class Frame:
    """One whole truth-stream frame: the id byte and its complete payload."""

    packet_id: int
    payload: bytes


@dataclass(frozen=True)
class TruthRow:
    """A decoded ``BSK_LINK/TruthState``."""

    sim_time_s: float
    r_bn_n: tuple[float, float, float]
    v_bn_n: tuple[float, float, float]
    sigma_bn: tuple[float, float, float, float]
    omega_bn_b: tuple[float, float, float]


def read_frames(sock: socket.socket, want: int, timeout_s: float) -> list[Frame]:
    """Read ``want`` whole frames from a stream socket.

    Raises TruthClientError on timeout, naming the frames collected and
    whether a link-state frame was seen.
    """
    frames: list[Frame] = []
    link_seen: dict[str, object] | None = None
    buf = bytearray()
    deadline = time.monotonic() + timeout_s
    while len(_truth(frames)) < want and time.monotonic() < deadline:
        try:
            chunk = sock.recv(65536)
        except TimeoutError as exc:
            raise _silence_error(frames, link_seen, want, timeout_s) from exc
        except OSError as exc:
            raise TruthClientError(f"read failed mid-stream: {exc}") from exc
        if not chunk:
            raise _silence_error(frames, link_seen, want, timeout_s)
        buf += chunk
        while len(buf) >= _HEADER.size:
            packet_id, _reserved, length = _HEADER.unpack(buf[: _HEADER.size])
            if len(buf) < _HEADER.size + length:
                break  # wait for the whole payload
            payload = bytes(buf[_HEADER.size : _HEADER.size + length])
            del buf[: _HEADER.size + length]
            if packet_id == TRUTH_LINK_PACKET_ID:
                link_seen = decode_link_state(payload)
                continue  # link-state frames are not truth rows
            frames.append(Frame(packet_id=packet_id, payload=payload))
            if packet_id == TRUTH_PACKET_ID and len(_truth(frames)) >= want:
                break
    if len(_truth(frames)) < want:
        raise _silence_error(frames, link_seen, want, timeout_s)
    return frames


def _truth(frames: list[Frame]) -> list[Frame]:
    return [f for f in frames if f.packet_id == TRUTH_PACKET_ID]


def _silence_error(
    frames: list[Frame], link: dict[str, object] | None, want: int, timeout_s: float
) -> TruthClientError:
    have = len(_truth(frames))
    named = f"got {have}/{want} truth frames in {timeout_s:.0f} s;"
    if link is not None:
        named += (
            f" the link emulator reports mode={link['mode']} access={link['access']} "
            f"(rows_seen={link['rows_seen']}); truth is never gated, so read the world log"
        )
    elif have == 0:
        named += (
            " no link frame either: the world is up but quiet, or this port is "
            "not the vehicle you meant (check 'python -m control status')"
        )
    else:
        named += " the stream stalled mid-count (a gateway that drops says so; check its log)"
    return TruthClientError(named)


def connect(host: str, port: int, timeout_s: float) -> socket.socket:
    """Open the truth TCP socket, or raise naming what to check."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout_s)
    try:
        sock.connect((host, port))
    except (ConnectionRefusedError, OSError) as exc:
        sock.close()
        raise TruthClientError(
            f"cannot reach the truth wire at {host}:{port} ({exc}): is the fleet up "
            "('python -m control status'), and is that port published to this host?"
        ) from exc
    return sock


def decode_truth(payload: bytes) -> TruthRow:
    """Decode a ``BSK_LINK/TruthState`` payload through the EDS model."""
    lib = _lib()
    obj = entry("BSK_LINK/TruthState")(lib.PackedObject(payload))
    return TruthRow(
        sim_time_s=obj["SimTimeS"](),
        r_bn_n=tuple(obj["r_BN_N"][i]() for i in range(3)),
        v_bn_n=tuple(obj["v_BN_N"][i]() for i in range(3)),
        sigma_bn=tuple(obj["sigma_BN"][i]() for i in range(4)),
        omega_bn_b=tuple(obj["omega_BN_B"][i]() for i in range(3)),
    )


def decode_link_state(payload: bytes) -> dict[str, object]:
    """Decode the link emulator's LinkState frame (LINK_STATE_FMT)."""
    (
        mode,
        access,
        up,
        down,
        t,
        rows,
        up_pass,
        up_drop,
        down_pass,
        down_drop,
        rate,
        queued,
        rate_dropped,
        utilisation,
        delay,
        up_in_flight,
        down_in_flight,
        up_due,
        up_unconfirmed,
    ) = struct.unpack(LINK_STATE_FMT, payload)
    return {
        "mode": MODES[mode] if mode < len(MODES) else f"unknown {mode}",
        "access": bool(access),
        "uplink_open": bool(up),
        "downlink_open": bool(down),
        "result_sim_time_s": t,
        "rows_seen": rows,
        "uplink_passed": up_pass,
        "uplink_dropped": up_drop,
        "downlink_passed": down_pass,
        "downlink_dropped": down_drop,
        "downlink_rate_bps": rate,
        "tx_queued_bytes": queued,
        "rate_dropped": rate_dropped,
        "downlink_utilisation": utilisation,
        "delay_s": delay,
        "uplink_in_flight": up_in_flight,
        "downlink_in_flight": down_in_flight,
        "uplink_due_s": up_due,
        "uplink_unconfirmed": up_unconfirmed,
    }


def separation(a: TruthRow, b: TruthRow) -> dict[str, float]:
    """Return range and range-rate between two truth rows at the same sim time.

    Rows from different ticks are refused: one tick of skew at orbital speed is kilometers.
    """
    dr = tuple(b.r_bn_n[i] - a.r_bn_n[i] for i in range(3))
    dv = tuple(b.v_bn_n[i] - a.v_bn_n[i] for i in range(3))
    rng = math.sqrt(sum(d * d for d in dr))
    if rng == 0.0:
        rel = math.sqrt(sum(v * v for v in dv))
        return {"rng_m": 0.0, "radial_mps": 0.0, "rel_speed_mps": rel}
    radial = sum(dv[i] * dr[i] for i in range(3)) / rng
    return {
        "rng_m": rng,
        "radial_mps": radial,
        "rel_speed_mps": math.sqrt(sum(v * v for v in dv)),
    }


def _vehicle_instance(scenario: str, name: str) -> int:
    fleet = scenario_vehicles(scenario)
    for vehicle in fleet:
        if vehicle.name == name:
            return vehicle.instance
    names = ", ".join(v.name for v in fleet) or "(none)"
    raise TruthClientError(f"{scenario!r} has no vehicle {name!r}; it has: {names}")


def _print_row(name: str, row: TruthRow) -> None:
    speed = math.sqrt(sum(v * v for v in row.v_bn_n))
    omega = math.sqrt(sum(w * w for w in row.omega_bn_b))
    print(
        f"{name:>8} t={row.sim_time_s:9.2f}s  r=[{row.r_bn_n[0]:14.4f} "
        f"{row.r_bn_n[1]:11.4f} {row.r_bn_n[2]:11.4f}] m  |v|={speed:.6f} m/s  "
        f"|omega|={omega:.3e} rad/s"
    )


def main(argv: list[str] | None = None) -> int:
    """Print current truth for a vehicle, and its separation from a peer if given."""
    parser = argparse.ArgumentParser(
        prog="python -m sim.truth_client",
        description="read the TRUTH wire (host debug): rows, or paired separation",
    )
    parser.add_argument("--scenario", default="sim/scenarios/pair_ops.toml")
    parser.add_argument("--vehicle", default="chief")
    parser.add_argument(
        "--peer",
        default=None,
        help="second vehicle: pair frames by sim instant and print separations",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--n", type=int, default=3, help="truth frames per vehicle")
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args(argv)

    try:
        inst = _vehicle_instance(args.scenario, args.vehicle)
        sock = connect(args.host, ports(inst).truth_tcp, args.timeout)
        # Open both sessions before draining either so both cover the same ticks.
        psock = None
        if args.peer is not None:
            peer_inst = _vehicle_instance(args.scenario, args.peer)
            psock = connect(args.host, ports(peer_inst).truth_tcp, args.timeout)
        try:
            frames = read_frames(sock, args.n, args.timeout)
            if psock is not None:
                pframes = read_frames(psock, args.n, args.timeout)
            else:
                pframes = []
        finally:
            sock.close()
            if psock is not None:
                psock.close()
        rows = [decode_truth(f.payload) for f in frames if f.packet_id == TRUTH_PACKET_ID]
        for row in rows:
            _print_row(args.vehicle, row)
        for frame in frames:
            if frame.packet_id == TRUTH_CONTACT_PACKET_ID:
                print(f"{args.vehicle:>8} (contact frames ride too; id={frame.packet_id})")
                break
        if args.peer is None:
            return 0

        prows = [decode_truth(f.payload) for f in pframes if f.packet_id == TRUTH_PACKET_ID]
        for row in prows:
            _print_row(args.peer, row)
        by_time = {row.sim_time_s: row for row in prows}
        paired = [(row, by_time[row.sim_time_s]) for row in rows if row.sim_time_s in by_time]
        if not paired:
            print(
                f"no identical sim instants between {args.vehicle} and {args.peer} "
                "while both feeds were open on the same window"
            )
            return 1
        seps = []
        for a, b in paired:
            s = separation(a, b)
            seps.append(s["rng_m"])
            print(
                f"{args.vehicle}<->{args.peer} t={a.sim_time_s:9.2f}s  "
                f"sep={s['rng_m']:10.3f} m  radial={s['radial_mps']:+.6f} m/s  "
                f"rel={s['rel_speed_mps']:.6f} m/s"
            )
        seps.sort()
        median = seps[len(seps) // 2]
        print(f"MEDIAN SEPARATION {args.vehicle}<->{args.peer}: {median:.3f} m")
        return 0
    except TruthClientError as refusal:
        print(f"TRUTH READ REFUSED: {refusal}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
