"""The console's TOML edits change only what they target and keep comments and layout."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("tomlkit")

from console.tomledit import EditError, Op, apply_ops, path_lines

SCENARIOS = sorted((Path(__file__).resolve().parent.parent / "sim" / "scenarios").glob("*.toml"))

TEXT = """\
# A fleet of two.
[simulation]
name = "pair"  # shown in the console
duration = 60.0

[[spacecraft]]
name = "chief"

# The second vehicle.
[[spacecraft]]
name = "deputy"

[spacecraft.hub]
mass = 300.0
"""


def _leaves(
    node: Any,  # noqa: ANN401 - parsed TOML
    path: tuple[str | int, ...] = (),
) -> list[tuple[tuple[str | int, ...], Any]]:
    """Every scalar or scalar-array leaf of a parsed document, with its path."""
    if isinstance(node, dict):
        return [leaf for k, v in node.items() for leaf in _leaves(v, (*path, k))]
    if isinstance(node, list) and node and all(isinstance(v, dict) for v in node):
        return [leaf for i, v in enumerate(node) for leaf in _leaves(v, (*path, i))]
    return [(path, node)]


def _get(doc: Any, path: tuple[str | int, ...]) -> Any:  # noqa: ANN401 - parsed TOML
    """The value at ``path`` in a parsed document."""
    for part in path:
        doc = doc[part]
    return doc


def test_set_replaces_one_value_and_keeps_its_comment() -> None:
    """Setting a scalar changes that line only and keeps its trailing comment."""
    out = apply_ops(TEXT, [Op("set", ("simulation", "name"), "trio")])
    assert 'name = "trio"  # shown in the console' in out, out
    assert out.replace('"trio"', '"pair"') == TEXT


def test_set_creates_missing_tables_inside_an_array_element() -> None:
    """A key under a table the element lacks lands in a new sub-table of that element."""
    out = apply_ops(TEXT, [Op("set", ("spacecraft", 0, "hub", "mass"), 250.0)])
    doc = tomllib.loads(out)
    assert doc["spacecraft"][0]["hub"] == {"mass": 250.0}, out
    assert doc["spacecraft"][1]["hub"] == {"mass": 300.0}, out


def test_append_adds_a_separated_table_to_an_array_of_tables() -> None:
    """An appended spacecraft is a new [[spacecraft]] block after a blank line."""
    out = apply_ops(TEXT, [Op("append", ("spacecraft",), {"name": "third"})])
    assert [s["name"] for s in tomllib.loads(out)["spacecraft"]] == ["chief", "deputy", "third"]
    assert '\n\n[[spacecraft]]\nname = "third"' in out, out


def test_move_keeps_the_comment_that_heads_a_block() -> None:
    """Moving an array element carries the comment written above it."""
    out = apply_ops(TEXT, [Op("move", ("spacecraft",), 1, to=0)])
    doc = tomllib.loads(out)
    assert [s["name"] for s in doc["spacecraft"]] == ["deputy", "chief"]
    assert (
        out.index("# The second vehicle.")
        < out.index('name = "deputy"')
        < out.index('name = "chief"')
    ), out


def test_remove_deletes_an_element_and_nothing_else() -> None:
    """Removing the first spacecraft leaves the second with its hub."""
    out = apply_ops(TEXT, [Op("remove", ("spacecraft", 0))])
    assert tomllib.loads(out)["spacecraft"] == [{"name": "deputy", "hub": {"mass": 300.0}}]
    assert out.startswith("# A fleet of two.\n[simulation]"), out


@pytest.mark.parametrize(
    ("op", "message"),
    [
        (Op("set", ("simulation", "name"), None), "null"),
        (Op("remove", ("simulation", "missing")), "missing"),
        (Op("move", ("spacecraft",), 5, to=0), "5"),
    ],
)
def test_an_impossible_edit_is_refused_with_its_path(op: Op, message: str) -> None:
    """Edits that cannot apply raise EditError and name what was wrong."""
    with pytest.raises(EditError, match=message):
        apply_ops(TEXT, [op])


def test_path_lines_points_each_key_at_its_line() -> None:
    """Every key's reported line is the line that defines it."""
    lines = {tuple(path): line for path, line in path_lines(TEXT)}
    source = TEXT.splitlines()
    assert source[lines[("simulation", "duration")] - 1].startswith("duration")
    assert source[lines[("spacecraft", 1, "hub", "mass")] - 1].startswith("mass")
    assert source[lines[("spacecraft", 1)] - 1] == "[[spacecraft]]"


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda p: p.stem)
def test_every_leaf_of_every_example_can_be_set_and_removed_in_isolation(scenario: Path) -> None:
    """Over the shipped scenarios, each leaf edit changes exactly that leaf in the parsed result."""
    text = scenario.read_text(encoding="utf-8")
    doc = tomllib.loads(text)
    located = {tuple(path) for path, _ in path_lines(text)}
    for path, value in _leaves(doc):
        assert path in located, f"{scenario.name}: no line for {path}"
        new = 7 if isinstance(value, bool) else "edited"
        edited = tomllib.loads(apply_ops(text, [Op("set", path, new)]))
        assert _get(edited, path) == new, f"{scenario.name}: set {path}"
        expected = tomllib.loads(text)
        target = _get(expected, path[:-1])
        target[path[-1]] = new
        assert edited == expected, f"{scenario.name}: set {path} changed other values"
        removed = tomllib.loads(apply_ops(text, [Op("remove", path)]))
        expected = tomllib.loads(text)
        del _get(expected, path[:-1])[path[-1]]
        assert removed == expected, f"{scenario.name}: remove {path} changed other values"


def test_moving_a_block_keeps_comments_between_blocks_in_place() -> None:
    """A vehicle's heading travels with it; the comment ahead of the next section stays put."""
    text = (SCENARIOS[0].parent / "pair_cam.toml").read_text(encoding="utf-8")
    out = apply_ops(text, [Op("move", ("spacecraft",), 0, to=1)])
    order = [
        line
        for line in out.splitlines()
        if line.startswith(("# --- vehicle", "[[spacecraft]]", "# required", "[visualization]"))
    ]
    assert order == [
        "# --- vehicle 1: deputy (port block 1: telemetry 5052/5053, link 5600/5601, truth 5152) -",
        "[[spacecraft]]",
        "# --- vehicle 0: chief (port block 0) ------------------------------------",
        "[[spacecraft]]",
        "# required for rendered cameras",
        "[visualization]",
    ], order
    assert apply_ops(out, [Op("move", ("spacecraft",), 1, to=0)]) == text


def test_an_edit_to_a_layout_tomlkit_regroups_changes_only_its_line() -> None:
    """pair_ops splits an array of tables; an edit elsewhere touches only its own line."""
    text = (SCENARIOS[0].parent / "pair_ops.toml").read_text(encoding="utf-8")
    out = apply_ops(text, [Op("set", ("simulation", "duration"), 99.0)])
    changed = [(a, b) for a, b in zip(text.splitlines(), out.splitlines(), strict=True) if a != b]
    assert len(changed) == 1 and changed[0][1].startswith("duration = 99.0"), changed
