"""Which lessons of the log fit the work at hand, in few words: an AI reads this in the middle of its work."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from kagkit.domain.answer_schema import grade_badge
from kagkit.domain.git_address import on_a_drive
from kagkit.domain.lesson_fit import same_file
from kagkit.domain.signs import is_number

Fact = Mapping[str, Any]
INDEX_LIMIT = 15
CLUSTER_MIN = 3


@dataclass(frozen=True)
class Lessons:
    """All lessons that an answer gives as they stand in the log now; refuted ones and changed lines are not among them."""

    facts: Mapping[str, Fact]
    attrs: Mapping[str, Mapping[str, Any]]
    proposed: Mapping[str, str]  # a lesson that no person confirmed yet -> the one that it wants to correct
    badge: str = "미확인"

    def holds_for(self, one: str) -> str:
        """The lesson that holds in place of this one, which may be itself."""
        seen = {one}
        while True:
            newer = str(self.attrs[one].get("corrected_by") or self.proposed.get(one) or "")
            if newer not in self.facts or newer in seen:
                return one
            seen.add(newer)
            one = newer


def files_of(attrs: Mapping[str, Any]) -> list[str]:
    return [name for part in str(attrs.get("files") or "").split(",") if (name := part.strip())]


def fitting(
    lessons: Lessons, *, project: str = "", files: Sequence[str] = (), found: Sequence[str] | None = None, limit: int | None = None
) -> list[str]:
    """The lessons that hold and fit, best first. `found`: what the words found, best first; None = no words were given.

    A lesson of the project alone does not fit when files or words were named.
    When both files and words match and `limit >= 2`, at least one slot in the first `limit` stays for a word-only match.
    """
    ranks: dict[str, tuple[Any, ...]] = {}
    for one, attrs in lessons.attrs.items():
        if one not in lessons.facts or project and attrs.get("project") != project:
            continue
        near = max((same_file(mine, asked) for mine in files_of(attrs) for asked in files), default=0)
        place = found.index(one) if found is not None and one in found else None
        if (files or found is not None) and not near and place is None:
            continue
        rank = (-near, place if place is not None else len(lessons.attrs), -int(str(attrs.get("day")).replace("-", "")), one)
        holds = lessons.holds_for(one)
        ranks[holds] = min(rank, ranks.get(holds, rank))
    ordered = sorted(ranks, key=lambda i: ranks[i])
    if files and found is not None and limit is not None and limit >= 2:
        file_hits = [i for i in ordered if ranks[i][0] < 0]
        word_only = [i for i in ordered if ranks[i][0] == 0]
        if file_hits and word_only and all(ranks[i][0] < 0 for i in ordered[:limit]):
            kept = [*file_hits[:limit - 1], word_only[0]]
            kept_set = set(kept)
            return [*kept, *(i for i in ordered if i not in kept_set)]
    return ordered


_TURNED = re.compile(r"않|말[고아라]|마라|마세요|금지|(?:^|\s)(?:안|못)(?=\s)|\b(?:not|no|never|without|cannot)\b|n't\b")
_ALIKE = 0.75


def nearly_the_same(one: str, other: str) -> bool:
    """Whether two lessons say the same but for small words. Another number or a "not" more is another lesson, however alike the rest is."""
    a, b = (unicodedata.normalize("NFC", text).casefold() for text in (one, other))
    if any(sorted(sign.findall(a)) != sorted(sign.findall(b)) for sign in (re.compile(r"\d+"), _TURNED)):
        return False
    pairs = [{word[at:at + 2] for word in re.findall(r"\w+", text) for at in range(max(len(word) - 1, 1))} for text in (a, b)]
    return 2 * len(pairs[0] & pairs[1]) >= _ALIKE * (len(pairs[0]) + len(pairs[1])) > 0


_INSIDE = (".internal", ".local", ".corp", ".lan", ".intranet", ".home.arpa")  # how names of servers end that only one network knows


def names_a_place(text: str) -> bool:
    """Whether a text names a folder of a computer or a server. The path of a file inside its repository is none."""
    for given in text.replace("->", " ").split():
        word = given.strip("\"'`()[]{}<>,;")
        if "://" in word or "@" in word.strip("@") or on_a_drive(word) or word.startswith("\\\\"):
            return True
        for part in word.replace("=", ":").split(":"):
            if len(part) > 1 and part.startswith(("/", "~/", "../")) or _is_a_number_of_a_server(part):
                return True
            if any(f"{end}/" in f"{part.casefold()}/" for end in _INSIDE):
                return True
    return False


def _is_a_number_of_a_server(word: str) -> bool:
    parts = word.split("/")[0].split(".")
    return len(parts) == 4 and all(is_number(part) and int(part) < 256 for part in parts)


def _words(text: object) -> str:
    return " ".join(str(text or "").split())


def render(lessons: Lessons, chosen: Collection[str], notes: Mapping[str, Sequence[str]]) -> list[str]:
    """Two lines for a lesson, and one for each that it corrects, that wants to correct it, or that a reader must know."""
    lines = []
    for one in chosen:
        fact, attrs = lessons.facts[one], lessons.attrs[one]
        place = next((str(pin.get("locator") or "") for pin in fact.get("evidence") or []), "")
        lines.append(
            f"- {_words(attrs.get('next_time'))} `{grade_badge(fact, lessons.badge)}` `{one}` ({place.split('#')[0]}:{place.rpartition(':')[2]})")
        when = f"; 언제: {_words(attrs['applies_when'])}" if attrs.get("applies_when") else ""
        lines.append(f"  [{_words(attrs.get('project'))}] 일어난 일: {_words(attrs.get('happened'))}{when}")
        lines += [f"  {_words(note)}" for note in notes.get(one, ())]
        for other in lessons.facts:
            if other != one and lessons.holds_for(other) == one:
                by_an_ai = lessons.facts[other].get("confidence") == "confirmed"
                grade = grade_badge(lessons.facts[other], lessons.badge) if by_an_ai else lessons.badge
                said = f"고치자는 제안, {grade}" if other in lessons.proposed else "바로잡기 전"
                lines.append(f"  {said}: {_words(lessons.attrs[other].get('next_time'))} `{other}`")
    return lines


def render_index(lessons: Lessons, remaining: Sequence[str], limit: int = INDEX_LIMIT) -> list[str]:
    """Compact one-line index of additional matched lessons beyond the full top entries."""
    lines: list[str] = []
    for one in remaining[:limit]:
        attrs = lessons.attrs[one]
        title = _words(attrs.get("next_time"))
        if len(title) > 60:
            title = title[:57].rstrip() + "..."
        proj = _words(attrs.get("project"))
        files = ", ".join(files_of(attrs)[:2])
        where = f"{proj}: {files}" if files else proj
        lines.append(f"  - [{where}] {title} `{one}`")
    if extra := len(remaining) - limit:
        if extra > 0:
            lines.append(f"  ... {extra} more not indexed")
    return lines


def clusters(lessons: Lessons, *, project: str = "", min_count: int = CLUSTER_MIN) -> list[tuple[str, int, tuple[str, ...]]]:
    """Files and projects with at least `min_count` active lessons (graduation candidates)."""
    buckets: dict[str, list[str]] = {}
    seen_holding: set[str] = set()
    for one, attrs in lessons.attrs.items():
        if one not in lessons.facts or project and attrs.get("project") != project:
            continue
        holding = lessons.holds_for(one)
        if holding != one or holding in seen_holding:
            continue
        seen_holding.add(holding)
        if proj := _words(attrs.get("project")):
            buckets.setdefault(f"project:{proj}", []).append(holding)
        for path in dict.fromkeys(files_of(attrs)):
            buckets.setdefault(f"file:{path}", []).append(holding)
    found = [(key, len(ids), tuple(sorted(ids))) for key, ids in buckets.items() if len(ids) >= min_count]
    return sorted(found, key=lambda item: (-item[1], item[0]))


def render_clusters(found: Sequence[tuple[str, int, Sequence[str]]]) -> list[str]:
    if not found:
        return ["no lesson clusters (need >=3 active lessons per file or project)"]
    lines = []
    for key, count, ids in found:
        shown_ids = ", ".join(ids[:5])
        more = f", +{len(ids) - 5}" if len(ids) > 5 else ""
        lines.append(f"- {key}: {count} lessons ({shown_ids}{more}) -> candidate to graduate into a rule or skill")
    return lines
