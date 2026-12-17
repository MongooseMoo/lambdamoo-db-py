"""Find runs of statements that occur more than once in a database's verb code.

Every verb is parsed. A run is one or more neighbouring statements of one block,
with everything nested in them. Two runs match when one renaming of local
variables, the same throughout the run, turns one into the other. Comments
(statements that are only a literal), layout and the case of names don't count.

Runs grow one statement at a time, each start keeping its own hash, and a start
is dropped as soon as nothing else matches it (Baxter et al. 1998, "Clone
Detection Using Abstract Syntax Trees"; consistent renaming is Baker's
parameterized match). Only maximal runs are reported: a group that extends by the
same statement everywhere, or lies inside a larger group everywhere, is left out.
So is a run that only repeats a shorter reported one end to end.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Iterable, Iterator, NamedTuple

from .audit_ast import IMPLICIT_LOCAL_VARS
from .database import MooDatabase
from .inspection import objects_with_programs
from .moo_ast import parse_moo

#: Fields that hold a variable's name, by node type ("" is a scatter or except item).
_VARIABLE_FIELDS: dict[str, frozenset[str]] = {
    "variable": frozenset({"name"}),
    "while": frozenset({"name"}),
    "break": frozenset({"name"}),
    "continue": frozenset({"name"}),
    "for": frozenset({"var", "index"}),
    "for_range": frozenset({"var"}),
    "fork": frozenset({"var"}),
    "": frozenset({"var"}),
}


class Occurrence(NamedTuple):
    """One place a run occurs; ``verb`` is the zero-based verb slot."""

    object: int
    verb: int
    first_line: int
    last_line: int
    literals: tuple[str, ...]


@dataclass(frozen=True)
class DuplicateRun:
    """A run and everywhere it occurs. ``nodes`` is the size of one copy in syntax nodes."""

    statements: int
    nodes: int
    occurrences: tuple[Occurrence, ...]

    @property
    def lines(self) -> int:
        """Source lines of the first copy."""
        first = self.occurrences[0]
        return first.last_line - first.first_line + 1

    @property
    def repeated_nodes(self) -> int:
        """Syntax nodes beyond the first copy: what sharing the run could remove."""
        return self.nodes * (len(self.occurrences) - 1)

    @property
    def varying_literals(self) -> tuple[int, ...]:
        """Positions in ``literals`` where the copies don't all hold the same value."""
        return tuple(i for i, values in enumerate(zip(*(o.literals for o in self.occurrences)))
                     if len(set(values)) > 1)


@dataclass(frozen=True)
class DuplicateReport:
    """Repeated runs, the ones repeating the most code first."""

    verbs: int
    runs: tuple[DuplicateRun, ...]


class _Statement(NamedTuple):
    """One statement as the hash sees it: ``text[0] names[0] text[1] names[1] ... text[-1]``."""

    text: tuple[bytes, ...]
    names: tuple[str, ...]
    literals: tuple[str, ...]
    nodes: int
    first_line: int
    last_line: int
    start: int
    end: int


class _Block(NamedTuple):
    program: int
    statements: list[_Statement]


class _Writer:
    """Turns a statement's tree into text with holes where local variables stand."""

    def __init__(self, any_literals: bool) -> None:
        self.any_literals = any_literals
        self.text: list[bytes] = []
        self.names: list[str] = []
        self.literals: list[str] = []
        self.nodes = 0
        self._parts: list[str] = []

    def _literal(self, value: Any, is_name: bool) -> None:
        kind = type(value).__name__
        if is_name and isinstance(value, str):
            self._parts.append(f"N{value.lower()!r}")
        elif self.any_literals:
            self._parts.append(f"L{kind}")
            self.literals.append(repr(value))
        else:
            self._parts.append(f"L{kind}{value!r}")

    def _variable(self, name: str) -> None:
        lowered = name.lower()
        if lowered in IMPLICIT_LOCAL_VARS:
            self._parts.append(f"B{lowered}")
            return
        self.text.append("\0".join(self._parts).encode("utf-8"))
        self._parts = []
        self.names.append(lowered)

    def write(self, node: Any, is_name: bool = False) -> None:
        if isinstance(node, list):
            self._parts.append("[")
            for item in node:
                if not is_comment(item):
                    self.write(item)
            self._parts.append("]")
            return
        kind = node.get("type", "")
        if kind:
            self.nodes += 1
        if kind == "literal":
            self._literal(node["value"], is_name)
            return
        self._parts.append(f"({kind}")
        variables = _VARIABLE_FIELDS.get(kind, frozenset())
        for field, value in node.items():
            if field == "type":
                continue
            self._parts.append(field)
            if field in variables:
                self._variable(value)
            elif isinstance(value, (dict, list)):
                self.write(value, (kind, field) in (("prop", "property"), ("verb_call", "verb")))
            else:
                self._parts.append(value.lower() if field == "function" else str(value))
        self._parts.append(")")

    def finish(self) -> None:
        self.text.append("\0".join(self._parts).encode("utf-8"))


def is_comment(node: Any) -> bool:
    """Whether ``node`` is a statement that is only a literal, MOO's comment."""
    return isinstance(node, dict) and node.get("type") == "expr" and node["expr"].get("type") == "literal"


def _inner_blocks(stmt: dict[str, Any]) -> Iterator[list[dict[str, Any]]]:
    for arm in stmt.get("arms", ()):
        yield arm["body"]
    for field in ("else", "body", "finally"):
        if field in stmt:
            yield stmt[field]
    for handler in stmt.get("excepts", ()):
        yield handler["body"]


def _program_blocks(program: int, code: list[str], any_literals: bool) -> Iterator[_Block]:
    parsed = parse_moo(code)
    position = 0

    def visit(stmts: list[dict[str, Any]]) -> Iterator[_Block]:
        nonlocal position
        block = []
        for stmt in stmts:
            if is_comment(stmt):
                continue
            start = position
            position += 1
            for inner in _inner_blocks(stmt):
                yield from visit(inner)
            writer = _Writer(any_literals)
            writer.write(stmt)
            writer.finish()
            block.append(_Statement(tuple(writer.text), tuple(writer.names), tuple(writer.literals), writer.nodes,
                                    parsed.lines[id(stmt)], parsed.end_lines[id(stmt)], start, position))
        if block:
            yield _Block(program, block)

    yield from visit(parsed.ast)


class _Start:
    """A growing run: its hash so far and the number each variable got at first use."""

    __slots__ = ("block", "at", "hash", "numbers")

    def __init__(self, block: int, at: int) -> None:
        self.block = block
        self.at = at
        self.hash = hashlib.blake2b(digest_size=16)
        self.numbers: dict[str, int] = {}

    def add(self, stmt: _Statement) -> bytes:
        numbers = self.numbers
        parts = [stmt.text[0]]
        for name, text in zip(stmt.names, stmt.text[1:]):
            parts.append(b"V%d" % numbers.setdefault(name, len(numbers)))
            parts.append(text)
        parts.append(b"\n")
        self.hash.update(b"\0".join(parts))
        return self.hash.digest()


class _Candidate(NamedTuple):
    length: int
    nodes: int
    starts: list[tuple[int, int]]


def _grow(blocks: list[_Block], min_nodes: int) -> Iterator[_Candidate]:
    """Yield each repeated run that cannot be extended by the same statement in all its copies."""
    groups = _extend((_Start(b, i) for b, block in enumerate(blocks) for i in range(len(block.statements))), blocks, 0)
    length = 1
    while groups:
        longer = _extend((s for group in groups for s in group), blocks, length)
        group_of = {(s.block, s.at): n for n, group in enumerate(longer) for s in group}
        for group in groups:
            first = blocks[group[0].block].statements
            copy = first[group[0].at:group[0].at + length]
            nodes = sum(s.nodes for s in copy)
            if nodes < min_nodes:
                continue
            starts = _apart(group, length)
            if len(starts) < 2:
                continue
            step = _overlap(group, length)
            if step and sum(s.nodes for s in copy[step:]) >= min_nodes:
                continue
            for back in (0, 1):
                ids = {group_of.get((s.block, s.at - back)) for s in group}
                grown = ids.pop() if len(ids) == 1 else None
                if grown is not None and len(_apart(longer[grown], length + 1)) >= len(starts):
                    break
            else:
                yield _Candidate(length, nodes, starts)
        groups = longer
        length += 1


def _extend(starts: Iterable[_Start], blocks: list[_Block], length: int) -> list[list[_Start]]:
    """Add statement ``length`` to every start that has one; keep the groups that still repeat."""
    found: dict[bytes, list[_Start]] = defaultdict(list)
    for start in starts:
        stmts = blocks[start.block].statements
        if start.at + length < len(stmts):
            found[start.add(stmts[start.at + length])].append(start)
    return [group for group in found.values() if len(group) > 1]


def _apart(group: list[_Start], length: int) -> list[tuple[int, int]]:
    """Where the runs of ``group`` start, without those overlapping an earlier one in the same block."""
    kept: list[tuple[int, int]] = []
    for block, at in sorted((s.block, s.at) for s in group):
        if not kept or kept[-1][0] != block or kept[-1][1] + length <= at:
            kept.append((block, at))
    return kept


def _overlap(group: list[_Start], length: int) -> int:
    """How far apart two overlapping runs of ``group`` start, 0 if none overlap.

    A run that overlaps its own copy N statements on repeats itself every N
    statements, like a table written out line by line. Leaving off those N gives
    a shorter run with more copies, so only the shortest one is worth reporting.
    """
    places = sorted((s.block, s.at) for s in group)
    return min((b[1] - a[1] for a, b in zip(places, places[1:]) if a[0] == b[0] and b[1] - a[1] < length), default=0)


class _Covered:
    """Reported runs by program, to tell when a group lies inside a larger one everywhere."""

    def __init__(self) -> None:
        self._spans: dict[int, list[tuple[int, int, int, int]]] = defaultdict(list)

    def add(self, group: int, spans: list[tuple[int, int, int]]) -> None:
        for n, (program, start, end) in enumerate(spans):
            self._spans[program].append((start, end, group, n))

    def holds(self, spans: list[tuple[int, int, int]]) -> bool:
        """Whether one reported group holds each span in a different copy."""
        copies: dict[int, set[int]] | None = None
        for program, start, end in spans:
            here: dict[int, set[int]] = defaultdict(set)
            for s, e, group, n in self._spans.get(program, ()):
                if s <= start and end <= e and (copies is None or group in copies):
                    here[group].add(n)
            copies = {g: (copies[g] if copies else set()) | seen for g, seen in here.items()}
            if not copies:
                return False
        return any(len(seen) >= len(spans) for seen in (copies or {}).values())


def find_duplicates(
    db: MooDatabase,
    *,
    min_nodes: int = 40,
    any_literals: bool = False,
    include: Any = None,
) -> DuplicateReport:
    """Every maximal run of at least ``min_nodes`` syntax nodes that occurs more than once.

    ``any_literals`` also matches runs whose literal values differ; property and
    verb names must still agree. ``include(obj, verb)`` picks the verbs to read.
    """
    programs: list[tuple[int, int]] = []
    blocks: list[_Block] = []
    for obj in objects_with_programs(db):
        for slot, verb in enumerate(obj.verbs):
            if verb.code and (include is None or include(obj, verb)):
                blocks.extend(_program_blocks(len(programs), verb.code, any_literals))
                programs.append((obj.id, slot))

    candidates = sorted(_grow(blocks, min_nodes), key=lambda c: (-c.nodes, -len(c.starts), c.starts))
    covered = _Covered()
    runs = []
    for n, (length, nodes, starts) in enumerate(candidates):
        spans = []
        occurrences = []
        for block, at in starts:
            program, stmts = blocks[block]
            copy = stmts[at:at + length]
            spans.append((program, copy[0].start, copy[-1].end))
            occurrences.append(Occurrence(*programs[program], copy[0].first_line, copy[-1].last_line,
                                          tuple(value for s in copy for value in s.literals)))
        if not covered.holds(spans):
            covered.add(n, spans)
            runs.append(DuplicateRun(length, nodes, tuple(sorted(occurrences))))
    runs.sort(key=lambda r: (-r.repeated_nodes, r.occurrences))
    return DuplicateReport(len(programs), tuple(runs))
