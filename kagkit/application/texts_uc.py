"""Read the texts of passages that this computer does not have again from their originals.

A text is kept only where the row proves it: by the hash in its anchor, or by its id, which is made of the text. What does not come
back equal stays missing and is counted with its reason."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property

from kagkit.application.cut_files import Cutting, SourceAt, StoredPieces, lessons_without_personal, personal_in, personal_on_page, rules_for, sha256_text, split_file
from kagkit.application.sources import resolve_source
from kagkit.domain.chunking import RawChunk, chunk_web_sections, code_lines, text_of_lines
from kagkit.domain.lesson_files import LESSONS
from kagkit.domain.model import Rows
from kagkit.domain.not_seen import (
    closed_because,
    closed_name,
    closed_passage,
    FILE_GONE,
    FOLDER_AWAY,
    NO_RULE,
    NOT_HELD,
    NOT_REGISTERED,
    NOT_UTF8,
    OTHER_KIND,
    OTHER_TEXT,
    SENSITIVE,
    counted,
    why_unreadable,
)
from kagkit.domain.pack_schema import ChunkerRule, Pack
from kagkit.domain.personal_data import Settings
from kagkit.domain.pieces import Piece, number_repeats, rule_of, without_sensitive
from kagkit.domain.redaction import find_values
from kagkit.ports.protocols import DumpCodec, EvidenceAdapter, SourceContents, VersionControl, WorkspaceFS
from kagkit.ports.rows import Look, Row, TextKeeper, Tried

# Kind of a source -> the part of a place that names its file. The place of a passage of a web page is its address: its anchor names the saved page.
FILE_IN = {"doc": "doc_id", "doc_lines": "doc_id", LESSONS: "doc_id", "law": "file", "design": "file", "paper": "doi", "web": "snapshot"}
PAGES = "snapshots"  # the folder of the saved pages, in the knowledge base
VERSIONS, AT_ONCE = 100, 10  # how many versions of a document are looked through, and how many of each in one question to git


@dataclass(frozen=True)
class TextsOutcome:
    kept: int = 0
    tried: tuple[Tried, ...] = ()  # one for each source that misses a text now
    why: Mapping[str, str] = field(default_factory=dict)  # id of a passage -> why it misses its text, of those that were looked for now


@dataclass
class _Reading:
    """One source whose passages are looked for."""

    at: SourceAt
    rules: Sequence[ChunkerRule]
    stored: StoredPieces
    rows: Sequence[Row]  # its passages without a text
    texts: dict[str, str] = field(default_factory=dict)  # id of a passage -> its text, proved and looked through
    why: dict[str, str] = field(default_factory=dict)  # id of a passage -> why it has none

    @cached_property
    def most_in_one_place(self) -> int:
        return max(Counter(str(row["locator_json"]) for row in self.stored.rows.table("chunk")).values(), default=1)

    def blobs(self) -> set[str]:
        return {_blob(row) for row in self.rows if not closed_passage(row)}

    def by_file(self, part: str) -> dict[str, list[Row]]:
        """The passages of each file; `part` of a locator names it, or of an anchor. "" for those that name none."""
        found: dict[str, list[Row]] = {}
        for row in self.rows:
            found.setdefault(str(_place(row).get(part) or _anchor(row).get(part) or ""), []).append(row)
        return found

    def missed(self, rows: Iterable[Row], why: str) -> None:
        self.why.update({str(row["chunk_id"]): why for row in rows})

    def keep(self, file: str, text: str, rows: Sequence[Row], same: Mapping[str, RawChunk], personal: Callable[[], object]) -> None:
        """`same`: id of a passage -> the equal piece of this text. It goes through the screen of the first reading; `personal` says
        whether that would leave out the whole text."""
        for row in rows:
            self.why.setdefault(str(row["chunk_id"]), OTHER_TEXT)  # why the file of today did not give it stays said
        self.why.update(dict.fromkeys(same, SENSITIVE))
        if not same or personal():
            return
        safe, _ = without_sensitive(self.at.src.name, file, text, (replace(piece, chunk_id=key) for key, piece in same.items()))
        self.texts.update({piece.chunk_id: piece.text for piece in safe if piece.text})

    def cut_code(self, contents: Mapping[str, bytes], absent: str) -> None:
        """The lines of each passage from the content that it was cut from. No parser is asked: the lines are in the row."""
        for file, of_file in self.by_file("path").items():
            if part := closed_name(file):
                self.missed(of_file, closed_because(part))
                continue
            for blob in dict.fromkeys(map(_blob, of_file)):
                rows = [row for row in of_file if _blob(row) == blob]
                if blob not in contents:
                    self.missed(rows, absent)
                elif (text := _as_read(contents[blob])) is None:
                    self.missed(rows, NOT_UTF8)
                else:
                    self.keep(file, text, rows, _equal_lines(rows, text), lambda: personal_in(self.stored, self.at, file, "code_symbols", text))

    def cut_files(self, git: SourceContents) -> None:
        """Each document as it is now, cut as at the first reading. For what is not in it any more, the versions that git has of it."""
        strategies: dict[str, str] = {}
        for file, rows in self.by_file(FILE_IN[self.at.kind]).items():
            if part := closed_name(file):
                self.missed(rows, closed_because(part))
                continue
            if (strategy := self.strategy(file)) is None:
                self.missed(rows, NO_RULE)
                continue
            if file:
                strategies[file] = strategy
            else:  # a passage that does not name its page: any of them may have it
                self.missed(rows, FILE_GONE)
            for one in [file] if file else self._pages():
                try:
                    self.cut(one, strategy, self.at.text(one), rows)
                except FileNotFoundError:
                    self.missed(rows, FILE_GONE)
                except (RuntimeError, OSError, ValueError) as exc:
                    self.missed(rows, why_unreadable(exc))
        self._cut_history(git, strategies)

    def strategy(self, file: str) -> str | None:
        """How the first reading cuts this file. It takes every saved page, whatever names the pack gives."""
        if self.at.kind == "web":
            return "web_sections"
        return rule.strategy if (rule := rule_of(file, self.rules)) else None

    def _pages(self) -> list[str]:
        return [file for file in self.at.vcs.list_files(self.at.src, self.at.commit) if file.endswith((".txt", ".md"))]

    def _cut_history(self, git: SourceContents, strategies: Mapping[str, str]) -> None:
        def left() -> dict[str, list[Row]]:
            found = ((file, [row for row in rows if row["chunk_id"] not in self.texts]) for file, rows in files.items())
            return {file: rows for file, rows in found if rows}

        files = {file: rows for file, rows in self.by_file(FILE_IN[self.at.kind]).items() if file in strategies}
        if self.at.kind == LESSONS or not (files := left()):  # git is never asked about a file of lessons
            return
        try:
            versions = git.blobs_ever(self.at.src, sorted(files))
        except (RuntimeError, OSError):
            return  # no git keeps this folder: there is only what stands in it now
        for start in range(0, VERSIONS, AT_ONCE):
            files = left()
            asked = {file: blobs for file in files if (blobs := versions.get(file, [])[start : start + AT_ONCE])}
            if not asked:
                return
            try:
                contents, _ = git.contents_here(self.at.src, [blob for blobs in asked.values() for blob in blobs])
            except (RuntimeError, OSError):
                return
            for file, blobs in asked.items():
                for blob in blobs:
                    rows = [row for row in files[file] if row["chunk_id"] not in self.texts]
                    if rows and (text := _as_read(contents.get(blob, b""))):
                        self.cut(file, strategies[file], text, rows)

    def cut(self, file: str, strategy: str, text: str, rows: Sequence[Row]) -> None:
        if self.at.kind == "web":
            self._cut_page(file, text, rows)
            return
        cutting = Cutting()
        if (pieces := split_file(cutting, self.at, file, strategy, text)) is None:
            self.missed(rows, next(iter([*cutting.unread.values(), *cutting.errors])))
            return
        if strategy == LESSONS:
            pieces, _ = lessons_without_personal(self.stored, self.at.src.name, file, pieces)
            self.keep(file, text, rows, self._same(pieces, rows), lambda: None)
            return
        self.keep(file, text, rows, self._same(pieces, rows), lambda: personal_in(self.stored, self.at, file, strategy, text))

    def _cut_page(self, page: str, text: str, rows: Sequence[Row]) -> None:
        name = self.at.src.name
        for url in dict.fromkeys(str(_place(row).get("url", "")) for row in rows):
            of_url = [row for row in rows if _place(row).get("url", "") == url]
            same = self._same(chunk_web_sections(name, url, text), of_url)
            self.keep(page, text, of_url, same, lambda: find_values(url) or personal_on_page(self.stored, name, f"{PAGES}/{page}", url, text))

    def _same(self, pieces: Sequence[RawChunk], rows: Sequence[Row]) -> dict[str, RawChunk]:
        """Id of a passage -> the piece that is proved to be it. Equal blocks in one place have ids with a number, which no piece has."""
        numbered: list[Piece] = [{"chunk_id": piece.chunk_id, "source": self.at.src.name, "text": piece.text, "of": piece} for piece in pieces for _ in range(self.most_in_one_place)]
        number_repeats(numbered)
        by_id = {one["chunk_id"]: one["of"] for one in numbered}
        by_hash = {sha256_text(piece.text): piece for piece in pieces}
        found = {str(row["chunk_id"]): by_id.get(row["chunk_id"]) or by_hash.get(str(_anchor(row).get("sha256"))) for row in rows}
        return {key: piece for key, piece in found.items() if piece is not None}


def bring_texts(
    codec: DumpCodec, keeper: TextKeeper, fs: WorkspaceFS, pack: Pack, vcs_by_kind: Mapping[str, VersionControl],
    adapters: Mapping[str, EvidenceAdapter], git: SourceContents, *, kb_dir: str, dump_dir: str, closed: Mapping[str, str],
    again: bool = False,
) -> TextsOutcome:
    """Look for every missing text and keep those that are proved, in one write. Without a missing text no original is opened.

    `closed`: source -> why nothing of it may be opened; no git runs for such a one. Every source that this computer has not accepted
    stands in it. A source is left alone while it is as it was when it was tried. `again` looks all the same: for a command that
    fetched, as more of the history may be here.
    """
    with codec.look(dump_dir) as look:
        missing: dict[str, list[Row]] = {}
        for row in look.missing_texts():
            missing.setdefault(str(row["source"]), []).append(row)
        if not missing:
            return TextsOutcome()
        before = {one.source: one for one in look.texts_tried()}
        settings = fs.read_kb_config(kb_dir).personal if fs.exists(fs.join_path(kb_dir, "kb.toml")) else Settings()
        tried: list[Tried] = []
        why: dict[str, str] = {}
        readings: list[_Reading] = []
        for name, rows in sorted(missing.items()):
            opened = _open(look, name, rows, fs, pack, vcs_by_kind, adapters, settings, kb_dir, closed)
            if isinstance(opened, str):
                tried.append(Tried(name, "", opened, len(rows)))
                why.update({str(row["chunk_id"]): opened for row in rows})
            elif not again and (last := before.get(name)) and (last.state, last.count) == (_state(opened, rows), len(rows)):
                tried.append(last)
            else:
                readings.append(opened)
        _read_code([one for one in readings if one.at.kind == "code"], git)
        for one in readings:
            if one.at.kind != "code":
                one.cut_files(git)
    for one in readings:
        if left := [row for row in one.rows if row["chunk_id"] not in one.texts]:
            reasons = {str(row["chunk_id"]): one.why[row["chunk_id"]] for row in left}
            tried.append(Tried(one.at.src.name, _state(one, left), counted(Counter(reasons.values())), len(left)))
            why.update(reasons)
    texts = {key: text for one in readings for key, text in one.texts.items()}
    kept = keeper.keep_texts(dump_dir, texts, tried) if texts or any(before.get(one.source) != one for one in tried) else 0
    return TextsOutcome(kept, tuple(sorted(tried, key=lambda one: one.source)), why)


def _open(
    look: Look, name: str, rows: Sequence[Row], fs: WorkspaceFS, pack: Pack, vcs_by_kind: Mapping[str, VersionControl],
    adapters: Mapping[str, EvidenceAdapter], settings: Settings, kb_dir: str, closed: Mapping[str, str],
) -> _Reading | str:
    """The source at the state that is read now, or why it cannot be read."""
    if name in closed:
        return closed[name]
    if (raw := look.get("source", (name,))) is None:
        return NOT_REGISTERED
    if (kind := pack.adapter_of(str(raw["kind"]))) != "code" and kind not in FILE_IN:
        return OTHER_KIND
    src = resolve_source(raw, kb_dir, fs)
    if kind == "web":  # its address is on the net; what was read of it lies in the knowledge base
        src = replace(src, location=fs.join_path(kb_dir, PAGES))
        if not fs.exists(src.location):
            return FILE_GONE
    if not fs.can_be_read(src.location):
        return FOLDER_AWAY
    vcs = vcs_by_kind.get(kind) or vcs_by_kind["none"]
    try:
        at = SourceAt(src, kind, vcs, vcs.head(src), adapters)
    except (RuntimeError, OSError) as exc:
        return str(exc)
    held = Rows()
    held.set_table("chunk", look.find("chunk", source=name))
    return _Reading(at, rules_for(pack, src.kind), StoredPieces(held, settings, ()), rows)


def _state(one: _Reading, left: Iterable[Row]) -> str:
    """All that decides which of these passages come back: another value means that it is worth to look again."""
    settings = one.stored.settings
    parts = [one.at.commit, repr(one.rules), repr(settings.patterns), sorted(settings.allowed), sorted([str(row["chunk_id"]), str(row["anchor_json"])] for row in left)]
    return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()


def _read_code(readings: Sequence[_Reading], git: SourceContents) -> None:
    """A content id names the same content in every repository, so each one is asked for all that is still wanted: sources of one
    repository then cost one process together."""
    contents: dict[str, bytes] = {}
    for number, one in enumerate(readings):
        absent = NOT_HELD
        if one.blobs() - contents.keys():
            wanted = set().union(*(later.blobs() for later in readings[number:])) - contents.keys()
            try:
                contents.update(git.contents_here(one.at.src, sorted(wanted))[0])
            except (RuntimeError, OSError) as exc:
                absent = str(exc)
        one.cut_code(contents, absent)


def _equal_lines(rows: Iterable[Row], text: str) -> dict[str, RawChunk]:
    lines, same = code_lines(text), {}
    for row in rows:
        place = _place(row)
        first, last = place.get("line"), place.get("line_end")
        if not (isinstance(first, int) and isinstance(last, int) and 0 < first <= last):
            continue
        piece = RawChunk(str(row["chunk_id"]), place, None, text_of_lines(lines, first, last))
        # Not by the id: it does not tell a text from the same one with another indentation of its first line.
        if hashlib.sha256(piece.text.encode("utf-8")).hexdigest() == _anchor(row).get("sha256"):
            same[piece.chunk_id] = piece
    return same


def _place(row: Row) -> dict[str, object]:
    return dict(json.loads(str(row["locator_json"])))


def _anchor(row: Row) -> dict[str, object]:
    return dict(json.loads(str(row["anchor_json"])))


def _blob(row: Row) -> str:
    return str(_anchor(row).get("blob_sha", ""))


def _as_read(content: bytes) -> str | None:
    """As the first reading decodes it: every line end is one "\\n". None when it is not UTF-8."""
    try:
        return content.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError:
        return None
