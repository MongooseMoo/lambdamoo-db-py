# fertile-caller-eq-this credits a permission drop

## Goal
Q (2026-12-20): "Start linting, finding issues, and fixing them." `fertile-caller-eq-this` flags `$container:stock` and `$chemical_oxygen_candle:drop_masks`, which call `set_task_perms(caller_perms())` / `set_task_perms(this.owner)` before their builtin and `$sys` sinks; a child's owner then runs those sinks only as themselves. In-MOO `$linter` (`#56303:_check_ast_walk`) fixed live, with `test_new_and_unified_rules` controls that failed first and pass now (12/12); this note covers moodb's copy. A `this:<verb>` sink (priv_method_sinks) is still flagged: it runs as its own wizard owner and passes `caller == this` again.

Plan: "Start linting, finding issues, and fixing them."
- [x] Failing tests: drop before `move` is clean; drop after `move` and drop before `this:login_as_player` still flagged. Command `PYTHONPATH=. ../lambdamoo-db-py/.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider tests/test_audit_ast.py`. Done when the clean assertion fails. | Evidence: 1 failed (tests/test_audit_ast.py:384, the clean assertion), 7 passed
- [x] In `evaluate_verb_ast_rules`, set `has_perm_drop` for `set_task_perms(caller_perms() | player | this.owner)` seen before any sink, `has_method_sink` for priv_method_sinks; skip the hit when `has_perm_drop and not has_method_sink`. Same command. Done when all pass. | Evidence: 8 passed
- [x] Commit. Command `git commit`. Done when `git log -1` shows it. | Evidence: "audit: fertile-caller-eq-this credits a permission drop before builtin sinks"

Not included: push, PR (need Q's order).
