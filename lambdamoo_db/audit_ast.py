"""AST and metadata audit engine shared with Mongoose's v2 rules JSON.

Evaluates the ``ast_rules`` and ``meta_rules`` sections of
``ops/files/mongoose-audit-rules.json`` over either a parsed database
(:class:`~lambdamoo_db.database.MooDatabase`) or standalone MOO verb source
(:func:`lint_source`). Mirrors the exact checks run in-MOO by ``$linter``.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .database import MooDatabase, MooObject, ObjNum, Verb, WaifReference
from .enums import ObjectFlags
from .inspection import VERB_DEBUG, VERB_EXEC, object_heads, own_properties, verb_args, verb_perms
from .moo_ast import MooSyntaxError, ParsedVerb, expr_root_var, parse_moo, walk_ast

TYPE_CONSTANTS: frozenset[str] = frozenset({
    "int", "num", "str", "list", "obj", "err", "float", "map", "anon", "waif", "bool",
})
KEY_VAR_NAMES: frozenset[str] = frozenset({
    "k", "key", "keys", "name", "prop", "field", "attr", "id", "cmd", "verb", "slot", "kind", "tag", "code", "event",
})
VAL_VAR_NAMES: frozenset[str] = frozenset({
    "v", "val", "value", "values", "data", "entry", "spec", "info", "cfg", "config",
    "rec", "record", "obj", "cnt", "count", "items", "list", "def", "defn", "meta",
    "payload", "handler", "handlers",
})

DEFAULT_DANGEROUS_SINKS: frozenset[str] = frozenset({
    "eval", "exec", "file_write", "file_delete", "file_rename", "file_mkdir", "file_rmdir",
    "file_append", "sqlite_execute", "chparent", "add_verb", "delete_verb", "set_verb_code",
    "set_verb_info", "set_verb_args", "add_property", "delete_property", "set_property_info",
    "boot_player", "set_player_flag", "set_max_object", "renumber", "reset_max_object",
})
DEFAULT_READER_SINKS: frozenset[str] = frozenset({
    "file_read", "file_open", "file_list", "file_readlines", "sqlite_query",
    "verb_code", "property_info", "disassemble", "file_stat", "file_size",
})
DEFAULT_PRESENTATION_VERBS: frozenset[str] = frozenset({
    "title", "short_desc", "description", "look_self", "tell_contents",
    "scent", "appearance", "examine_text", "short_description",
})
DEFAULT_STRUCTURAL_ROOT_CAPS: frozenset[str] = frozenset({
    "room", "spatial_room", "mud_room", "mud_area", "mud_world", "mud_mob",
    "exit", "thing", "player", "channel",
})
DEFAULT_VALID_SND_KEYS: frozenset[str] = frozenset({
    "group", "sound", "volume", "gain_db", "vary", "normalize", "modifiers",
})
DEFAULT_PRIV_METHOD_SINKS: frozenset[str] = frozenset({"force", "login_as_player"})
DEFAULT_PRIV_SYS_VERB_SINKS: dict[str, frozenset[str]] = {
    "wiz_utils": frozenset({"set_owner"}),
    "recycler": frozenset({"_recycle"}),
    "network": frozenset({"open"}),
    "executor": frozenset({"exec", "execute", "exec_json"}),
}
IMPLICIT_LOCAL_VARS: frozenset[str] = (
    frozenset({
        "this", "player", "caller", "verb", "args", "dobj", "dobjstr", "prepstr",
        "iobj", "iobjstr", "argstr", "true", "false",
        "e_none", "e_type", "e_div", "e_perm", "e_propnf", "e_verbnf", "e_varnf",
        "e_invind", "e_recmove", "e_maxrec", "e_range", "e_args", "e_nacc",
        "e_invarg", "e_quota", "e_float", "e_file", "e_exec", "e_intrpt",
    })
    | TYPE_CONSTANTS
)

_DENIAL_RE = re.compile(
    r"\b(?:permission denied|you can'?t|only wizards|not allowed|unauthorized|access denied|must be a wizard|not permitted)\b",
    re.I,
)
_REENTRY_PROP_RE = re.compile(
    r"(?:^|_)(?:in_progress|re_?entry|reentering|entering|busy|is_running|running_lock|guard_flag|lock_flag)(?:$|_)",
    re.I,
)
_TEST_LOCK_PROP_RE = re.compile(
    r"(?:^|_)(?:lock|suite_lock|test_lock|last_result|last_run|saved_result|test_result)(?:$|_)",
    re.I,
)
_COLLECTION_VAR_RE = re.compile(
    r"(?:list|items|results|lines|keys|vals|values|verbs|props|contents|names|tags|msgs|messages|output|out|res|errors|hits|entries|matches|objects|players|rooms|exits|handlers|specs|caps|parts|words|tokens|rows|records|log|logs|history|text|desc|str|string|buf|body|haystack|arr|xs|ys|zs)s?$",
    re.I,
)
_DESC_AUTHOR_NOTE_RE = re.compile(
    r"\b(?:TODO|FIXME|XXX|TBD|WIP|lorem ipsum|under construction|needs description)\b|\[(?:todo|fixme|placeholder|tbd|wip)\b",
    re.I,
)
_DEFAULT_SECRET_PROP_RE = re.compile(
    r"(?:^|_)(?:token|secret|api_?key|passw(?:or)?d|private_key|webhook|credential|auth_key|bearer)(?:$|_)",
    re.I,
)
_DEFAULT_SECRET_EXCLUDE_RE = re.compile(
    r"(?:_msg|_name|_label|_prompt|_subject|_help|_hint|_header|_field|_type|_url|_path|_mode|_id|_count|_enabled)$",
    re.I,
)

KNOWN_AST_RULE_IDS: frozenset[str] = frozenset({
    "chained-indexed-assign",
    "falsy-obj-cond",
    "falsy-waif-cond",
    "type-constant-clobbered",
    "mixed-or-then-and",
    "mixed-case-var",
    "map-get-one-arg-typed",
    "map-iter-key-value-swap",
    "decode-binary-index-1",
    "say-action-fifth-arg",
    "moveto-strict-scatter",
    "material-data-recursion",
    "whole-material-profiles-write",
    "unselected-global-event-sub",
    "wiz-x-cmd-unguarded",
    "mcp-tool-no-perms",
    "test-assert-contains-order",
    "test-locks-or-saved-results",
    "wiz-sink-unguarded",
    "wiz-unguarded-reader",
    "unscoped-kill-task",
    "event-caller-eq-arg",
    "denial-without-return",
    "ast-any-catch-swallow",
    "ast-raw-fork",
    "ast-hardcoded-objnum",
    "direct-capability-prop-access",
    "isa-instead-of-capability",
    "inline-perm-duplication",
    "reentry-flag-not-task-id",
    "single-parent-walk",
    "range-max-object",
    "db-scan-no-yield",
    "random-element-unchecked",
    "task-local-clobber",
    "presentation-mutates-state",
    "room-desc-missing-pass",
    "event-uses-player",
    "mcp-tool-doc-hygiene",
    "test-live-singleton-mutation",
    "test-raw-create-or-bulk-recycle",
    "test-pbt-fixtures-in-prop",
    "prod-docstrings",
    "test-docstrings",
    "ast-any-catch-broad",
    "wiz-fork-before-perms",
    "undefined-local-var",
    "fertile-caller-eq-this",
    "wiz-privileged-verb-sink",
    "typed-cmd-naked-caller-perms",
    "set-task-perms-this-owner",
    "unreachable-after-return",
})

KNOWN_META_RULE_IDS: frozenset[str] = frozenset({
    "code-verb-missing-x-flag",
    "feature-cmd-missing-x-flag",
    "verb-shadowing",
    "verb-missing-d-flag",
    "readable-secret-prop",
    "capability-contract-drift",
    "snd-map-invalid-keys",
    "smell-msg-hygiene",
    "stored-lf-cr",
    "integrate-room-msg-hygiene",
    "waif-prop-clone-reset",
    "desc-author-notes",
    "orphan-owner-and-leftovers",
})


def _is_sys_prop(node: dict[str, Any]) -> str | None:
    if (
        node.get("type") == "prop"
        and node["object"].get("type") == "literal"
        and node["object"].get("value") == ObjNum(0)
        and node["property"].get("type") == "literal"
        and isinstance(node["property"].get("value"), str)
    ):
        return node["property"]["value"]
    return None


def _is_var(node: dict[str, Any], name: str | None = None) -> bool:
    if node.get("type") != "variable":
        return False
    return True if name is None else node["name"].lower() == name.lower()


def _is_lit_str(node: dict[str, Any]) -> str | None:
    if node.get("type") == "literal" and isinstance(node.get("value"), str):
        return node["value"]
    return None


def _is_lit_num(node: dict[str, Any]) -> int | float | None:
    if node.get("type") == "literal" and isinstance(node.get("value"), (int, float)) and not isinstance(node.get("value"), bool):
        return node["value"]
    return None


def _has_terminator(stmts: Sequence[dict[str, Any]]) -> bool:
    if not stmts:
        return False
    last = stmts[-1]
    t = last.get("type")
    if t in ("return", "break", "continue"):
        return True
    if t == "expr" and last["expr"].get("type") == "call" and last["expr"]["function"].lower() == "raise":
        return True
    if t == "if" and "else" in last:
        return all(_has_terminator(arm["body"]) for arm in last["arms"]) and _has_terminator(last["else"])
    return False


def _subtree_contains_call(node: Any, names: frozenset[str] | set[str]) -> bool:
    for _, n in walk_ast(node):
        t = n.get("type")
        if t == "call" and n["function"].lower() in names:
            return True
        if t == "verb_call":
            v = _is_lit_str(n["verb"])
            if v and v.lower() in names:
                return True
    return False


def _subtree_has_strict_perm_guard(node: Any) -> bool:
    for _, n in walk_ast(node):
        t = n.get("type")
        if t == "call" and n["function"].lower() in ("caller_perms", "callers"):
            return True
        if t == "prop":
            p = _is_lit_str(n["property"])
            if p and p.lower() == "wizard":
                return True
        if t == "verb_call":
            v = _is_lit_str(n["verb"])
            if v and v.lower() in (
                "controls", "controls_strict", "check_perms", "is_wizard",
                "require_wizard", "assert_wizard", "can_edit", "authorized", "act_as", "allowed",
            ):
                return True
        if t == "binary" and n["op"] in ("==", "!=", "in"):
            if _is_var(n["lhs"], "caller") or _is_var(n["rhs"], "caller") or _is_var(n["lhs"], "player") or _is_var(n["rhs"], "player"):
                return True
    return False


def _subtree_has_mutation(node: Any, mut_builtins: frozenset[str]) -> bool:
    for _, n in walk_ast(node):
        t = n.get("type")
        if t == "assign":
            tgt = n["target"]
            if tgt.get("type") == "prop":
                return True
            if tgt.get("type") in ("index", "range"):
                b = tgt["base"]
                while isinstance(b, dict) and b.get("type") in ("index", "range"):
                    b = b["base"]
                if isinstance(b, dict) and b.get("type") == "prop":
                    return True
        elif t == "call" and n["function"].lower() in mut_builtins:
            return True
        elif t == "fork":
            return True
    return False


def _leading_docstring_count(stmts: Sequence[dict[str, Any]]) -> int:
    count = 0
    for s in stmts:
        if s.get("type") == "expr" and _is_lit_str(s["expr"]) is not None:
            count += 1
        else:
            break
    return count


def _infer_local_types(
    ast: Sequence[dict[str, Any]],
    sys_obj_props: frozenset[str] | set[str],
) -> tuple[set[str], set[str], set[str]]:
    obj_assigned: set[str] = {"this", "player", "caller", "dobj", "iobj"}
    non_obj_assigned: set[str] = set()
    waif_assigned: set[str] = set()
    non_waif_assigned: set[str] = set()
    map_assigned: set[str] = set()
    non_map_assigned: set[str] = set()

    def _classify(e: dict[str, Any]) -> str | None:
        t = e.get("type")
        if t == "literal":
            return "OBJ" if isinstance(e["value"], ObjNum) else "OTHER"
        if t == "map":
            return "MAP"
        if t == "list":
            return "LIST"
        if t == "variable":
            if e["name"].lower() in ("this", "player", "caller", "dobj", "iobj"):
                return "OBJ"
            return None
        if t == "prop":
            sp = _is_sys_prop(e)
            if sp and sp.lower() in sys_obj_props:
                return "OBJ"
            p = _is_lit_str(e["property"])
            if p and p.lower() in ("location", "owner"):
                return "OBJ"
            return None
        if t == "call":
            fn = e["function"].lower()
            if fn == "new_waif":
                return "WAIF"
            if fn in ("create", "parent", "caller_perms", "max_object"):
                return "OBJ"
            if fn in ("mapdelete",):
                return "MAP"
            if fn in ("maphaskey", "mapkeys", "mapvalues", "length", "typeof", "valid", "tostr", "tonum", "toint"):
                return "OTHER"
            return None
        if t == "verb_call":
            v = _is_lit_str(e["verb"])
            if v:
                vl = v.lower()
                if vl in ("_create", "clone", "fixture"):
                    return "OBJ"
                if vl == "new":
                    sp = _is_sys_prop(e["object"])
                    if sp and ("waif" in sp.lower() or sp.lower() in ("sound", "capability", "vec", "quat")):
                        return "WAIF"
            return None
        if t in ("binary", "unary"):
            return "OTHER"
        return None

    for _, n in walk_ast(ast):
        t = n.get("type")
        if t == "assign" and n["target"].get("type") == "variable":
            vn = n["target"]["name"].lower()
            kind = _classify(n["value"])
            (obj_assigned if kind == "OBJ" else non_obj_assigned).add(vn)
            (waif_assigned if kind == "WAIF" else non_waif_assigned).add(vn)
            (map_assigned if kind == "MAP" else non_map_assigned).add(vn)
        elif t == "assign" and n["target"].get("type") == "scatter":
            for it in n["target"]["items"]:
                vn = it["var"].lower()
                non_obj_assigned.add(vn)
                non_waif_assigned.add(vn)
                non_map_assigned.add(vn)
        elif t in ("for", "for_range"):
            vn = n["var"].lower()
            non_obj_assigned.add(vn)
            non_waif_assigned.add(vn)
            non_map_assigned.add(vn)
            if t == "for" and "index" in n:
                ix = n["index"].lower()
                non_obj_assigned.add(ix)
                non_waif_assigned.add(ix)
                non_map_assigned.add(ix)

    return obj_assigned - non_obj_assigned, waif_assigned - non_waif_assigned, map_assigned - non_map_assigned


def _check_truthiness_expr(
    cond: dict[str, Any],
    pure_obj: set[str],
    pure_waif: set[str],
    sys_obj_props: frozenset[str] | set[str],
) -> tuple[str | None, str]:
    t = cond.get("type")
    if t == "unary" and cond["op"] == "!":
        return _check_truthiness_expr(cond["expr"], pure_obj, pure_waif, sys_obj_props)
    if t == "variable":
        nm = cond["name"].lower()
        if nm in pure_waif:
            return ("waif", cond["name"])
        if nm in pure_obj:
            return ("obj", cond["name"])
    if t == "literal" and isinstance(cond["value"], ObjNum):
        return ("obj", f"#{int(cond['value'])}")
    if t == "prop":
        sp = _is_sys_prop(cond)
        if sp and sp.lower() in sys_obj_props:
            return ("obj", f"${sp}")
    if t == "call" and cond["function"].lower() == "new_waif":
        return ("waif", "new_waif()")
    return (None, "")


@dataclass
class AuditContext:
    """World context derived from a database (or defaults for standalone ``lint_source``)."""

    config: dict[str, Any] = field(default_factory=dict)
    sys_props: dict[str, Any] = field(default_factory=dict)
    sys_obj_props: frozenset[str] = field(default_factory=frozenset)
    wizard_ids: set[int] = field(default_factory=set)
    valid_ids: set[int] = field(default_factory=set)
    fertile_ids: set[int] = field(default_factory=set)
    sys_names_by_oid: dict[int, str] = field(default_factory=dict)
    parents_map: dict[int, list[int]] = field(default_factory=dict)
    ancestors_memo: dict[int, set[int]] = field(default_factory=dict)
    verb_names_by_obj: dict[int, set[str]] = field(default_factory=dict)
    cap_specs: dict[str, tuple[list[str], list[str]]] = field(default_factory=dict)

    scheduler_oids: set[int] = field(default_factory=set)
    cap_engine_oids: set[int] = field(default_factory=set)
    login_boot_oids: set[int] = field(default_factory=set)
    oid_room: int | None = None
    oid_feature: int | None = None
    oid_ai_toolkit: int | None = None
    oid_material_engine: int | None = None
    oid_perm_utils: int | None = None
    oid_capabilities: int | None = None
    dangerous_sinks: frozenset[str] = DEFAULT_DANGEROUS_SINKS
    reader_sinks: frozenset[str] = DEFAULT_READER_SINKS
    priv_method_sinks: frozenset[str] = DEFAULT_PRIV_METHOD_SINKS
    priv_sys_verb_sinks: dict[str, frozenset[str]] = field(default_factory=lambda: dict(DEFAULT_PRIV_SYS_VERB_SINKS))
    presentation_verbs: frozenset[str] = DEFAULT_PRESENTATION_VERBS
    structural_root_caps: frozenset[str] = DEFAULT_STRUCTURAL_ROOT_CAPS
    valid_snd_keys: frozenset[str] = DEFAULT_VALID_SND_KEYS
    secret_prop_re: re.Pattern[str] = _DEFAULT_SECRET_PROP_RE
    secret_exclude_re: re.Pattern[str] = _DEFAULT_SECRET_EXCLUDE_RE
    min_doc_lines: int = 3

    def sys_oid(self, name: str) -> int | None:
        v = self.sys_props.get(name)
        return int(v) if isinstance(v, ObjNum) and int(v) >= 0 else None

    def ancestors(self, oid: int) -> set[int]:
        if oid in self.ancestors_memo:
            return self.ancestors_memo[oid]
        seen: set[int] = set()
        stack = list(self.parents_map.get(oid, ()))
        while stack:
            p = stack.pop()
            if p not in seen:
                seen.add(p)
                stack.extend(self.parents_map.get(p, ()))
        self.ancestors_memo[oid] = seen
        return seen

    def is_descendant(self, oid: int, target: int | None) -> bool:
        if target is None:
            return False
        return oid == target or target in self.ancestors(oid)

    def has_verb_inherited(self, oid: int, vname: str) -> bool:
        vl = vname.lower()
        wl = ":" + vl
        own = self.verb_names_by_obj.get(oid, ())
        if vl in own or wl in own:
            return True
        for a in self.ancestors(oid):
            av = self.verb_names_by_obj.get(a, ())
            if vl in av or wl in av:
                return True
        return False

    @classmethod
    def from_database(
        cls,
        db: MooDatabase,
        rules_cfg: Mapping[str, Any] | None = None,
        *,
        need_ancestry: bool = True,
        need_caps: bool = True,
        min_doc_lines: int = 3,
    ) -> AuditContext:
        cfg = dict((rules_cfg or {}).get("config", {}))
        sys_props: dict[str, Any] = {}
        if 0 in db.objects:
            for p in db.objects[0].properties:
                if p.propertyName:
                    sys_props[p.propertyName] = p.value
        sys_obj_props = frozenset(k.lower() for k, v in sys_props.items() if isinstance(v, ObjNum) and int(v) >= 0)

        ctx = cls(
            config=cfg,
            sys_props=sys_props,
            sys_obj_props=sys_obj_props,
            min_doc_lines=min_doc_lines,
        )
        ctx.dangerous_sinks = frozenset(s.lower() for s in cfg.get("dangerous_sinks", DEFAULT_DANGEROUS_SINKS))
        ctx.reader_sinks = frozenset(s.lower() for s in cfg.get("reader_sinks", DEFAULT_READER_SINKS))
        ctx.priv_method_sinks = frozenset(s.lower() for s in cfg.get("privileged_method_sinks", DEFAULT_PRIV_METHOD_SINKS))
        raw_psys = cfg.get("privileged_sys_verb_sinks")
        if isinstance(raw_psys, Mapping):
            ctx.priv_sys_verb_sinks = {
                str(k).lower(): frozenset(str(v).lower() for v in vs)
                for k, vs in raw_psys.items()
                if isinstance(vs, list)
            }
        ctx.sys_names_by_oid = {
            int(v): k.lower()
            for k, v in sys_props.items()
            if isinstance(v, ObjNum) and int(v) > 1
        }
        ctx.presentation_verbs = frozenset(s.lower() for s in cfg.get("presentation_verbs", DEFAULT_PRESENTATION_VERBS))
        ctx.structural_root_caps = frozenset(s.lower() for s in cfg.get("structural_root_capabilities", DEFAULT_STRUCTURAL_ROOT_CAPS))
        ctx.valid_snd_keys = frozenset(cfg.get("valid_snd_keys", DEFAULT_VALID_SND_KEYS))
        if cfg.get("secret_prop_pattern"):
            ctx.secret_prop_re = re.compile(cfg["secret_prop_pattern"], re.I)
        if cfg.get("secret_prop_exclude_suffix"):
            ctx.secret_exclude_re = re.compile(cfg["secret_prop_exclude_suffix"], re.I)

        ctx.oid_room = ctx.sys_oid("room")
        ctx.oid_feature = ctx.sys_oid("feature")
        ctx.oid_ai_toolkit = ctx.sys_oid("ai_toolkit")
        ctx.oid_material_engine = ctx.sys_oid("material_engine")
        ctx.oid_perm_utils = ctx.sys_oid("perm_utils")
        ctx.oid_capabilities = ctx.sys_oid("capabilities")

        for ref in cfg.get("scheduler_refs", ("task", "physics", "events", "test_runner", "scheduler", "bf_layer")):
            oid = ctx.sys_oid(ref)
            if oid is not None:
                ctx.scheduler_oids.add(oid)
        for ref in cfg.get("capability_engine_refs", ("capabilities", "generic_catalog", "steward", "material_engine")):
            oid = ctx.sys_oid(ref)
            if oid is not None:
                ctx.cap_engine_oids.add(oid)
        for ref in cfg.get("login_boot_refs", ("login", "http_server", "account_login", "finger_server")):
            oid = ctx.sys_oid(ref)
            if oid is not None:
                ctx.login_boot_oids.add(oid)

        for head in object_heads(db):
            if head.anon:
                continue
            ctx.valid_ids.add(head.id)
            if head.flags & ObjectFlags.WIZARD:
                ctx.wizard_ids.add(head.id)
            if head.flags & ObjectFlags.FERTILE:
                ctx.fertile_ids.add(head.id)
            if need_ancestry:
                ps = head.parents if isinstance(head.parents, list) else ([head.parents] if head.parents is not None else [])
                ctx.parents_map[head.id] = [int(p) for p in ps if int(p) >= 0]
                ctx.verb_names_by_obj[head.id] = {
                    tok.replace("*", "").lower()
                    for v in head.verbs
                    for tok in v.name.split()
                }

        if need_caps and ctx.oid_capabilities is not None and ctx.oid_capabilities in db.objects:
            cap_obj = db.objects[ctx.oid_capabilities]
            for p in cap_obj.properties:
                if p.propertyName == "specs" and isinstance(p.value, dict):
                    for cname, ref in p.value.items():
                        if isinstance(ref, WaifReference) and ref.index in db.waifs:
                            w = db.waifs[ref.index]
                            pd = dict(w.props)
                            rv = pd.get(1) if isinstance(pd.get(1), list) else []
                            rk = pd.get(2) if isinstance(pd.get(2), list) else []
                            ctx.cap_specs[str(cname).lower()] = (
                                [str(x) for x in rv],
                                [str(x) for x in rk],
                            )
                    break

        return ctx


def _snippet(code: Sequence[str], lineno: int) -> str:
    if not code or lineno < 1 or lineno > len(code):
        return ""
    return code[lineno - 1].strip()[:140]


def evaluate_verb_ast_rules(
    code: Sequence[str],
    *,
    verb_name: str,
    vargs: str,
    vperms_bits: int,
    is_wizard_verb: bool,
    is_test: bool,
    oid: int,
    ctx: AuditContext,
    enabled_ids: set[str] | frozenset[str],
    parsed: ParsedVerb | None = None,
    is_fertile: bool | None = None,
) -> list[dict[str, Any]]:
    """Run all enabled AST rules on one verb, returning structured finding dicts."""
    if not code or not enabled_ids:
        return []
    if parsed is None:
        try:
            parsed = parse_moo(code)
        except MooSyntaxError:
            return []

    ast = parsed.ast
    lines = parsed.lines
    paren_nodes = parsed.paren_nodes
    ln = lambda node: lines.get(id(node), 1)
    findings: list[dict[str, Any]] = []

    def emit(rule_id: str, line_no: int, detail: str) -> None:
        if rule_id in enabled_ids:
            findings.append({
                "rule": rule_id,
                "lineno": line_no,
                "detail": detail,
                "line": _snippet(code, line_no),
            })

    vtokens = [t.replace("*", "").lower() for t in verb_name.split()]
    vprimary = vtokens[0] if vtokens else verb_name.lower()
    has_x = bool(vperms_bits & VERB_EXEC)
    is_prop_test = vprimary.startswith(("prop_", "property_"))
    is_event = any(t.startswith("event_") for t in vtokens)
    is_room = ctx.is_descendant(oid, ctx.oid_room)
    is_toolkit = ctx.oid_ai_toolkit is not None and oid != ctx.oid_ai_toolkit and ctx.is_descendant(oid, ctx.oid_ai_toolkit)
    first_doc = _is_lit_str(ast[0]["expr"]) if (ast and ast[0].get("type") == "expr") else None
    is_mcp_tool = is_toolkit and isinstance(first_doc, str) and first_doc.startswith("@tool")

    need_types = bool(enabled_ids & {"falsy-obj-cond", "falsy-waif-cond", "map-get-one-arg-typed"})
    pure_obj, pure_waif, pure_map = _infer_local_types(ast, ctx.sys_obj_props) if need_types else (set(), set(), set())
    if ctx.sys_names_by_oid.get(oid, "") in ("list_proto", "str_proto", "map_proto"):
        # On a primitive prototype, `this` is the LIST, STR or MAP the verb was called on.
        pure_obj.discard("this")

    # Docstring counts
    doc_cnt = _leading_docstring_count(ast)
    if is_test and doc_cnt < ctx.min_doc_lines:
        emit("test-docstrings", 1, f"{doc_cnt} docstring line(s) (<{ctx.min_doc_lines})")
    elif not is_test and doc_cnt < ctx.min_doc_lines:
        emit("prod-docstrings", 1, f"{doc_cnt} docstring line(s) (<{ctx.min_doc_lines})")
    if is_mcp_tool and doc_cnt < ctx.min_doc_lines:
        emit("mcp-tool-doc-hygiene", 1, f"@tool verb has {doc_cnt} docstring line(s) (<{ctx.min_doc_lines})")

    # mixed-case-var (raw input)
    if "mixed-case-var" in enabled_ids:
        for low, spellings in parsed.var_spellings.items():
            if len(spellings) > 1 and low not in TYPE_CONSTANTS and low not in ("true", "false"):
                emit("mixed-case-var", 1, f"variable spelled {sorted(spellings)}")

    has_strict_perm = _subtree_has_strict_perm_guard(ast)
    has_stp = _subtree_contains_call(ast, {"set_task_perms"})
    has_callers = _subtree_contains_call(ast, {"callers"})
    has_pass = _subtree_contains_call(ast, {"pass"})
    mut_builtins = ctx.dangerous_sinks | frozenset({"move", "recycle", "create", "kill_task", "clear_property"})
    fertile_obj = (oid in ctx.fertile_ids) if is_fertile is None else is_fertile
    target_sys_name = ctx.sys_names_by_oid.get(oid, "")

    # undefined-local-var
    if "undefined-local-var" in enabled_ids:
        bound_vars: set[str] = set(IMPLICIT_LOCAL_VARS)
        for _, n in walk_ast(ast):
            nt = n.get("type")
            if nt == "assign":
                tgt = n["target"]
                if tgt.get("type") == "variable":
                    bound_vars.add(tgt["name"].lower())
                elif tgt.get("type") == "scatter":
                    for it in tgt["items"]:
                        bound_vars.add(it["var"].lower())
            elif nt == "for":
                bound_vars.add(n["var"].lower())
                if "index" in n:
                    bound_vars.add(n["index"].lower())
            elif nt == "for_range":
                bound_vars.add(n["var"].lower())
            elif nt == "fork" and "var" in n:
                bound_vars.add(n["var"].lower())
            elif nt == "try_except":
                for ex in n["excepts"]:
                    if "var" in ex:
                        bound_vars.add(ex["var"].lower())
        undef_seen: set[str] = set()
        for _, n in walk_ast(ast):
            if n.get("type") == "variable":
                vn = n["name"]
                vlow = vn.lower()
                if vlow not in bound_vars and vlow not in undef_seen:
                    undef_seen.add(vlow)
                    emit("undefined-local-var", ln(n), f"variable '{vn}' read without being assigned (E_VARNF)")

    # fertile-caller-eq-this
    if "fertile-caller-eq-this" in enabled_ids and is_wizard_verb and has_x and not is_test and fertile_obj:
        fertile_sinks = ctx.dangerous_sinks | frozenset({"call_function", "curl", "move", "recycle", "create", "kill_task"})
        has_priv_sink = False
        has_cet = False
        has_cet_or_wiz = False
        has_wiz_prop = False
        has_this_pin = False
        # set_task_perms(caller_perms() | player | this.owner) before any sink covers builtin
        # and $sys sinks, never a this:verb sink, which runs as its own owner.
        has_perm_drop = False
        has_method_sink = False
        cet_line = 1

        def _is_perm_drop_arg(node: dict[str, Any]) -> bool:
            if node.get("type") == "call" and node["function"].lower() == "caller_perms":
                return True
            if _is_var(node, "player"):
                return True
            return (
                node.get("type") == "prop"
                and _is_var(node["object"], "this")
                and (_is_lit_str(node["property"]) or "").lower() == "owner"
            )

        def _is_cet_cmp(node: dict[str, Any], ops: tuple[str, ...]) -> bool:
            if node.get("type") != "binary" or node["op"] not in ops:
                return False
            return (_is_var(node["lhs"], "caller") and _is_var(node["rhs"], "this")) or (
                _is_var(node["rhs"], "caller") and _is_var(node["lhs"], "this")
            )

        for _, n in walk_ast(ast):
            nt = n.get("type")
            if nt == "call" and n["function"].lower() in fertile_sinks:
                has_priv_sink = True
            elif (
                nt == "call"
                and n["function"].lower() == "set_task_perms"
                and not has_priv_sink
                and len(n["args"]) == 1
                and _is_perm_drop_arg(n["args"][0])
            ):
                has_perm_drop = True
            elif nt == "verb_call":
                vnm = (_is_lit_str(n["verb"]) or "").lower()
                vsp = (_is_sys_prop(n["object"]) or "").lower()
                if vnm in ctx.priv_method_sinks:
                    has_priv_sink = True
                    has_method_sink = True
                elif vsp in ctx.priv_sys_verb_sinks and vnm in ctx.priv_sys_verb_sinks[vsp]:
                    has_priv_sink = True
            elif nt == "prop" and (_is_lit_str(n["property"]) or "").lower() == "wizard":
                has_wiz_prop = True
            elif nt == "binary":
                op = n["op"]
                if op == "||" and (_is_cet_cmp(n["lhs"], ("==",)) or _is_cet_cmp(n["rhs"], ("==",))):
                    has_cet_or_wiz = True
                    cet_line = ln(n)
                elif _is_cet_cmp(n, ("==", "!=")):
                    if not has_cet:
                        has_cet = True
                        cet_line = ln(n)
                elif op in ("==", "!=", "in") and not has_this_pin:
                    l_th = _is_var(n["lhs"], "this")
                    r_th = _is_var(n["rhs"], "this")
                    if l_th or r_th:
                        oth = n["rhs"] if l_th else n["lhs"]
                        if _is_sys_prop(oth) or (oth.get("type") == "literal" and isinstance(oth.get("value"), ObjNum)) or (op == "in" and oth.get("type") == "list"):
                            has_this_pin = True
        if (
            has_priv_sink
            and has_cet
            and not has_this_pin
            and (not has_wiz_prop or has_cet_or_wiz)
            and not (has_perm_drop and not has_method_sink)
        ):
            emit("fertile-caller-eq-this", cet_line, "fertile wizard +x verb guards privileged sink with caller == this without pinning this == $<ref>")

    # unreachable-after-return
    if "unreachable-after-return" in enabled_ids:
        def _check_unreachable(stmts: Sequence[dict[str, Any]]) -> None:
            terminated = False
            for s in stmts:
                st = s.get("type")
                if terminated:
                    if st == "expr" and _is_lit_str(s["expr"]) is not None:
                        continue
                    emit("unreachable-after-return", ln(s), f"unreachable {st} statement after unconditional exit")
                    break
                if st == "if":
                    for arm in s["arms"]:
                        _check_unreachable(arm["body"])
                    if "else" in s:
                        _check_unreachable(s["else"])
                elif st in ("for", "for_range", "while", "fork"):
                    _check_unreachable(s["body"])
                elif st == "try_except":
                    _check_unreachable(s["body"])
                    for ex in s["excepts"]:
                        _check_unreachable(ex["body"])
                elif st == "try_finally":
                    _check_unreachable(s["body"])
                    _check_unreachable(s["finally"])
                if _has_terminator([s]):
                    terminated = True

        _check_unreachable(ast)

    # Emptiness-checked vars for random-element-unchecked
    checked_vars: set[str] = set()
    if "random-element-unchecked" in enabled_ids:
        for _, n in walk_ast(ast):
            if n.get("type") == "if":
                for arm in n["arms"]:
                    for _, cn in walk_ast(arm["condition"]):
                        if cn.get("type") == "variable":
                            checked_vars.add(cn["name"].lower())
            elif n.get("type") == "conditional":
                for _, cn in walk_ast(n["condition"]):
                    if cn.get("type") == "variable":
                        checked_vars.add(cn["name"].lower())

    # moveto-strict-scatter
    if "moveto-strict-scatter" in enabled_ids and "moveto" in vtokens and oid != 1 and not is_test:
        for _, n in walk_ast(ast):
            if (
                n.get("type") == "assign"
                and n["target"].get("type") == "scatter"
                and _is_var(n["value"], "args")
                and all(it["kind"] == "required" for it in n["target"]["items"])
            ):
                emit("moveto-strict-scatter", ln(n), "strict scatter on moveto args without optional/rest")
                break

    # room-desc-missing-pass
    if "room-desc-missing-pass" in enabled_ids and is_room and "description" in vtokens and oid != ctx.oid_room and not is_test:
        if not has_pass and not _subtree_contains_call(ast, {"integrate_room", "look_self", "compose_description", "room_description"}):
            emit("room-desc-missing-pass", 1, "$room descendant description() neither calls pass() nor integrate_room")

    # mcp-tool-no-perms
    if "mcp-tool-no-perms" in enabled_ids and is_mcp_tool:
        if not has_stp and not has_strict_perm and not _subtree_contains_call(ast, {"actor", "check_input", "run_as", "with_perms", "_check_perms", "_with_actor", "allowed"}):
            emit("mcp-tool-no-perms", 1, "@tool verb has no actor/perms guard")

    # presentation-mutates-state
    if "presentation-mutates-state" in enabled_ids and any(t in ctx.presentation_verbs for t in vtokens) and not is_test:
        for _, n in walk_ast(ast):
            if n.get("type") == "assign" and n["target"].get("type") == "prop":
                p = _is_lit_str(n["target"]["property"]) or ""
                if "cache" not in p.lower():
                    emit("presentation-mutates-state", ln(n), f"writes .{p} during presentation read")
                    break
            elif n.get("type") == "call" and n["function"].lower() in ("move", "recycle"):
                emit("presentation-mutates-state", ln(n), f"calls {n['function']}() during presentation read")
                break

    # event-uses-player
    if "event-uses-player" in enabled_ids and is_event and not is_test:
        for _, n in walk_ast(ast):
            if _is_var(n, "player"):
                emit("event-uses-player", ln(n), "event_* handler references bare 'player'")
                break

    # event-caller-eq-arg
    if "event-caller-eq-arg" in enabled_ids and is_event and not is_test and _subtree_has_mutation(ast, mut_builtins):
        arg_vars: set[str] = set()
        for stmt in ast[doc_cnt : doc_cnt + 5]:
            if stmt.get("type") == "expr" and stmt["expr"].get("type") == "assign":
                a = stmt["expr"]
                if _is_var(a["value"], "args") and a["target"].get("type") == "scatter":
                    for it in a["target"]["items"]:
                        arg_vars.add(it["var"].lower())
                elif a["value"].get("type") == "index" and _is_var(a["value"]["base"], "args") and a["target"].get("type") == "variable":
                    arg_vars.add(a["target"]["name"].lower())
        if arg_vars and not _subtree_contains_call(ast, {"caller_perms", "controls", "controls_strict"}):
            for _, n in walk_ast(ast):
                if n.get("type") == "binary" and n["op"] in ("==", "!="):
                    other = n["rhs"] if _is_var(n["lhs"], "caller") else (n["lhs"] if _is_var(n["rhs"], "caller") else None)
                    if other and other.get("type") == "variable" and other["name"].lower() in arg_vars:
                        vnm = other["name"].lower()
                        bound_check = False
                        for _, c2 in walk_ast(ast):
                            if c2.get("type") == "binary" and c2["op"] in ("==", "!=", "in"):
                                if _is_var(c2["lhs"], vnm) or _is_var(c2["rhs"], vnm):
                                    side2 = c2["rhs"] if _is_var(c2["lhs"], vnm) else c2["lhs"]
                                    if not _is_var(side2, "caller"):
                                        bound_check = True
                                        break
                        if not bound_check:
                            emit("event-caller-eq-arg", ln(n), f"caller == {other['name']} (from args, not bound to stored/trusted ref)")
                            break

    # wiz-x-cmd-unguarded
    if "wiz-x-cmd-unguarded" in enabled_ids and is_wizard_verb and has_x and vargs != "this none this" and not is_test:
        if not has_strict_perm and not has_stp:
            cmd_sinks = ctx.dangerous_sinks | frozenset({"call_function", "curl", "move", "recycle", "create"})
            for _, n in walk_ast(ast):
                if n.get("type") == "call" and n["function"].lower() in cmd_sinks:
                    emit("wiz-x-cmd-unguarded", ln(n), f"wizard +x cmd ({vargs}) calls {n['function']}() without perm check or set_task_perms")
                    break

    # wiz-fork-before-perms
    if "wiz-fork-before-perms" in enabled_ids and is_wizard_verb and not is_test and oid not in ctx.scheduler_oids:
        saw_stp = False
        for stmt in ast:
            if _subtree_contains_call(stmt, {"set_task_perms"}) and stmt.get("type") != "fork":
                saw_stp = True
            for _, n in walk_ast(stmt):
                if n.get("type") == "fork":
                    if not saw_stp and not _subtree_contains_call(n["body"], {"set_task_perms"}):
                        emit("wiz-fork-before-perms", ln(n), "wizard verb forks without set_task_perms before/inside fork")
                        break

    # test-pbt-fixtures-in-prop
    if "test-pbt-fixtures-in-prop" in enabled_ids and is_prop_test:
        if _subtree_contains_call(ast, {"fixture", "create", "reset_pool", "_create"}):
            emit("test-pbt-fixtures-in-prop", 1, "PBT prop_* callback allocates/resets fixtures per example")

    # type-constant-clobbered (strict: assigns TC AND compares typeof(...) against TC on the OTHER side)
    if "type-constant-clobbered" in enabled_ids and _subtree_contains_call(ast, {"typeof"}):
        assigned_tc: dict[str, int] = {}
        for _, n in walk_ast(ast):
            t = n.get("type")
            if t == "assign":
                tgt = n["target"]
                if tgt.get("type") == "variable" and tgt["name"].lower() in TYPE_CONSTANTS:
                    assigned_tc.setdefault(tgt["name"].lower(), ln(n))
                elif tgt.get("type") == "scatter":
                    for it in tgt["items"]:
                        if it["var"].lower() in TYPE_CONSTANTS:
                            assigned_tc.setdefault(it["var"].lower(), ln(n))
            elif t == "for":
                if n["var"].lower() in TYPE_CONSTANTS:
                    assigned_tc.setdefault(n["var"].lower(), ln(n))
                if n.get("index", "").lower() in TYPE_CONSTANTS:
                    assigned_tc.setdefault(n["index"].lower(), ln(n))
            elif t == "for_range" and n["var"].lower() in TYPE_CONSTANTS:
                assigned_tc.setdefault(n["var"].lower(), ln(n))
            elif t == "try_except":
                for ex in n["excepts"]:
                    if ex.get("var", "").lower() in TYPE_CONSTANTS:
                        assigned_tc.setdefault(ex["var"].lower(), ln(ex))
        if assigned_tc:
            for _, n in walk_ast(ast):
                if n.get("type") == "binary" and n["op"] in ("==", "!=", "in"):
                    lhs_to = n["lhs"].get("type") == "call" and n["lhs"]["function"].lower() == "typeof"
                    rhs_to = n["rhs"].get("type") == "call" and n["rhs"]["function"].lower() == "typeof"
                    other = n["rhs"] if lhs_to else (n["lhs"] if rhs_to else None)
                    if other is not None:
                        for _, sub in walk_ast(other):
                            if sub.get("type") == "variable" and sub["name"].lower() in assigned_tc:
                                tc = sub["name"].lower()
                                emit("type-constant-clobbered", ln(n), f"clobbers type constant '{tc}' (L{assigned_tc[tc]}) compared with typeof()")
                                break

    # denial-without-return (direct statement inside no-else if body with real statements after)
    if "denial-without-return" in enabled_ids and not is_test:
        def _is_last_modified_stmt(stmt: dict[str, Any]) -> bool:
            if stmt.get("type") != "expr":
                return False
            ls = _is_lit_str(stmt["expr"])
            return isinstance(ls, str) and ls.startswith("Last modified ")

        def _check_denials(stmts: Sequence[dict[str, Any]]) -> None:
            eff_len = len(stmts)
            while eff_len > 0 and _is_last_modified_stmt(stmts[eff_len - 1]):
                eff_len -= 1
            for i, s in enumerate(stmts):
                st = s.get("type")
                if st == "if":
                    if "else" not in s and i + 1 < eff_len:
                        for arm in s["arms"]:
                            if not _has_terminator(arm["body"]):
                                denied = None
                                for bs in arm["body"]:
                                    if bs.get("type") == "expr":
                                        e = bs["expr"]
                                        if (e.get("type") == "verb_call" and (_is_lit_str(e["verb"]) or "").lower() in ("tell", "tell_lines", "notify")) or (
                                            e.get("type") == "call" and e["function"].lower() == "notify"
                                        ):
                                            for a in e["args"]:
                                                ls = _is_lit_str(a)
                                                if ls and _DENIAL_RE.search(ls):
                                                    denied = ls[:60]
                                                    break
                                    if denied:
                                        break
                                if denied:
                                    emit("denial-without-return", ln(s), f"denial {denied!r} falls through without return/raise")
                    for arm in s["arms"]:
                        _check_denials(arm["body"])
                    if "else" in s:
                        _check_denials(s["else"])
                elif st in ("for", "for_range", "while", "fork"):
                    _check_denials(s["body"])
                elif st == "try_except":
                    _check_denials(s["body"])
                    for ex in s["excepts"]:
                        _check_denials(ex["body"])
                elif st == "try_finally":
                    _check_denials(s["body"])
                    _check_denials(s["finally"])

        _check_denials(ast)

    # try_finally protected span (for test-live-singleton-mutation)
    protected_ids: set[int] = set()
    if is_test and "test-live-singleton-mutation" in enabled_ids:
        for _, n in walk_ast(ast):
            if n.get("type") == "try_finally":
                for _, bn in walk_ast(n["body"]):
                    protected_ids.add(id(bn))
                for _, fn in walk_ast(n["finally"]):
                    protected_ids.add(id(fn))

    # Per-node walk
    wiz_sink_emitted = False
    wiz_reader_emitted = False
    wiz_priv_v_emitted = False
    unscoped_kill_emitted = False
    inline_perm_emitted = False
    test_lock_emitted = False

    for _, n in walk_ast(ast):
        t = n.get("type")
        line_no = ln(n)

        # chained-indexed-assign
        if t == "assign" and n["target"].get("type") in ("index", "range"):
            val = n["value"]
            if val.get("type") == "assign" and val["target"].get("type") in ("index", "range"):
                b1 = expr_root_var(n["target"], include_props=True)
                b2 = expr_root_var(val["target"], include_props=True)
                if b1 and b1 == b2:
                    emit("chained-indexed-assign", line_no, f"chained indexed assign on '{b1}' drops inner write")

        # falsy-obj-cond & falsy-waif-cond (boolean test position ONLY!)
        if need_types:
            test_exprs: list[dict[str, Any]] = []
            if t == "if":
                test_exprs = [arm["condition"] for arm in n["arms"]]
            elif t == "while":
                test_exprs = [n["condition"]]
            elif t == "conditional":
                test_exprs = [n["condition"]]
            elif t == "unary" and n["op"] == "!":
                test_exprs = [n["expr"]]
            elif t == "binary" and n["op"] in ("&&", "||"):
                test_exprs = [n["lhs"]]
            for te in test_exprs:
                if t != "unary" and te.get("type") == "unary" and te["op"] == "!":
                    continue
                kind, desc = _check_truthiness_expr(te, pure_obj, pure_waif, ctx.sys_obj_props)
                if kind == "obj":
                    emit("falsy-obj-cond", ln(te), f"boolean test on OBJ '{desc}' (always falsy)")
                elif kind == "waif":
                    emit("falsy-waif-cond", ln(te), f"boolean test on WAIF '{desc}' (always falsy)")

        # mixed-or-then-and (raw pre-compile surface)
        if t == "binary" and n["op"] == "&&":
            lhs = n["lhs"]
            if lhs.get("type") == "binary" and lhs["op"] == "||" and id(lhs) not in paren_nodes:
                emit("mixed-or-then-and", line_no, "unparenthesized `a || b && c` groups as `(a || b) && c`")

        # inline-perm-duplication (object .owner check only — NOT principal identity == who)
        if t == "binary" and n["op"] == "||" and oid != ctx.oid_perm_utils and not inline_perm_emitted and not is_test:
            def _is_cp_wiz(e: dict[str, Any]) -> bool:
                return (
                    e.get("type") == "prop"
                    and (_is_lit_str(e["property"]) or "").lower() == "wizard"
                    and e["object"].get("type") == "call"
                    and e["object"]["function"].lower() == "caller_perms"
                )
            def _is_cp_call(e: dict[str, Any]) -> bool:
                return e.get("type") == "call" and e["function"].lower() == "caller_perms"
            def _is_owner_prop(e: dict[str, Any]) -> bool:
                return e.get("type") == "prop" and (_is_lit_str(e["property"]) or "").lower() == "owner"
            if _is_cp_wiz(n["lhs"]) or _is_cp_wiz(n["rhs"]):
                other = n["rhs"] if _is_cp_wiz(n["lhs"]) else n["lhs"]
                if other.get("type") == "binary" and other["op"] == "==":
                    ol, orr = other["lhs"], other["rhs"]
                    if (_is_cp_call(ol) and _is_owner_prop(orr)) or (_is_cp_call(orr) and _is_owner_prop(ol)):
                        emit("inline-perm-duplication", line_no, "hand-rolled `caller_perms().wizard || caller_perms() == x.owner` (use $perm_utils:controls_strict)")
                        inline_perm_emitted = True

        # for_range / for rules
        if t == "for_range":
            if n["to"].get("type") == "call" and n["to"]["function"].lower() == "max_object" and not is_test:
                emit("range-max-object", line_no, "for-range up to max_object()")
                if not _subtree_contains_call(n["body"], {"suspend", "suspend_if_needed"}):
                    emit("db-scan-no-yield", line_no, "max_object() scan without suspend/suspend_if_needed")
            if is_test and _subtree_contains_call(n["body"], {"recycle"}):
                emit("test-raw-create-or-bulk-recycle", line_no, "test calls recycle() inside for-range loop")
        elif t == "for":
            ex = n["expr"]
            if not is_test:
                is_big = (
                    (ex.get("type") == "call" and ex["function"].lower() in ("players", "objects"))
                    or (ex.get("type") == "verb_call" and (_is_lit_str(ex["verb"]) or "").lower() in ("descendants", "all_descendants"))
                )
                if is_big and not _subtree_contains_call(n["body"], {"suspend", "suspend_if_needed"}):
                    emit("db-scan-no-yield", line_no, "whole-DB/descendants loop without suspend")
            if "index" in n:
                v1, v2 = n["var"].lower(), n["index"].lower()
                if v1 in KEY_VAR_NAMES and v2 in VAL_VAR_NAMES:
                    emit("map-iter-key-value-swap", line_no, f"`for {n['var']}, {n['index']} in (...)` — MOO is `for value, key`")

        # assign rules
        if t == "assign":
            tgt = n["target"]
            if tgt.get("type") == "prop":
                pname = _is_lit_str(tgt["property"]) or ""
                pl = pname.lower()
                if pl == "material_profiles" and oid != ctx.oid_material_engine and not is_test:
                    emit("whole-material-profiles-write", line_no, "direct .material_profiles = write outside $material_engine")
                if not is_test and _REENTRY_PROP_RE.search(pname) and n["value"].get("type") == "literal":
                    lval = n["value"].get("value")
                    if (isinstance(lval, bool) and lval is True) or (type(lval) is int and lval == 1):
                        emit("reentry-flag-not-task-id", line_no, f"boolean {lval} stored in .{pname} instead of task_id()")
                if is_test and id(n) not in protected_ids:
                    sp = _is_sys_prop(tgt["object"])
                    if sp and sp.lower() not in ("test_runner", "fixtures"):
                        emit("test-live-singleton-mutation", line_no, f"test mutates ${sp}.{pname} outside try..finally")
                if is_test and not test_lock_emitted and _is_var(tgt["object"], "this"):
                    if _TEST_LOCK_PROP_RE.search(pname):
                        emit("test-locks-or-saved-results", line_no, f"test writes .{pname} on this")
                        test_lock_emitted = True

        # catch / try_except ANY
        if t == "try_except" and not is_test:
            for ex in n["excepts"]:
                if "codes" not in ex:
                    eb = ex["body"]
                    is_swallow = len(eb) == 0 or (
                        len(eb) == 1
                        and eb[0].get("type") == "return"
                        and ("value" not in eb[0] or eb[0]["value"].get("type") in ("literal", "list", "map"))
                    )
                    emit("ast-any-catch-swallow" if is_swallow else "ast-any-catch-broad", ln(ex), "except (ANY)" + (" swallows error" if is_swallow else " with handler"))
        elif t == "catch" and "codes" not in n and not is_test:
            dflt = n.get("default")
            is_swallow = dflt is None or dflt.get("type") in ("literal", "list", "map")
            emit("ast-any-catch-swallow" if is_swallow else "ast-any-catch-broad", line_no, "`... ! ANY'" + (" swallows error" if is_swallow else " => expr"))

        # ast-raw-fork
        if t == "fork" and not is_test and oid not in ctx.scheduler_oids:
            tag = f"named fork {n['var']}" if "var" in n else "anonymous fork"
            emit("ast-raw-fork", line_no, tag)

        # single-parent-walk (require actual v = parent(v) chain walk inside while)
        if t == "while" and not is_test and not _subtree_contains_call(n, {"parents", "ancestors"}):
            has_pwalk = False
            for _, wn in walk_ast(n):
                if (
                    wn.get("type") == "assign"
                    and wn["target"].get("type") == "variable"
                    and wn["value"].get("type") == "call"
                    and wn["value"]["function"].lower() == "parent"
                    and len(wn["value"]["args"]) == 1
                ):
                    pa = wn["value"]["args"][0]
                    if pa.get("type") == "variable" and pa["name"].lower() == wn["target"]["name"].lower():
                        has_pwalk = True
                        break
            if has_pwalk:
                emit("single-parent-walk", line_no, "while loop walks parent() instead of parents()/ancestors()")

        # index rules
        if t == "index":
            base = n["base"]
            if (
                base.get("type") == "call"
                and base["function"].lower() == "decode_binary"
                and _is_lit_num(n["index"]) == 1
                # decode_binary(s, fully) with a true `fully` returns every byte as an INT, so [1] is the first byte.
                and (len(base["args"]) < 2 or (base["args"][1].get("type") == "literal" and not base["args"][1].get("value")))
            ):
                emit("decode-binary-index-1", line_no, "decode_binary(...)[1] assumes single element")
            idx = n["index"]
            if not is_test and idx.get("type") == "call" and idx["function"].lower() == "random" and len(idx["args"]) == 1:
                ra = idx["args"][0]
                is_len_same = ra.get("type") == "last" or (
                    ra.get("type") == "call" and ra["function"].lower() == "length" and len(ra["args"]) == 1 and ra["args"][0] == base
                )
                if is_len_same and base.get("type") != "list":
                    rv = expr_root_var(base)
                    if rv is None or rv not in checked_vars:
                        emit("random-element-unchecked", line_no, "xs[random(length(xs))] without emptiness check")

        # ast-hardcoded-objnum
        if t == "literal" and isinstance(n["value"], ObjNum) and not is_test:
            if int(n["value"]) > 1:
                emit("ast-hardcoded-objnum", line_no, f"hardcoded #{int(n['value'])}")

        # direct-capability-prop-access (excluding #0.capabilities == $capabilities!)
        if t == "prop" and (_is_lit_str(n["property"]) or "").lower() == "capabilities":
            if (
                not is_test
                and oid not in ctx.cap_engine_oids
                and not _is_var(n["object"], "this")
                and not (n["object"].get("type") == "literal" and n["object"].get("value") == ObjNum(0))
            ):
                emit("direct-capability-prop-access", line_no, "direct x.capabilities access outside $capabilities")

        # Builtin calls
        if t == "call":
            fn = n["function"].lower()
            if fn == "set_task_local" and len(n["args"]) == 1 and not is_test:
                if n["args"][0].get("type") in ("map", "list", "literal"):
                    emit("task-local-clobber", line_no, f"set_task_local({n['args'][0]['type']}) overwrites whole task_local()")
            if fn == "set_task_perms" and len(n["args"]) == 1 and not is_test:
                a1 = n["args"][0]
                if vargs != "this none this" and not has_callers and a1.get("type") == "call" and a1["function"].lower() == "caller_perms":
                    emit("typed-cmd-naked-caller-perms", line_no, f"typed cmd ({vargs}) calls set_task_perms(caller_perms()) without callers() check")
                elif not has_strict_perm and a1.get("type") == "prop" and _is_var(a1["object"], "this") and (_is_lit_str(a1["property"]) or "").lower() == "owner":
                    emit("set-task-perms-this-owner", line_no, "unguarded set_task_perms(this.owner) escalation")
            if is_wizard_verb and has_x and not is_test and not has_strict_perm:
                if fn in ctx.dangerous_sinks and not wiz_sink_emitted:
                    if not (fn == "boot_player" and oid in ctx.login_boot_oids):
                        emit("wiz-sink-unguarded", line_no, f"wizard +x verb calls {fn}() without perm check")
                        wiz_sink_emitted = True
                if fn in ctx.reader_sinks and not wiz_reader_emitted:
                    emit("wiz-unguarded-reader", line_no, f"wizard +x verb calls {fn}() without perm check")
                    wiz_reader_emitted = True
            if is_wizard_verb and not is_test and fn == "kill_task" and not unscoped_kill_emitted:
                if not has_strict_perm and not _subtree_contains_call(ast, {"queued_tasks"}):
                    is_self = len(n["args"]) == 1 and n["args"][0].get("type") == "call" and n["args"][0]["function"].lower() == "task_id"
                    if not is_self:
                        emit("unscoped-kill-task", line_no, "wizard verb calls kill_task(other) without perm/ownership check")
                        unscoped_kill_emitted = True
            if fn == "isa" and len(n["args"]) == 2 and not is_test and oid != ctx.oid_capabilities:
                sp = _is_sys_prop(n["args"][1])
                if sp and sp.lower() in ctx.cap_specs and sp.lower() not in ctx.structural_root_caps:
                    emit("isa-instead-of-capability", line_no, f"isa(..., ${sp}) where '{sp}' is a registered trait capability")
            if is_test and fn == "create":
                emit("test-raw-create-or-bulk-recycle", line_no, "test calls raw create() instead of $fixtures")

        # Verb calls
        if t == "verb_call":
            vn = (_is_lit_str(n["verb"]) or "").lower()
            sp = _is_sys_prop(n["object"])

            if is_wizard_verb and not is_test and not has_strict_perm and not has_stp and not wiz_priv_v_emitted:
                spl = sp.lower() if sp else ""
                if vn in ctx.priv_method_sinks:
                    emit("wiz-privileged-verb-sink", line_no, f"wizard verb calls :{vn}() without perm check or set_task_perms")
                    wiz_priv_v_emitted = True
                elif spl and spl != target_sys_name and spl in ctx.priv_sys_verb_sinks and vn in ctx.priv_sys_verb_sinks[spl]:
                    emit("wiz-privileged-verb-sink", line_no, f"wizard verb calls ${sp}:{vn}() without perm check or set_task_perms")
                    wiz_priv_v_emitted = True

            if vn == "get" and len(n["args"]) == 1:
                recv = n["object"]
                is_known_map = (
                    recv.get("type") == "map"
                    or (recv.get("type") == "variable" and recv["name"].lower() in pure_map)
                    or (sp is not None and sp.lower() == "map_proto")
                )
                if is_known_map:
                    emit("map-get-one-arg-typed", line_no, "map:get(key) with 1 arg raises E_ARGS ($map_proto:get needs default)")

            if any(x in vtokens for x in ("material_data", "capabilities", "capability_data")):
                if sp and sp.lower() == "capabilities" and vn in ("has", "declaration", "data") and n["args"] and _is_var(n["args"][0], "this"):
                    emit("material-data-recursion", line_no, f"calls $capabilities:{vn}(this, ...) inside {verb_name}")

            if sp and sp.lower() == "object_utils" and vn == "isa" and len(n["args"]) == 2 and not is_test and oid != ctx.oid_capabilities:
                sp2 = _is_sys_prop(n["args"][1])
                if sp2 and sp2.lower() in ctx.cap_specs and sp2.lower() not in ctx.structural_root_caps:
                    emit("isa-instead-of-capability", line_no, f"$object_utils:isa(..., ${sp2}) where '{sp2}' is a registered trait capability")

            if sp and sp.lower() == "events" and vn == "_add_handler" and len(n["args"]) == 1 and not is_test:
                emit("unselected-global-event-sub", line_no, "$events:_add_handler(listener) without explicit event list")

            if sp and sp.lower() == "you" and vn == "say_action" and len(n["args"]) >= 5:
                a4 = n["args"][4]
                is_excl = a4.get("type") == "list" or (
                    a4.get("type") == "variable" and any(k in a4["name"].lower() for k in ("exclud", "omit", "but", "except", "skip", "hide"))
                )
                if not is_excl:
                    emit("say-action-fifth-arg", line_no, "$you:say_action() 5th arg is 'excluding', not dobj")

            if is_test and sp and sp.lower() == "recycler" and vn == "_recycle":
                emit("test-raw-create-or-bulk-recycle", line_no, "test calls $recycler:_recycle()")

            if is_test and vn == "assert_contains" and len(n["args"]) >= 2:
                a0, a1 = n["args"][0], n["args"][1]
                a0_coll = a0.get("type") in ("list", "map") or (a0.get("type") == "variable" and bool(_COLLECTION_VAR_RE.search(a0["name"])))
                a1_scalar = a1.get("type") == "literal" and isinstance(a1["value"], (str, int, float, ObjNum))
                if a0_coll and a1_scalar:
                    emit("test-assert-contains-order", line_no, "assert_contains(collection, literal) — signature is (item, list)")

    return findings


def evaluate_verb_meta_rules(
    verb: Verb,
    obj: MooObject,
    ctx: AuditContext,
    enabled_ids: set[str] | frozenset[str],
) -> list[dict[str, Any]]:
    """Run verb-level metadata rules (flags and invalid owner)."""
    if not enabled_ids:
        return []
    findings: list[dict[str, Any]] = []
    aspec = verb_args(verb)
    vperms = verb_perms(verb)
    has_x = bool(verb.perms & VERB_EXEC)
    has_d = bool(verb.perms & VERB_DEBUG)

    if verb.code:
        if "verb-missing-d-flag" in enabled_ids and not has_d:
            findings.append({"rule": "verb-missing-d-flag", "lineno": 1, "detail": f"perms={vperms} (missing d)", "line": ""})
        if "code-verb-missing-x-flag" in enabled_ids and aspec == "this none this" and not has_x:
            findings.append({"rule": "code-verb-missing-x-flag", "lineno": 1, "detail": f"args={aspec} perms={vperms} (missing x)", "line": ""})
        if "feature-cmd-missing-x-flag" in enabled_ids and aspec != "this none this" and not has_x and ctx.is_descendant(obj.id, ctx.oid_feature):
            findings.append({"rule": "feature-cmd-missing-x-flag", "lineno": 1, "detail": f"feature cmd args={aspec} perms={vperms} (missing x)", "line": ""})

    if "orphan-owner-and-leftovers" in enabled_ids and ctx.valid_ids:
        vowner = int(verb.owner)
        if vowner >= 0 and vowner not in ctx.valid_ids:
            findings.append({"rule": "orphan-owner-and-leftovers", "lineno": 1, "detail": f"verb owned by invalid/recycled #{vowner}", "line": ""})

    return findings


def evaluate_object_meta_rules(
    obj: MooObject,
    ctx: AuditContext,
    enabled_ids: set[str] | frozenset[str],
) -> list[dict[str, Any]]:
    """Run object- and property-level metadata rules (verb shadowing, secrets, caps, sound, desc)."""
    if not enabled_ids or obj.anon:
        return []
    findings: list[dict[str, Any]] = []
    oid = obj.id
    is_fertile = bool(obj.flags & ObjectFlags.FERTILE)

    # verb-shadowing (same object, overlapping name token + identical argspec)
    if "verb-shadowing" in enabled_ids and obj.verbs:
        seen_sigs: dict[tuple[str, str], str] = {}
        for v in obj.verbs:
            aspec = verb_args(v)
            verb_tokens = {tok.replace("*", "").lower() for tok in v.name.split() if tok.replace("*", "")}
            for clean in sorted(verb_tokens):
                sig = (clean, aspec)
                if sig in seen_sigs:
                    findings.append({
                        "rule": "verb-shadowing",
                        "target": v.name,
                        "detail": f"shadows earlier '{seen_sigs[sig]}' ({aspec}) on #{oid}",
                    })
                else:
                    seen_sigs[sig] = v.name

    # orphan-owner-and-leftovers (object owner)
    if "orphan-owner-and-leftovers" in enabled_ids and ctx.valid_ids:
        oowner = int(obj.owner)
        if oowner >= 0 and oowner not in ctx.valid_ids:
            findings.append({
                "rule": "orphan-owner-and-leftovers",
                "target": "owner",
                "detail": f"object owned by invalid/recycled #{oowner}",
            })

    own_count = obj.propdefs_count
    for idx, p in enumerate(obj.properties):
        pname = p.propertyName
        if not pname:
            continue
        pl = pname.lower()
        val = p.value
        is_own = idx < own_count

        if "orphan-owner-and-leftovers" in enabled_ids and is_own and pl == "proposed" and is_fertile:
            findings.append({
                "rule": "orphan-owner-and-leftovers",
                "target": pname,
                "detail": f"fertile generic still defines .{pname}",
            })

        # readable-secret-prop (NEVER include value in detail!)
        if "readable-secret-prop" in enabled_ids and (p.perms & 0x1):
            if ctx.secret_prop_re.search(pname) and not ctx.secret_exclude_re.search(pname):
                if isinstance(val, str) and len(val.strip()) >= 8:
                    findings.append({
                        "rule": "readable-secret-prop",
                        "target": pname,
                        "detail": f"readable (+r) secret-like property (len={len(val)}, owner=#{int(p.owner)}) [VALUE REDACTED]",
                    })

        # capability-contract-drift (honors #9777:validate — skips material verb check and explicit 0 disables)
        if "capability-contract-drift" in enabled_ids and pl == "capabilities" and isinstance(val, dict) and ctx.cap_specs:
            for cname, cdata in val.items():
                cl = str(cname).lower()
                if cl == "material" or cdata == 0 or cdata is False:
                    continue
                if cl not in ctx.cap_specs:
                    findings.append({
                        "rule": "capability-contract-drift",
                        "target": f"capabilities[{cname}]",
                        "detail": f"declares unregistered capability '{cname}'",
                    })
                    continue
                req_v, req_k = ctx.cap_specs[cl]
                mv = [rv for rv in req_v if not ctx.has_verb_inherited(oid, rv)]
                mk: list[str] = []
                if req_k:
                    if isinstance(cdata, dict):
                        ckeys = {str(k).lower() for k in cdata.keys()}
                        mk = [rk for rk in req_k if rk.lower() not in ckeys]
                    else:
                        mk = list(req_k)
                if mv or mk:
                    parts = []
                    if mv:
                        parts.append(f"missing verbs={mv}")
                    if mk:
                        parts.append(f"missing keys={mk}")
                    findings.append({
                        "rule": "capability-contract-drift",
                        "target": f"capabilities[{cname}]",
                        "detail": "; ".join(parts),
                    })

        # waif-prop-clone-reset
        if "waif-prop-clone-reset" in enabled_ids and is_own and is_fertile and isinstance(val, WaifReference):
            own_v = ctx.verb_names_by_obj.get(oid, ())
            if not any(x in own_v for x in ("clone", "cloned", "event_cloned", "initialize", "init_for_core")):
                findings.append({
                    "rule": "waif-prop-clone-reset",
                    "target": pname,
                    "detail": "fertile object defines WaifReference default with no clone/cloned/initialize override",
                })

        # snd-map-invalid-keys (exact #2585:_snd_candidates schema; skips empty map [])
        if "snd-map-invalid-keys" in enabled_ids and pl.endswith("_snd") and val is not None:
            entries = val if isinstance(val, list) else [val]
            for entry in entries:
                if isinstance(entry, dict) and entry:
                    bad = [str(k) for k in entry.keys() if str(k) not in ctx.valid_snd_keys]
                    if bad:
                        findings.append({
                            "rule": "snd-map-invalid-keys",
                            "target": pname,
                            "detail": f"unknown sound key(s) {bad}",
                        })
                    elif ("group" in entry) == ("sound" in entry):
                        findings.append({
                            "rule": "snd-map-invalid-keys",
                            "target": pname,
                            "detail": "expected exactly one of 'group' or 'sound'",
                        })

        # smell-msg-hygiene
        if "smell-msg-hygiene" in enabled_ids and pl == "smell_msg" and isinstance(val, str) and val.strip():
            if val.strip().lower().startswith("you smell "):
                findings.append({
                    "rule": "smell-msg-hygiene",
                    "target": pname,
                    "detail": f"starts with 'You smell ': {val[:70]!r}",
                })

        # integrate-room-msg-hygiene
        if "integrate-room-msg-hygiene" in enabled_ids and pl == "integrate_room_msg" and isinstance(val, str) and val.strip():
            vl = val.strip().lower()
            if vl.startswith(("you see ", "there is ", "there are ")) or "\n" in val or "\r" in val:
                findings.append({
                    "rule": "integrate-room-msg-hygiene",
                    "target": pname,
                    "detail": f"awkward integrate_room_msg: {val[:70]!r}",
                })

        # stored-lf-cr
        if "stored-lf-cr" in enabled_ids and (pl in ("description", "smell_msg", "integrate_room_msg") or pl.endswith("_msg")):
            has_bad_nl = (
                (isinstance(val, str) and ("\n" in val or "\r" in val))
                or (isinstance(val, list) and any(isinstance(x, str) and ("\n" in x or "\r" in x) for x in val))
            )
            if has_bad_nl:
                findings.append({
                    "rule": "stored-lf-cr",
                    "target": pname,
                    "detail": f"raw CR/LF in string property .{pname}",
                })

        # desc-author-notes (non-clear description on non-root objects)
        if "desc-author-notes" in enabled_ids and pl == "description" and oid != 1 and val is not None:
            text = val if isinstance(val, str) else ("\n".join(x for x in val if isinstance(x, str)) if isinstance(val, list) else "")
            m = _DESC_AUTHOR_NOTE_RE.search(text)
            if m:
                findings.append({
                    "rule": "desc-author-notes",
                    "target": pname,
                    "detail": f"author note '{m.group(0)}' in description",
                })

    return findings


def lint_source(
    code: Sequence[str],
    *,
    rules: Mapping[str, Any] | None = None,
    verb_name: str = "verb",
    vargs: str = "this none this",
    vperms_bits: int = 0xD,  # rxd
    is_wizard_verb: bool = False,
    is_test: bool = False,
    is_fertile: bool | None = None,
    oid: int = 9999,
    ctx: AuditContext | None = None,
    include_raw: bool = True,
) -> list[dict[str, Any]]:
    """Lint standalone MOO source lines using the v2 AST rules (including raw pre-compile rules).

    Matches ``$linter:check_source`` behavior for cross-implementation parity tests.
    """
    if ctx is None:
        ctx = AuditContext(
            config=dict((rules or {}).get("config", {})),
            min_doc_lines=int((rules or {}).get("min_doc_lines", 3)),
        )
    if rules and "ast_rules" in rules:
        specs = {r["id"]: r for r in rules["ast_rules"]}
        enabled = {
            rid for rid, r in specs.items()
            if include_raw or "moodb" in r.get("surfaces", ["moodb", "mcp"])
        }
    else:
        specs = {}
        enabled = set(KNOWN_AST_RULE_IDS) if include_raw else (set(KNOWN_AST_RULE_IDS) - {"mixed-or-then-and", "mixed-case-var"})

    raw_hits = evaluate_verb_ast_rules(
        code,
        verb_name=verb_name,
        vargs=vargs,
        vperms_bits=vperms_bits,
        is_wizard_verb=is_wizard_verb,
        is_test=is_test,
        oid=oid,
        ctx=ctx,
        enabled_ids=enabled,
        is_fertile=is_fertile,
    )
    enriched: list[dict[str, Any]] = []
    for h in raw_hits:
        spec = specs.get(h["rule"], {})
        enriched.append({
            **h,
            "severity": spec.get("severity", "warn"),
            "category": spec.get("category", "ast"),
            "autofix": spec.get("autofix"),
        })
    return enriched
