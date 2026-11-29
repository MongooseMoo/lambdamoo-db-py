"""Tests for v2 unified AST/meta audit rules in lambdamoo_db.audit & audit_ast."""

from __future__ import annotations

from pathlib import Path

import pytest

from lambdamoo_db.audit import AuditRuleError, audit_database, format_audit_text, load_rules, validate_rules
from lambdamoo_db.audit_ast import AuditContext, lint_source
from lambdamoo_db.database import MooDatabase, MooObject, ObjNum, Property, Verb
from lambdamoo_db.enums import ObjectFlags
from lambdamoo_db.inspection import VERB_DEBUG, VERB_EXEC, VERB_READ


def _make_obj(oid: int, name: str, *, owner: int = 2, flags: int = 0, parents: list[int] | None = None) -> MooObject:
    obj = MooObject(id=oid, name=name, flags=flags, owner=ObjNum(owner), location=ObjNum(-1))
    obj.parents = [ObjNum(p) for p in (parents or [])]
    obj.contents = []
    obj.children = []
    obj.verbs = []
    obj.properties = []
    obj.propdefs_count = 0
    return obj


def _make_verb(
    name: str,
    code: list[str],
    *,
    owner: int = 2,
    perms: int = VERB_READ | VERB_EXEC | VERB_DEBUG,
    preps: int = -1,
    dobj_this: bool = True,
    iobj_this: bool = True,
    obj_id: int = 10,
) -> Verb:
    # dobj/iobj encoding: none=0, any=1, this=2
    arg_bits = ((2 if dobj_this else 0) << 4) | ((2 if iobj_this else 0) << 6)
    v = Verb(name, owner, perms | arg_bits, preps, obj_id)
    v.code = code
    return v


def _add_prop(obj: MooObject, name: str, value, *, owner: int = 2, perms: int = 1) -> None:
    obj.properties.append(Property(name, value, owner, perms))
    obj.propdefs_count += 1


def _hit_ids(code: list[str], **kwargs) -> set[str]:
    return {h["rule"] for h in lint_source(code, **kwargs)}


def test_tier1_ast_rules_true_positives_and_negatives():
    # chained-indexed-assign: same base flags, different base clean
    assert "chained-indexed-assign" in _hit_ids(['t["a"] = t["b"] = 1;'])
    assert "chained-indexed-assign" not in _hit_ids(['a["x"] = b["x"] = 1;'])

    # falsy-obj-cond: LHS / if / ! flag, RHS value position clean
    assert "falsy-obj-cond" in _hit_ids(["caller && raise(E_PERM);"])
    assert "falsy-obj-cond" in _hit_ids(["if (!iobj)", "  return 0;", "endif"])
    assert "falsy-obj-cond" not in _hit_ids(["return ok && this;"])
    assert "falsy-obj-cond" not in _hit_ids(["owner = opt || player;"])

    # falsy-waif-cond
    assert "falsy-waif-cond" in _hit_ids(["w = new_waif();", "if (w)", "  return 1;", "endif"])
    assert "falsy-waif-cond" not in _hit_ids(["w = new_waif();", "if (typeof(w) == WAIF)", "  return 1;", "endif"])

    # type-constant-clobbered: clobbers OBJ used in typeof() vs clean typeof(OBJ)
    assert "type-constant-clobbered" in _hit_ids(["OBJ = $nothing;", "if (typeof(x) == OBJ)", "  return 1;", "endif"])
    assert "type-constant-clobbered" not in _hit_ids(["OBJ = $nothing;", "if (typeof(OBJ) == LIST)", "  return 1;", "endif"])

    # mixed-or-then-and (raw surface)
    assert "mixed-or-then-and" in _hit_ids(["return a || b && c;"])
    assert "mixed-or-then-and" not in _hit_ids(["return (a || b) && c;"])
    assert "mixed-or-then-and" not in _hit_ids(["return a || (b && c);"])

    # mixed-case-var (raw surface)
    assert "mixed-case-var" in _hit_ids(["foo = 1;", "Foo = 2;"])
    assert "mixed-case-var" not in _hit_ids(["foo = 1;", "foo = 2;"])

    # map-get-one-arg-typed
    assert "map-get-one-arg-typed" in _hit_ids(['m = ["a" -> 1];', 'return m:get("a");'])
    assert "map-get-one-arg-typed" not in _hit_ids(['m = ["a" -> 1];', 'return m:get("a", 0);'])
    assert "map-get-one-arg-typed" not in _hit_ids(['return bb:get("log");'])

    # decode-binary-index-1
    assert "decode-binary-index-1" in _hit_ids(["return decode_binary(s)[1];"])

    # say-action-fifth-arg
    assert "say-action-fifth-arg" in _hit_ids(['$you:say_action("hi", player, this, room, target);'])
    assert "say-action-fifth-arg" not in _hit_ids(['$you:say_action("hi", player, this, room, {target});'])

    # moveto-strict-scatter
    assert "moveto-strict-scatter" in _hit_ids(["{dest} = args;", "return pass(@args);"], verb_name="moveto")
    assert "moveto-strict-scatter" not in _hit_ids(["{dest, ?extra = 0} = args;", "return pass(@args);"], verb_name="moveto")

    # material-data-recursion & whole-material-profiles-write
    assert "material-data-recursion" in _hit_ids(['return $capabilities:declaration(this, "material");'], verb_name="material_data")
    assert "whole-material-profiles-write" in _hit_ids(["this.material_profiles = [];"])

    # unselected-global-event-sub
    assert "unselected-global-event-sub" in _hit_ids(["$events:_add_handler(obj);"])
    assert "unselected-global-event-sub" not in _hit_ids(['$events:_add_handler(obj, {"moved"});'])

    # test rules
    assert "test-assert-contains-order" in _hit_ids(['$test_runner:assert_contains(results, "ok");'], is_test=True)
    assert "test-assert-contains-order" not in _hit_ids(['$test_runner:assert_contains("ok", results);'], is_test=True)
    assert "test-locks-or-saved-results" in _hit_ids(["this.suite_lock = 1;"], is_test=True)


def test_tier2_security_and_architecture_rules():
    # wiz-x-cmd-unguarded
    assert "wiz-x-cmd-unguarded" in _hit_ids(
        ['call_function("curl", url);'],
        verb_name="@load-package", vargs="none none none", vperms_bits=0xD, is_wizard_verb=True,
    )
    assert "wiz-x-cmd-unguarded" not in _hit_ids(
        ['caller_perms().wizard || raise(E_PERM);', 'call_function("curl", url);'],
        verb_name="@load-package", vargs="none none none", vperms_bits=0xD, is_wizard_verb=True,
    )

    # unscoped-kill-task (excludes kill_task(task_id())!)
    assert "unscoped-kill-task" in _hit_ids(["kill_task(caller.walk_task);"], is_wizard_verb=True)
    assert "unscoped-kill-task" not in _hit_ids(["kill_task(task_id());"], is_wizard_verb=True)

    # event-caller-eq-arg
    assert "event-caller-eq-arg" in _hit_ids(
        ["{paper, actor} = args;", "caller == paper || raise(E_PERM);", "this.rows = {@this.rows, actor};"],
        verb_name="event_text_changed",
    )
    assert "event-caller-eq-arg" not in _hit_ids(
        ["{host} = args;", "if (caller == host && host == this.binding)", "  this.ok = 1;", "endif"],
        verb_name="event_recycling",
    )

    # denial-without-return (no-else fallthrough vs clean return)
    assert "denial-without-return" in _hit_ids(
        ['if (!ok)', '  player:tell("Permission denied.");', 'endif', 'this.x = 1;']
    )
    assert "denial-without-return" not in _hit_ids(
        ['if (!ok)', '  player:tell("Permission denied.");', '  return;', 'endif', 'this.x = 1;']
    )

    # ast-raw-fork catches named fork too!
    assert "ast-raw-fork" in _hit_ids(["fork tid (0)", "  this:run();", "endfork"])

    # direct-capability-prop-access ignores $capabilities (#0.capabilities) and this.capabilities
    assert "direct-capability-prop-access" in _hit_ids(['return ship.capabilities["power"];'])
    assert "direct-capability-prop-access" not in _hit_ids(['return $capabilities:has(ship, "power");'])
    assert "direct-capability-prop-access" not in _hit_ids(['return this.capabilities;'])

    # test-live-singleton-mutation allows try..finally, flags unprotected
    assert "test-live-singleton-mutation" in _hit_ids(["$calendar.events = [];"], is_test=True)
    assert "test-live-singleton-mutation" not in _hit_ids(
        ["saved = $calendar.events;", "try", "  $calendar.events = [];", "finally", "  $calendar.events = saved;", "endtry"],
        is_test=True,
    )


def test_v2_database_audit_end_to_end():
    db = MooDatabase()
    sys0 = _make_obj(0, "System Object", owner=2)
    wiz = _make_obj(2, "Wizard", owner=2, flags=int(ObjectFlags.USER | ObjectFlags.PROGRAMMER | ObjectFlags.WIZARD))
    thing = _make_obj(5, "generic thing", owner=2, flags=int(ObjectFlags.FERTILE))
    item = _make_obj(10, "broken item", owner=2, parents=[5])

    # Add verbs triggering AST + meta rules
    item.verbs.append(_make_verb(
        "bad_chain",
        ['"Doc 1.";', '"Doc 2.";', '"Doc 3.";', 't = [];', 't["a"] = t["b"] = 1;'],
        owner=2,
        perms=VERB_READ | VERB_DEBUG,  # missing +x!
    ))
    item.verbs.append(_make_verb("dup", ['return 1;'], owner=2))
    item.verbs.append(_make_verb("dup", ['return 2;'], owner=2))

    # Add meta property violations
    _add_prop(item, "net_password", "supersecretvalue", owner=2, perms=1)  # +r
    _add_prop(item, "use_snd", {"bogus_key": 1}, owner=2, perms=1)
    _add_prop(item, "smell_msg", "You smell cinnamon.", owner=2, perms=1)

    db.objects = {0: sys0, 2: wiz, 5: thing, 10: item}

    rules = validate_rules({
        "version": 2,
        "name": "test-v2",
        "ast_rules": [
            {"id": "chained-indexed-assign", "category": "moo-semantics", "severity": "error", "surfaces": ["moodb", "mcp"], "autofix": "split-chained-indexed-assign"},
            {"id": "mixed-or-then-and", "category": "moo-semantics", "severity": "error", "surfaces": ["mcp"]},
        ],
        "meta_rules": [
            {"id": "code-verb-missing-x-flag", "category": "verb-flags", "severity": "error", "surfaces": ["moodb", "mcp"]},
            {"id": "verb-shadowing", "category": "verb-flags", "severity": "error", "surfaces": ["moodb", "mcp"]},
            {"id": "readable-secret-prop", "category": "security", "severity": "error", "surfaces": ["moodb", "mcp"]},
            {"id": "snd-map-invalid-keys", "category": "sound", "severity": "error", "surfaces": ["moodb", "mcp"]},
            {"id": "smell-msg-hygiene", "category": "presentation", "severity": "error", "surfaces": ["moodb", "mcp"]},
        ],
    })

    report = audit_database(db, rules=rules, object_ids=(10,), severity="error")
    by_id = {r["id"]: r for r in report["rules"]}
    assert by_id["chained-indexed-assign"]["count"] == 1
    assert "mixed-or-then-and" not in by_id  # mcp-only surface skipped on dump
    assert by_id["code-verb-missing-x-flag"]["count"] == 1
    assert by_id["verb-shadowing"]["count"] == 1
    assert by_id["readable-secret-prop"]["count"] == 1
    assert "supersecretvalue" not in str(by_id["readable-secret-prop"])  # NEVER leak secret value!
    assert by_id["snd-map-invalid-keys"]["count"] == 1
    assert by_id["smell-msg-hygiene"]["count"] == 1

    txt = format_audit_text(report)
    assert "chained-indexed-assign" in txt
    assert "supersecretvalue" not in txt


def test_validate_rules_rejects_unknown_v2_ids():
    with pytest.raises(AuditRuleError):
        validate_rules({"version": 2, "ast_rules": [{"id": "not-a-real-rule", "severity": "error"}]})
    with pytest.raises(AuditRuleError):
        validate_rules({"version": 99})


def test_loads_ops_mongoose_audit_rules_if_present():
    ops_rules = Path(r"C:\Users\Q\projects\mongoose\ops\files\mongoose-audit-rules.json")
    if not ops_rules.exists():
        pytest.skip("ops rules file not checked out at standard path")
    loaded = load_rules(ops_rules)
    assert loaded["version"] == 2
    assert len(loaded["ast_rules"]) >= 40
    assert len(loaded["meta_rules"]) >= 10
