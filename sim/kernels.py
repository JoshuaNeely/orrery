"""Download the SPICE kernels needed when a scenario has a non-central gravity body.

bskforge places such bodies from ephemerides, which needs Basilisk's default
kernel set. ``compose.yml`` points ``BSK_SUPPORT_DATA_CACHE`` at the venv volume
and the ``sync`` service runs this before any world starts, so runs work offline.

    uv run python -m sim.kernels --check      # report, change nothing
    uv run python -m sim.kernels              # fetch what is absent
"""

from __future__ import annotations

import argparse
import sys
from enum import Enum
from pathlib import Path

from Basilisk.utilities.supportDataTools import dataFetcher
from Basilisk.utilities.supportDataTools.spiceKernels import DEFAULT_KERNELS


def cache_dir() -> Path:
    """Return the directory Basilisk reads support data from."""
    return Path(dataFetcher.POOCH.path)


def _expected(member: Enum) -> Path:
    """Return where a support-data file is expected, for reporting only.

    A source build uses its ``supportData/`` tree, an installed one the pooch
    cache; :func:`get_path` makes the real decision.
    """
    rel = dataFetcher.relpath(member)
    if dataFetcher.LOCAL_SUPPORT:
        local = dataFetcher.local_support_path(rel)
        if local is not None and local.exists():
            return local
    return cache_dir() / rel


def _readable(path: Path) -> None:
    """Make a kernel group- and world-readable.

    ``sync`` runs as root while the world runs as the host UID.
    """
    try:
        path.chmod(path.stat().st_mode | 0o044)
    except OSError:
        pass  # a read-only cache is still readable


def ensure(*, fetch: bool = True) -> list[tuple[str, Path, bool, str]]:
    """Return ``(name, path, fetched_now, error)`` for each default kernel.

    ``error`` is empty when the kernel is on disk.
    """
    rows: list[tuple[str, Path, bool, str]] = []
    for member in DEFAULT_KERNELS:
        name = str(getattr(member, "name", member))
        if not fetch:
            path = _expected(member)
            ok = path.exists()
            rows.append((name, path, False, "" if ok else "absent"))
            continue
        was = _expected(member).exists()
        try:
            path = dataFetcher.get_path(member)
            _readable(path)
            rows.append((name, path, not was, ""))
        except Exception as exc:
            rows.append((name, _expected(member), False, f"{type(exc).__name__}: {exc}"))
    return rows


def main(argv: list[str] | None = None) -> int:
    """Fetch or check the default kernel set, printing one line per kernel."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="report what is on disk, fetch nothing")
    args = ap.parse_args(argv)

    print(f"sim.kernels: {'checking' if args.check else 'cache'} {cache_dir()}")
    bad = 0
    for name, path, fetched, error in ensure(fetch=not args.check):
        if error:
            bad += 1
            word, size = "FAILED", "-"
        else:
            word = "fetched" if fetched else "present"
            size = f"{path.stat().st_size / 2**20:.1f} MiB" if path.exists() else "-"
        print(f"  {word:<7} {name:<16} {size:>10}  {path}")
    if bad:
        print(
            f"sim.kernels: {bad} kernel(s) unavailable. A plant naming a second gravity "
            f"body cannot build without them; fetch needs network once, into "
            f"{cache_dir()} (override with BSK_SUPPORT_DATA_CACHE).",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
