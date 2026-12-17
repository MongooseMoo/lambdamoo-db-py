"""CLI registration for ``moodb duplicates``."""

from __future__ import annotations

import json
from fnmatch import fnmatchcase

import click

from .duplicates import DuplicateRun, find_duplicates
from .inspection import LookupFailed, find_verb, label, resolve_object


def _targets(db, refs: tuple[str, ...]) -> set[tuple[int, int | None]]:
    """The verbs REF and REF:VERB arguments name; a slot of None is every verb of the object."""
    found: set[tuple[int, int | None]] = set()
    for spec in refs:
        ref, separator, wanted = spec.partition(":")
        try:
            obj = resolve_object(db, ref)
            if separator:
                hit = find_verb(db, obj, wanted)
                found.add((hit.obj.id, hit.index))
            else:
                found.add((obj.id, None))
        except LookupFailed as e:
            raise click.ClickException(str(e)) from e
    return found


def register_duplicates(moodb: click.Group, get_db) -> None:
    @moodb.command("duplicates")
    @click.argument("refs", nargs=-1, metavar="[REF|REF:VERB]...")
    @click.option("--min-size", type=click.IntRange(min=1), default=40, show_default=True, metavar="N",
                  help="Smallest run to report, in syntax nodes (about 10 to a line of code).")
    @click.option("--any-literals", is_flag=True,
                  help="Also match runs whose strings, numbers or object numbers differ, and list the differences.")
    @click.option("--skip", "skipped", multiple=True, metavar="GLOB",
                  help="Leave out verbs whose first name matches, such as 'test_*' (repeatable).")
    @click.option("--source", is_flag=True, help="Print the code of each run's first copy.")
    @click.option("--limit", type=click.IntRange(min=0), default=20, show_default=True,
                  help="Show at most N runs; 0 for the counts only.")
    @click.option("--format", "fmt", type=click.Choice(["text", "json"]), default="text", show_default=True)
    @click.pass_context
    def duplicates(ctx: click.Context, refs: tuple[str, ...], min_size: int, any_literals: bool,
                   skipped: tuple[str, ...], source: bool, limit: int, fmt: str) -> None:
        """Find runs of statements that occur more than once in the verb code.

        Runs match when they differ only in the names of their variables,
        comments, layout or case. The runs repeating the most code come first.
        With REF or REF:VERB, only runs with a copy there are shown; their
        other copies may be anywhere.
        """
        db, names = get_db(ctx)
        targets = _targets(db, refs)
        globs = tuple(g.lower() for g in skipped)

        def include(obj, verb) -> bool:
            first = (verb.name.split() or [""])[0].lower()
            return not any(fnmatchcase(first, g) for g in globs)

        report = find_duplicates(db, min_nodes=min_size, any_literals=any_literals, include=include)
        runs = [r for r in report.runs
                if not targets or any((o.object, None) in targets or (o.object, o.verb) in targets for o in r.occurrences)]

        def verb_of(occurrence):
            return db.objects[occurrence.object].verbs[occurrence.verb]

        def code_of(run: DuplicateRun) -> list[str]:
            first = run.occurrences[0]
            return verb_of(first).code[first.first_line - 1:first.last_line]

        def differences(run: DuplicateRun) -> list[list[str]]:
            """The values at each place where the copies differ; places that differ alike are given once."""
            places = dict.fromkeys(tuple(o.literals[i] for o in run.occurrences) for i in run.varying_literals)
            return [list(dict.fromkeys(values)) for values in places]

        if fmt == "json":
            click.echo(json.dumps({
                "verbs": report.verbs, "runs_found": len(runs), "runs": [{
                    "copies": len(r.occurrences), "statements": r.statements, "lines": r.lines, "size": r.nodes,
                    "differing_literals": differences(r),
                    "occurrences": [{"object": o.object, "index": o.verb, "names": verb_of(o).name,
                                     "first_line": o.first_line, "last_line": o.last_line} for o in r.occurrences],
                    **({"source": code_of(r)} if source else {}),
                } for r in runs[:limit]]}))
            return

        for r in runs[:limit]:
            click.echo(f"{len(r.occurrences)} copies of {r.lines} lines ({r.statements} statements, size {r.nodes}):")
            for o in r.occurrences:
                first = (verb_of(o).name.split() or [""])[0]
                click.echo(f"  {label(db, o.object, names)}:[{o.verb}] {first}:{o.first_line}-{o.last_line}")
            for values in differences(r):
                click.echo(f"  differs: {' | '.join(values)}")
            if source:
                for line in code_of(r):
                    click.echo(f"    {line}")
        click.echo(f"{len(runs)} repeated runs of size {min_size} or more in {report.verbs} verbs"
                   + (f"; showing {limit}" if limit < len(runs) else ""))
