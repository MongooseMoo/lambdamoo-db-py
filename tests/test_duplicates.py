"""Finding repeated runs of statements in verb code."""

from __future__ import annotations

import json
import random

import pytest
from click.testing import CliRunner

from lambdamoo_db import cli
from lambdamoo_db.database import MooDatabase, MooObject, ObjNum, Verb
from lambdamoo_db.duplicates import find_duplicates
from lambdamoo_db.moo_ast import parse_moo


def make_db(*programs: list[str], names: tuple[str, ...] = ()) -> MooDatabase:
    """One object per program, numbered from 10, each with a single verb."""
    db = MooDatabase()
    db.objects[0] = MooObject(id=0, name="System Object", flags=0, owner=ObjNum(2), location=ObjNum(-1))
    for n, code in enumerate(programs):
        obj = MooObject(id=10 + n, name=f"thing {n}", flags=0, owner=ObjNum(2), location=ObjNum(-1))
        verb = Verb(names[n] if names else f"verb{n}", 2, 0, -1, obj.id)
        verb.code = code
        obj.verbs = [verb]
        db.objects[obj.id] = obj
    return db


def found(db: MooDatabase, **options) -> list[tuple[int, list[tuple[int, int, int]]]]:
    """Each run as (statements, [(object, first line, last line), ...])."""
    options.setdefault("min_nodes", 1)
    return [(r.statements, [(o.object, o.first_line, o.last_line) for o in r.occurrences])
            for r in find_duplicates(db, **options).runs]


def test_renamed_variables_comments_case_and_layout_do_not_matter():
    one = ['"Doc.";', "total = 0;", "for x in (this.contents)", "  total = total + x.weight;", "endfor", "return total;"]
    two = ["sum = 0;", "for Item in (THIS.Contents)", "  \"why\";", "  SUM = sum + (item.Weight);", "endfor", "return sum;"]
    assert found(make_db(one, two)) == [(3, [(10, 2, 6), (11, 1, 6)])]


def test_a_renaming_must_hold_through_the_whole_run():
    assert found(make_db(["a = f(b);", "g(a, b);"], ["x = f(y);", "g(y, x);"])) == [(1, [(10, 1, 1), (11, 1, 1)]), (1, [(10, 2, 2), (11, 2, 2)])]
    assert found(make_db(["f(a, b);"], ["f(x, x);"])) == []


def test_variables_the_server_sets_keep_their_meaning():
    assert found(make_db(["player:tell(1);"], ["caller:tell(1);"])) == []
    assert found(make_db(["player:tell(1);"], ["who:tell(1);"])) == []


def test_every_variable_position_is_renamed():
    code = ["{a, ?b = 1, @c} = args;", "for v, k in (c)", "  while loop (v)", "    break loop;", "  endwhile", "endfor",
            "for i in [1..b]", "  fork t (i)", "    kill_task(t);", "  endfork", "endfor",
            "try", "  a:go();", "except e (E_PERM)", "  raise(e[1]);", "endtry"]
    other = ["{q, ?r = 1, @s} = args;", "for m, n in (s)", "  while again (m)", "    break again;", "  endwhile", "endfor",
             "for j in [1..r]", "  fork u (j)", "    kill_task(u);", "  endfork", "endfor",
             "try", "  q:go();", "except f (E_PERM)", "  raise(f[1]);", "endtry"]
    assert found(make_db(code, other)) == [(4, [(10, 1, 16), (11, 1, 16)])]


def test_names_of_properties_verbs_and_functions_count():
    assert found(make_db(["x.size;"], ["x.mass;"]), any_literals=True) == []
    assert found(make_db(["x:go();"], ["x:stop();"]), any_literals=True) == []
    assert found(make_db(["min(x);"], ["max(x);"]), any_literals=True) == []


def test_only_the_longest_run_is_reported_unless_a_shorter_one_has_more_copies():
    long = ["a = f(1);", "b = g(a);", "h(b);"]
    assert found(make_db(long, long)) == [(3, [(10, 1, 3), (11, 1, 3)])]
    assert found(make_db(long, long, ["k();", "z = g(q);", "h(z);"])) == [
        (2, [(10, 2, 3), (11, 2, 3), (12, 2, 3)]), (3, [(10, 1, 3), (11, 1, 3)])]


def test_code_nested_in_a_repeated_statement_is_not_reported_again():
    one = ["if (this.open)", "  a = f(1);", "  h(a);", "endif"]
    assert found(make_db(one, one)) == [(1, [(10, 1, 4), (11, 1, 4)])]


def test_a_run_matches_at_another_depth():
    assert found(make_db(["a = f(1);", "h(a);"], ["if (x)", "  b = f(1);", "  h(b);", "endif"])) == [
        (2, [(10, 1, 2), (11, 2, 3)])]


def test_a_table_in_one_verb_is_one_run():
    table = [f"f({n}, {n});" for n in range(12)]
    assert found(make_db(table), any_literals=True) == [(1, [(10, n, n) for n in range(1, 13)])]


def test_copies_do_not_overlap():
    assert found(make_db(["f(1);", "g(2);", "f(1);", "g(2);", "f(1);"])) == [
        (1, [(10, 1, 1), (10, 3, 3), (10, 5, 5)]),
        (2, [(10, 1, 2), (10, 3, 4)]),
        (2, [(10, 2, 3), (10, 4, 5)])]


def test_differing_literals_match_on_request_and_are_listed():
    db = make_db(["x:tell(\"Hello\", 5);"], ["y:tell(\"Goodbye\", 5);"])
    assert found(db) == []
    run, = find_duplicates(db, min_nodes=1, any_literals=True).runs
    assert [[o.literals[i] for o in run.occurrences] for i in run.varying_literals] == [["'Hello'", "'Goodbye'"]]


def test_a_literal_of_another_type_does_not_match():
    assert found(make_db(["x:tell(1);"], ["x:tell(1.0);"])) == []
    assert found(make_db(["x:tell(1);"], ["x:tell(\"1\");"]), any_literals=True) == []


def test_small_runs_are_left_out():
    db = make_db(["f(1);"], ["f(1);"])
    assert found(db, min_nodes=3) == [(1, [(10, 1, 1), (11, 1, 1)])]
    assert found(db, min_nodes=4) == []


def test_every_statement_has_its_last_line():
    parsed = parse_moo(["if (a)", "  b(1,", "    2);", "endif", "c();"])
    outer, last = parsed.ast
    inner, = outer["arms"][0]["body"]
    assert [parsed.end_lines[id(s)] for s in (outer, inner, last)] == [4, 3, 5]


def _renamed(tree, numbers: dict[str, str]):
    """The tree with each local variable replaced by its place in order of first use: the plain definition."""
    if isinstance(tree, list):
        return [_renamed(t, numbers) for t in tree]
    if not isinstance(tree, dict):
        return tree
    return {k: numbers.setdefault(v, str(len(numbers))) if (tree.get("type"), k) == ("variable", "name") else _renamed(v, numbers)
            for k, v in tree.items()}


@pytest.mark.parametrize("seed", range(150))
def test_random_programs_agree_with_comparing_every_pair(seed):
    rng = random.Random(seed)
    kinds = rng.choice((1, 4, 8))

    def program(depth: int = 0) -> list[str]:
        lines = []
        for _ in range(rng.randint(2, 6)):
            if depth < 2 and rng.random() < 0.2:
                lines += [f"if ({rng.choice('ab')})", *program(depth + 1), "endif"]
            else:
                lines.append(f"{rng.choice('ab')} = f{rng.randint(1, kinds)}({rng.choice('ab')});")
        return lines

    programs = [program() for _ in range(3)]
    runs = find_duplicates(make_db(*programs), min_nodes=1).runs
    spans = [[(o.object, o.first_line, o.last_line) for o in r.occurrences] for r in runs]

    windows = []
    for n, code in enumerate(programs):
        parsed = parse_moo(code)
        blocks, todo = [], [parsed.ast]
        while todo:
            block = todo.pop()
            blocks.append(block)
            todo += [s["arms"][0]["body"] for s in block if s["type"] == "if"]
        for block in blocks:
            for i in range(len(block)):
                for j in range(i + 1, len(block) + 1):
                    windows.append(((10 + n, parsed.lines[id(block[i])], parsed.end_lines[id(block[j - 1])]),
                                    _renamed(block[i:j], {})))
    shape = dict(windows)
    for copies in spans:
        assert len(copies) > 1
        assert all(shape[c] == shape[copies[0]] for c in copies)
        assert all(a[0] != b[0] or a[2] < b[1] for a, b in zip(copies, copies[1:]))

    def held(one, other) -> bool:
        """Whether some reported run has ``one`` in one copy and ``other`` in another."""
        def copies_with(span, copies):
            return {c for c in copies if c[0] == span[0] and c[1] <= span[1] and span[2] <= c[2]}
        return any(len(copies_with(one, copies) | copies_with(other, copies)) > 1
                   and copies_with(one, copies) and copies_with(other, copies) for copies in spans)

    for i, (one, tree) in enumerate(windows):
        statements = [_renamed(s, {}) for s in tree]
        if any(s in statements[:n] for n, s in enumerate(statements)):
            continue  # such a run can repeat a shorter one, which is reported instead
        for other, same in windows[i + 1:]:
            if same == tree and (other[0] != one[0] or other[2] < one[1] or one[2] < other[1]):
                assert held(one, other), (programs, one, other)


@pytest.fixture
def run(monkeypatch):
    def invoke(db: MooDatabase, *args: str) -> str:
        monkeypatch.setattr(cli, "open_indexed", lambda path, cache: db)
        result = CliRunner().invoke(cli.moodb, ["--db", __file__, "duplicates", *args])
        assert result.exit_code == 0, result.output
        return result.output
    return invoke


CODE = ["x = this.size;", "y = x * 2;", "this:grow(x, y);"]


def test_command_prints_copies_and_source(run):
    text = run(make_db(CODE, CODE), "--min-size", "5", "--source")
    assert "2 copies of 3 lines (3 statements, size" in text
    assert 'verb0:1-3' in text and 'verb1:1-3' in text
    assert "    y = x * 2;" in text
    assert "1 repeated runs of size 5 or more in 2 verbs" in text


def test_command_narrows_to_a_verb_and_skips_names(run):
    other = ["for x in (args)", "  this:add(x, 1);", "endfor"]
    db = make_db(CODE, CODE, other, other, names=("grow", "grow", "add", "test_add"))
    options = ("--min-size", "5", "--format", "json")
    data = json.loads(run(db, "#12:add", *options))
    assert [[o["object"] for o in r["occurrences"]] for r in data["runs"]] == [[12, 13]]
    assert [r["copies"] for r in json.loads(run(db, "#10", *options))["runs"]] == [2]
    data = json.loads(run(db, "--skip", "test_*", *options))
    assert data["verbs"] == 3
    assert [[o["object"] for o in r["occurrences"]] for r in data["runs"]] == [[10, 11]]


def test_command_lists_differing_literals(run):
    text = run(make_db(["x:tell(\"Hello\", \"Hello\");"], ["y:tell(\"Goodbye\", \"Goodbye\");"]), "--min-size", "2", "--any-literals")
    assert text.count("differs: 'Hello' | 'Goodbye'") == 1
