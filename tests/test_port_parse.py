"""orrery_port.h accepts only a whole decimal port in 1..65535 and falls back otherwise."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

INC = Path(__file__).resolve().parent.parent / "cfs_mission" / "mission" / "orrery_defs" / "inc"
CC = shutil.which("cc")

HARNESS = r"""
#include <stdio.h>
#include "orrery_port.h"
int main(int argc, char **argv)
{
    printf("%u\n", (unsigned)ORRERY_ParsePort(argc > 1 ? argv[1] : NULL, 4242));
    return 0;
}
"""

CASES = (
    (None, 4242),
    ("", 4242),
    ("5050", 5050),
    ("1", 1),
    ("65535", 65535),
    ("5050abc", 4242),
    ("abc", 4242),
    (" 5050", 5050),
    ("5050 ", 4242),
    ("0", 4242),
    ("-1", 4242),
    ("65536", 4242),
    ("99999999999999999999", 4242),
)


@pytest.fixture(scope="module")
def parse_port(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The header compiled into a one-call harness."""
    if CC is None:
        pytest.skip("no C compiler on PATH")
    work = tmp_path_factory.mktemp("port")
    source = work / "harness.c"
    source.write_text(HARNESS)
    binary = work / "harness"
    subprocess.run(
        [CC, "-std=c99", "-Wall", "-Werror", f"-I{INC}", str(source), "-o", str(binary)],
        check=True,
    )
    return binary


@pytest.mark.parametrize(("text", "want"), CASES)
def test_parse_port(parse_port: Path, text: str | None, want: int) -> None:
    """Each input maps to the expected port or to the default."""
    argv = [str(parse_port)] if text is None else [str(parse_port), text]
    got = int(subprocess.run(argv, check=True, capture_output=True, text=True).stdout)
    assert got == want, f"ORRERY_ParsePort({text!r}) expected {want}, got {got}"
