# falsy-obj-cond on primitive prototypes

## Goal
Q (2026-12-20): "Start linting, finding issues, and fixing them." `falsy-obj-cond` treats `this` as an OBJ everywhere. On `$list_proto`, `$str_proto` and `$map_proto`, `this` is the LIST, STR or MAP the verb was called on, so `if (this && ...)` in `$list_proto:*` line 30 is a correct emptiness test (live finding, false positive). In-MOO `$linter` (`#56303:_check_ast_walk`) fixed live with `test_tier1_errors` controls; this note covers moodb's copy.

Plan: "Start linting, finding issues, and fixing them."
- [x] Failing test: `if (this)` flagged on an ordinary object, clean with `oid` mapped to `list_proto`. Command `PYTHONPATH=. ../lambdamoo-db-py/.venv/Scripts/python.exe -m pytest -q tests/test_audit_ast.py`. Done when the prototype assertion fails. | Evidence: 1 failed (tests/test_audit_ast.py:68), 7 passed
- [x] In `evaluate_verb_ast_rules`, drop `this` from the OBJ set when `ctx.sys_names_by_oid[oid]` is list_proto, str_proto or map_proto. Same command. Done when all pass. | Evidence: 8 passed
- [x] Commit. Command `git commit`. Done when `git log -1` shows it. | Evidence: "audit: this is not an OBJ on $list_proto, $str_proto and $map_proto"

Not included: push, PR (need Q's order).
