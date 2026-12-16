"""Apply structured edits to TOML text while keeping its comments, order and formatting.

The scenario text is the single source of truth: the block editor sends path-based
operations, this module applies them with tomlkit, and the result is re-read by both
views. A path is a list of table keys (str) and array indices (int).
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import pairwise
from typing import Any, Literal

import tomlkit
from tomlkit.container import Container
from tomlkit.exceptions import TOMLKitError
from tomlkit.items import AoT, Array, Comment, InlineTable, Item, Key, Table, Whitespace

PathPart = str | int
Path = Sequence[PathPart]


class EditError(ValueError):
    """An edit names a path the document does not have, or a value TOML cannot hold."""


@dataclass(frozen=True)
class Op:
    """One edit: set a value, remove a key or element, append to an array, or move an element.

    ``move`` takes the array's path, the source index as ``value`` and the destination as ``to``.
    """

    op: Literal["set", "remove", "append", "move"]
    path: tuple[PathPart, ...]
    value: Any = None
    to: int | None = None


def parse_ops(raw: Sequence[dict[str, Any]]) -> list[Op]:
    """Validate the JSON form of a list of operations."""
    ops: list[Op] = []
    for index, item in enumerate(raw):
        kind = item.get("op")
        path = item.get("path")
        if kind not in ("set", "remove", "append", "move"):
            raise EditError(f"operation {index}: unknown op {kind!r}")
        if not isinstance(path, list) or not all(
            isinstance(p, str) or (isinstance(p, int) and not isinstance(p, bool)) for p in path
        ):
            raise EditError(f"operation {index}: path must be a list of keys and indices")
        if kind in ("set", "remove", "move") and not path:
            raise EditError(f"operation {index}: {kind} needs a non-empty path")
        if kind in ("set", "append", "move") and "value" not in item:
            raise EditError(f"operation {index}: {kind} needs a value")
        to = item.get("to")
        if kind == "move" and (not isinstance(to, int) or isinstance(to, bool)):
            raise EditError(f"operation {index}: move needs an integer 'to'")
        ops.append(Op(op=kind, path=tuple(path), value=item.get("value"), to=to))
    return ops


def apply_ops(text: str, ops: Sequence[Op]) -> str:
    """Return ``text`` with every operation applied in order.

    Raises:
        EditError: the text does not parse, or an operation cannot be applied.
    """
    try:
        doc = tomlkit.parse(text)
    except TOMLKitError as exc:
        raise EditError(f"the TOML does not parse: {exc}") from exc
    base = tomlkit.dumps(doc)
    for op in ops:
        _apply(doc, op)
    out = tomlkit.dumps(doc)
    if base == text:
        return out
    # tomlkit regroups some layouts (an array of tables split by other tables); carry
    # only the lines the edit changed over to the original text, when that is exact.
    patched = _rebase(text, base, out)
    if patched is not None and tomllib.loads(patched) == tomllib.loads(out):
        return patched
    return out


def _rebase(text: str, base: str, out: str) -> str | None:
    """Apply the line changes from ``base`` to ``out`` onto ``text``; None if they do not map."""
    original = text.splitlines(keepends=True)
    before = base.splitlines(keepends=True)
    after = out.splitlines(keepends=True)
    where: dict[int, int] = {}
    for tag, i1, _i2, j1, j2 in SequenceMatcher(
        None, original, before, autojunk=False
    ).get_opcodes():
        if tag == "equal":
            where.update({j: i1 + (j - j1) for j in range(j1, j2)})
    hunks: list[tuple[int, int, list[str]]] = []
    for tag, j1, j2, k1, k2 in SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        if j1 < j2:
            if j1 not in where or any(where.get(j) != where[j1] + j - j1 for j in range(j1, j2)):
                return None
            start, stop = where[j1], where[j1] + j2 - j1
        elif j1 in where:
            start = stop = where[j1]
        elif j1 - 1 in where:
            start = stop = where[j1 - 1] + 1
        else:
            return None
        hunks.append((start, stop, after[k1:k2]))
    hunks.sort(key=lambda h: h[0], reverse=True)
    for later, earlier in pairwise(hunks):
        if earlier[1] > later[0]:
            return None
    for start, stop, lines in hunks:
        original[start:stop] = lines
    return "".join(original)


def _apply(doc: tomlkit.TOMLDocument, op: Op) -> None:
    if op.op == "set":
        parent = _walk(doc, op.path[:-1], create=True)
        _assign(parent, op.path[-1], op.value)
    elif op.op == "remove":
        parent = _walk(doc, op.path[:-1], create=False)
        _delete(parent, op.path[-1], op.path)
    elif op.op == "append":
        target = _walk(doc, op.path, create=False, missing_ok=True)
        if target is None:
            parent = _walk(doc, op.path[:-1], create=True)
            _assign(parent, op.path[-1], [op.value])
        elif isinstance(target, AoT | Array):
            _append(target, op.value, op.path)
        else:
            raise EditError(f"{_fmt(op.path)} is not an array")
    else:
        target = _walk(doc, op.path, create=False)
        if not isinstance(target, AoT | Array):
            raise EditError(f"{_fmt(op.path)} is not an array")
        holder = _walk(doc, op.path[:-1], create=False)
        parent = holder if isinstance(holder, Container) else holder.value
        _move(target, parent, op.path, op.value, op.to)


def _walk(doc: Any, path: Path, *, create: bool, missing_ok: bool = False) -> Any:  # noqa: ANN401 - tomlkit nodes
    """Follow ``path`` from the document root, creating missing tables when asked."""
    node: Any = doc
    for depth, part in enumerate(path):
        here = path[: depth + 1]
        if isinstance(part, int):
            if not isinstance(node, AoT | Array | list):
                raise EditError(f"{_fmt(here)}: {_fmt(path[:depth])} is not an array")
            if not -len(node) <= part < len(node):
                raise EditError(f"{_fmt(here)}: index out of range (length {len(node)})")
            node = node[part]
            continue
        if not isinstance(node, Container | Table | InlineTable | dict):
            raise EditError(f"{_fmt(here)}: {_fmt(path[:depth]) or 'the root'} is not a table")
        if part not in node:
            if missing_ok and depth == len(path) - 1:
                return None
            if not create:
                raise EditError(f"{_fmt(here)} does not exist")
            child = tomlkit.inline_table() if isinstance(node, InlineTable) else tomlkit.table(True)
            node[part] = child
        node = node[part]
    return node


def _assign(parent: Any, key: PathPart, value: object) -> None:  # noqa: ANN401 - tomlkit node
    inline = isinstance(parent, InlineTable | Array)
    item = to_item(value, inline=inline)
    if isinstance(key, int):
        if not isinstance(parent, AoT | Array):
            raise EditError(f"index {key} into something that is not an array")
        if not -len(parent) <= key < len(parent):
            raise EditError(f"index {key} out of range (length {len(parent)})")
        if isinstance(parent, AoT) and not isinstance(item, Table):
            raise EditError("an array of tables holds only tables")
        parent[key] = item
        return
    if not isinstance(parent, Container | Table | InlineTable):
        raise EditError(f"key {key!r} into something that is not a table")
    existing = parent.get(key)
    if isinstance(existing, Item) and _same_scalar_kind(existing, item):
        # Replacing in place keeps the line's indent, trailing comment and its spacing.
        old, new = existing.trivia, item.trivia
        new.indent, new.comment_ws, new.comment, new.trail = (
            old.indent,
            old.comment_ws,
            old.comment,
            old.trail,
        )
    parent[key] = item


def _same_scalar_kind(existing: Item, new: Item) -> bool:
    return not isinstance(existing, Table | AoT | InlineTable) and not isinstance(
        new, Table | AoT | InlineTable
    )


def _delete(parent: Any, key: PathPart, path: Path) -> None:  # noqa: ANN401 - tomlkit node
    if isinstance(key, int):
        if not isinstance(parent, AoT | Array):
            raise EditError(f"{_fmt(path)}: parent is not an array")
        if not -len(parent) <= key < len(parent):
            raise EditError(f"{_fmt(path)}: index out of range (length {len(parent)})")
        del parent[key]
        return
    if not isinstance(parent, Container | Table | InlineTable) or key not in parent:
        raise EditError(f"{_fmt(path)} does not exist")
    del parent[key]


def _append(target: AoT | Array, value: object, path: Path) -> None:
    if isinstance(target, AoT):
        item = to_item(value, inline=False)
        if not isinstance(item, Table):
            raise EditError(f"{_fmt(path)} is an array of tables: append a table")
        _separate(target)
        item.add(tomlkit.nl())
        target.append(item)
    else:
        target.append(to_item(value, inline=True))


def _move(
    target: AoT | Array, parent: Container, path: Path, source: object, dest: int | None
) -> None:
    n = len(target)
    if not isinstance(source, int) or isinstance(source, bool) or dest is None:
        raise EditError(f"{_fmt(path)}: move needs integer 'value' (from) and 'to'")
    if not (0 <= source < n and 0 <= dest < n):
        raise EditError(f"{_fmt(path)}: move {source} -> {dest} out of range (length {n})")
    if source == dest:
        return
    if isinstance(target, AoT):
        # Reattach the original tables so their comments and number formats are kept. The
        # comment lines above a header travel with its table; blank lines between tables,
        # and comments after the last one, stay where they are.
        gaps = [_pop_gap(_before(target, parent, i)) for i in range(n + 1)]
        order = list(range(n))
        order.insert(dest, order.pop(source))
        tables = list(target.body)
        for _ in range(n):
            del target[0]
        for i in order:
            target.append(tables[i])
        for j, i in enumerate([*order, n]):
            _put_gap(_before(target, parent, j), gaps[j][0] + gaps[i][1])
        return
    values = [_plain(target[i]) for i in range(n)]
    values.insert(dest, values.pop(source))
    for _ in range(n):
        del target[0]
    for value in values:
        target.append(to_item(value, inline=True))


Entry = tuple[Key | None, Item]


def _tail(item: object) -> Container | None:
    """The innermost container that renders last inside a table, or None."""
    if isinstance(item, AoT):
        item = item.body[-1] if item.body else None
    if not isinstance(item, Table):
        return None
    container = item.value
    while container.body:
        last = container.body[-1][1]
        if isinstance(last, AoT):
            last = last.body[-1] if last.body else None
        if not isinstance(last, Table):
            break
        container = last.value
    return container


def _before(target: AoT, parent: Container, index: int) -> tuple[Container, int] | None:
    """Where the text just above table ``index``'s header lives: a container and a position."""
    if index > 0:
        tail = _tail(target.body[index - 1])
        return (tail, len(tail.body)) if tail is not None else None
    at = next((k for k, (_, item) in enumerate(parent.body) if item is target), None)
    if at is None:
        return None
    if at > 0:
        tail = _tail(parent.body[at - 1][1])
        if tail is not None:
            return tail, len(tail.body)
    return parent, at


def _pop_gap(place: tuple[Container, int] | None) -> tuple[list[Entry], list[Entry]]:
    """Detach the blank and comment lines ending at ``place`` as (blank lines, heading)."""
    if place is None:
        return [], []
    container, end = place
    body = container.body
    start = end
    while start > 0 and body[start - 1][0] is None:
        if not isinstance(body[start - 1][1], Comment | Whitespace):
            break
        start -= 1
    split = start
    while split < end and isinstance(body[split][1], Whitespace):
        split += 1
    blank, heading = list(body[start:split]), list(body[split:end])
    _splice(container, start, end, [])
    return blank, heading


def _put_gap(place: tuple[Container, int] | None, entries: list[Entry]) -> None:
    if place is not None and entries:
        container, at = place
        _splice(container, at, at, entries)


def _splice(container: Container, start: int, stop: int, entries: list[Entry]) -> None:
    """Replace keyless body entries ``[start, stop)`` and shift the key index to match."""
    shift = len(entries) - (stop - start)
    container.body[start:stop] = entries
    if shift == 0:
        return
    index = container._map  # tomlkit keeps key -> body position here
    for key, where in index.items():
        if isinstance(where, tuple):
            index[key] = tuple(w + shift if w >= stop else w for w in where)
        elif where >= stop:
            index[key] = where + shift


def _separate(target: AoT) -> None:
    """End the last table of ``target`` with a blank line before another is appended."""
    if len(target) == 0:
        return
    tail = _tail(target.body[-1])
    end = tail.body[-1][1] if tail is not None and tail.body else None
    if tail is not None and not isinstance(end, Whitespace | Comment):
        tail.append(None, tomlkit.nl())


def _plain(item: object) -> object:
    return item.unwrap() if isinstance(item, Item | Container) else item


def to_item(value: object, *, inline: bool) -> Item:
    """Convert a JSON value to a tomlkit item; tables become inline inside arrays."""
    if value is None:
        raise EditError("TOML has no null: remove the key instead")
    if isinstance(value, dict):
        table: Table | InlineTable = tomlkit.inline_table() if inline else tomlkit.table()
        for key, child in value.items():
            if child is None:
                continue
            table[key] = to_item(child, inline=inline or not _is_table_like(child))
        return table
    if isinstance(value, list):
        if not inline and value and all(isinstance(v, dict) for v in value):
            aot = tomlkit.aot()
            for v in value:
                aot.append(to_item(v, inline=False))
            return aot
        array = tomlkit.array()
        for v in value:
            array.append(to_item(v, inline=True))
        return array
    if isinstance(value, bool | int | float | str):
        return tomlkit.item(value)
    raise EditError(f"TOML cannot hold a {type(value).__name__}")


def _is_table_like(value: object) -> bool:
    return isinstance(value, dict) or (
        isinstance(value, list) and bool(value) and all(isinstance(v, dict) for v in value)
    )


def _fmt(path: Path) -> str:
    out = ""
    for part in path:
        out += f"[{part}]" if isinstance(part, int) else (f".{part}" if out else str(part))
    return out


# ---- path -> line index -------------------------------------------------------------

_HEADER = re.compile(r"^\s*(\[\[?)\s*([^\]]+?)\s*\]\]?\s*(#.*)?$")
_KEY = re.compile(r"^\s*([A-Za-z0-9_\-\"'. ]+?)\s*=")


def _split_key(raw: str) -> list[str]:
    parts: list[str] = []
    for piece in re.findall(r'"[^"]*"|\'[^\']*\'|[^.]+', raw):
        piece = piece.strip()
        if piece[:1] in "\"'":
            piece = piece[1:-1]
        parts.append(piece)
    return parts


def _bracket_delta(line: str) -> int:
    depth = 0
    quote: str | None = None
    for ch in line:
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#":
            break
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
    return depth


def path_lines(text: str) -> list[tuple[list[PathPart], int]]:
    """Return ``(path, line)`` pairs for every table header and key, lines counted from 1.

    Best effort for navigation: values spanning several lines map to their first line.
    """
    out: list[tuple[list[PathPart], int]] = []
    aot_counts: dict[tuple[PathPart, ...], int] = {}
    current: list[PathPart] = []
    depth = 0

    def resolve(keys: list[str]) -> list[PathPart]:
        resolved: list[PathPart] = []
        for key in keys:
            resolved.append(key)
            count = aot_counts.get(tuple(resolved))
            if count is not None:
                resolved.append(count - 1)
        return resolved

    for lineno, line in enumerate(text.splitlines(), start=1):
        if depth > 0:
            depth += _bracket_delta(line)
            continue
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        header = _HEADER.match(line)
        if header and not _KEY.match(line):
            keys = _split_key(header.group(2))
            if header.group(1) == "[[":
                parent = resolve(keys[:-1])
                full = (*parent, keys[-1])
                aot_counts[full] = aot_counts.get(full, 0) + 1
                current = [*parent, keys[-1], aot_counts[full] - 1]
            else:
                current = resolve(keys)
            out.append((list(current), lineno))
            continue
        key = _KEY.match(line)
        if key:
            out.append(([*current, *_split_key(key.group(1))], lineno))
            depth = _bracket_delta(line[key.end() :])
    return out
