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
    # on a primitive prototype ($list_proto, $str_proto, $map_proto) `this` is the LIST/STR/MAP itself
    assert "falsy-obj-cond" in _hit_ids(["if (this)", "  return 1;", "endif"])
    proto_ctx = AuditContext()
    proto_ctx.sys_names_by_oid = {2341: "list_proto"}
    assert "falsy-obj-cond" not in _hit_ids(["if (this)", "  return 1;", "endif"], oid=2341, ctx=proto_ctx)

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
    assert "decode-binary-index-1" in _hit_ids(["return decode_binary(s, 0)[1];"])
    assert "decode-binary-index-1" not in _hit_ids(["return decode_binary(s, 1)[1];"])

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


def test_validate_rules_accepts_rules_meant_for_another_surface():
    for section in ("ast_rules", "meta_rules"):
        rule = {"id": "only-in-the-moo", "severity": "warn", "surfaces": ["mcp"]}
        assert validate_rules({"version": 2, section: [rule]})[section] == [rule]
        with pytest.raises(AuditRuleError):
            validate_rules({"version": 2, section: [{**rule, "surfaces": ["moodb", "mcp"]}]})


def test_loads_ops_mongoose_audit_rules_if_present():
    ops_rules = Path(r"C:\Users\Q\projects\mongoose\ops\files\mongoose-audit-rules.json")
    if not ops_rules.exists():
        pytest.skip("ops rules file not checked out at standard path")
    loaded = load_rules(ops_rules)
    assert loaded["version"] == 2
    assert len(loaded["ast_rules"]) >= 40
    assert len(loaded["meta_rules"]) >= 10


def test_parity_false_positive_and_edge_case_fixes():
    # chained-indexed-assign: distinct properties on same object are NOT chained on same base
    assert "chained-indexed-assign" in _hit_ids(["this.a[1] = this.a[2] = 0;"])
    assert "chained-indexed-assign" not in _hit_ids(["this.a[1] = this.b[2] = 0;"])

    # type-constant-clobbered: for-loop index variable
    assert "type-constant-clobbered" in _hit_ids(["for v, INT in (m)", "  if (typeof(v) == INT)", "    return 1;", "  endif", "endfor"])

    # mixed-or-then-and with comparisons
    assert "mixed-or-then-and" in _hit_ids(["return a || b == 1 && c;"])
    assert "mixed-or-then-and" in _hit_ids(["return a || b != 1 && c;"])

    # reentry-flag-not-task-id: clearing to 0 in finally is valid, setting to 1 is flagged
    assert "reentry-flag-not-task-id" in _hit_ids(["this.service_busy = 1;"])
    hits_re = [h for h in lint_source(["this.service_busy = 1;"]) if h["rule"] == "reentry-flag-not-task-id"]
    assert "boolean 1 stored" in hits_re[0]["detail"]  # must not format raw AST dict!
    assert "reentry-flag-not-task-id" not in _hit_ids([
        "this.service_busy = task_id();",
        "try",
        "  this:work();",
        "finally",
        "  this.service_busy = 0;",
        "endtry",
    ])

    # single-parent-walk: only actual v = parent(v) chain walk flags
    assert "single-parent-walk" in _hit_ids(["while (valid(o))", "  o = parent(o);", "endwhile"])
    assert "single-parent-walk" not in _hit_ids(["while (entries)", "  if (parent(announcer) == $garbage)", "    break;", "  endif", "endwhile"])

    # inline-perm-duplication: only .owner check flags, principal identity == who does NOT
    hits_perm = [h for h in lint_source(["caller_perms().wizard || caller_perms() == this.owner || raise(E_PERM);"]) if h["rule"] == "inline-perm-duplication"]
    assert len(hits_perm) == 1 and "controls_strict" in hits_perm[0]["detail"]
    assert "inline-perm-duplication" not in _hit_ids(["caller_perms().wizard || caller_perms() == who || raise(E_PERM);"])

    # denial-without-return: trailing Last modified does not count as fallthrough statement
    assert "denial-without-return" not in _hit_ids([
        "if (!ok)",
        '  player:tell("Permission denied.");',
        "endif",
        '"Last modified Sun Nov 29 00:00:00 2026 UTC by gemini (#15880@Mongoose).";',
    ])

    # test-locks-or-saved-results: boundary match ignores airlock/clock/locked
    assert "test-locks-or-saved-results" not in _hit_ids(["this.airlock = 1;", "this.clock = 2;", "this.locked = 0;"], is_test=True)
    assert "test-locks-or-saved-results" in _hit_ids(["this.suite_lock = 1;"], is_test=True)

    # event-caller-eq-arg: skips leading docstring lines
    assert "event-caller-eq-arg" in _hit_ids(
        ['"Doc 1.";', '"Doc 2.";', '"Doc 3.";', '"Doc 4.";', "{paper, actor} = args;", "caller == paper || raise(E_PERM);", "this.rows = {@this.rows, actor};"],
        verb_name="event_text_changed",
    )


def test_object_meta_parity_and_new_only_diff():
    old_db = MooDatabase()
    new_db = MooDatabase()
    for db in (old_db, new_db):
        sys0 = _make_obj(0, "System Object", owner=2)
        root = _make_obj(1, "Root", owner=2, flags=int(ObjectFlags.FERTILE))
        wiz = _make_obj(2, "Wizard", owner=2, flags=int(ObjectFlags.USER | ObjectFlags.PROGRAMMER | ObjectFlags.WIZARD))
        db.objects = {0: sys0, 1: root, 2: wiz}

    old_item = _make_obj(10, "item", owner=2, parents=[1])
    old_item.verbs.append(_make_verb("foo", [
        '"Doc 1.";', '"Doc 2.";', '"Doc 3.";',
        "t = [];",
        't["a"] = t["b"] = 1;',
        "return t;",
    ]))
    old_db.objects[10] = old_item

    new_item = _make_obj(10, "item", owner=2, parents=[1])
    new_item.verbs.append(_make_verb("foo", [
        '"Doc 1.";', '"Doc 2.";', '"Doc 3.";',
        "t = [];",
        't["a"] = t["b"] = 1;',
        "x = 2;",
        "return t;",
    ]))
    # Inherited (non-own) description with TODO, empty _snd map, and explicit 0 capability disable
    new_item.properties.append(Property("description", "TODO write this", 2, 1))
    new_item.properties.append(Property("empty_snd", {}, 2, 1))
    new_item.properties.append(Property("capabilities", {"disabled_cap": 0}, 2, 1))
    new_db.objects[10] = new_item

    rules = validate_rules({
        "version": 2,
        "ast_rules": [
            {"id": "chained-indexed-assign", "category": "moo-semantics", "severity": "error", "surfaces": ["moodb", "mcp"]},
        ],
        "meta_rules": [
            {"id": "desc-author-notes", "category": "presentation", "severity": "info", "surfaces": ["moodb", "mcp"]},
            {"id": "snd-map-invalid-keys", "category": "sound", "severity": "error", "surfaces": ["moodb", "mcp"]},
            {"id": "capability-contract-drift", "category": "capabilities", "severity": "error", "surfaces": ["moodb", "mcp"]},
        ],
    })

    # Without new_only: pre-existing chained-indexed-assign on line 5 is reported
    rep_all = audit_database(new_db, old_db, rules=rules)
    by_all = {r["id"]: r for r in rep_all["rules"]}
    assert by_all["chained-indexed-assign"]["count"] == 1
    assert by_all["desc-author-notes"]["count"] == 1  # inherited non-clear description now caught!
    assert by_all["snd-map-invalid-keys"]["count"] == 0  # empty {} map ignored!
    assert by_all["capability-contract-drift"]["count"] == 0  # explicit 0 disable ignored!

    # With new_only=True: untouched line 5 is filtered out because only line 6 changed
    rep_new = audit_database(new_db, old_db, rules=rules, new_only=True)
    by_new = {r["id"]: r for r in rep_new["rules"]}
    assert by_new["chained-indexed-assign"]["count"] == 0


def test_six_new_ast_rules_and_v2_builtin_dedup():
    # 1. undefined-local-var
    assert "undefined-local-var" in _hit_ids(["{x} = args;", "return y + x;"])
    assert "undefined-local-var" not in _hit_ids([
        "{a} = args;",
        "for v, k in (a)",
        "  try",
        "    return {v, k, this, player, caller, true, false, E_PERM, INT};",
        "  except e (ANY)",
        "    return e;",
        "  endtry",
        "endfor",
    ])

    # 2. fertile-caller-eq-this
    assert "fertile-caller-eq-this" in _hit_ids(
        ["{who} = args;", "caller == this || raise(E_PERM);", "this:login_as_player(who);"],
        is_wizard_verb=True, is_fertile=True,
    )
    assert "fertile-caller-eq-this" in _hit_ids(
        ["{who} = args;", "caller == this || caller_perms().wizard || raise(E_PERM);", "this:login_as_player(who);"],
        is_wizard_verb=True, is_fertile=True,
    )
    assert "fertile-caller-eq-this" not in _hit_ids(
        ["{who} = args;", "this == $gmcp_autologin && caller == this || raise(E_PERM);", "this:login_as_player(who);"],
        is_wizard_verb=True, is_fertile=True,
    )
    assert "fertile-caller-eq-this" not in _hit_ids(
        ["{who} = args;", "caller == this || raise(E_PERM);", "this:login_as_player(who);"],
        is_wizard_verb=True, is_fertile=False,
    )
    # A permission drop before builtin sinks leaves a child's owner only their own powers.
    assert "fertile-caller-eq-this" not in _hit_ids(
        ["caller == this || raise(E_PERM);", "set_task_perms(this.owner);", "move(this, player);"],
        is_wizard_verb=True, is_fertile=True,
    )
    assert "fertile-caller-eq-this" in _hit_ids(
        ["caller == this || raise(E_PERM);", "move(this, player);", "set_task_perms(this.owner);"],
        is_wizard_verb=True, is_fertile=True,
    )
    # A this:verb sink runs as its own owner and passes caller == this again.
    assert "fertile-caller-eq-this" in _hit_ids(
        ["caller == this || raise(E_PERM);", "set_task_perms(caller_perms());", "this:login_as_player(player);"],
        is_wizard_verb=True, is_fertile=True,
    )

    # 3. wiz-privileged-verb-sink (catches both +x and -x cmds, skips guarded)
    assert "wiz-privileged-verb-sink" in _hit_ids(
        ["{who} = args;", 'who:force("quit");'],
        vargs="any none none", vperms_bits=VERB_READ | VERB_DEBUG, is_wizard_verb=True,
    )
    assert "wiz-privileged-verb-sink" in _hit_ids(
        ["{host} = args;", "return $network:open(host, 80);"],
        is_wizard_verb=True,
    )
    assert "wiz-privileged-verb-sink" not in _hit_ids(
        ["{who} = args;", "caller_perms().wizard || raise(E_PERM);", 'who:force("look");'],
        is_wizard_verb=True,
    )

    # 4. typed-cmd-naked-caller-perms
    assert "typed-cmd-naked-caller-perms" in _hit_ids(
        ["set_task_perms(caller_perms());", "return 1;"],
        vargs="any none none",
    )
    assert "typed-cmd-naked-caller-perms" not in _hit_ids(
        ["set_task_perms(callers() ? caller_perms() | player);", "return 1;"],
        vargs="any none none",
    )

    # 5. set-task-perms-this-owner
    assert "set-task-perms-this-owner" in _hit_ids(["set_task_perms(this.owner);", "return 1;"])
    assert "set-task-perms-this-owner" not in _hit_ids(
        ["caller_perms().wizard || raise(E_PERM);", "set_task_perms(this.owner);", "return 1;"]
    )

    # 6. unreachable-after-return
    assert "unreachable-after-return" in _hit_ids(["return 1;", "x = 2;"])
    assert "unreachable-after-return" not in _hit_ids([
        "return 1;",
        '"Last modified Sun Dec 1 2026 UTC by x (#1@Mongoose).";',
    ])

    # Verify ops/files/mongoose-audit-rules.json validates cleanly with all 52 AST rules
    ops_rules = Path(r"C:\Users\Q\projects\mongoose\ops\files\mongoose-audit-rules.json")
    if ops_rules.exists():
        loaded = load_rules(ops_rules)
        assert len(loaded["ast_rules"]) >= 52
        assert "undefined-local-var" in {r["id"] for r in loaded["ast_rules"]}

    # Verify v2 builtin deduplication under severity="error"
    db = MooDatabase()
    db.objects = {
        0: _make_obj(0, "System", owner=2),
        2: _make_obj(2, "Wiz", owner=2, flags=int(ObjectFlags.WIZARD)),
        10: _make_obj(10, "Item", owner=2),
    }
    db.objects[10].verbs.append(_make_verb("foo", ["return #42;"]))
    v2_rules = validate_rules({
        "version": 2,
        "ast_rules": [
            {"id": "ast-hardcoded-objnum", "category": "refs", "severity": "warn", "surfaces": ["moodb", "mcp"]},
            {"id": "undefined-local-var", "category": "moo-semantics", "severity": "error", "surfaces": ["moodb", "mcp"]},
        ],
    })
    rep_err = audit_database(db, rules=v2_rules, object_ids=(10,), severity="error")
    assert "raw-refs" not in rep_err["builtins"]
    assert "docstrings" not in rep_err["builtins"]
    # Explicit --check still works!
    rep_explicit = audit_database(db, rules=v2_rules, object_ids=(10,), checks=("raw-refs",))
    assert "raw-refs" in rep_explicit["builtins"]
