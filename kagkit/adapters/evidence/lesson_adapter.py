"""Lessons of a file, each cited by its id and its line: `lessons.md#4368fe:7`. No git is started for them."""

from __future__ import annotations

from typing import Any

from kagkit.adapters.evidence.doc_adapter import DocEvidenceAdapter
from kagkit.adapters.lesson_folder import OUTSIDE, LessonFolder, LessonsNotRead
from kagkit.domain.chunking import RawChunk, chunk_lessons
from kagkit.domain.lesson_files import LESSONS, read_lessons
from kagkit.domain.model import Anchor, CachePolicy, Drift, DriftStatus, Locator, Source
from kagkit.domain.source_date import WITHOUT_GIT, SourceDate, unknown


class LessonsAdapter(DocEvidenceAdapter):
    kind = LESSONS
    number = "line"

    def __init__(self, folder: LessonFolder) -> None:
        super().__init__()
        self.folder = folder

    def cut(self, source: str, doc_id: str, text: str) -> list[RawChunk]:
        return chunk_lessons(source, doc_id, read_lessons(text.encode("utf-8", "surrogateescape")).lessons)

    def current_revision(self, src: Source, doc_id: str) -> str | None:
        return None

    def _doc_path(self, src: Source, doc_id: str) -> Any:
        raise LessonsNotRead(OUTSIDE)  # only `folder` opens a file

    def _load_raw_doc(self, src: Source, doc_id: str, revision: str | None = None) -> str:
        return self.folder.show(src, "", doc_id)

    def _place_by_line(self, *_: Any) -> None:
        return None

    def is_current(self, src: Source, loc: Locator, anc: Anchor) -> Drift:
        found = super().is_current(src, loc, anc)
        if found.status != DriftStatus.CHANGED:
            return found
        doc_id, one = str(loc.data["doc_id"]), str(loc.data["section"])
        _, blocks = self._load_chunks(src, doc_id)
        if any(section == one for section, _ in blocks.by_place):
            return found
        return Drift(status=DriftStatus.GONE, detail=f"{doc_id} holds no lesson {one} that can be read")

    def outdated_since(self, src: Source, loc: Locator, anc: Anchor) -> str:
        return ""

    def text_then(self, src: Source, loc: Locator, anc: Anchor) -> tuple[str, str] | None:
        return None

    def source_dates(self, src: Source, cited: list[tuple[Locator, Anchor]]) -> list[SourceDate]:
        return [unknown(WITHOUT_GIT)] * len(cited)

    def cache_policy(self, src: Source, loc: Locator) -> CachePolicy:
        return CachePolicy(allowed=False, reason="a lesson is read from its file each time")

    def state(self, src: Source) -> str | None:
        try:
            return self.folder.head(src)
        except OSError:
            return None

    def part_states(self, src: Source, parts: dict[str, list[dict[str, Any]]], since: str | None) -> dict[str, str]:
        found = {}
        for doc_id in parts:
            try:
                found[doc_id] = self.folder.blob_sha(src, "", doc_id)
            except OSError:
                continue
        return found
