"""``sim.kernels``: SPICE kernel report and fetch, tested without a network.

Whether kernels are on disk depends on the machine, so ``--check`` is tested on its output,
never on its return code.
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest
from Basilisk.utilities.supportDataTools import dataFetcher
from Basilisk.utilities.supportDataTools.spiceKernels import DEFAULT_KERNELS

from sim import kernels


def test_the_report_covers_basilisks_own_default_set() -> None:
    """The report lists every Basilisk default kernel in order with a path."""
    rows = kernels.ensure(fetch=False)
    assert len(rows) == len(list(DEFAULT_KERNELS))
    for (name, path, fetched, error), member in zip(rows, DEFAULT_KERNELS, strict=True):
        assert name == str(getattr(member, "name", member))
        assert str(path), f"{name} has no path to read from"
        assert fetched is False, "--check must never claim a fetch"
        assert error in ("", "absent"), f"{name}: unexpected {error!r}"


def test_a_failed_fetch_is_a_line_not_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed fetch is reported per kernel without raising."""

    def boom(member: object) -> Path:
        raise FileNotFoundError("no route to NAIF")

    monkeypatch.setattr(dataFetcher, "get_path", boom)
    rows = kernels.ensure(fetch=True)
    assert rows, "nothing to report"
    for name, _, fetched, error in rows:
        assert fetched is False, f"{name}: a failed fetch cannot have fetched"
        assert "FileNotFoundError" in error and name, error


def test_a_written_kernel_is_readable_by_every_uid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fetched kernel is made group- and world-readable."""
    f = tmp_path / "de430.bsp"
    f.write_bytes(b"x")
    f.chmod(0o600)
    monkeypatch.setattr(dataFetcher, "get_path", lambda member: f)
    rows = kernels.ensure(fetch=True)
    assert rows and not rows[0][3], rows
    assert f.stat().st_mode & 0o044 == 0o044, stat.filemode(f.stat().st_mode)


def test_check_speaks_one_line_per_kernel(capsys: pytest.CaptureFixture[str]) -> None:
    """``--check`` prints a header naming the cache and one line per kernel."""
    rc = kernels.main(["--check"])
    out = capsys.readouterr().out.splitlines()
    assert rc in (0, 1), "a check reports, it does not crash on a cold cache"
    assert out[0].startswith("sim.kernels: checking "), out[0]
    assert len(out) >= 1 + len(list(DEFAULT_KERNELS)), out
    assert any("de430" in line for line in out), "the ephemeris is never named"
