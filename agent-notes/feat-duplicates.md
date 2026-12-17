# Duplicate runs of code in the database

## Goal

Q, 2026-12-17: "Let's build infrastructure to find duplicate runs of code in the database? I'd imagine alpha stripping and hashing / sliding windows / ...? search? also we have C:\Users\Q\code\ast-equiv and $ast_utils" and "we have lambdamoo_db_py and the moo-side $linter and $ast_utils etc".

Not included: merging the duplicates found, push, PR.

## State

`moodb duplicates` works and is committed on `feat/duplicates`. Tests pass (`tests/test_duplicates.py`). Nothing is built in the MOO.

Dump 2026-12-17T0609, 40,225 verbs, 947,234 lines, all parse. Runs of size 40 or more:

- Equal apart from variable names: 3,236 with tests, 1,104 without verbs named test_, prop_, property_, _property_, sm_, fixture_ or bench_.
- `--any-literals` without those verbs: 1,497.

Largest finds outside tests: `$cloth` and `$string` share `dry_to` (125 lines), `soak_from`, `moisture_state`, `partition_moisture` and `prepare_moisture_partition`; `@map` on #410, #2259, #2269; `s*ubst` on #48, #50, #2032; `$evidence_container` seal, breakseal and transfer; `$mud_container`, `$mud_food` and `$mud_drink`; and 13 `step_*` verbs on nine objects that repeat one nine-line "did the plan change" check, differing only in the plan's key.

Checked: every reported run and every pair of equal runs against a plain comparison of all pairs, on 150 random sets of programs; the command on the dump above, about 50 seconds a scan.

To run it before it is merged, in this worktree, with the main checkout's environment: `PYTHONPATH=. ../lambdamoo-db-py/.venv/Scripts/python.exe -c "from lambdamoo_db.cli import moodb; moodb()" --db DUMP duplicates`.

## Decisions and why

- **Own matcher over `moo_ast`, not ast-equiv.** ast-equiv canonicalizes Python `ast` and uses SymPy; none of it reads MOO.
- **Hash statements and grow runs** (Baxter 1998, in the hub's `papers/`), each start keeping its own running hash and dropped once nothing matches it. No fixed window size, so a run is found at its full length.
- **One renaming for the whole run** (Baker's parameterized match). Both copies can then really call one verb. MOSS replaces every name by one constant, which also matches runs that use their variables differently.
- **No winnowing** (Schleimer 2003): it shrinks an index too big to keep, and all statements fit in memory here.
- **Size in syntax nodes**, since one statement can be one line or a hundred.
- **`IMPLICIT_LOCAL_VARS`** from `audit_ast` says which variables the server sets; those keep their names.
- **Read through `objects_with_programs`**, shared with `grep`: 180 s fell to 40 s, because properties are not read.
- `parse_moo` now gives each statement's last line.

## Surprises

- A table written out line by line repeated at every length and filled the top 30 places. A run that overlaps its own copy is now reported only at its shortest length.
- `moodb audit` has its own "duplicates" check: exact text of whole added verbs. It is unchanged.
- `object_heads` gives objects without verb code; `objects_with_programs` is the one to search code with.
- The worktree has no `uv.lock` (untracked in the main checkout), so `uv run --frozen` fails here.

## Next step

Merged to main and pushed on Q's word ("merge it to our main and push it", 2026-12-17). Main's tests had failed since 2026-12-11 in `test_split.py`: its digest sorted Windows paths without case. Fixed here by sorting on name parts.

Grouped by the objects that share code, the findings that look most worth fixing: `$cloth` with `$string`; `$mud_container`, `$mud_food`, `$mud_drink`, `$mud_light`, `$mud_wearable` and #129950, whose shared parent #129128 could hold `description` and `room_description`; `$github_fo` (25 verbs); `*_browser_candidate` on `$notifications` and `$away`, which no other code names. 36 verbs copy the verb they override.

Open: a live check (`$linter` telling whoever saves a verb that the same run already exists elsewhere). That needs a stored index of statement hashes in the MOO, kept current on every save. Not designed, not ordered.
