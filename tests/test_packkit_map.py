"""orrery_link's map parser reads what `python -m packs map` writes and names a bad line."""

from __future__ import annotations

import ctypes
import shutil
import subprocess
from pathlib import Path

import pytest

from packs.mapping import compile_map, load_mapping

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "packkit/cfs/orrery_link/fsw/src"
DEMO = REPO / "examples/packs/demo-sat"

pytestmark = pytest.mark.skipif(shutil.which("cc") is None, reason="needs a C compiler")

# A shim so the test needs no knowledge of OL_Map_t's layout.
SHIM = r"""
#include <string.h>
#include "orrery_link_map.h"

static OL_Map_t Map;

int parse(const char *text, unsigned *line, char *why, unsigned *summary)
{
    static char copy[65536];
    uint32_t bad = 0;
    bool ok;

    strncpy(copy, text, sizeof(copy) - 1);
    ok = OL_MapParse(copy, &Map, &bad, why, 96);
    *line = bad;
    summary[0] = Map.MsgCount;
    summary[1] = Map.InCount;
    summary[2] = Map.OutCount;
    summary[3] = Map.WakeCount;
    summary[4] = Map.EndMid;
    summary[5] = Map.Wheels;
    summary[6] = Map.DevCount;
    summary[7] = Map.DevInCount;
    summary[8] = Map.DevOutCount;
    return ok;
}

double roundtrip(int type, double value)
{
    uint8_t buf[8] = {0};
    OL_WriteNative(buf, (OL_Type_t)type, value);
    return OL_ReadNative(buf, (OL_Type_t)type);
}
"""

OL_I16, OL_U32 = 3, 4


@pytest.fixture(scope="module")
def parser(tmp_path_factory: pytest.TempPathFactory) -> ctypes.CDLL:
    """The parser and a shim, built as a shared library with the host compiler."""
    out = tmp_path_factory.mktemp("olmap")
    shim = out / "shim.c"
    shim.write_text(SHIM)
    lib = out / "libolmap.so"
    subprocess.run(
        [
            "cc", "-std=c99", "-D_XOPEN_SOURCE=600", "-Wall", "-Werror", "-pedantic",
            "-shared", "-fPIC", f"-I{SRC}", str(SRC / "orrery_link_map.c"), str(shim),
            "-o", str(lib), "-lm",
        ],
        check=True,
    )  # fmt: skip
    loaded = ctypes.CDLL(str(lib))
    loaded.roundtrip.restype = ctypes.c_double
    loaded.roundtrip.argtypes = [ctypes.c_int, ctypes.c_double]
    return loaded


def _parse(parser: ctypes.CDLL, text: str) -> tuple[bool, int, str, list[int]]:
    line = ctypes.c_uint()
    why = ctypes.create_string_buffer(96)
    summary = (ctypes.c_uint * 9)()
    ok = parser.parse(text.encode(), ctypes.byref(line), why, summary)
    return bool(ok), line.value, why.value.decode(), list(summary)


def test_the_compiled_demo_map_parses_to_its_directives(parser: ctypes.CDLL) -> None:
    """Messages, wakes, end mid, wheel count and devices match demo-sat's mapping.toml."""
    text = compile_map(load_mapping(DEMO / "mapping.toml"))
    ok, line, why, summary = _parse(parser, text)
    assert ok, f"line {line}: {why}"
    assert summary == [0, 0, 0, 1, 0x08D3, 3, 3, 10, 3], summary


def test_the_shipped_map_is_the_compiled_one(parser: ctypes.CDLL) -> None:
    """The hand-written orrery_link.map holds the directives the compiler writes."""

    def directives(text: str) -> list[str]:
        rows = (row.split("#", 1)[0].split() for row in text.splitlines())
        return [" ".join(row) for row in rows if row]

    shipped = (DEMO / "fsw/defs/orrery_link.map").read_text()
    compiled = compile_map(load_mapping(DEMO / "mapping.toml"))
    assert directives(shipped) == directives(compiled)


@pytest.mark.parametrize(
    ("text", "line", "reason"),
    [
        ("", 1, "empty map"),
        ("orrery-link-map 2\n", 1, "map version 2"),
        ("orrery-link-map 1\ncounts 3 0 0\n", 2, "no end line"),
        (
            "orrery-link-map 1\nend 2259\n\nmsg 0 1 tlm 8 0\nin 0 SENSOR 8 f64 4 f64 1 0\n",
            5,
            "past the end",
        ),
        ("orrery-link-map 1\nend 1\nin 0 SENSOR 8 f64 0 f64 1 0\n", 3, "not declared"),
        ("orrery-link-map 1\nend 1\ncounts 2 0 0\nout 5 0 f64 wheel 2 1 0\n", 4, "past the counts"),
        ("orrery-link-map 1\nend 1\nwake 5 cmd 0 0 0\n", 3, "every (1 or more)"),
        ("orrery-link-map 1\nend 1\nmsg 1 5 tlm 8 0\n", 3, "count from 0"),
        ("orrery-link-map 1\nend 1\nfrobnicate\n", 3, "unknown directive"),
        ("orrery-link-map 1\nend 1\ndevice 1 g i2c /dev/i2c-1 104 0 g.so g\n", 3, "count from 0"),
        ("orrery-link-map 1\nend 1\ndcfg 0 lsb 1\n", 3, "declared above"),
        ("orrery-link-map 1\nend 1\ndin 0 0 x SENSOR 8 f64 1 0\n", 3, "declared above"),
        (
            "orrery-link-map 1\ncounts 1 0 0\nend 1\ndevice 0 w can can0 0 1 w.so w\n"
            "dout 0 0 t wheel 1 1 0\n",
            5,
            "past the counts",
        ),
        (
            "orrery-link-map 1\nend 1\nmsg 0 5 tlm 8 0\nin 0 SENSOR 8 f32x 0 f64 1 0\n",
            4,
            "in takes",
        ),
    ],
)
def test_a_bad_map_is_refused_naming_its_line(
    parser: ctypes.CDLL, text: str, line: int, reason: str
) -> None:
    """Each refusal names the line at fault and why."""
    ok, bad, why, _ = _parse(parser, text)
    assert not ok, f"accepted {text!r}"
    assert (bad, reason in why) == (line, True), (
        f"line {bad}: {why!r}; want line {line}: {reason!r}"
    )


def test_integer_writes_round_and_saturate(parser: ctypes.CDLL) -> None:
    """A value past an integer field's range is clamped, not wrapped."""
    assert parser.roundtrip(OL_I16, 1e6) == 32767
    assert parser.roundtrip(OL_I16, -2.6) == -3
    assert parser.roundtrip(OL_U32, -5.0) == 0
    assert parser.roundtrip(OL_U32, float("nan")) == 0
