"""Fast, zero-dependency recursive-descent MOO parser emitting ToastStunt's parse_ast() schema.

Matches ToastStunt's ``src/parser.y`` and ``src/ast_map.cc`` (``docs/Features/ast.md``):
- A parsed program is a ``list[dict[str, Any]]`` of statement nodes.
- Each node dict has ``"type"`` and the exact ToastStunt field names.
- Literals use Python ``int``/``float``/``str``, :class:`~lambdamoo_db.database.ObjNum`,
  and :class:`~lambdamoo_db.database.MooError`.
- :func:`parse_moo` also retains side metadata keyed by ``id(node)`` (1-based line
  numbers, each statement's last line, explicitly parenthesized expressions, and raw identifier spellings) so
  the AST dicts themselves remain 100% ToastStunt-clean.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterator, Sequence

from .database import MooError, ObjNum

ERROR_NAMES: tuple[str, ...] = (
    "E_NONE", "E_TYPE", "E_DIV", "E_PERM", "E_PROPNF", "E_VERBNF", "E_VARNF",
    "E_INVIND", "E_RECMOVE", "E_MAXREC", "E_RANGE", "E_ARGS", "E_NACC",
    "E_INVARG", "E_QUOTA", "E_FLOAT", "E_FILE", "E_EXEC", "E_INTRPT",
)
_ERROR_MAP: dict[str, int] = {name.lower(): idx for idx, name in enumerate(ERROR_NAMES)}

KEYWORDS: frozenset[str] = frozenset({
    "if", "else", "elseif", "endif",
    "for", "in", "endfor",
    "fork", "endfork",
    "return",
    "while", "endwhile",
    "try", "except", "finally", "endtry",
    "any",
    "break", "continue",
})


class MooSyntaxError(ValueError):
    """Raised when MOO source cannot be tokenized or parsed."""

    def __init__(self, message: str, line: int = 1) -> None:
        super().__init__(f"Line {line}: {message}")
        self.line = line


@dataclass(slots=True)
class Token:
    kind: str
    value: Any
    line: int


def tokenize(code: Sequence[str] | str) -> list[Token]:
    """Lex MOO source lines into tokens matching ToastStunt's ``yylex()``."""
    src = code if isinstance(code, str) else "\n".join(code)
    n = len(src)
    i = 0
    line = 1
    tokens: list[Token] = []

    while i < n:
        c = src[i]

        if c <= " ":
            if c == "\n":
                line += 1
            i += 1
            continue

        # Block comment /* ... */
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            start_line = line
            i += 2
            closed = False
            while i < n:
                ch = src[i]
                if ch == "\n":
                    line += 1
                    i += 1
                elif ch == "*" and i + 1 < n and src[i + 1] == "/":
                    i += 2
                    closed = True
                    break
                else:
                    i += 1
            if not closed:
                raise MooSyntaxError("End of program while in a comment", start_line)
            continue

        # Object literal #123 or #-1
        if c == "#":
            start_line = line
            j = i + 1
            neg = False
            if j < n and src[j] == "-":
                neg = True
                j += 1
            k = j
            while k < n and "0" <= src[k] <= "9":
                k += 1
            if k == j:
                raise MooSyntaxError("Malformed object number", start_line)
            oid = int(src[j:k])
            if neg:
                oid = -oid
            tokens.append(Token("OBJECT", ObjNum(oid), start_line))
            i = k
            continue

        # String literal "..."
        if c == '"':
            start_line = line
            i += 1
            buf: list[str] = []
            while i < n:
                ch = src[i]
                if ch == '"':
                    i += 1
                    break
                if ch == "\\":
                    i += 1
                    if i >= n or src[i] == "\n":
                        raise MooSyntaxError("Missing quote", start_line)
                    buf.append(src[i])
                    i += 1
                elif ch == "\n":
                    raise MooSyntaxError("Missing quote", start_line)
                else:
                    buf.append(ch)
                    i += 1
            else:
                raise MooSyntaxError("Missing quote", start_line)
            tokens.append(Token("STRING", "".join(buf), start_line))
            continue

        # Number literal (INT or FLOAT)
        if "0" <= c <= "9" or (c == "." and i + 1 < n and "0" <= src[i + 1] <= "9"):
            start_line = line
            start = i
            is_float = False
            while i < n and "0" <= src[i] <= "9":
                i += 1
            if i < n and src[i] == ".":
                if i + 1 < n and src[i + 1] == ".":
                    pass
                else:
                    is_float = True
                    i += 1
                    while i < n and "0" <= src[i] <= "9":
                        i += 1
            if i < n and src[i] in ("e", "E"):
                is_float = True
                i += 1
                if i < n and src[i] in ("+", "-"):
                    i += 1
                exp_start = i
                while i < n and "0" <= src[i] <= "9":
                    i += 1
                if i == exp_start:
                    raise MooSyntaxError("Malformed floating-point literal", start_line)
            raw = src[start:i]
            if is_float:
                tokens.append(Token("FLOAT", float(raw), start_line))
            else:
                tokens.append(Token("INT", int(raw), start_line))
            continue

        # Identifier / Keyword / Error code
        if ("a" <= c <= "z") or ("A" <= c <= "Z") or c == "_":
            start_line = line
            start = i
            i += 1
            while i < n and (
                ("a" <= src[i] <= "z")
                or ("A" <= src[i] <= "Z")
                or ("0" <= src[i] <= "9")
                or src[i] == "_"
            ):
                i += 1
            word = src[start:i]
            low = word.lower()
            if low in KEYWORDS:
                tokens.append(Token(low.upper(), word, start_line))
            elif low in _ERROR_MAP:
                tokens.append(Token("ERROR", MooError(_ERROR_MAP[low]), start_line))
            else:
                tokens.append(Token("ID", word, start_line))
            continue

        nxt = src[i + 1] if i + 1 < n else ""
        if c == "^":
            if nxt == "." and not (i + 2 < n and src[i + 2] == "."):
                tokens.append(Token("^.", "^.", line))
                i += 2
            else:
                tokens.append(Token("^", "^", line))
                i += 1
            continue
        if c == ".":
            if nxt == ".":
                tokens.append(Token("..", "..", line))
                i += 2
            else:
                tokens.append(Token(".", ".", line))
                i += 1
            continue
        if c == "=":
            if nxt == "=":
                tokens.append(Token("==", "==", line))
                i += 2
            elif nxt == ">":
                tokens.append(Token("=>", "=>", line))
                i += 2
            else:
                tokens.append(Token("=", "=", line))
                i += 1
            continue
        if c == "!":
            if nxt == "=":
                tokens.append(Token("!=", "!=", line))
                i += 2
            else:
                tokens.append(Token("!", "!", line))
                i += 1
            continue
        if c == "<":
            if nxt == "<":
                tokens.append(Token("<<", "<<", line))
                i += 2
            elif nxt == "=":
                tokens.append(Token("<=", "<=", line))
                i += 2
            else:
                tokens.append(Token("<", "<", line))
                i += 1
            continue
        if c == ">":
            if nxt == ">":
                tokens.append(Token(">>", ">>", line))
                i += 2
            elif nxt == "=":
                tokens.append(Token(">=", ">=", line))
                i += 2
            else:
                tokens.append(Token(">", ">", line))
                i += 1
            continue
        if c == "|":
            if nxt == ".":
                tokens.append(Token("|.", "|.", line))
                i += 2
            elif nxt == "|":
                tokens.append(Token("||", "||", line))
                i += 2
            else:
                tokens.append(Token("|", "|", line))
                i += 1
            continue
        if c == "&":
            if nxt == ".":
                tokens.append(Token("&.", "&.", line))
                i += 2
            elif nxt == "&":
                tokens.append(Token("&&", "&&", line))
                i += 2
            else:
                tokens.append(Token("&", "&", line))
                i += 1
            continue
        if c == "-":
            if nxt == ">":
                tokens.append(Token("->", "->", line))
                i += 2
            else:
                tokens.append(Token("-", "-", line))
                i += 1
            continue

        tokens.append(Token(c, c, line))
        i += 1

    tokens.append(Token("EOF", None, line))
    return tokens


_BINARY_PRECEDENCE: dict[str, tuple[int, bool]] = {
    "||": (3, False),
    "&&": (3, False),
    "==": (4, False),
    "!=": (4, False),
    "<": (4, False),
    "<=": (4, False),
    ">": (4, False),
    ">=": (4, False),
    "IN": (4, False),
    "|.": (5, False),
    "&.": (5, False),
    "^.": (5, False),
    "<<": (6, False),
    ">>": (6, False),
    "+": (7, False),
    "-": (7, False),
    "*": (8, False),
    "/": (8, False),
    "%": (8, False),
    "^": (9, True),
}

_STMT_TERMINATORS = frozenset({
    "EOF", "ELSE", "ELSEIF", "ENDIF", "ENDFOR", "ENDWHILE", "ENDFORK", "EXCEPT", "FINALLY", "ENDTRY",
})


class _Parser:
    __slots__ = ("tokens", "pos", "dollars_ok", "lines", "paren_nodes", "var_spellings", "end_lines")

    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.pos = 0
        self.dollars_ok = 0
        self.lines: dict[int, int] = {}
        self.paren_nodes: set[int] = set()
        self.var_spellings: dict[str, set[str]] = {}
        self.end_lines: dict[int, int] = {}

    def _peek(self, offset: int = 0) -> Token:
        idx = self.pos + offset
        return self.tokens[idx] if idx < len(self.tokens) else self.tokens[-1]

    def _advance(self) -> Token:
        tok = self.tokens[self.pos]
        if tok.kind != "EOF":
            self.pos += 1
        return tok

    def _expect(self, kind: str) -> Token:
        tok = self.tokens[self.pos]
        if tok.kind != kind:
            raise MooSyntaxError(f"Expected {kind}, got {tok.kind} ({tok.value!r})", tok.line)
        self.pos += 1
        return tok

    def _mark(self, node: dict[str, Any], line: int) -> dict[str, Any]:
        self.lines[id(node)] = line
        return node

    def _record_var(self, name: str) -> None:
        self.var_spellings.setdefault(name.lower(), set()).add(name)

    def parse_program(self) -> list[dict[str, Any]]:
        stmts = self._parse_statements()
        if self._peek().kind != "EOF":
            tok = self._peek()
            raise MooSyntaxError(f"Unexpected token {tok.kind} ({tok.value!r})", tok.line)
        return stmts

    def _parse_statements(self) -> list[dict[str, Any]]:
        stmts: list[dict[str, Any]] = []
        while self._peek().kind not in _STMT_TERMINATORS:
            if self._peek().kind == ";":
                self._advance()
                continue
            stmt = self._parse_statement()
            self.end_lines[id(stmt)] = self.tokens[self.pos - 1].line
            stmts.append(stmt)
        return stmts

    def _parse_statement(self) -> dict[str, Any]:
        tok = self._peek()
        kind = tok.kind
        line = tok.line

        if kind == "IF":
            return self._parse_if()
        if kind == "FOR":
            return self._parse_for()
        if kind == "WHILE":
            return self._parse_while()
        if kind == "FORK":
            return self._parse_fork()
        if kind == "TRY":
            return self._parse_try()
        if kind == "RETURN":
            self._advance()
            node: dict[str, Any] = {"type": "return"}
            if self._peek().kind != ";":
                node["value"] = self._parse_expr(0)
            self._expect(";")
            return self._mark(node, line)
        if kind == "BREAK":
            self._advance()
            node = {"type": "break"}
            if self._peek().kind == "ID":
                name = self._advance().value
                self._record_var(name)
                node["name"] = name
            self._expect(";")
            return self._mark(node, line)
        if kind == "CONTINUE":
            self._advance()
            node = {"type": "continue"}
            if self._peek().kind == "ID":
                name = self._advance().value
                self._record_var(name)
                node["name"] = name
            self._expect(";")
            return self._mark(node, line)

        expr = self._parse_expr(0)
        self._expect(";")
        return self._mark({"type": "expr", "expr": expr}, line)

    def _parse_if(self) -> dict[str, Any]:
        start_line = self._expect("IF").line
        self._expect("(")
        cond = self._parse_expr(0)
        self._expect(")")
        body = self._parse_statements()
        arms: list[dict[str, Any]] = [{"condition": cond, "body": body}]
        while self._peek().kind == "ELSEIF":
            self._advance()
            self._expect("(")
            ec = self._parse_expr(0)
            self._expect(")")
            eb = self._parse_statements()
            arms.append({"condition": ec, "body": eb})
        node: dict[str, Any] = {"type": "if", "arms": arms}
        if self._peek().kind == "ELSE":
            self._advance()
            node["else"] = self._parse_statements()
        self._expect("ENDIF")
        return self._mark(node, start_line)

    def _parse_for(self) -> dict[str, Any]:
        start_line = self._expect("FOR").line
        var_tok = self._expect("ID")
        self._record_var(var_tok.value)
        idx_name: str | None = None
        if self._peek().kind == ",":
            self._advance()
            idx_tok = self._expect("ID")
            self._record_var(idx_tok.value)
            idx_name = idx_tok.value
        self._expect("IN")
        if self._peek().kind == "(":
            self._advance()
            expr = self._parse_expr(0)
            self._expect(")")
            body = self._parse_statements()
            self._expect("ENDFOR")
            node: dict[str, Any] = {"type": "for", "var": var_tok.value, "expr": expr, "body": body}
            if idx_name is not None:
                node["index"] = idx_name
            return self._mark(node, start_line)
        if self._peek().kind == "[":
            self._advance()
            frm = self._parse_expr(0)
            self._expect("..")
            to = self._parse_expr(0)
            self._expect("]")
            body = self._parse_statements()
            self._expect("ENDFOR")
            return self._mark(
                {"type": "for_range", "var": var_tok.value, "from": frm, "to": to, "body": body},
                start_line,
            )
        raise MooSyntaxError("Expected '(' or '[' after 'in'", self._peek().line)

    def _parse_while(self) -> dict[str, Any]:
        start_line = self._expect("WHILE").line
        name: str | None = None
        if self._peek().kind == "ID":
            name = self._advance().value
            self._record_var(name)
        self._expect("(")
        cond = self._parse_expr(0)
        self._expect(")")
        body = self._parse_statements()
        self._expect("ENDWHILE")
        node: dict[str, Any] = {"type": "while", "condition": cond, "body": body}
        if name is not None:
            node["name"] = name
        return self._mark(node, start_line)

    def _parse_fork(self) -> dict[str, Any]:
        start_line = self._expect("FORK").line
        var: str | None = None
        if self._peek().kind == "ID":
            var = self._advance().value
            self._record_var(var)
        self._expect("(")
        delay = self._parse_expr(0)
        self._expect(")")
        body = self._parse_statements()
        self._expect("ENDFORK")
        node: dict[str, Any] = {"type": "fork", "delay": delay, "body": body}
        if var is not None:
            node["var"] = var
        return self._mark(node, start_line)

    def _parse_try(self) -> dict[str, Any]:
        start_line = self._expect("TRY").line
        body = self._parse_statements()
        if self._peek().kind == "FINALLY":
            self._advance()
            handler = self._parse_statements()
            self._expect("ENDTRY")
            return self._mark({"type": "try_finally", "body": body, "finally": handler}, start_line)
        excepts: list[dict[str, Any]] = []
        while self._peek().kind == "EXCEPT":
            ex_line = self._advance().line
            var: str | None = None
            if self._peek().kind == "ID":
                var = self._advance().value
                self._record_var(var)
            self._expect("(")
            codes = self._parse_codes()
            self._expect(")")
            ex_body = self._parse_statements()
            item: dict[str, Any] = {"body": ex_body}
            if var is not None:
                item["var"] = var
            if codes is not None:
                item["codes"] = codes
            self.lines[id(item)] = ex_line
            excepts.append(item)
        if not excepts:
            raise MooSyntaxError("Expected 'except' or 'finally'", self._peek().line)
        self._expect("ENDTRY")
        return self._mark({"type": "try_except", "body": body, "excepts": excepts}, start_line)

    def _parse_codes(self) -> list[dict[str, Any]] | None:
        if self._peek().kind == "ANY":
            self._advance()
            return None
        return self._parse_ne_arglist()

    def _parse_arglist(self, end_kind: str) -> list[dict[str, Any]]:
        if self._peek().kind == end_kind:
            return []
        return self._parse_ne_arglist()

    def _parse_ne_arglist(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        while True:
            if self._peek().kind == "@":
                sp_line = self._advance().line
                expr = self._parse_expr(0)
                items.append(self._mark({"type": "splice", "expr": expr}, sp_line))
            else:
                items.append(self._parse_expr(0))
            if self._peek().kind == ",":
                self._advance()
            else:
                break
        return items

    def _parse_brace_list_or_scatter(self) -> dict[str, Any]:
        start_line = self._expect("{").line
        if self._peek().kind == "}":
            self._advance()
            return self._mark({"type": "list", "items": []}, start_line)

        is_scatter = False
        raw_items: list[tuple[str, Any, int]] = []
        while True:
            tok = self._peek()
            if tok.kind == "?":
                is_scatter = True
                self._advance()
                vtok = self._expect("ID")
                self._record_var(vtok.value)
                default = None
                if self._peek().kind == "=":
                    self._advance()
                    default = self._parse_expr(0)
                item: dict[str, Any] = {"kind": "optional", "var": vtok.value}
                if default is not None:
                    item["default"] = default
                raw_items.append(("optional", item, tok.line))
            elif tok.kind == "@":
                self._advance()
                expr = self._parse_expr(0)
                raw_items.append(("splice", expr, tok.line))
            else:
                expr = self._parse_expr(0)
                raw_items.append(("expr", expr, tok.line))
            if self._peek().kind == ",":
                self._advance()
            else:
                break
        self._expect("}")

        if is_scatter:
            return self._build_scatter(raw_items, start_line)
        items: list[dict[str, Any]] = []
        for kind, payload, ln in raw_items:
            if kind == "splice":
                items.append(self._mark({"type": "splice", "expr": payload}, ln))
            else:
                items.append(payload)
        return self._mark({"type": "list", "items": items}, start_line)

    def _build_scatter(self, raw_items: list[tuple[str, Any, int]], line: int) -> dict[str, Any]:
        scatter_items: list[dict[str, Any]] = []
        for kind, payload, ln in raw_items:
            if kind == "optional":
                scatter_items.append(payload)
            elif kind == "splice":
                if payload.get("type") != "variable":
                    raise MooSyntaxError("Scattering assignment targets must be simple variables.", ln)
                scatter_items.append({"kind": "rest", "var": payload["name"]})
            else:
                if payload.get("type") != "variable":
                    raise MooSyntaxError("Scattering assignment targets must be simple variables.", ln)
                scatter_items.append({"kind": "required", "var": payload["name"]})
        return self._mark({"type": "scatter", "items": scatter_items}, line)

    def _list_to_scatter(self, list_node: dict[str, Any], line: int) -> dict[str, Any]:
        items = list_node["items"]
        if not items:
            raise MooSyntaxError("Empty list in scattering assignment.", line)
        scatter_items: list[dict[str, Any]] = []
        for item in items:
            t = item.get("type")
            if t == "variable":
                scatter_items.append({"kind": "required", "var": item["name"]})
            elif t == "splice" and item["expr"].get("type") == "variable":
                scatter_items.append({"kind": "rest", "var": item["expr"]["name"]})
            else:
                raise MooSyntaxError("Scattering assignment targets must be simple variables.", line)
        return self._mark({"type": "scatter", "items": scatter_items}, line)

    def _parse_expr(self, min_prec: int) -> dict[str, Any]:
        lhs = self._parse_prefix()

        while True:
            tok = self._peek()
            kind = tok.kind

            if kind == ".":
                self._advance()
                if self._peek().kind == "(":
                    self._advance()
                    prop_expr = self._parse_expr(0)
                    self._expect(")")
                elif self._peek().kind == ":":
                    self._advance()
                    ptok = self._expect("ID")
                    prop_expr = self._mark({"type": "literal", "value": ":" + ptok.value}, ptok.line)
                else:
                    ptok = self._expect("ID")
                    prop_expr = self._mark({"type": "literal", "value": ptok.value}, ptok.line)
                lhs = self._mark({"type": "prop", "object": lhs, "property": prop_expr}, tok.line)
                continue

            if kind == ":":
                self._advance()
                if self._peek().kind == "(":
                    self._advance()
                    vexpr = self._parse_expr(0)
                    self._expect(")")
                else:
                    vtok = self._expect("ID")
                    vexpr = self._mark({"type": "literal", "value": vtok.value}, vtok.line)
                self._expect("(")
                args = self._parse_arglist(")")
                self._expect(")")
                lhs = self._mark({"type": "verb_call", "object": lhs, "verb": vexpr, "args": args}, tok.line)
                continue

            if kind == "[":
                self._advance()
                self.dollars_ok += 1
                try:
                    first_expr = self._parse_expr(0)
                    if self._peek().kind == "..":
                        self._advance()
                        to_expr = self._parse_expr(0)
                        self._expect("]")
                        lhs = self._mark(
                            {"type": "range", "base": lhs, "from": first_expr, "to": to_expr},
                            tok.line,
                        )
                    else:
                        self._expect("]")
                        lhs = self._mark({"type": "index", "base": lhs, "index": first_expr}, tok.line)
                finally:
                    self.dollars_ok -= 1
                continue

            if kind == "=" and min_prec <= 1:
                self._advance()
                if lhs.get("type") == "list":
                    lhs = self._list_to_scatter(lhs, tok.line)
                rhs = self._parse_expr(1)
                lhs = self._mark({"type": "assign", "target": lhs, "value": rhs}, tok.line)
                continue

            if kind == "?" and min_prec <= 2:
                self._advance()
                consequent = self._parse_expr(0)
                self._expect("|")
                alternate = self._parse_expr(2)
                lhs = self._mark(
                    {"type": "conditional", "condition": lhs, "consequent": consequent, "alternate": alternate},
                    tok.line,
                )
                continue

            info = _BINARY_PRECEDENCE.get(kind)
            if info is not None:
                prec, right_assoc = info
                if prec >= min_prec:
                    self._advance()
                    op = "in" if kind == "IN" else kind
                    rhs = self._parse_expr(prec if right_assoc else prec + 1)
                    lhs = self._mark({"type": "binary", "op": op, "lhs": lhs, "rhs": rhs}, tok.line)
                    continue

            break

        return lhs

    def _parse_prefix(self) -> dict[str, Any]:
        tok = self._peek()
        kind = tok.kind
        line = tok.line

        if kind in ("INT", "FLOAT", "STRING", "OBJECT", "ERROR"):
            self._advance()
            return self._mark({"type": "literal", "value": tok.value}, line)

        if kind == "ID":
            self._advance()
            if self._peek().kind == "(":
                self._advance()
                args = self._parse_arglist(")")
                self._expect(")")
                return self._mark({"type": "call", "function": tok.value, "args": args}, line)
            self._record_var(tok.value)
            return self._mark({"type": "variable", "name": tok.value}, line)

        if kind == "$":
            self._advance()
            if self._peek().kind == "ID":
                name_tok = self._advance()
                zero = self._mark({"type": "literal", "value": ObjNum(0)}, line)
                lit_name = self._mark({"type": "literal", "value": name_tok.value}, name_tok.line)
                if self._peek().kind == "(":
                    self._advance()
                    args = self._parse_arglist(")")
                    self._expect(")")
                    return self._mark({"type": "verb_call", "object": zero, "verb": lit_name, "args": args}, line)
                return self._mark({"type": "prop", "object": zero, "property": lit_name}, line)
            if self.dollars_ok > 0:
                return self._mark({"type": "last"}, line)
            raise MooSyntaxError("Illegal context for '$' expression.", line)

        if kind == "^":
            self._advance()
            if self.dollars_ok > 0:
                return self._mark({"type": "first"}, line)
            raise MooSyntaxError("Illegal context for '^' expression.", line)

        if kind == "-":
            self._advance()
            operand = self._parse_expr(10)
            if operand.get("type") == "literal" and isinstance(operand["value"], (int, float)) and not isinstance(operand["value"], bool):
                operand["value"] = -operand["value"]
                return operand
            return self._mark({"type": "unary", "op": "-", "expr": operand}, line)

        if kind in ("!", "~"):
            self._advance()
            operand = self._parse_expr(10)
            return self._mark({"type": "unary", "op": kind, "expr": operand}, line)

        if kind == "(":
            self._advance()
            expr = self._parse_expr(0)
            self._expect(")")
            self.paren_nodes.add(id(expr))
            return expr

        if kind == "{":
            return self._parse_brace_list_or_scatter()

        if kind == "[":
            self._advance()
            entries: list[dict[str, Any]] = []
            if self._peek().kind != "]":
                while True:
                    k = self._parse_expr(0)
                    self._expect("->")
                    v = self._parse_expr(0)
                    entries.append({"key": k, "value": v})
                    if self._peek().kind == ",":
                        self._advance()
                    else:
                        break
            self._expect("]")
            return self._mark({"type": "map", "entries": entries}, line)

        if kind == "`":
            self._advance()
            expr = self._parse_expr(0)
            self._expect("!")
            codes = self._parse_codes()
            default = None
            if self._peek().kind == "=>":
                self._advance()
                default = self._parse_expr(0)
            self._expect("'")
            node: dict[str, Any] = {"type": "catch", "expr": expr}
            if codes is not None:
                node["codes"] = codes
            if default is not None:
                node["default"] = default
            return self._mark(node, line)

        raise MooSyntaxError(f"Unexpected token {kind} ({tok.value!r})", line)


@dataclass
class ParsedVerb:
    """Parsed MOO program plus side metadata keyed by ``id(node)``."""

    ast: list[dict[str, Any]]
    lines: dict[int, int]
    paren_nodes: set[int]
    var_spellings: dict[str, set[str]]
    end_lines: dict[int, int]


def parse_moo(code: Sequence[str] | str) -> ParsedVerb:
    """Parse MOO verb source into ToastStunt-compatible AST plus line/paren/var metadata."""
    tokens = tokenize(code)
    parser = _Parser(tokens)
    ast = parser.parse_program()
    return ParsedVerb(
        ast=ast,
        lines=parser.lines,
        paren_nodes=parser.paren_nodes,
        var_spellings=parser.var_spellings,
        end_lines=parser.end_lines,
    )


def parse_ast(code: Sequence[str] | str) -> list[dict[str, Any]]:
    """Parse MOO verb source into a ToastStunt-compatible list of statement dicts."""
    return parse_moo(code).ast


def walk_ast(tree: Any, path: tuple[Any, ...] = ()) -> Iterator[tuple[tuple[Any, ...], dict[str, Any]]]:
    """Preorder walk yielding ``(path, node)`` for every AST node dict (matching ``$ast_utils:walk``)."""
    if isinstance(tree, dict):
        if "type" in tree:
            yield path, tree
            if tree["type"] == "literal":
                return
        for k, v in tree.items():
            if isinstance(v, (dict, list)):
                yield from walk_ast(v, path + (k,))
    elif isinstance(tree, list):
        for idx, item in enumerate(tree, 1):
            if isinstance(item, (dict, list)):
                yield from walk_ast(item, path + (idx,))


def expr_root_var(node: dict[str, Any], *, include_props: bool = False) -> str | None:
    """Return the lowercased root variable/property target key of an indexed expression, or None.

    When ``include_props`` is True, retains literal property segments (e.g. ``this.a``,
    ``$foo.a``) so distinct properties on the same object are not conflated.
    """
    cur: Any = node
    suffix = ""
    while isinstance(cur, dict):
        t = cur.get("type")
        if t == "variable":
            return cur["name"].lower() + suffix
        if t in ("index", "range"):
            cur = cur["base"]
        elif t == "prop":
            if include_props:
                pr = cur.get("property")
                if isinstance(pr, dict) and pr.get("type") == "literal" and isinstance(pr.get("value"), str):
                    suffix = f".{pr['value'].lower()}{suffix}"
                else:
                    return None
            cur = cur["object"]
        elif include_props and t == "literal" and isinstance(cur.get("value"), ObjNum) and int(cur["value"]) == 0 and suffix:
            return "$" + suffix[1:]
        else:
            return None
    return None


def split_chained_indexed_assigns(stmts: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Autofix same-base chained indexed assignments in statement lists.

    Transforms ``a[k1] = a[k2] = v;`` into ``a[k2] = v; a[k1] = v;`` (or when ``v`` is
    non-trivial, ``a[k2] = v; a[k1] = a[k2];`` so ``v`` is evaluated only once).
    Returns ``(new_stmts, fixes_applied)``.
    """
    fixes = 0

    def _is_pure_rhs(expr: dict[str, Any]) -> bool:
        t = expr.get("type")
        if t in ("literal", "variable"):
            return True
        if t == "list":
            return all(_is_pure_rhs(it) for it in expr["items"])
        if t == "map":
            return all(_is_pure_rhs(e["key"]) and _is_pure_rhs(e["value"]) for e in expr["entries"])
        if t == "unary":
            return _is_pure_rhs(expr["expr"])
        return False

    def _unroll_expr_stmt(stmt: dict[str, Any]) -> list[dict[str, Any]]:
        nonlocal fixes
        if stmt.get("type") != "expr":
            return [stmt]
        expr = stmt["expr"]
        if expr.get("type") != "assign" or expr["target"].get("type") not in ("index", "range"):
            return [stmt]
        val = expr["value"]
        if val.get("type") != "assign" or val["target"].get("type") not in ("index", "range"):
            return [stmt]
        b1 = expr_root_var(expr["target"], include_props=True)
        b2 = expr_root_var(val["target"], include_props=True)
        if not b1 or b1 != b2:
            return [stmt]

        # Collect chain of targets from outer to inner while sharing root target b1
        targets: list[dict[str, Any]] = [expr["target"]]
        cur = val
        while (
            cur.get("type") == "assign"
            and cur["target"].get("type") in ("index", "range")
            and expr_root_var(cur["target"], include_props=True) == b1
        ):
            targets.append(cur["target"])
            cur = cur["value"]
        rhs = cur
        fixes += 1

        # Emit innermost first, then outer targets reading from either pure rhs or innermost target
        inner_target = targets[-1]
        out: list[dict[str, Any]] = [{"type": "expr", "expr": {"type": "assign", "target": inner_target, "value": rhs}}]
        reuse_val = rhs if _is_pure_rhs(rhs) else inner_target
        for tgt in reversed(targets[:-1]):
            out.append({"type": "expr", "expr": {"type": "assign", "target": tgt, "value": reuse_val}})
        return out

    def _rewrite_block(block: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for s in block:
            t = s.get("type")
            if t == "expr":
                out.extend(_unroll_expr_stmt(s))
            elif t == "if":
                ns = dict(s)
                ns["arms"] = [{"condition": arm["condition"], "body": _rewrite_block(arm["body"])} for arm in s["arms"]]
                if "else" in s:
                    ns["else"] = _rewrite_block(s["else"])
                out.append(ns)
            elif t in ("for", "for_range", "while", "fork"):
                ns = dict(s)
                ns["body"] = _rewrite_block(s["body"])
                out.append(ns)
            elif t == "try_except":
                ns = dict(s)
                ns["body"] = _rewrite_block(s["body"])
                ns["excepts"] = [{**ex, "body": _rewrite_block(ex["body"])} for ex in s["excepts"]]
                out.append(ns)
            elif t == "try_finally":
                ns = dict(s)
                ns["body"] = _rewrite_block(s["body"])
                ns["finally"] = _rewrite_block(s["finally"])
                out.append(ns)
            else:
                out.append(s)
        return out

    return _rewrite_block(stmts), fixes
