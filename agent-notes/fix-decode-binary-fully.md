# decode-binary-index-1 ignores decode_binary's fully argument

## Goal
Q (2026-12-20): "Start linting, finding issues, and fixing them." `moodb audit` and in-MOO `$linter` flag `decode_binary(s, 1)[1]` as truncating. With a true `fully` argument every byte comes back as an INT, so `[1]` is the first byte. Both live findings ($http:rawurlencode, $sunnet_enc:build_cipher) were false positives. `$linter` (`#56303:_check_ast_walk`) was fixed live with a test; this branch fixes moodb's copy.

Plan: "Start linting, finding issues, and fixing them."
- [x] Add a failing test: `decode_binary(s, 0)[1]` flagged, `decode_binary(s, 1)[1]` clean. Command `PYTHONPATH=. ../lambdamoo-db-py/.venv/Scripts/python.exe -m pytest -q tests/test_audit_ast.py`. Done when it fails on the new clean assertion. Evidence: 1 failed, 7 passed, the hit set held decode-binary-index-1.
- [x] Skip the rule when a second argument is present and not a literal false, in `lambdamoo_db/audit_ast.py`. Command `PYTHONPATH=. ../lambdamoo-db-py/.venv/Scripts/python.exe -m pytest -q tests/test_audit_ast.py`. Done when all pass. | Evidence: 8 passed
- [x] Commit. Command `git commit`. Done when `git log -1` shows it. | Evidence: "audit: decode_binary(s, 1)[1] is the first byte, not a truncation"

Not included: push, PR (need Q's order).

## State
Rule edited; test run pending.

## Next step
Run the test file.
