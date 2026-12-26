"""Ingest use case: chunk registered sources according to pack `extract.toml`."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection
from dataclasses import dataclass, field, replace
from typing import Any

from kagkit.application.cut_files import NAMES_FILE, Cutting, StoredPieces, cut_files, cut_snapshots, rules_for
from kagkit.application.keep_anchors import keep_stored_anchors
from kagkit.application.snapshot_uc import folders_away
from kagkit.application.sources import chosen_sources, own_sources, resolve_source
from kagkit.domain.model import Rows
from kagkit.domain.pack_schema import Pack
from kagkit.domain.personal_data import Settings, document_of
from kagkit.domain.pieces import Piece, links_now, not_replaced, number_repeats, of_unread, same_cut, texts_gone
from kagkit.domain.redaction import Refusal
from kagkit.domain.row_hash import parse_row_key
from kagkit.ports.protocols import DumpCodec, EvidenceAdapter, VersionControl, WorkspaceFS


@dataclass(frozen=True)
class IngestOutcome:
    ok: bool
    chunks_written: int
    errors: list[str]
    refused: tuple[Refusal, ...] = ()
    unread: dict[tuple[str, str], str] = field(default_factory=dict)  # (source, file, or folder with a / at its end) -> why
    gone: int = 0  # texts that stood in the rows before and do not any more
    held: tuple[str, ...] = ()  # reviewed passages that no original has any more, and that stay
    without_text: tuple[str, ...] = ()  # sources that never gave a piece and give none now
    away: dict[str, int] = field(default_factory=dict)  # source whose folder cannot be read or was emptied -> pieces it had; they stay
    lost: dict[str, int] = field(default_factory=dict)  # source that gives none now -> pieces it had; they stay, with `go_on` as many went
    # (source, document, line, kind) of the personal data that keeps a document from being stored; its pieces stay
    personal: list[tuple[str, str, int, str]] = field(default_factory=list)
    told: tuple[str, ...] = ()  # code that was read without its language server, or that the server and the parser read differently


def _reviewed_chunk_ids(rows: Rows) -> set[str]:
    pinned = {str(cn["chunk_id"]) for cn in rows.table("chunk_node") if cn.get("confidence") == "confirmed"}
    for table in ("evidence", "review"):
        for row in rows.table(table):
            name, parts = parse_row_key(str(row["row_key"]))
            if name == "chunk_node":
                pinned.add(str(parts[0]))
    return pinned


def cut_mark(rows: Rows, name: str, state: str) -> str:
    """All that decides what `chunk_rows` with `only_if_changed` makes of this source, for one pack and one program.

    `state` stands for the content of the source. While the mark is the same, so is the outcome.
    """
    chunks = [c for c in rows.table("chunk") if c["source"] == name]
    held = _reviewed_chunk_ids(rows)
    parts = [
        [s for s in own_sources(rows.table("source")) if s["name"] == name],
        state,
        sorted([str(c["chunk_id"]), str(c["locator_json"]), c["text"] is None] for c in chunks),
        sorted(str(c["chunk_id"]) for c in chunks if c["chunk_id"] in held),
    ]
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()


def _cut(
    fs: WorkspaceFS, pack: Pack, vcs_by_kind: dict[str, VersionControl], evidence_adapters: dict[str, EvidenceAdapter],
    sources: list[dict[str, Any]], stored: StoredPieces, kb_dir: str,
) -> tuple[Cutting, set[str]]:
    """(what the originals of these sources give, the sources that give text; code in most languages gives rows and no pieces)."""
    cutting, of_text = Cutting(), set()
    for raw in sources:
        src = resolve_source(raw, kb_dir, fs)
        kind = pack.adapter_of(src.kind)
        vcs = vcs_by_kind.get(kind) or vcs_by_kind.get("none")
        if vcs is None:
            cutting.errors.append(f"source {src.name!r}: missing VCS adapter")
            continue
        rules = rules_for(pack, src.kind)
        if not rules:
            continue
        if kind != "code":
            of_text.add(src.name)
        if kind == "web":
            cut_snapshots(cutting, stored, src, fs, kb_dir)
        else:
            cut_files(cutting, stored, src, kind, rules, vcs, evidence_adapters)
    return cutting, of_text


def _give_none(
    names: list[str], stored: list[Piece], new: list[Piece], half_read: set[str], of_text: set[str], reviewed: set[str], go_on: bool
) -> tuple[list[Piece], dict[str, int], list[str]]:
    """For sources that gave no piece: (stored pieces that stay, source -> how many are lost, sources that never had one)."""
    stay: list[Piece] = []
    lost: dict[str, int] = {}
    without_text: list[str] = []
    for name in names:
        had = [piece for piece in stored if piece["source"] == name]
        if had and name in half_read:  # what could not be read may hold it: nobody emptied this source
            there = {str(piece["chunk_id"]) for piece in new if piece["source"] == name}
            stay += [dict(piece) for piece in had if str(piece["chunk_id"]) not in there]
        elif had and go_on:
            if name in of_text and (out := {str(piece["chunk_id"]) for piece in had} - reviewed):
                lost[name] = len(out)
        elif had:
            lost[name] = len(had)
        elif name in of_text and name not in half_read and not go_on:
            without_text.append(name)
    return stay, lost, without_text


def _with_pieces(rows: Rows, new: list[Piece], affected: set[str], reviewed: set[str], moved: dict[str, Piece]) -> tuple[Rows, list[Piece]]:
    """(a copy of `rows` where `new` are the pieces of the `affected` sources, the pieces that stay without an original).

    A piece that carries a reviewed or evidenced link is never deleted: its evidence and review history would
    dangle. It reads as changed and is filtered at search.
    """
    new_ids, stored = {piece["chunk_id"] for piece in new}, rows.table("chunk")
    others = [piece for piece in stored if piece["source"] not in affected]
    held = [piece for piece in stored if piece["source"] in affected and piece["chunk_id"] in reviewed and piece["chunk_id"] not in new_ids]
    made = rows.copy()
    made.set_table("chunk", others + held + new)
    ids = {piece["chunk_id"] for piece in made.table("chunk")}
    made.set_table("chunk_node", links_now(rows.table("chunk_node"), ids, moved))
    return made, held


def chunk_rows(
    fs: WorkspaceFS,
    pack: Pack,
    vcs_by_kind: dict[str, VersionControl],
    evidence_adapters: dict[str, EvidenceAdapter],
    rows: Rows,
    *,
    kb_dir: str,
    source_filter: str | Collection[str] | None = None,
    only_if_changed: bool = False,
    go_on: bool = False,
    settled: Collection[str] = (),
) -> tuple[Rows, IngestOutcome]:
    """Chunk sources in memory. `only_if_changed` leaves rows alone unless the text moved.

    `go_on`: a source without anything to chunk is no error, and loses the chunks it had.

    A file that cannot be read is named in `unread` and keeps the chunks it had. So do the files of a folder that this
    user may not open: it is named there with a "/" at its end. Where the chunks do not name their file, each
    old one stays that no new one takes the place of.

    A document with personal data that is new to its pieces and not allowed in kb.toml is named in `personal`, is not
    stored and keeps the chunks it had. Code is not looked at.

    `settled`: sources that this program read before with this pack. A document of theirs whose file has the hash that its
    row keeps, and is cut as it is stored, keeps its chunks without being looked through.
    """
    sources = chosen_sources(rows, source_filter)
    if not sources:
        return rows, IngestOutcome(ok=False, chunks_written=0, errors=["empty input: zero sources to ingest"])

    has_config = fs.exists(fs.join_path(kb_dir, "kb.toml"))
    stored = rows.table("chunk")
    # With nothing left in the folder nobody can tell a disk that is not connected from files that were deleted.
    away = {name: sum(c["source"] == name for c in stored) for name in folders_away(fs, sources, kb_dir, rows.table)}
    there = [s for s in sources if s["name"] not in away]
    known = StoredPieces(rows, fs.read_kb_config(kb_dir).personal if has_config else Settings(), settled)
    cutting, of_text = _cut(fs, pack, vcs_by_kind, evidence_adapters, there, known, kb_dir)
    refused, unread, personal = tuple(cutting.refused), cutting.unread, cutting.personal
    if cutting.errors:
        return rows, IngestOutcome(ok=False, chunks_written=0, errors=cutting.errors, refused=refused, personal=personal)

    new = cutting.pieces
    gave = {str(c["source"]) for c in new} | cutting.refused_sources | {source for source, *_ in personal}
    if unread:
        names_file = {str(s["name"]): NAMES_FILE.get(pack.adapter_of(str(s["kind"])), "") for s in sources}
        new += of_unread(stored, new, unread, names_file)
    # Of a file of lessons the others were cut: there nothing old stays beside them.
    cut = {(str(c["source"]), document_of(json.loads(c["locator_json"]))) for c in new} if personal else set()
    kept_back = dict.fromkeys(key for source, document, _, _ in personal if (key := (source, document)) not in cut)
    new += not_replaced([c for key in kept_back for c in known.of(*key)], new)
    reviewed = _reviewed_chunk_ids(rows)
    lost: dict[str, int] = {}
    without_text: list[str] = []
    if not only_if_changed:
        silent = [str(s["name"]) for s in there if s["name"] not in gave]
        stay, lost, without_text = _give_none(silent, stored, new, {source for source, _ in unread}, of_text, reviewed, go_on)
        new += stay
    number_repeats(new)

    if go_on or only_if_changed:
        affected = {str(s["name"]) for s in there}
    else:
        affected = {str(c["source"]) for c in new} | cutting.refused_sources | {source for source, _ in kept_back}
    if only_if_changed:
        new_ids = {c["chunk_id"] for c in new}
        old = [c for c in stored if c["source"] in affected and (c["chunk_id"] in new_ids or c["chunk_id"] not in reviewed)]
        if same_cut(old, [c for c in new if c["source"] in affected]):
            return rows, IngestOutcome(ok=True, chunks_written=0, errors=[], refused=refused, unread=unread, personal=personal)
    made, held = _with_pieces(rows, new, affected, reviewed, cutting.moved)
    return made, IngestOutcome(
        ok=True, chunks_written=len(new), errors=[], refused=refused, unread=unread, without_text=tuple(without_text), away=away,
        lost=lost, held=tuple(str(c["chunk_id"]) for c in held), personal=personal, told=tuple(cutting.told))


def ingest_sources(
    fs: WorkspaceFS,
    codec: DumpCodec,
    pack: Pack,
    vcs_by_kind: dict[str, VersionControl],
    evidence_adapters: dict[str, EvidenceAdapter],
    *,
    kb_dir: str,
    dump_dir: str,
    source_filter: str | Collection[str] | None = None,
    only_if_changed: bool = False,
    go_on: bool = False,
    settled: Collection[str] = (),
) -> IngestOutcome:
    """The originals are read before the unit of work opens; again inside it when somebody wrote to the KB meanwhile."""

    def cut(stored: Rows) -> tuple[Rows | None, IngestOutcome]:
        """(the rows to write, None when there is nothing to write; what was found)."""
        rows, outcome = chunk_rows(
            fs,
            pack,
            vcs_by_kind,
            evidence_adapters,
            stored,
            kb_dir=kb_dir,
            source_filter=source_filter,
            only_if_changed=only_if_changed,
            go_on=go_on,
            settled=settled,
        )
        if not (outcome.ok and (outcome.chunks_written or outcome.refused or go_on or (outcome.personal and not only_if_changed))):
            return None, outcome
        sources = {str(raw["name"]): resolve_source(raw, kb_dir, fs) for raw in own_sources(stored.table("source"))}
        rows = keep_stored_anchors(stored, rows, sources, vcs_by_kind.get("code"))
        return rows, replace(outcome, gone=texts_gone(stored.table("chunk"), rows.table("chunk")))

    with codec.look(dump_dir) as look:
        mark, (rows, outcome) = look.mark(), cut(look.everything())
    if rows is None:
        return outcome
    with codec.change(dump_dir) as unit:
        if unit.mark() != mark:
            rows, outcome = cut(unit.everything())
            if rows is None:
                return outcome
        unit.become(rows, of=unit.mark())
        late = unit.keep()
    if late:
        outcome = replace(
            outcome,
            chunks_written=outcome.chunks_written - sum(r.table == "chunk" for r in late),
            refused=outcome.refused + late,
        )
    return outcome
