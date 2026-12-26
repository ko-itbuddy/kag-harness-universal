"""CLI: uv run scripts/record.py TABLE --json '{...}' [--evidence PLACE ...] [--gap ID] [--kb DIR]
     uv run scripts/record.py none --gap ID --evidence PLACE [--kb DIR]   (the call means none of the listed candidates)
     uv run scripts/record.py show --row ROW_KEY [--kb DIR]   (a stored row as one line, to change and give back as --json)
     uv run scripts/record.py many --file FILE [--kb DIR]   (many rows at once: all are written, or none)

FILE has one JSON object on each line: {"table": "node", "row": {...}, "evidence": ["PLACE", ...]}; where a single call
takes them also "gap", "instead_of" (a list of numbers), "keywords" and "new_keyword". A line sees the lines before it,
so an item comes before the relation that names it. A source is registered on its own, before the rows that cite it.

PLACE is <source>:<path>:<line> or <source>:<path>:<first>-<last> in code, and
<source>:<document>:<heading> in documents (#2 behind it: its second paragraph).
A ticket, page or screen is cited whole: <source>:<number or name>, as in tickets:SHOP-7.
The place exactly as an answer prints it is taken for every kind of source. Commit and hash are worked out from the pushed state.

A decision has a state in its attrs_json. Name a role, not a person:
  open:  {"state": "open", "question": "...", "owner": "<role that decides>", "default": "<what is used until then, or none>"}
  valid: {"state": "valid", "decided_on": "YYYY-MM-DD", "decided_by": "<role>"} with --evidence that quotes it
A new decision replaces an old one by an edge with the relation `replaces`; the old row stays as it is."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from pathlib import Path
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._python import stop_if_too_old  # noqa: E402

stop_if_too_old("record", packages=True)  # before an import that such a Python cannot do

from kagkit.domain.redaction import mask_tree, mask_values  # noqa: E402
from kagkit.domain.relation_values import VALUES_OF_RELATIONS  # noqa: E402
from kagkit.domain.alignment import content_words  # noqa: E402
from kagkit.domain.decision import decision_types, named_by_mail, older_notes  # noqa: E402
from kagkit.domain.derived import compute_fingerprint  # noqa: E402
from kagkit.domain.fitting_relations import fitting  # noqa: E402
from kagkit.domain.keyword_choice import Limits  # noqa: E402
from kagkit.domain.faults import in_words  # noqa: E402
from kagkit.domain.model import JSON_COLUMNS, TABLE_SPECS, Change, DriftStatus, Rows, normalize_row, row_pk_tuple  # noqa: E402
from kagkit.domain.node_id import new_id  # noqa: E402
from kagkit.domain.removal import PURGED  # noqa: E402
from kagkit.domain.repository import REPOSITORY, repository_in  # noqa: E402
from kagkit.domain.row_hash import parse_row_key, row_key_for_row  # noqa: E402
from kagkit.domain.shell_words import in_powershell, quoted  # noqa: E402
from kagkit.domain.told import one_line  # noqa: E402
from kagkit.domain.writer_rules import attrs_of, fills_no_gap, model_definition  # noqa: E402
from scripts._copies import tell_cleared  # noqa: E402
from scripts._wiring import add_kb_option, closes_snapshots, load_kb_context, make_code_analyzers, make_evidence_adapters, make_vcs_by_kind, named_row, packs_that_know, tell_personal  # noqa: E402

if TYPE_CHECKING:
    from kagkit.application.gateway import Batch
    from kagkit.ports.rows import Look
    from scripts._wiring import KBContext


CITES_BY_ITSELF = ("chunk", "evidence")  # tables whose row is a cited place: it is compared with the original


class _Refused(Exception):
    """Why a row is not written: what to print, a line for each, and the exit code of a single call."""

    def __init__(self, *said: str, code: int = 1) -> None:
        super().__init__(*said)
        self.code = code


def _cited_in(ctx: KBContext, rows: Rows, values: list[str]) -> list[dict]:
    """The evidence rows of --evidence; ValueError when one cannot be cited or is not what the source says now."""
    from kagkit.application.cite_uc import evidence_at

    if not values:
        return []
    found = evidence_at(values, rows, ctx.pack, ctx.fs, str(ctx.kb_dir), make_evidence_adapters(ctx.kb_dir))
    for ev in found:
        normalize_row("evidence", {"row_key": "node:_check", "seq": int(ev.get("seq", 1)), **{
            k: ev[k] for k in ("kind", "source", "locator_json", "anchor_json")}})
    return found


def _cited(ctx: KBContext, values: list[str]) -> list[dict]:
    """The same from what is stored. A source whose pieces are older than a place asked for is read again, once."""
    from kagkit.application.cite_uc import NotInDocument

    read: set[str] = set()
    while values:
        try:
            with ctx.codec.look(str(ctx.dump_dir)) as seen:
                return _cited_in(ctx, seen.everything(), values)
        except NotInDocument as exc:
            if exc.source in read:
                raise
            read.add(exc.source)
            _read_again(ctx, exc.source)
    return []


def _read_again(ctx: KBContext, source: str) -> None:
    """What `update` does for this source, told in notes. ValueError: it cannot be read now."""
    from kagkit.application.cite_uc import read_again

    done = read_again(
        source, ctx.fs, ctx.codec, ctx.clock, ctx.pack, make_vcs_by_kind(ctx.kb_dir), make_evidence_adapters(ctx.kb_dir),
        kb_dir=str(ctx.kb_dir), dump_dir=str(ctx.dump_dir),
    )
    print(f"note record source {source!r} was read again, because a place asked for is not in the pieces read last")
    for entry in done.refused:
        print(f"note record {one_line(entry.format())}")
    tell_personal(done.personal)
    tell_cleared(ctx, "record", done.gone, done.held)


def _masked_fields(row: dict) -> list[str]:
    """Names of the fields that an output would mask, never their values."""
    found = []
    for name, value in mask_tree(row).items():
        if value == row[name]:
            continue
        attrs = json.loads(row[name]) if name in JSON_COLUMNS else None
        inner = [f"{name}.{k}" for k, v in mask_tree(attrs).items() if v != attrs[k]] if isinstance(attrs, dict) else []
        found += [mask_values(n) for n in inner] or [name]
    return found


def _replaced(ctx: KBContext, rows: Rows, table: str, row: dict[str, Any], numbers: list[int]) -> tuple[list[Change], str]:
    """The deletions that --instead-of asks for; a piece that may stand refuses all of them."""
    from kagkit.application.changed_evidence_uc import NO_LONGER_STANDS, compare

    key = row_key_for_row(table, normalize_row(table, row))
    stored = {int(e["seq"]): e for e in rows.find("evidence", row_key=key)}
    adapters = make_evidence_adapters(ctx.kb_dir)
    gone = []
    for seq in dict.fromkeys(numbers):
        if seq not in stored:
            has = ", ".join(str(n) for n in sorted(stored)) or "none"
            return [], f"--instead-of: {key} has no evidence with number {seq}; it has: {has}"
        found = compare(ctx.fs, rows, ctx.pack, adapters, stored[seq], kb_dir=str(ctx.kb_dir)).drift
        if found.status == DriftStatus.UNCHECKED:
            return [], f"--instead-of: piece {seq} cannot be compared with its source, so it stays ({found.detail})"
        if found.status not in NO_LONGER_STANDS:
            return [], f"--instead-of: piece {seq} still says what was cited, so it stays ({found.status.value})"
        gone.append(Change("delete", "evidence", stored[seq]))
    return gone, ""


def _show(key: str, kb: str) -> int:
    try:
        ctx = load_kb_context(kb, sources="skip")
        if (found := named_row(ctx, key, key=True)) is None:
            return 0
        key = found
        table, pk = parse_row_key(key)
        with ctx.codec.look(str(ctx.dump_dir), table) as seen:
            row = seen.get(table, pk)
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL record show {exc}", file=sys.stderr)
        return 1
    if row is None:
        print(f"FAIL record show row not found: {key}", file=sys.stderr)
        return 1
    if "confidence" in row:
        row = {**row, "confidence": "heuristic"}  # a row is written unconfirmed, and confirmed by a review
    if hidden := _masked_fields(row):
        # Given back, the mask would be stored in place of the value.
        print(f"FAIL record show nothing printed: {', '.join(hidden)} of this row would be masked, so what is printed could not be"
              " given back; write the whole row by hand with record.py --json, without that value", file=sys.stderr)
        return 1
    print(json.dumps(row, ensure_ascii=False))
    return 0


def _joining(ctx: KBContext, ends: list[tuple[str, str]]) -> list[str]:
    """The relations that fit these two, each a type and what to write in the row."""
    return fitting(ctx.pack, *ends, values=ctx.cfg.codec in VALUES_OF_RELATIONS) or [f"no relation joins {' and '.join(kind for kind, _ in ends)} in the packs of this KB"]


def _between(ctx: KBContext, ends: list[str]) -> list[str]:
    """The same for two items or types as they are asked for. Items are looked up by key. ValueError: one is neither."""
    ids = [end for end in ends if end not in ctx.pack.node_types]
    if ids and ctx.store.fingerprint() != compute_fingerprint(ctx.pack.raw_fingerprint, ctx.codec.fingerprint(str(ctx.dump_dir))):
        raise ValueError("the items are looked up in the built KB, which is older than what is recorded; "
                         f"run: uv run scripts/build.py --kb {quoted(str(ctx.kb_dir))}, or give the two types in place of the ids")
    kinds = {str(n["id"]): str(n["type"]) for n in ctx.store.neighbours(ids, depth=0)[0]}
    for end in ids:
        if end not in kinds:
            raise ValueError(f"{end!r} is no item of this KB and no type of its packs{packs_that_know('node_types', end)}")
    return _joining(ctx, [(kinds.get(end, end), end) for end in ends])


def _relations_for(ctx: KBContext, seen: Look | Batch, table: str, row: dict[str, Any]) -> str:
    """For a relation that is unknown or does not join these two: those that do."""
    if table != "edge":
        return ""
    ends = [str(row.get("src")), str(row.get("dst"))]
    # From the rows the write was refused with; the built KB may not hold them yet.
    kinds = {str(n["id"]): str(n["type"]) for n in seen.find("node", id=ends)}
    rel = ctx.pack.rels.get(str(row.get("rel")))
    if not all(end in kinds for end in ends) or (rel and rel.allows(kinds[ends[0]], kinds[ends[1]])):
        return ""
    return "\nBetween these two:\n" + "\n".join(f"  {line}" for line in _joining(ctx, [(kinds[end], end) for end in ends]))


def _pack_for(ctx: KBContext, table: str, row: dict[str, Any]) -> str:
    """For a type or a relation that no pack of the KB has."""
    part, column = {"node": ("node_types", "type"), "edge": ("rels", "rel")}.get(table, ("", ""))
    key = str(row.get(column) or "")
    return packs_that_know(part, key) if key and key not in getattr(ctx.pack, part) else ""


def _deleted_ends(seen: Look | Batch, table: str, row: dict[str, Any]) -> str:
    """For a row that names a node which is not there, because it was deleted."""
    named = {f"node:{row.get(c)}" for c in {"edge": ("src", "dst"), "node_concept": ("node_id",), "chunk_node": ("node_id",)}.get(table, ())}
    deletions = seen.deletions()
    return "".join(
        f"; {key} was deleted" + (" for good" if deletions.status(key) == PURGED else f"{in_powershell(key)}: uv run scripts/restore.py {quoted(key)} brings it back")
        for key in sorted(named & deletions.keys()))


def _with_hints(ctx: KBContext, seen: Look | Batch, error: str, table: str, row: dict[str, Any]) -> str:
    """Why the row was refused, and what helps."""
    return f"{mask_values(error)}{_deleted_ends(seen, table, row)}{_pack_for(ctx, table, row)}{_relations_for(ctx, seen, table, row)}"


def _none_fits(gap_id: str, kb: str, values: list[str], argv: list[str] | None) -> int:
    from kagkit.application.evidence_gate_uc import stale_items
    from kagkit.application.gap_uc import prepare_none
    from kagkit.application.gateway import record_none
    from kagkit.application.screen_gaps_uc import prepare_no_screen, screen_of

    try:
        ctx = load_kb_context(kb, sources="read")
        if (named := named_row(ctx, gap_id, ("record.py", argv))) is None:
            return 2
        gap_id = named
        evidence, adapters = _cited(ctx, values), make_evidence_adapters(ctx.kb_dir)
        with ctx.codec.look(str(ctx.dump_dir)) as seen:
            rows = seen.everything()
            if stale := stale_items(ctx.fs, rows, ctx.pack, adapters, evidence, kb_dir=str(ctx.kb_dir)):
                raise ValueError("; ".join(said for _, said in stale))
            among, found, problem = prepare_no_screen(rows, ctx.pack, gap_id, evidence) if screen_of(gap_id) else prepare_none(
                ctx.fs, rows, ctx.pack, make_vcs_by_kind()["code"], adapters["code"], str(ctx.kb_dir), gap_id, evidence)
        if not problem:
            done = record_none(ctx.codec, str(ctx.dump_dir), ctx.pack, ctx.check_rows, gap_id, among, found)
            problem = "" if done.ok else done.error
        said = f"ok record none of {len(among)} candidate(s) for {gap_id}"
    except Exception as exc:  # noqa: BLE001
        problem, said = str(exc) or type(exc).__name__, ""
    if problem:
        print(f"FAIL record {problem}", file=sys.stderr)
        return 1
    print(said)
    return 0


def _unwritable(table: str, row: Any) -> str:
    """Why this table and row are refused whatever the knowledge base holds, or ''."""
    if table == "review":
        return "a verdict is not written here: uv run scripts/review.py next --row-key <row key> prints the row and the command for the verdict"
    if table == "schema_migration":
        return "which steps of the pack were applied is written only by scripts/migrate.py"
    if table not in TABLE_SPECS:
        return f"unknown table: {table}"
    if not isinstance(row, dict):
        return "invalid JSON: --json must be a JSON object"
    try:
        normalize_row(table, row)
    except (ValueError, KeyError, TypeError) as exc:
        return f"invalid row for {table}: {exc}"
    return ""


# What a line of --file may hold beside its table and row, with the option of a single call that it stands for.
_LINE_PARTS = {"evidence": list, "gap": str, "instead_of": list, "keywords": str, "new_keyword": dict}


def _line(text: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Table, row and options of one line of --file. ValueError says what is wrong with it."""
    try:
        given = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"invalid JSON: {exc}") from None
    if not isinstance(given, dict):
        raise ValueError("a line must be a JSON object with table and row")
    if unknown := sorted(set(given) - {"table", "row", *_LINE_PARTS}):
        raise ValueError(f"unknown part: {mask_values(', '.join(unknown))}; there are table, row, {', '.join(_LINE_PARTS)}")
    for part, kind in _LINE_PARTS.items():
        if part in given and not isinstance(given[part], kind):
            raise ValueError(f"{part} must be {({list: 'a list', str: 'a text', dict: 'an object'})[kind]}")
    table, row = str(given.get("table") or ""), given.get("row")
    if (problem := _unwritable(table, row)) or not isinstance(row, dict):  # it names every row that is no object
        raise ValueError(problem)
    if table == "source":
        raise ValueError("a source is registered on its own (add_source.py, or one record), before the rows that cite it")
    places = [p if isinstance(p, str) else json.dumps(p) for p in given.get("evidence", ())]
    numbers = given.get("instead_of", [])
    if not all(type(n) is int for n in numbers):
        raise ValueError("instead_of must be a list of numbers")
    if numbers and (table not in ("node", "edge") or not places):
        raise ValueError("instead_of goes with evidence, for node and edge")
    new = given.get("new_keyword")
    if (given.get("keywords") or new is not None) and table != "node":
        raise ValueError("keywords and new_keyword go with node")
    return table, row, {"places": places, "options": {
        "gap": given.get("gap", ""), "instead_of": numbers, "keywords": given.get("keywords", ""), "new_keyword": "" if new is None else json.dumps(new)}}


Line = tuple[int, str, dict[str, Any], dict[str, Any]]  # its number, table, row and options


@dataclass
class _Round:
    """What came of the lines of a file in one unit of work."""

    refused: dict[int, str] = field(default_factory=dict)  # line -> why
    behind: dict[str, int] = field(default_factory=dict)  # source whose pieces are older than a place asked for -> the first such line
    notes: list[str] = field(default_factory=list)
    applied: int = 0


def _add(ctx: KBContext, batch: Batch, table: str, row: dict[str, Any], places: list[str], options: dict[str, Any]) -> tuple[int, list[str]]:
    """One line, taken into the batch: how many rows it changes, and what is to be said of it."""
    from kagkit.application.cite_uc import NotInDocument

    try:
        cited = _cited_in(ctx, batch.rows, places)
    except NotInDocument:
        raise
    except (ValueError, KeyError, TypeError) as exc:
        raise _Refused(f"invalid --evidence: {exc}") from exc
    ready = _ready(ctx, batch.rows, table, row, cited, **options)
    older = _older(ctx, batch.rows, table, row, ready)
    done = batch.add(ctx.pack, ctx.check_rows, table, row, ready.evidence, gap_id=ready.gap, found=ready.found, also=ready.also)
    if not done.ok:
        raise _Refused(_with_hints(ctx, batch, done.error, table, row))
    return done.applied, older + _notes(ctx, batch.rows, table, row, ready)


def _round(ctx: KBContext, lines: list[Line], write: bool) -> _Round:
    """All lines in one unit of work, which is kept when `write` and no line was refused. ValueError: nothing was written."""
    from kagkit.application.cite_uc import NotInDocument
    from kagkit.application.gateway import Batch

    done = _Round()
    with ctx.codec.change(str(ctx.dump_dir)) as unit:
        batch = Batch(ctx.codec, unit)
        for number, table, row, options in lines:
            told = io.StringIO()  # what an id that means several rows can stand for
            try:
                with contextlib.redirect_stderr(told):
                    applied, notes = _add(ctx, batch, table, row, **options)
            except NotInDocument as exc:
                done.behind.setdefault(exc.source, number)
                done.refused[number] = f"invalid --evidence: {exc}"
            except _Refused as exc:
                done.refused[number] = "\n".join(exc.args) or told.getvalue().strip()
            except Exception as exc:  # noqa: BLE001  the line is named, and nothing is written
                done.refused[number] = mask_values(str(exc))
            else:
                done.applied += applied
                done.notes += [f"note record line {number}: {note}" for note in notes]
        if write and not done.refused and (problems := batch.keep()):
            raise ValueError("; ".join(p.format() for p in problems))
    return done


def _read_for_line(ctx: KBContext, source: str, number: int) -> list[str]:
    """`_read_again` before the lines are tried another time. Its notes, with the number of the line that asked for it."""
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        _read_again(ctx, source)
    return [line.replace("note record ", f"note record line {number}: ", 1) for line in said.getvalue().splitlines()]


def _written(ctx: KBContext, lines: list[Line], write: bool) -> _Round:
    """The lines, tried again after each reading of a source that turned out to be older than a place they cite."""
    read: dict[str, list[str]] = {}
    failed: dict[int, str] = {}
    while True:
        done = _round(ctx, lines, write)
        if failed or not (behind := {source: number for source, number in done.behind.items() if source not in read}):
            done.refused |= failed
            done.notes = [note for notes in read.values() for note in notes] + done.notes
            return done
        for source, number in behind.items():
            read[source] = []
            try:
                read[source] = _read_for_line(ctx, source, number)
            except ValueError as exc:
                failed[number], write = f"invalid --evidence: {exc}", False


def _many(kb: str, path: str) -> int:
    """Every line of the file as one call would take it, all in one unit of work: written at its end if none was refused."""
    try:
        texts = [(n, text) for n, text in enumerate(Path(path).read_text(encoding="utf-8-sig").split("\n"), 1) if text.strip()]
    except (OSError, UnicodeError) as exc:
        print(f"FAIL record many: the file cannot be read ({type(exc).__name__})", file=sys.stderr)
        return 2
    if not texts:
        print("FAIL record many: the file has no rows", file=sys.stderr)
        return 2
    refused: dict[int, str] = {}
    lines: list[Line] = []
    for number, text in texts:
        try:
            lines.append((number, *_line(text)))
        except ValueError as exc:
            refused[number] = str(exc)
    done = _Round()
    if lines:
        try:
            reads = any(o["places"] or o["options"]["gap"] or table in CITES_BY_ITSELF for _, table, _, o in lines)
            ctx = load_kb_context(kb, sources="read" if reads else "skip")
        except Exception as exc:  # noqa: BLE001
            print(f"FAIL record {exc}", file=sys.stderr)
            return 1
        try:
            done = _written(ctx, lines, write=not refused)
        except (ValueError, OSError, RuntimeError) as exc:
            print(f"FAIL record many: nothing was written; {mask_values(str(exc))}", file=sys.stderr)
            return 1
    if refused := refused | done.refused:
        for number, why in sorted(refused.items()):
            print(f"FAIL record line {number}: {why}", file=sys.stderr)
        print(f"FAIL record many: nothing was written; {len(refused)} of {len(texts)} rows were refused", file=sys.stderr)
        return 1
    print(f"ok record many rows={len(texts)} applied={done.applied}")
    for note in done.notes:
        print(note)
    return 0


def _brings_an_address(ctx, row: dict) -> bool:
    """Whether the row names a repository that the stored one does not: only a look at the folder and its server may."""
    with ctx.codec.look(str(ctx.dump_dir), "source") as seen:
        stored = seen.get("source", (row["name"],)) or {}
    given = repository_in(row)
    return bool(given) and given != repository_in(stored)


@closes_snapshots("record")
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Write a validated row through the gateway.",
        epilog=(__doc__ or "").partition("\n\n")[2], formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("table", help="Target table name; `none`: the call of --gap means none of its candidates; `show`: print --row; `relations`: those that join --between; `many`: the rows of --file")
    parser.add_argument("--between", nargs=2, default=None, metavar=("A", "B"), help="With relations: two items or types")
    parser.add_argument("--row", default="", metavar="ROW_KEY", help="With show: the stored row to print, as `edge:<src>|calls|<dst>`")
    parser.add_argument("--json", dest="row_json", default=None, help="Row data as JSON object")
    parser.add_argument("--file", default="", metavar="FILE", help="With many: one row on each line, see below")
    parser.add_argument(
        "--evidence",
        dest="places",
        action="append",
        default=[],
        metavar="PLACE",
        help="What the row rests on; may be given more than once. Also takes evidence rows as JSON",
    )
    parser.add_argument(
        "--gap", default="", metavar="GAP_ID", help="The open gap this row fills (relations that tools write need one)"
    )
    parser.add_argument(
        "--instead-of", action="append", type=int, default=[], metavar="SEQ",
        help="With --evidence, for node and edge: the stored piece with this number goes; only one that is changed or gone",
    )
    parser.add_argument("--keywords", default="", help="With node: keywords of the row, separated by ','")
    parser.add_argument(
        "--new-keyword", default="", metavar="JSON",
        help='With node: {"key", "words", "from", "reason"} of a keyword that is not there yet')
    add_kb_option(parser)
    args = parser.parse_args(argv)
    if (args.keywords or args.new_keyword) and args.table != "node":
        parser.error("--keywords and --new-keyword go with node")

    if args.instead_of and (args.table not in ("node", "edge") or not args.places):
        parser.error("--instead-of goes with --evidence, for node and edge")

    if (args.table == "many") != bool(args.file):
        parser.error("many takes --file, and nothing else does")
    if args.table == "many":
        if args.row or args.between or args.row_json or args.places or args.gap or args.instead_of or args.keywords or args.new_keyword:
            parser.error("many takes --file and --kb; everything else is said in the lines of the file")
        return _many(args.kb, args.file)

    if args.table == "show":
        if not args.row or args.gap or args.row_json or args.places:
            parser.error("show takes --row and nothing else")
        return _show(args.row, args.kb)
    if args.row:
        parser.error("--row belongs to show")
    if (args.table == "relations") != (args.between is not None):
        parser.error("relations takes --between A B, and nothing else does")
    if args.table == "relations":
        try:
            print("\n".join(_between(load_kb_context(args.kb, sources="skip"), args.between)))
        except Exception as exc:  # noqa: BLE001
            print(f"FAIL record relations {exc}", file=sys.stderr)
            return 1
        return 0
    if args.table == "none":
        if not args.gap or args.row_json:
            parser.error("none takes --gap, --evidence and no row")
        return _none_fits(args.gap, args.kb, args.places, argv)
    if args.row_json is None:
        parser.error("--json is required")
    if args.table in ("review", "schema_migration") or args.table not in TABLE_SPECS:
        print(f"FAIL record {_unwritable(args.table, {})}", file=sys.stderr)
        return 2
    try:
        row_data = json.loads(args.row_json)
        if not isinstance(row_data, dict):
            raise ValueError("--json must be a JSON object")
    except ValueError as exc:
        print(f"FAIL record invalid JSON: {exc}", file=sys.stderr)
        return 2
    if problem := _unwritable(args.table, row_data):
        print(f"FAIL record {problem}", file=sys.stderr)
        return 2

    try:
        ctx = load_kb_context(args.kb, sources="read" if args.places or args.gap or args.table in CITES_BY_ITSELF else "skip")
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL record {exc}", file=sys.stderr)
        return 1

    return _write(ctx, args.table, row_data, places=args.places, gap=args.gap, instead_of=args.instead_of,
                  keywords=args.keywords, new_keyword=args.new_keyword, argv=argv)


@dataclass(frozen=True)
class _Ready:
    """What goes in with a row, worked out from the stored rows and the originals."""

    evidence: list[dict] | None
    gap: str  # the id that the gap has now
    found: list[Change]  # rows of a tool, and evidence that goes
    also: list[Change]  # links to keywords
    unproven: str  # why promote.py will refuse this binding
    before: str = ""  # what a stored row of this name said, as far as it is replaced


def _fills(ctx: KBContext, rows: Rows, table: str, row: dict[str, Any], cited: list[dict], gap: str) -> tuple[list[dict], list[Change], str]:
    """For the row that fills a gap: its evidence, the rows of the gap, and why the binding is not proven yet."""
    from kagkit.application.base_uc import binding_evidence, binding_problem
    from kagkit.application.gap_uc import prepare_call_fill
    from kagkit.application.proof_uc import CitedCode, host_problem

    vcs, adapter, kb_dir, unproven = make_vcs_by_kind()["code"], make_evidence_adapters(ctx.kb_dir)["code"], str(ctx.kb_dir), ""
    try:
        found, problem = prepare_call_fill(ctx.fs, rows, ctx.pack, vcs, adapter, kb_dir, gap, row, cited)
        if table == "node" and row.get("type") == "binding" and not problem:
            cited = [*cited, *binding_evidence(ctx.fs, rows, vcs, adapter, kb_dir, row)]
            stored = rows.find("evidence", row_key=f"node:{row.get('id')}")
            host = host_problem(row, [*cited, *stored], CitedCode(ctx.fs, rows, ctx.pack, adapter, kb_dir))
            unproven = binding_problem(ctx.fs, rows, kb_dir, row, host=host)
    except (RuntimeError, OSError) as exc:
        raise _Refused(str(exc)) from exc
    if problem:
        raise _Refused(problem)
    return cited, found, unproven


def _of_a_call(ctx: KBContext, rows: Rows, row: dict[str, Any], cited: list[dict]) -> list[Change]:
    """For a call that fills no gap: the stored evidence of it that has changed since. A review could never pass it."""
    from kagkit.application.evidence_gate_uc import stale_items
    from kagkit.application.proof_uc import CitedCode, kept_call_problem

    if not fills_no_gap(rows, ctx.pack, normalize_row("edge", row)):
        return []
    adapters = make_evidence_adapters(ctx.kb_dir)
    of_ends = {key: rows.find("evidence", row_key=key) for key in (f"node:{row['src']}", f"node:{row['dst']}")}
    if problem := kept_call_problem(row, cited, of_ends, CitedCode(ctx.fs, rows, ctx.pack, adapters["code"], str(ctx.kb_dir))):
        raise _Refused(problem)
    old = rows.find("evidence", row_key=row_key_for_row("edge", row))
    return [Change("delete", "evidence", e) for e, _ in stale_items(ctx.fs, rows, ctx.pack, adapters, old, kb_dir=str(ctx.kb_dir))]


def _keywords(rows: Rows, row: dict[str, Any], keywords: str, new_keyword: str) -> list[Change]:
    from kagkit.application.keywords_uc import given_when_saved

    if not (keywords or new_keyword):
        return []
    try:
        new = json.loads(new_keyword) if new_keyword else None
        if new_keyword and not isinstance(new, dict):
            raise ValueError("--new-keyword must be an object")
        also, problem = given_when_saved(rows, row, keywords, new, limits=Limits())
    except ValueError as exc:
        raise _Refused(mask_values(str(exc))) from exc
    if problem:
        raise _Refused(mask_values(problem))
    return also


def _read_first(ctx: KBContext, rows: Rows, row_data: dict[str, Any], cited: list[dict]) -> str:
    """Why a function or class of a model waits for a tool, and how to go on; "" when no tool is to run first."""
    from kagkit.application.read_first_uc import tool_draws, tool_to_run_first
    from kagkit.application.sources import resolve_source

    try:
        row = normalize_row("node", row_data)
        source, path, name = model_definition(rows, ctx.pack, row, cited)
    except (ValueError, KeyError, TypeError):  # the write itself says what is wrong with the row
        return ""
    if not source:
        return ""
    src = resolve_source(next(s for s in rows.table("source") if s["name"] == source), str(ctx.kb_dir), ctx.fs)
    vcs, analyzers = make_vcs_by_kind()["code"], make_code_analyzers(ctx.pack)
    if not (tool := tool_to_run_first(rows, ctx.pack, src, path, vcs, analyzers)):
        return ""
    command = f"uv run {'--extra map ' if tool == 'map' else ''}scripts/{tool}.py --source {quoted(source)} --kb {quoted(str(ctx.kb_dir))}"
    why = f"{path!r} of source {source!r} is read by {tool}.py, so that tool adds its functions and classes, not a model"
    after = (f"then send the same row with the id {new_id(row['type'], source, path, name)}, under which the tool draws it; "
             "if it draws none, the last commit has no such definition there, so commit the file and run it again")
    if tool == "map":
        after = "then send the same row again: what the map draws takes your words, and what it leaves out is yours to add"
    elif not tool_draws(ctx.pack, src, path, vcs, analyzers):
        why = f"no program has read source {source!r} yet, so a model adds no function or class of it"
        after = f"then send the same row again: no tool draws {path!r}, so it is yours to add"
    return mask_values(one_line(f"{why}. Nothing was written; keep your row, run {command}{in_powershell(source)}, {after}"))


def _ready(
    ctx: KBContext, rows: Rows, table: str, row_data: dict[str, Any], cited: list[dict], *, gap: str, instead_of: list[int],
    keywords: str, new_keyword: str, argv: list[str] | None = None,
) -> _Ready:
    """The row checked against the originals and `rows`, the stored ones. Writes nothing; `_Refused` says why it may not be written."""
    from kagkit.application.evidence_gate_uc import stale_items
    from kagkit.application.screen_gaps_uc import prepare_screen_fill, screen_of

    found: list[Change] = []
    unproven = ""
    if gap:
        if (now := named_row(ctx, gap, ("record.py", argv), rows=rows)) is None:
            raise _Refused(code=2)
        gap = now
        if screen_of(gap):  # `draws` is no relation of tools alone, so the gateway is not told of a gap
            cited, found, problem = prepare_screen_fill(rows, ctx.pack, gap, row_data if table == "edge" else {}, cited)
            if problem:
                raise _Refused(problem)
            gap = ""
        else:
            cited, found, unproven = _fills(ctx, rows, table, row_data, cited, gap)
    elif table == "edge" and cited and row_data.get("rel") == "calls" and row_data.get("origin") == "agent":
        found = _of_a_call(ctx, rows, row_data, cited)

    if instead_of:
        replaced, problem = _replaced(ctx, rows, table, row_data, instead_of)
        if problem:
            raise _Refused(mask_values(problem))
        found = [*found, *(c for c in replaced if c.row not in [known.row for known in found])]

    if claims := cited + ([row_data] if table in CITES_BY_ITSELF else []):
        kinds = {str(s["name"]): str(s["kind"]) for s in rows.table("source")}
        claims = [dict(c, kind=c.get("kind") or kinds.get(str(c.get("source")), "")) for c in claims]
        if stale := stale_items(ctx.fs, rows, ctx.pack, make_evidence_adapters(ctx.kb_dir), claims, kb_dir=str(ctx.kb_dir)):
            raise _Refused(*(said for _, said in stale))
    if table == "node" and (waits := _read_first(ctx, rows, row_data, cited)):
        raise _Refused(waits)
    return _Ready(cited or None, gap, found, _keywords(rows, row_data, keywords, new_keyword), unproven, _said_before(rows, table, row_data))


def _said_before(rows: Rows, table: str, row_data: dict[str, Any]) -> str:
    if table == "evidence":
        return ""  # a number that is taken replaces nothing
    row = normalize_row(table, row_data)
    old = rows.get(table, row_pk_tuple(table, row)) or {}
    other = {column: value for column, value in old.items() if column not in ("origin", "confidence") and value != row[column]}
    return "; ".join(f"{column}: {one_line(value)}" for column, value in other.items())


def _notes(ctx: KBContext, rows: Rows, table: str, row_data: dict[str, Any], ready: _Ready) -> list[str]:
    """What to say of a row that was taken. `rows` hold it."""
    from kagkit.application.keywords_uc import words_leading_nowhere

    notes = []
    if ready.before:
        notes.append(mask_values(f"{in_words(table, row_data)} was there already and is replaced. Before it said: {ready.before}"))
    if table == "node" and not ready.also and (lost := words_leading_nowhere(rows, normalize_row("node", row_data), Limits())):
        notes.append(f"words of the name that lead to no keyword: {mask_values(', '.join(lost))}")
    if table == "node" and row_data.get("type") in decision_types(ctx.pack):
        notes += [f"{name} looks like an e-mail address; write a role (for example \"product owner\") instead"
                  for name in named_by_mail(attrs_of(normalize_row("node", row_data)))]
    if ready.unproven:
        notes.append(f"promote.py will refuse this binding: {ready.unproven}")
    return notes + _copied(ctx, rows, table, row_data)


def _older(ctx: KBContext, rows: Rows, table: str, row_data: dict[str, Any], ready: _Ready) -> list[str]:
    """Older decisions that a new one may concern, found by the search of the built KB."""
    types = decision_types(ctx.pack)
    if table != "node" or ready.before or row_data.get("type") not in types:
        return []
    words = content_words(f"{row_data.get('label') or ''} {row_data.get('summary') or ''}")
    found = [str(r["id"]) for r in ctx.store.search_nodes(words, types=sorted(types), limit=20)]
    said = older_notes(rows, ctx.pack, str(row_data.get("id")), found)
    ids = [str(n["id"]) for n in rows.find("node", type=types) if str(n["id"]) != str(row_data.get("id"))]
    if unsearched := len(ids) - len(ctx.store.neighbours(ids, depth=0)[0]) if ids else 0:
        said.append(f"{unsearched} decision(s) recorded since the last build were not searched; "
                    f"to have them searched next time: uv run scripts/build.py --kb {quoted(str(ctx.kb_dir))}")
    return said


def _copied(ctx: KBContext, rows: Rows, table: str, row_data: dict[str, Any]) -> list[str]:
    """What of the row repeats an original that it cites. It is warned of, not refused."""
    from kagkit.adapters.vcs.inside import in_same_repository
    from kagkit.application.check_uc import copied_originals

    if table not in ("node", "edge"):
        return []
    key = row_key_for_row(table, normalize_row(table, row_data))
    looked = copied_originals(ctx.fs, rows, ctx.pack, str(ctx.kb_dir), partial(in_same_repository, ctx.kb_dir), only=(key,))
    return [mask_values(line) for line in [*(copy.said() for copy in looked.copies), *looked.not_compared()]]


def _write(ctx: KBContext, table: str, row_data: dict[str, Any], places: list[str], **options: Any) -> int:
    """One row, checked and written. What it says is printed; the exit code is returned."""
    from kagkit.application.gateway import record_row

    if table == "source" and _brings_an_address(ctx, normalize_row("source", row_data)):
        name = str(row_data["name"])
        print(f"FAIL record {REPOSITORY!r} may not stand in settings_json: it is read from the folder. When the source is registered{in_powershell(name)}: "
              f"uv run scripts/add_source.py {quoted(name)} --address", file=sys.stderr)
        return 2
    try:
        cited = _cited(ctx, places)
    except (ValueError, KeyError, TypeError) as exc:
        print(f"FAIL record invalid --evidence: {exc}", file=sys.stderr)
        return 2
    codec, dump_dir = ctx.codec, str(ctx.dump_dir)
    try:
        with codec.look(dump_dir) as seen:
            ready = _ready(ctx, seen.everything(), table, row_data, cited, **options)
            older = _older(ctx, seen.everything(), table, row_data, ready)
    except _Refused as exc:
        for said in exc.args:
            print(f"FAIL record {said}", file=sys.stderr)
        return exc.code
    for note in older:
        print(f"note record {note}")
    try:
        res = record_row(
            codec, dump_dir, ctx.pack, ctx.check_rows, table, row_data, ready.evidence, gap_id=ready.gap, found=ready.found, also=ready.also)
    except ValueError as exc:  # such as a row that was deleted: the message names restore.py
        print(f"FAIL record {mask_values(str(exc))}", file=sys.stderr)
        return 1
    with codec.look(dump_dir) as seen:
        if not res.ok:
            print(f"FAIL record {_with_hints(ctx, seen, res.error, table, row_data)}", file=sys.stderr)
            return 1
        print(f"ok record {table} applied={res.applied}")
        for note in _notes(ctx, seen.everything(), table, row_data, ready):
            print(f"note record {note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
