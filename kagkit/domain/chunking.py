"""Deterministic text/code/regulation/paper/web chunkers with stable chunk IDs."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from kagkit.domain.design_unit import parse_unit_markdown
from kagkit.domain.lesson_files import Lesson
from kagkit.domain.markdown import Heading, Outline, headings_by_line, outline_of


@dataclass(frozen=True)
class RawChunk:
    chunk_id: str
    locator: dict[str, Any]
    parent_id: str | None
    text: str
    lines: range = range(0)  # where a passage of Markdown stands; a place is not recorded by it


def stable_chunk_id(source: str, locator_hint: str, text: str) -> str:
    h = hashlib.sha256()
    h.update(source.encode("utf-8"))
    h.update(b"\0")
    h.update(locator_hint.encode("utf-8"))
    h.update(b"\0")
    h.update(text.strip().encode("utf-8"))
    return f"chk.{h.hexdigest()[:16]}"


def says_something(text: str | None) -> bool:
    """No for a text that is missing (None). A rule, a table's separator line or bare punctuation is a paragraph to count, but nothing to find or show."""
    return text is not None and any(ch.isalnum() for ch in text)


def chunk_markdown_sections(source: str, doc_id: str, text: str, outline: Outline | None = None) -> list[RawChunk]:
    """Split markdown into heading-scoped paragraph chunks. Each line that is no heading and not empty stands in one."""
    return _sections(source, doc_id, text, (outline or outline_of(text)).headings)


def places_by_line(source: str, doc_id: str, text: str) -> dict[tuple[str, int, str], dict[str, Any]]:
    """(section, paragraph, text) of a passage, where each line with a # counts as a heading -> where that passage stands.

    A place recorded below a comment in a block of code names that comment. It is the same passage only when the
    document has its text as often both ways.
    """
    def by_text(chunks: list[RawChunk]) -> dict[str, list[dict[str, Any]]]:
        found: dict[str, list[dict[str, Any]]] = {}
        for chunk in chunks:
            found.setdefault(chunk.text, []).append(chunk.locator)
        return found

    now = by_text(chunk_markdown_sections(source, doc_id, text))
    return {
        (before["section"], before["paragraph"], words): after
        for words, places in by_text(_sections(source, doc_id, text, headings_by_line(text))).items()
        if len(places) == len(now.get(words, ()))
        for before, after in zip(places, now[words], strict=True)
    }


def _sections(source: str, doc_id: str, text: str, headings_at: Mapping[int, Heading]) -> list[RawChunk]:
    lines = text.replace("\r\n", "\n").split("\n")
    heading_until = 0
    headings: list[str] = []
    chunks: list[RawChunk] = []
    para_lines: list[str] = []
    para_idx = para_start = 0

    def flush() -> None:
        nonlocal para_lines, para_idx
        body = "\n".join(para_lines).strip()
        here = range(para_start, para_start + len(para_lines))  # its lines follow each other
        para_lines = []
        if not body:
            return
        para_idx += 1
        sec_path = " > ".join(headings) if headings else "root"
        loc = {"doc_id": doc_id, "section": sec_path, "paragraph": para_idx}
        cid = stable_chunk_id(source, f"{doc_id}#{sec_path}:{para_idx}", body)
        chunks.append(RawChunk(chunk_id=cid, locator=loc, parent_id=None, text=body, lines=here))

    for number, line in enumerate(lines, start=1):
        if heading := headings_at.get(number):
            flush()
            headings = [*headings[: heading.level - 1], heading.title]
            para_idx = 0
            heading_until = heading.last
        elif number <= heading_until:
            continue
        elif not line.strip():
            flush()
        else:
            para_start = para_start if para_lines else number
            para_lines.append(line)
    flush()
    return chunks


def chunk_list_lines(source: str, doc_id: str, text: str) -> list[RawChunk]:
    """Like `chunk_markdown_sections`, but one item of a list is one block, and a block is named by its first line.

    What stands below an item without an empty line between belongs to it, also a list of its own that is indented.
    The id of a block does not hold its line, so a new line above it leaves it as it is.
    """
    headings: list[tuple[int, str]] = []
    chunks: list[RawChunk] = []
    block: list[str] = []
    start = item_until = heading_until = 0

    def flush(before: int) -> None:
        nonlocal block
        body = "\n".join(block).strip()
        block = []
        if not body:
            return
        section = " > ".join(title for _, title in headings) or "root"
        place: dict[str, Any] = {"doc_id": doc_id, "section": section, "line": start}
        if before - 1 > start:
            place["line_end"] = before - 1
        chunks.append(RawChunk(stable_chunk_id(source, f"{doc_id}#{section}", body), place, None, body))

    outline = outline_of(text)
    lines = text.removeprefix("\ufeff").replace("\r\n", "\n").split("\n")
    for number, line in enumerate(lines, start=1):
        if heading := outline.headings.get(number):
            flush(number)
            headings = [*(h for h in headings if h[0] < heading.level), (heading.level, heading.title)]
            heading_until = heading.last
        if number <= heading_until:
            continue
        item = outline.items.get(number, 0)
        # Below plain text an indented item belongs to it, below an item each one that is not inside of it stands alone.
        alone = item > 0 and number > item_until and (item_until > 0 or not line[:1].isspace())
        if alone or not line.strip() and number not in outline.fenced:
            flush(number)
        if block or line.strip():
            if not block:
                start, item_until = number, item
            block.append(line)
    flush(len(lines) + 1)
    return chunks


def chunk_lessons(source: str, doc_id: str, lessons: Iterable[Lesson]) -> list[RawChunk]:
    """One passage for each lesson, below its id. How often it was used is no part of it, and its line none of the name of the passage."""
    return [
        RawChunk(
            stable_chunk_id(source, f"{doc_id}#{one.id}", one.to_hash),
            {"doc_id": doc_id, "section": one.id, "line": one.line, "line_end": one.line + 1}, None, one.to_hash)
        for one in lessons]


@dataclass(frozen=True)
class Defined:
    """A function or class of a file, as the parser of its language found it. Lines count from 1."""

    name: str  # `Outer.save(String)`
    line: int  # the first one, with its decorators and the comments directly above it
    line_end: int
    piece: bool  # a piece of the file begins with it
    name_line: int


def code_lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").split("\n")


def text_of_lines(lines: Sequence[str], first: int, last: int) -> str:
    """The text of a piece of code as it stands there: its hash is compared with these lines."""
    return "\n".join(lines[first - 1 : last])


def chunk_code_symbols(source: str, rel_path: str, text: str, defined: Sequence[Defined]) -> list[RawChunk]:
    """Cut a file where its definitions begin. Each line stands in one piece; only empty lines at the ends of a piece are in none.

    What stands above the first definition, or in a file without one, is a piece without a symbol.
    """
    lines = code_lines(text)
    starts: dict[int, str | None] = {}
    for one in sorted((d for d in defined if d.piece), key=lambda d: d.line):
        starts.setdefault(one.line, one.name)
    starts = {1: None, **starts} if 1 not in starts else starts
    chunks: list[RawChunk] = []
    for (first, symbol), end in zip(starts.items(), [*(line - 1 for line in list(starts)[1:]), len(lines)], strict=True):
        while first <= end and not lines[first - 1].strip():
            first += 1
        while end > first and not lines[end - 1].strip():
            end -= 1
        if first > end:
            continue
        body = text_of_lines(lines, first, end)
        place = {"path": rel_path, "line": first, "line_end": end, "symbol": symbol}
        chunks.append(RawChunk(stable_chunk_id(source, f"{rel_path}:{symbol or 'module'}", body), place, None, body))
    return chunks


_ACT_HEADER_RE = re.compile(r"^#(?!#)\s*(.+?)\s*$")
_EFFECTIVE_RE = re.compile(r"effective_from\s*[:=]\s*(\d{4}-\d{2}-\d{2})")
_VERSION_RE = re.compile(r"version\s*[:=]\s*([A-Za-z0-9._-]+)")
_ARTICLE_RE = re.compile(r"^##\s*(제\d+조(?:의\d+)?)\s*(?:\(([^)]*)\)|(.*?))?\s*$")


def chunk_law_articles(source: str, act_file: str, text: str) -> list[RawChunk]:
    """Chunk Korean regulation/law markdown into article chunks."""
    lines = text.replace("\r\n", "\n").split("\n")
    act = act_file.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    effective_from = ""
    version = "v1"
    for line in lines[:10]:
        me = _EFFECTIVE_RE.search(line)
        if me:
            effective_from = me.group(1)
        mv = _VERSION_RE.search(line)
        if mv:
            version = mv.group(1)
        mh = _ACT_HEADER_RE.match(line)
        if mh:
            act = mh.group(1).strip()

    articles: list[tuple[str, str, int, list[str]]] = []
    cur_art = ""
    cur_title = ""
    cur_start = 1
    cur_lines: list[str] = []

    def flush() -> None:
        nonlocal cur_lines
        if cur_art:
            body = "\n".join(cur_lines).strip()
            if body:
                articles.append((cur_art, cur_title, cur_start, [body]))
        cur_lines = []

    for idx, line in enumerate(lines, start=1):
        ma = _ARTICLE_RE.match(line)
        if ma:
            flush()
            cur_art = ma.group(1).strip()
            cur_title = (ma.group(2) or ma.group(3) or "").strip()
            cur_start = idx
            cur_lines = [line]
        elif cur_art:
            cur_lines.append(line)
    flush()

    chunks: list[RawChunk] = []
    for art, title, _, body_list in articles:
        body = "\n".join(body_list).strip()
        loc = {
            "act": act,
            "article": art,
            "clause": 1,
            "item": "",
            "file": act_file,
            "title": title,
            "effective_from": effective_from,
            "version": version,
        }
        cid = stable_chunk_id(source, f"{act_file}:{art}:{effective_from}:{version}", body)
        chunks.append(RawChunk(chunk_id=cid, locator=loc, parent_id=None, text=body))
    return chunks


def chunk_paper_paragraphs(source: str, paper_id: str, text: str) -> list[RawChunk]:
    """Chunk extracted paper text marked with `[[page N]]` markers into paragraphs."""
    page = 1
    para = 0
    chunks: list[RawChunk] = []
    buf: list[str] = []

    def flush() -> None:
        nonlocal buf, para
        body = "\n".join(buf).strip()
        buf = []
        if not body:
            return
        para += 1
        loc = {"doi": paper_id, "page": page, "paragraph": para}
        cid = stable_chunk_id(source, f"{paper_id}:p{page}:para{para}", body)
        chunks.append(RawChunk(chunk_id=cid, locator=loc, parent_id=None, text=body))

    for line in text.replace("\r\n", "\n").split("\n"):
        mp = re.match(r"^\[\[page\s+(\d+)\]\]$", line.strip(), re.IGNORECASE)
        if mp:
            flush()
            page = int(mp.group(1))
            para = 0
        elif not line.strip():
            flush()
        else:
            buf.append(line)
    flush()
    return chunks


def chunk_web_sections(source: str, url: str, text: str) -> list[RawChunk]:
    """Chunk a committed web text snapshot into paragraph chunks with text fragments."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text.replace("\r\n", "\n")) if p.strip()]
    chunks: list[RawChunk] = []
    for p in paras:
        fragment = " ".join(p.split())[:80]
        loc = {"url": url, "fragment": fragment}
        cid = stable_chunk_id(source, f"{url}#{fragment}", p)
        chunks.append(RawChunk(chunk_id=cid, locator=loc, parent_id=None, text=p))
    return chunks


def chunk_design_units(source: str, rel_path: str, text: str) -> list[RawChunk]:
    """Chunk a `.unit.md` design/Figma unit file into a single deterministic unit chunk."""
    fallback_id = rel_path.rsplit("/", 1)[-1].split(".", 1)[0]
    spec = parse_unit_markdown(text, fallback_unit_id=fallback_id)
    chunk_text = f"# {spec.title}\n{spec.body}".strip() if spec.title else spec.body.strip()
    if not chunk_text:
        return []
    loc = {
        "file": rel_path,
        "unit_id": spec.unit_id,
        "unit_kind": spec.unit_kind,
        "connector": spec.connector,
        "origin_url": spec.origin_url,
        "file_key": spec.file_key,
        "node_id": spec.node_id,
        "page_id": spec.page_id,
        "ticket_key": spec.ticket_key,
        "ticket_status": spec.ticket_status,
    }
    cid = stable_chunk_id(source, f"{rel_path}:{spec.unit_id}", chunk_text)
    return [RawChunk(chunk_id=cid, locator=loc, parent_id=None, text=chunk_text)]
