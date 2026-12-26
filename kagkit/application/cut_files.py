"""Read the originals of one source and cut them into pieces (no writing to disk)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property

from kagkit.domain.chunking import (
    Defined,
    RawChunk,
    chunk_code_symbols,
    chunk_design_units,
    chunk_law_articles,
    chunk_lessons,
    chunk_list_lines,
    chunk_markdown_sections,
    chunk_paper_paragraphs,
    chunk_web_sections,
    says_something,
)
from kagkit.domain.documents import DOCUMENT, FILE_HASH
from kagkit.domain.lesson_files import LESSONS, read_lessons
from kagkit.domain.model import Anchor, Locator, Rows, Source, canonical_json, unsafe_relpath
from kagkit.domain.not_seen import FILE_GONE, FOLDER_CLOSED, NAME_OF_ANOTHER_PLACE, SOURCES_SHOWN, ClosedByName, closed_name, why_unreadable
from kagkit.domain.now_reading import one_by_one
from kagkit.domain.pack_schema import ChunkerRule, Pack
from kagkit.domain.paper_files import title_and_version
from kagkit.domain.personal_data import Settings, document_of, find_personal
from kagkit.domain.pieces import Piece, cut_elsewhere, new_personal_data, rule_of, without_sensitive
from kagkit.domain.read_from import with_branch
from kagkit.domain.redaction import Refusal, find_values, is_code_path
from kagkit.domain.stand_in import IN_THE_CLOUD, LFS_POINTER, annex_pointer_message, in_the_cloud, is_annex_pointer, is_lfs_pointer, is_pointer
from kagkit.ports.protocols import CodeEvidence, EvidenceAdapter, VersionControl, WorkspaceFS, of_code

# Which part of a chunk's locator names its file; the chunks of other kinds name an act or a page.
NAMES_FILE = {"code": "path", "doc": "doc_id", "doc_lines": "doc_id", LESSONS: "doc_id", "design": "file"}


@dataclass
class Cutting:
    """What the originals gave so far, source after source."""

    pieces: list[Piece] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    refused: list[Refusal] = field(default_factory=list)
    refused_sources: set[str] = field(default_factory=set)
    unread: dict[tuple[str, str], str] = field(default_factory=dict)  # (source, file, or folder with a / at its end) -> why
    personal: list[tuple[str, str, int, str]] = field(default_factory=list)  # (source, document, line, kind)
    told: list[str] = field(default_factory=list)
    moved: dict[str, Piece] = field(default_factory=dict)  # id of an old piece -> the new one in its place

    def safe(self, source: str, file: str, text: str, chunks: Iterable[RawChunk]) -> list[RawChunk]:
        """The chunks of one file that say something and hold nothing sensitive; those that do are named in `refused`.

        Left out here and not by the splitters: their numbers are part of citations, and a rule may be cited.
        """
        kept, refused = without_sensitive(source, file, text, (c for c in chunks if says_something(c.text)))
        self.refused += [entry for entry in refused if entry not in self.refused]
        if refused:
            self.refused_sources.add(source)
        return kept

    def tell_closed(self, source: str, files: Sequence[str]) -> None:
        if files:
            more = f" and {len(files) - SOURCES_SHOWN} more" if len(files) > SOURCES_SHOWN else ""
            self.told.append(f"source {source!r}: {len(files)} file(s) not opened, their names alone look like keys or passwords: "
                             f"{', '.join(files[:SOURCES_SHOWN])}{more}")

    def add(self, source: str, chunk: RawChunk, locator_json: str, anchor: Anchor) -> None:
        self.pieces.append({
            "chunk_id": chunk.chunk_id, "source": source, "locator_json": locator_json, "anchor_json": anchor.to_json(),
            "parent_id": chunk.parent_id, "text": chunk.text})


@dataclass(frozen=True)
class StoredPieces:
    """What the KB holds of each document. The tables are gone through once, and only when somebody asks."""

    rows: Rows
    settings: Settings
    settled: Collection[str]  # sources that this program read before with this pack

    @cached_property
    def _by_document(self) -> dict[tuple[str, str], list[Piece]]:
        found: dict[tuple[str, str], list[Piece]] = {}
        for c in self.rows.table("chunk"):
            found.setdefault((str(c["source"]), document_of(json.loads(str(c["locator_json"])))), []).append(c)
        return found

    @cached_property
    def _hashes(self) -> dict[tuple[str, str], str]:
        """(source, document) -> the hash of the file that the row of the document was drawn from."""
        found = {}
        for item in self.rows.table("evidence"):
            if str(item["row_key"]).startswith(f"node:{DOCUMENT}.") and (digest := json.loads(str(item["anchor_json"])).get(FILE_HASH)):
                found[(str(item["source"]), document_of(json.loads(str(item["locator_json"]))))] = str(digest)
        return found

    def documents(self, source: str) -> list[str]:
        return [document for name, document in self._by_document if name == source]

    def of(self, source: str, document: str) -> list[Piece]:
        return self._by_document.get((source, document), [])

    def unchanged(self, source: str, document: str, text: str, digest: Callable[[], str]) -> list[Piece]:
        """The stored pieces of a document that is the same as when they were cut; [] = it has to be read, also for a text that is not here."""
        if source not in self.settled or (known := self._hashes.get((source, document))) is None or known != digest():
            return []
        pieces = self.of(source, document)
        cut = sorted(c.chunk_id for c in chunk_markdown_sections(source, document, text) if says_something(c.text))
        whole = cut == sorted(str(c["chunk_id"]) for c in pieces) and not any(
            c["text"] is None or "revision" in json.loads(str(c["anchor_json"])) for c in pieces)
        return [dict(c) for c in pieces] if whole else []

    def personal(self, source: str, document: str, text: str) -> list[tuple[str, str, int, str]]:
        return new_personal_data(self.settings, source, document, text, self.of(source, document))

    def had_text(self, source: str, names_file: str, file: str, pointer: str) -> bool:
        """Whether the real text of this file was read before. A pointer that was always one is stored as it is; where the stored text is
        not here, only its hash can say that it was this `pointer`."""
        def is_pointer_piece(piece: Piece) -> bool:
            if piece["text"] is None:
                return bool(json.loads(str(piece["anchor_json"])).get("sha256") == sha256_text(pointer.strip()))
            return is_pointer(piece["text"])

        return any(
            c["source"] == source and json.loads(str(c["locator_json"])).get(names_file) == file and not is_pointer_piece(c)
            for c in self.rows.table("chunk"))


def cut_snapshots(cutting: Cutting, stored: StoredPieces, src: Source, fs: WorkspaceFS, kb_dir: str) -> None:
    """The saved web pages under <kb_dir>/snapshots."""
    folder = fs.join_path(kb_dir, "snapshots")
    closed: list[str] = []
    for path in fs.list_files(folder, "*.txt") + fs.list_files(folder, "*.md"):
        page = path.removeprefix(folder)[1:].replace("\\", "/")
        name = f"snapshots/{page}"
        if closed_name(page):
            closed.append(name)
            continue
        try:
            text = fs.read_text(path)
        except (OSError, ValueError) as exc:
            cutting.unread[(src.name, name)] = why_unreadable(exc)
            continue
        meta = fs.read_json(path + ".meta.json") if fs.exists(path + ".meta.json") else {}
        url = str(meta.get("url", src.location))
        if personal := personal_on_page(stored, src.name, name, url, text):
            cutting.personal += personal
            continue
        chunks = chunk_web_sections(src.name, url, text)
        if find_values(url):
            cutting.refused.append(Refusal("chunk", "chunk", src.name, f"{name}.meta.json:1", "url_credential"))
            if any(says_something(c.text) for c in chunks):
                cutting.refused_sources.add(src.name)
            continue
        anchor = Anchor(kind="web", data={"retrieved_at": str(meta.get("retrieved_at", "")), "snapshot": page, "sha256": sha256_text(text)})
        for chunk in cutting.safe(src.name, name, text, chunks):
            cutting.add(src.name, chunk, canonical_json(chunk.locator), anchor)
    cutting.tell_closed(src.name, closed)


def personal_on_page(stored: StoredPieces, source: str, name: str, url: str, text: str) -> list[tuple[str, str, int, str]]:
    """The personal data that keeps this text of a saved page from being stored. `name`: its file, seen from the knowledge base."""
    if is_code_path(name):
        return []
    # A piece of a web page names its address; an address that holds personal data is not said.
    return stored.personal(source, name if find_personal(url, stored.settings.patterns) else url, text)


def rules_for(pack: Pack, kind: str) -> list[ChunkerRule]:
    """The rules that cut the files of a source of this kind."""
    return [rule for rule in pack.chunkers if rule.source_kind in (kind, pack.adapter_of(kind))]


@dataclass(frozen=True)
class SourceAt:
    """One source at the commit that is read."""

    src: Source
    kind: str  # what reads it, as the pack says
    vcs: VersionControl
    commit: str
    adapters: Mapping[str, EvidenceAdapter]

    def text(self, file: str) -> str:
        return self.vcs.show(self.src, self.commit, file)

    def blob(self, file: str) -> str:
        return self.vcs.blob_sha(self.src, self.commit, file)

    @property
    def definitions(self) -> CodeEvidence:
        return of_code(self.adapters["code"])


def cut_files(
    cutting: Cutting, stored: StoredPieces, src: Source, kind: str, rules: Sequence[ChunkerRule], vcs: VersionControl,
    adapters: Mapping[str, EvidenceAdapter],
) -> None:
    try:
        commit = vcs.head(src)
        files = vcs.list_files(src, commit)
    except (RuntimeError, OSError) as exc:
        if kind == LESSONS:  # one that is closed keeps no other source from being read
            files = stored.documents(src.name) or [src.location.replace("\\", "/").rpartition("/")[2]]
            cutting.unread |= {(src.name, file): str(exc) for file in files}
        else:
            cutting.errors.append(f"source {src.name!r}: {exc}")
        return
    for folder in vcs.closed_folders(src) if hasattr(vcs, "closed_folders") else ():
        cutting.unread[(src.name, f"{folder}/")] = FOLDER_CLOSED
    chosen = [(file, rule) for file in files if (rule := rule_of(file, rules))]
    not_here = {real: IN_THE_CLOUD for file in files if (real := in_the_cloud(file)) and real not in files and rule_of(real, rules)}
    vcs.prefetch(src, commit, [file for file, _ in chosen])
    at = SourceAt(src, kind, vcs, commit, adapters)
    closed: list[str] = []
    _confirm_code(cutting, at, [file for file, rule in chosen if rule.strategy == "code_symbols"])
    for file, rule in one_by_one(chosen, src.name):
        if unsafe_relpath(file):
            cutting.unread[(src.name, file)] = NAME_OF_ANOTHER_PLACE
            continue
        try:
            text = at.text(file)
        except ClosedByName:
            closed.append(file)
            continue
        except (RuntimeError, OSError, ValueError) as exc:
            cutting.unread[(src.name, file)] = why_unreadable(exc)
            continue
        if is_lfs_pointer(text) and stored.had_text(src.name, NAMES_FILE.get(kind, ""), file, text):
            not_here[file] = LFS_POINTER
            continue
        if is_annex_pointer(text):
            not_here[file] = annex_pointer_message(file)
            continue
        _cut_file(cutting, stored, at, file, rule.strategy, text)
    cutting.tell_closed(src.name, closed)
    if kind == LESSONS:
        not_here |= dict.fromkeys(_lessons_away(cutting, stored, src.name, files), FILE_GONE)
    cutting.unread.update({(src.name, file): why for file, why in not_here.items()})


def _lessons_away(cutting: Cutting, stored: StoredPieces, source: str, files: Collection[str]) -> list[str]:
    """A file that is away took no lesson back, unless all of its lessons stand in the others now, as when it was divided into months."""
    here = {json.loads(piece["locator_json"])["section"] for piece in cutting.pieces if piece["source"] == source}
    return [
        file for file in set(stored.documents(source)) - set(files)
        if not here.issuperset(json.loads(piece["locator_json"])["section"] for piece in stored.of(source, file))]


def _confirm_code(cutting: Cutting, at: SourceAt, files: Iterable[str]) -> None:
    """Ask the language servers about all code of the source at once."""
    code: dict[str, str] = {}
    for file in files:
        try:
            code[file] = at.text(file)
        except (RuntimeError, OSError, ValueError):
            continue  # named when it is its turn to be cut
    if code:
        cutting.told += at.definitions.confirm(at.src.name, code)


def _cut_file(cutting: Cutting, stored: StoredPieces, at: SourceAt, file: str, strategy: str, text: str) -> None:
    source = at.src.name
    if at.kind == "doc" and strategy == "markdown_sections" and (same := stored.unchanged(source, file, text, lambda: at.blob(file))):
        cutting.pieces += same
        return
    if strategy != LESSONS and (personal := personal_in(stored, at, file, strategy, text)):
        cutting.personal += personal
        return
    if (chunks := split_file(cutting, at, file, strategy, text)) is None:
        return
    if strategy == LESSONS:
        chunks, personal = lessons_without_personal(stored, source, file, chunks)
        cutting.personal += personal
    if at.kind == "code" and any("path" not in c.locator for c in chunks):
        cutting.errors.append(
            f"source {source!r}: {file} is split by {strategy!r}, which a code "
            "source cannot cite; register markdown folders as a 'doc' source")
        return
    before = len(cutting.pieces)
    for chunk in cutting.safe(source, file, text, chunks):
        locator = Locator(kind=at.kind, data=dict(chunk.locator))
        cutting.add(source, chunk, locator.to_json(), _anchor(at, file, text, chunk, locator))
    if strategy == "code_symbols":
        cutting.moved |= cut_elsewhere(stored.of(source, file), cutting.pieces[before:], text)


def personal_in(stored: StoredPieces, at: SourceAt, file: str, strategy: str, text: str) -> list[tuple[str, str, int, str]]:
    """The personal data that keeps this text of a file from being stored. Code is not looked at."""
    # As the pieces name it: those of web sections name the place of the source and no file.
    document = at.src.location if strategy == "web_sections" else file
    return [] if is_code_path(file) else stored.personal(at.src.name, document, text)


def lessons_without_personal(
    stored: StoredPieces, source: str, file: str, chunks: Iterable[RawChunk],
) -> tuple[list[RawChunk], list[tuple[str, str, int, str]]]:
    """(the lessons without personal data, the lines that hold some). One of them keeps out itself and not the whole file."""
    kept, personal = [], []
    for chunk in chunks:
        found = stored.personal(source, file, chunk.text)
        personal += [(source, file, chunk.locator["line"] + line - 1, kind) for _, _, line, kind in found]
        kept += [] if found else [chunk]
    return kept, personal


def split_file(cutting: Cutting, at: SourceAt, file: str, strategy: str, text: str) -> list[RawChunk] | None:
    """All pieces of this text of a file, before any is looked through. None: `cutting` says why it cannot be split."""
    try:
        defined = at.definitions.defined(file, text) if strategy == "code_symbols" else ()
    except RuntimeError as exc:  # a parser is not installed: the words say how to get it
        cutting.unread[(at.src.name, file)] = str(exc)
        return None
    if strategy == LESSONS:
        read = read_lessons(text.encode("utf-8", "surrogateescape"))
        cutting.told += [f"source {at.src.name!r}: {file}:{one.line}: {one.why}; left out" for one in read.unread if not one.hidden]
        cutting.refused += [Refusal("chunk", "chunk", at.src.name, f"{file}:{one.line}", one.hidden) for one in read.unread if one.hidden]
        return chunk_lessons(at.src.name, file, read.lessons)
    chunks = _split(strategy, at.src, file, text, defined)
    if chunks is None:
        cutting.errors.append(f"unknown chunker strategy: {strategy!r}")
    return chunks


def _split(strategy: str, src: Source, file: str, text: str, defined: Sequence[Defined]) -> list[RawChunk] | None:
    """None for a strategy that nobody knows."""
    match strategy:
        case "markdown_sections":
            return chunk_markdown_sections(src.name, file, text)
        case "list_lines":
            return chunk_list_lines(src.name, file, text)
        case "code_symbols":
            return chunk_code_symbols(src.name, file, text, defined)
        case "law_articles":
            return chunk_law_articles(src.name, file, text)
        case "paper_paragraphs":
            return chunk_paper_paragraphs(src.name, file, text)
        case "web_sections":
            return chunk_web_sections(src.name, src.location, text)
        case "design_units":
            return chunk_design_units(src.name, file, text)
    return None


def _anchor(at: SourceAt, file: str, text: str, chunk: RawChunk, locator: Locator) -> Anchor:
    """What the piece is compared with later, to see whether the original changed."""
    if at.kind == "code":
        digest = hashlib.sha256(chunk.text.encode("utf-8")).hexdigest()
        data = {"commit": at.commit, "blob_sha": at.blob(file), "sha256": digest}
        return Anchor(kind="code", data=with_branch(data, at.vcs.branch_read(at.src)))
    if at.kind == "law":
        return Anchor(kind="law", data={
            "effective_from": str(chunk.locator.get("effective_from", "")),
            "version": str(chunk.locator.get("version", "v1")),
            "sha256": sha256_text(chunk.text)})
    if at.kind == "paper":
        _, version = title_and_version(file, str(at.src.settings.get("version", "v1")))
        return Anchor(kind="paper", data={"version": version, "file": file, "sha256": sha256_text(text)})
    adapter, of_its_text = at.adapters.get(at.kind), Anchor(kind=at.kind, data={"sha256": sha256_text(chunk.text)})
    try:
        return adapter.anchor(at.src, locator) if adapter is not None else of_its_text
    except Exception:  # noqa: BLE001
        return of_its_text


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()
