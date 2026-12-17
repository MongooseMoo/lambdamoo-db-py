# Duplicate runs of code in the database

## Goal

Q, 2026-12-17: "Let's build infrastructure to find duplicate runs of code in the database? I'd imagine alpha stripping and hashing / sliding windows / ...? search? also we have C:\Users\Q\code\ast-equiv and $ast_utils" and "we have lambdamoo_db_py and the moo-side $linter and $ast_utils etc".

Not included: merging the duplicates found, push, PR.

## State

Reading done, nothing built. Measuring parse cost and duplicate counts on dump 2026-12-17T0609.

## What exists (read 2026-12-17)

- `lambdamoo_db/moo_ast.py`: `parse_moo` gives ToastStunt's `parse_ast` schema plus line numbers kept beside the tree.
- `lambdamoo_db/audit.py` "duplicates": exact text of whole added production verb bodies only.
- ast-equiv: Python `ast` and SymPy only.
- `$ast_utils` #12929: `walk`, `variables`, `locations`, `line_for`, `rewrite`. No duplicate finding. `$linter` #56303: none either.

## Next step

Measure, then settle the design.
