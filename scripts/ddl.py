"""Read MySQL and PostgreSQL definition files, and which code reads or writes their tables.

With a knowledge base (stores databases, schemas, tables, columns, foreign keys, and the tables
each function reads or writes; what is not certain is stored as a gap):
  uv run --extra map --extra ddl scripts/ddl.py --kb <dir> [--source <name> ...] [--dry-run] [--full]
  uv run scripts/ddl.py --kb <dir> --touched-by <function> [--json]
Definitions are SQL files and Laravel migrations (PHP files in a `migrations` folder).
A source holds definitions when its settings say so; everything in them is optional:
  add_source.py --settings '{"ddl": {"group": "main", "schema": "shop", "paths": ["db/migration"], "dialect": "postgres"}}'
Without a dialect (`mysql` or `postgres`) the words that only one of them knows decide, in the file or in the
other files of the source; a file that could be either is a gap. PostgreSQL names without a schema are in `public`.
The code of a source is tied to its database by a `binding` row with the base `db:default`, or
`db:<connection>`; an open gap asks for it (scripts/record.py node --gap <id>). A table is never
linked by its name alone. A class that names no table gets the default name of Spring Boot or
Laravel, unless the source sets another rule. What did not change since the last run is not read again.
`--touched-by` follows requests, routes and calls from a function (a name or a node id) to the
tables, and prints the file and line behind every step.

Without one (a preview; writes nothing):
  uv run --extra ddl scripts/ddl.py --source <name>=<dir>[,group=<g>][,schema=<s>][,dialect=<d>] [--json]

The preview shows the databases, schemas, tables, columns and foreign keys found in SQL definition
files, and lists every statement that could not be read. Reads files only: it opens no
database connection.

  group   database server the files belong to; sources with the same group share tables
          (default: the source name)
  schema  schema of the statements that name none and follow no USE

Exit codes: 0 = done (gaps included), 1 = a parser is missing or has another version, a source
was not read, or the function is not in the KB, 2 = bad arguments.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from collections import Counter
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._python import stop_if_too_old  # noqa: E402

stop_if_too_old("ddl", packages=True)  # before an import that such a Python cannot do

from kagkit.adapters.cache.passing_folder import passing_folder  # noqa: E402
from kagkit.adapters.ddl.files import load_sql_files  # noqa: E402
from kagkit.application.db_schema_uc import DbSchema, DdlSource, read_db_schema  # noqa: E402
from kagkit.application.db_kb_uc import code_sources, ddl_setting, draw_tables  # noqa: E402
from kagkit.application.table_paths_uc import TouchReport, touched_by  # noqa: E402
from kagkit.application.view_uc import open_view  # noqa: E402
from kagkit.domain.addresses import address_note  # noqa: E402
from kagkit.domain.code_facts import SymbolFact  # noqa: E402
from kagkit.domain.db_schema import MYSQL, POSTGRES, Gap, database_id, schema_id  # noqa: E402
from kagkit.domain.model import Source  # noqa: E402
from kagkit.domain.shell_words import in_powershell, quoted  # noqa: E402
from kagkit.domain.told import one_line, told  # noqa: E402
from scripts._wiring import (  # noqa: E402
    KBContext,
    add_kb_option,
    closes_snapshots,
    load_kb_context,
    make_definition_reader,
    make_evidence_adapters,
    make_history,
    make_vcs_by_kind,
    make_view,
    report_refused,
)

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


def as_data(found: DbSchema) -> dict[str, object]:
    catalog = found.catalog
    schemas = catalog.all_schemas()
    return {
        "reader": found.reader,
        "databases": [{"id": database_id(g), "group": g} for g in sorted({g for g, _ in schemas})],
        "schemas": [
            {"id": schema_id(g, s), "group": g, "name": s, "place": asdict(schemas[g, s])}
            for g, s in sorted(schemas)
        ],
        "tables": [
            {"id": t.id, **asdict(t), "columns": [{"id": t.column_id(c.name), **asdict(c)} for c in t.columns]}
            for _, t in sorted(catalog.tables.items())
        ],
        "references": [asdict(r) for r in found.references],
        "gaps": [asdict(g) for g in found.gaps],
        "coverage": {
            "files": found.files_read,
            "undo_files": found.undo_files,
            "create_tables_in_text": found.create_tables_in_text,
            "create_tables_read": found.create_tables_read,
            "skipped_statements": catalog.skipped,
        },
    }


def _gap_line(gap: Gap) -> str:
    place = f"{gap.place.source}:{gap.place.file}:{gap.place.line}"
    return f"  [{gap.reason}] {place}" + "".join(f" {p}" for p in (gap.kind, gap.detail) if p)


def as_text(found: DbSchema) -> str:
    tables = found.catalog.tables
    lines = [f"tables ({len(tables)})"]
    for _, table in sorted(tables.items()):
        mark = " INCOMPLETE" if table.incomplete else ""
        place = f"{table.place.source}:{table.place.file}:{table.place.line}"
        lines.append(f"  {table.id} columns={len(table.columns)} keys={len(table.keys)} {place}{mark}")
    lines.append(f"references ({len(found.references)})")
    lines += [f"  {r.src} -> {r.dst}" for r in found.references]
    lines.append(f"gaps ({len(found.gaps)})")
    lines += [_gap_line(g) for g in found.gaps]
    skipped = ", ".join(f"{k} {v}" for k, v in sorted(Counter(found.catalog.skipped).items())) or "none"
    lines += [
        "coverage",
        f"  files {found.files_read}, undo files left out {len(found.undo_files)}",
        f"  table definitions read {found.create_tables_read}, CREATE TABLE in the text {found.create_tables_in_text}",
        f"  statements that define no table: {skipped}",
    ]
    return "\n".join(told(one_line(line)) for line in lines)


def _make_readers():
    """The parsers are imported only when there is something to read."""
    from kagkit.adapters.ddl.by_file import DefinitionReader
    from kagkit.adapters.table_access.java import JavaTableReader
    from kagkit.adapters.table_access.mongoose import MongooseReader
    from kagkit.adapters.table_access.php import PhpTableReader
    from kagkit.adapters.table_access.python import PythonTableReader
    from kagkit.adapters.table_access.typescript import TypeScriptTableReader

    readers = (JavaTableReader(), PhpTableReader(), PythonTableReader(), TypeScriptTableReader(), MongooseReader())
    return DefinitionReader(), readers


def _names_tables(files: Mapping[str, str]) -> bool:
    from kagkit.adapters.table_access.java_names import names_tables
    from kagkit.adapters.table_access.mongoose_names import loads_mongoose

    return names_tables(files) or loads_mongoose(files)


def _definitions(src: Source, commit: str, path: str) -> Sequence[SymbolFact]:
    return make_definition_reader().definitions(src, commit, path)


def tell_renamed(renamed: Mapping[str, str], unclear: Sequence[str], again: Mapping[str, str], kb_dir: str) -> None:
    """What became of the rows of functions with another name. Also said by map.py."""
    for old, new in sorted(renamed.items()):
        print(one_line(f"  renamed {old} -> {new}"))
    for said in unclear:
        print(one_line(f"  {said}"))
    for old, new in sorted(again.items()):
        was, now = (i.partition("::")[2] for i in (old, new))
        print(one_line(f"  `{was}` is called `{now}` now; its confirmation has to be given again: uv run scripts/review.py next"
                       f" --row-key {quoted(f'node:{new}')} --kb {quoted(kb_dir)}"))


def draw_tables_into_kb(
    ctx: KBContext, only: list[str], dry_run: bool, full: bool, leave: Mapping[str, str] | None = None,
    failed: list[tuple[str, str]] | None = None,
) -> int:
    """Store tables and their use, and say which definitions are not set up. Also run by map.py.

    `leave`: sources not to open, with the reason. `failed` receives (source or "", why) of what went wrong.
    """
    failed = [] if failed is None else failed
    from kagkit.adapters.route_map.commit_tree import CommitSourceTree
    from kagkit.adapters.route_map.syntax import MissingParsers

    vcs = make_vcs_by_kind()["code"]
    try:
        run = draw_tables(
            ctx.fs, ctx.codec, ctx.pack, ctx.check_rows, vcs, make_evidence_adapters(ctx.kb_dir)["code"],
            lambda pinned: CommitSourceTree(vcs, pinned), _make_readers,
            names_tables=_names_tables, defined_in=_definitions,
            kb_dir=str(ctx.kb_dir), dump_dir=str(ctx.dump_dir), only=only, full=full, dry_run=dry_run, leave=leave, follow=[one for one in ctx.cfg.follow if not one.startswith("field.")],
            tell=lambda line: print(one_line(f"NOTE tables {line}"), file=sys.stderr),
        )
    except (ImportError, MissingParsers) as error:
        with ctx.codec.look(str(ctx.dump_dir)) as unit:
            registered = code_sources(unit.everything(), ctx.pack, ctx.fs, str(ctx.kb_dir))
        if not any(ddl_setting(source) for source in registered.values()):  # nobody asked for tables
            print("NOTE tables that classes name in the code are not shown without the parsers: uv run --extra map --extra ddl ...")
            return 0
        print(one_line(f"FAIL tables {error}. Run with: uv run --extra map --extra ddl ..."), file=sys.stderr)
        failed.append(("", f"tables: {error}"))
        return 1
    _hint_unset(ctx, leave or {})
    if not run.configured:
        return 0
    failed += [(name, f"tables: {why}") for name, why in run.failed.items()]
    failed += [("", f"tables: {error}") for error in run.written.errors]
    failed += [(r.source, r.format()) for r in run.written.refused]
    for name, why in run.failed.items():
        print(one_line(f"FAIL tables {name}: {why}; its stored rows were left as they are"), file=sys.stderr)
    for name, sites in run.low.items():
        print(one_line(f"WARN tables {name}: text search finds {sites} places that may use a table, none was read"), file=sys.stderr)
    for problem in run.written.errors:
        print(one_line(f"FAIL tables {problem}"), file=sys.stderr)
    if not run.written.ok:
        return 1
    print(
        f"{'FAIL' if run.failed else 'ok'} tables{' (dry run, nothing written)' if dry_run else ''}"
        f"{' (unchanged, nothing was read)' if run.unchanged else ''} "
        + " ".join(f"{k.replace(' ', '_')}={v}" for k, v in run.written.counts.items())
        + f" deleted={len(run.written.deleted)} lowered={len(run.written.lowered)} contradicted={len(run.written.contradicted)}"
        + (f" refuted={len(run.written.refuted)}" if run.written.refuted else "")
    )
    tell_renamed(run.written.renamed, run.written.unclear, run.written.again, str(ctx.kb_dir))
    for label, items in (("lowered", run.written.lowered), ("contradicted", run.written.contradicted), ("refuted, not stored:", run.written.refuted)):
        for item in items:
            print(one_line(f"  {label} {item}"))
    return max(report_refused(run.written.refused), 1 if run.failed else 0)


def _hint_unset(ctx: KBContext, leave: Mapping[str, str]) -> None:
    """Name the sources that hold CREATE TABLE and are not set up as definitions; with no such source and no definitions, say that."""
    vcs = make_vcs_by_kind()["code"]
    with ctx.codec.look(str(ctx.dump_dir)) as unit:
        sources = code_sources(unit.everything(), ctx.pack, ctx.fs, str(ctx.kb_dir))
    try:
        unset = {name: src for name, src in sources.items() if ddl_setting(src) is None}
    except ValueError:
        return  # the run itself reports a setting that cannot be read
    named = False
    for name, src in sorted(unset.items()):
        if name in leave:
            continue
        try:
            sha = vcs.head(src)
            files = [f for f in vcs.list_files(src, sha) if f.lower().endswith(".sql")]
            count = sum(b"create table" in text.lower() for text in vcs.read_files(src, sha, files).values())
        except (RuntimeError, OSError):
            continue  # the run itself reports a source that cannot be read
        if count:
            named = True
            print(one_line(f"note: {count} .sql files of {name} hold CREATE TABLE, but its settings have no \"ddl\"; they were not read"))
    if not named and len(unset) == len(sources):
        print("tables not read: no definitions registered (docs/guide/connect-repositories.md)")


def _as_path_text(found: TouchReport) -> str:
    def said(text: object) -> str:
        return told(one_line(text))

    lines = []
    for touch in found.touches:
        lines.append(said(f"{touch.rel} {touch.table}"))
        for step in touch.steps:
            mark = "" if step.current else "  CHANGED since it was read: not verified"
            note = address_note({"rests_on": step.rests_on})
            lines.append(f"  {said(f'{step.src} -{step.rel}-> {step.dst}')}  [{step.confidence}]{note} {said(step.at)}{mark}")
            if step.note:
                lines.append(f"    {said(step.note)}")
            if step.named_at:
                rule = f" (the framework's default name for {said(step.default_name_of)})" if step.default_name_of else ""
                lines.append(f"    table named at {said(step.named_at)}{rule}")
    if not found.touches:
        lines.append("no table was found")
    if found.gaps:
        lines.append(f"open gaps on the way ({len(found.gaps)}): more tables may be involved")
        lines += [f"  [{g.reason}] {said(f'{g.what} at {g.at}')}\n    --gap {quoted(g.id)}{in_powershell(g.id)}" for g in found.gaps]
    return "\n".join(lines)


def kb_main(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    if any("=" in name for name in args.source):
        parser.error("with --kb, --source takes the name of a registered source")
    if args.json and not args.touched_by:
        parser.error("with --kb, --json goes with --touched-by")
    if args.touched_by and (args.source or args.dry_run or args.full):
        parser.error("--touched-by only reads; it takes no --source, --dry-run or --full")
    try:
        ctx = load_kb_context(args.kb)
        if not args.touched_by:
            return draw_tables_into_kb(ctx, args.source, args.dry_run, args.full)
    except (OSError, ValueError, KeyError) as error:
        print(f"FAIL ddl {error}", file=sys.stderr)
        return 1
    kb_dir, dump_dir, adapters = str(ctx.kb_dir), str(ctx.dump_dir), make_evidence_adapters(ctx.kb_dir)
    with passing_folder("kag-view-") as view_dir:
        stores, view_cache, notes = make_view(ctx.cfg, ctx.kb_dir, view_dir)
        view, errors = open_view(
            ctx.fs, ctx.codec, ctx.clock, ctx.pack, make_vcs_by_kind(ctx.kb_dir), adapters, kb_dir=kb_dir, dump_dir=dump_dir, stores=stores, notes=notes,
            cache=view_cache, latest_sources=ctx.snapshotted, history=make_history(), peers=ctx.peers)
        if view is None:
            for problem in errors:
                print(one_line(f"FAIL ddl {problem}"), file=sys.stderr)
            return 1
        with ctx.codec.look(dump_dir, "source") as unit:
            sources = unit.find("source")
        found = touched_by(view, args.touched_by, sources, ctx.fs, adapters["code"], kb_dir)
    if found.error:
        print(f"FAIL ddl {found.error}", file=sys.stderr)
        return 1
    print(json.dumps(asdict(found), ensure_ascii=False, indent=2) if args.json else _as_path_text(found))
    return 0


@closes_snapshots("ddl")
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Tables in SQL definition files, and the code that uses them.")
    add_kb_option(parser, preview=True, what="KB folder, or a name on your list; without it the tables are only printed")
    parser.add_argument("--source", action="append", default=[], metavar="NAME[=DIR[,group=G][,schema=S][,dialect=D]]")
    parser.add_argument("--dry-run", action="store_true", help="with --kb: show the counts, write nothing")
    parser.add_argument("--full", action="store_true", help="with --kb: read again what did not change")
    parser.add_argument("--touched-by", metavar="FUNCTION", help="with --kb: the tables a function reaches, step by step")
    parser.add_argument("--json", action="store_true", help="print JSON")
    args = parser.parse_args(argv)
    if args.kb:
        return kb_main(parser, args)
    if args.dry_run or args.full or args.touched_by:
        parser.error("--dry-run, --full and --touched-by need --kb")
    if not args.source:
        parser.error("--source is required without --kb")

    wanted: list[tuple[str, str, dict[str, str]]] = []
    for item in args.source:
        head, *settings = item.split(",")
        name, _, folder = head.partition("=")
        pairs = dict(s.partition("=")[::2] for s in settings)
        if not name or not folder or not os.path.isdir(folder):
            parser.error(f"--source needs NAME=DIR with an existing directory: {item}")
        if set(pairs) - {"group", "schema", "dialect"} or not all(pairs.values()):
            parser.error(f"--source takes only group=<name>, schema=<name> and dialect=<name>: {item}")
        if pairs.get("dialect", MYSQL) not in (MYSQL, POSTGRES):
            parser.error(f"dialect is {MYSQL} or {POSTGRES}: {item}")
        if any(name == n for n, _, _ in wanted):
            parser.error(f"duplicate source name: {name}")
        wanted.append((name, folder, pairs))
    try:
        from kagkit.adapters.ddl.sql_files import SqlDdlReader

        reader = SqlDdlReader()
    except (ImportError, RuntimeError) as error:
        print(f"error: {error}. Run: uv run --extra ddl scripts/ddl.py ...", file=sys.stderr)
        return 1
    sources, unread = [], []
    for name, folder, pairs in wanted:
        files, gaps = load_sql_files(name, folder)
        unread += gaps
        sources.append(DdlSource(name, files, pairs.get("group", ""), pairs.get("schema", ""), pairs.get("dialect", "")))
    found = read_db_schema(sources, reader)
    found.gaps = unread + found.gaps
    print(json.dumps(as_data(found), ensure_ascii=False, indent=2) if args.json else as_text(found))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
