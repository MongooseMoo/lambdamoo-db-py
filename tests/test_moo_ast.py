"""Tests for lambdamoo_db.moo_ast ToastStunt-exact recursive-descent parser and autofixes."""

from __future__ import annotations

import pytest

from lambdamoo_db.database import MooError, ObjNum
from lambdamoo_db.moo_ast import (
    MooSyntaxError,
    parse_ast,
    parse_moo,
    split_chained_indexed_assigns,
    walk_ast,
)


def test_precedence_and_or_equal_left_to_right():
    """ToastStunt gives || and && equal precedence, grouping left-to-right."""
    ast = parse_ast("return a || b && c;")
    assert ast == [
        {
            "type": "return",
            "value": {
                "type": "binary",
                "op": "&&",
                "lhs": {
                    "type": "binary",
                    "op": "||",
                    "lhs": {"type": "variable", "name": "a"},
                    "rhs": {"type": "variable", "name": "b"},
                },
                "rhs": {"type": "variable", "name": "c"},
            },
        }
    ]

    pv_unparen = parse_moo("return a || b && c;")
    lhs_unparen = pv_unparen.ast[0]["value"]["lhs"]
    assert id(lhs_unparen) not in pv_unparen.paren_nodes

    pv_paren = parse_moo("return (a || b) && c;")
    lhs_paren = pv_paren.ast[0]["value"]["lhs"]
    assert id(lhs_paren) in pv_paren.paren_nodes


def test_toaststunt_construct_parity():
    """Verify exact ToastStunt parse_ast() dict shapes across language constructs."""
    # $foo:bar(1, @xs)
    ast = parse_ast("return $foo:bar(1, @xs);")
    assert ast[0]["value"] == {
        "type": "verb_call",
        "object": {
            "type": "prop",
            "object": {"type": "literal", "value": ObjNum(0)},
            "property": {"type": "literal", "value": "foo"},
        },
        "verb": {"type": "literal", "value": "bar"},
        "args": [
            {"type": "literal", "value": 1},
            {"type": "splice", "expr": {"type": "variable", "name": "xs"}},
        ],
    }

    # Waif prop x.:prop
    assert parse_ast("return x.:prop;")[0]["value"] == {
        "type": "prop",
        "object": {"type": "variable", "name": "x"},
        "property": {"type": "literal", "value": ":prop"},
    }

    # Negative literal folding vs unary minus on variable
    assert parse_ast("return -5;")[0]["value"] == {"type": "literal", "value": -5}
    assert parse_ast("return -x;")[0]["value"] == {
        "type": "unary",
        "op": "-",
        "expr": {"type": "variable", "name": "x"},
    }

    # Range with ^ and $ (must not lex ^.. as ^.)
    assert parse_ast("return a[^..$];")[0]["value"] == {
        "type": "range",
        "base": {"type": "variable", "name": "a"},
        "from": {"type": "first"},
        "to": {"type": "last"},
    }

    # Scatter assignment
    sc = parse_ast("{a, ?b = 1, @c} = args;")[0]["expr"]["target"]
    assert sc == {
        "type": "scatter",
        "items": [
            {"kind": "required", "var": "a"},
            {"kind": "optional", "var": "b", "default": {"type": "literal", "value": 1}},
            {"kind": "rest", "var": "c"},
        ],
    }

    # try/except ANY omits codes; specific codes included
    te_any = parse_ast("try tostr(1); except e (ANY) tostr(2); endtry")[0]
    assert te_any["type"] == "try_except"
    assert "codes" not in te_any["excepts"][0]
    assert te_any["excepts"][0]["var"] == "e"

    te_spec = parse_ast("try tostr(1); except (E_PERM, E_PROPNF) tostr(2); endtry")[0]
    assert te_spec["excepts"][0]["codes"] == [
        {"type": "literal", "value": MooError(3)},
        {"type": "literal", "value": MooError(4)},
    ]

    # Map literal + 2-var for loop
    fl = parse_ast('for v, k in ([1 -> 2, "a" -> 3]) x = 1; endfor')[0]
    assert fl["type"] == "for"
    assert fl["var"] == "v"
    assert fl["index"] == "k"
    assert fl["expr"]["type"] == "map"

    # Right-associative power ^
    pw = parse_ast("return 2 ^ 3 ^ 4;")[0]["value"]
    assert pw["lhs"] == {"type": "literal", "value": 2}
    assert pw["rhs"]["op"] == "^"

    # Named fork & labeled while/break/continue
    fk = parse_ast("fork tid (0) tostr(1); endfork")[0]
    assert fk["type"] == "fork" and fk["var"] == "tid"

    wh = parse_ast("while loop (x > 0) continue loop; endwhile")[0]
    assert wh["name"] == "loop" and wh["body"][0] == {"type": "continue", "name": "loop"}


def test_syntax_errors():
    with pytest.raises(MooSyntaxError):
        parse_ast("return $;")
    with pytest.raises(MooSyntaxError):
        parse_ast('return "unterminated')
    with pytest.raises(MooSyntaxError):
        parse_ast("if (1) return 1;")


def test_var_spellings_and_walk():
    pv = parse_moo(["foo = 1;", "Foo = 2;", "return foo;"])
    assert pv.var_spellings["foo"] == {"foo", "Foo"}
    types = [n["type"] for _, n in walk_ast(pv.ast)]
    assert types.count("assign") == 2
    assert types[-2:] == ["return", "variable"]


def test_split_chained_indexed_assigns():
    # Pure literal RHS splits into two direct assignments (inner first)
    ast = parse_ast(['t = [];', 't["a"] = t["b"] = "ok";'])
    fixed, count = split_chained_indexed_assigns(ast)
    assert count == 1
    assert len(fixed) == 3
    assert fixed[1]["expr"]["target"]["index"] == {"type": "literal", "value": "b"}
    assert fixed[2]["expr"]["target"]["index"] == {"type": "literal", "value": "a"}
    assert fixed[2]["expr"]["value"] == {"type": "literal", "value": "ok"}

    # Impure call RHS evaluates call once and reuses inner target
    ast2 = parse_ast(['t["a"] = t["b"] = compute();'])
    fixed2, count2 = split_chained_indexed_assigns(ast2)
    assert count2 == 1
    assert len(fixed2) == 2
    assert fixed2[0]["expr"]["value"]["type"] == "call"
    assert fixed2[1]["expr"]["value"]["type"] == "index"

    # Different base variables are left alone (valid MOO)
    ast3 = parse_ast(['a["x"] = b["x"] = 1;'])
    fixed3, count3 = split_chained_indexed_assigns(ast3)
    assert count3 == 0
    assert fixed3 == ast3
