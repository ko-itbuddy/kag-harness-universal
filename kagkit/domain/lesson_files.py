"""A file of lessons, read from its bytes, and changed so that every other byte stays.

    - Try a week with a public holiday first
      because: [overruled by 9c01ab] the refund day was one day short. files: src/refund.py. when: refund day, holidays. held by: payments · 2026-12-14 · used 1

`때:` is `when:`, and `반영:` is `held by:`, the skill or rule that has the lesson too. A person may write such a file by hand, so whatever
looks like a lesson and cannot be read is told with its line. A hook loads this module: it needs the standard library and nothing else.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from kagkit.domain.redaction import find_values
from kagkit.domain.signs import is_date, is_hex, is_number

# Foreign text decides how much work this is, so it is read up to here, and the rest is told.
MOST_BYTES, MOST_LINES, LONGEST_LINE = 4_000_000, 40_000, 4_000
MOST_SAID = 300  # letters of a sentence, and of a reason, that is written here: one lesson always has room in an answer
ID_LETTERS = 6
LESSONS = "lessons"  # a kind of source and what reads it: no pack may give the name to one without the other
NOT_PRIVATE = "only a knowledge base that says it is private may read files of lessons, and this one does not say it"
_MOST_USED = 999_999_999
_REASON, _OVERRULED, _USED = "because:", "[overruled by ", " · used "
_MARKS = {"files:": "files", "when:": "when", "때:": "when", "held by:": "held_by", "반영:": "held_by"}
_BEFORE_A_MARK = frozenset(".!?。…)]\"'`”’」")  # `실패할 때: 다시` and `two files: a and b` are words of the reason


class WrongLesson(ValueError):
    """A lesson that cannot be read or written, and why. The text itself is never in the message; `hidden`: the kind of password or key in it."""

    def __init__(self, why: str, hidden: str = "") -> None:
        super().__init__(why)
        self.hidden = hidden


@dataclass(frozen=True)
class Lesson:
    id: str
    sentence: str
    why: str = ""
    day: str = ""
    files: tuple[str, ...] = ()
    when: str = ""  # occasions, parted by commas
    held_by: str = ""
    overruled_by: tuple[str, ...] = ()
    used: int = 0
    by_user: bool = False
    raw: str = ""  # as it stands there, for whoever shows it
    line: int = 0
    place: str = ""
    project: str = ""  # "" = for all projects

    @property
    def to_hash(self) -> str:
        """What it says without the count: used once more is the same lesson."""
        said, _, _ = self.raw.rpartition(_USED)
        return said + " · user" if self.by_user else said


@dataclass(frozen=True)
class Unread:
    line: int
    why: str
    hidden: str = ""  # the kind of password or key that it holds


@dataclass(frozen=True)
class LessonFile:
    lessons: tuple[Lesson, ...]
    unread: tuple[Unread, ...]


def is_lesson_file(name: str) -> bool:
    """`lessons.md`, or a file for each month such as `2026-12.md`. Whatever else lies in a registered folder is not opened."""
    month = name.removesuffix(".md")
    return name == "lessons.md" or month != name and is_date(f"{month}-01")


def lesson_id(sentence: str) -> str:
    """The marks in skills and in `[overruled by ..]` name a lesson by it."""
    return hashlib.sha1(sentence.strip().encode("utf-8", "surrogateescape"), usedforsecurity=False).hexdigest()[:ID_LETTERS]


def _as_said(sentence: str) -> str:
    return lesson_id(" ".join(sentence.split()))


def copies(said: Mapping[str, str], lessons: Iterable[Lesson]) -> dict[str, str]:
    """Which lines of the log only repeat a lesson of a file: line -> id of that lesson. `said`: line -> what it says to do next time.

    `lessons`: all of the files that were read, also the overruled ones, or a copy would bring those back. Nobody stores this: with the
    file away its copy is the only one that can be read.
    """
    here = {_as_said(one.sentence): one.id for one in lessons}
    return {line: here[key] for line, sentence in said.items() if (key := _as_said(sentence)) in here}


def _is_reason(line: str) -> bool:
    return line[:1] in (" ", "\t") and line.lstrip(" \t").startswith(_REASON)


def _refuse_strange(line: str) -> None:
    if len(line) > LONGEST_LINE:
        raise WrongLesson(f"a line is longer than {LONGEST_LINE} letters")
    if line.isprintable():
        return
    if any("\udc80" <= c <= "\udcff" for c in line):
        raise WrongLesson("it is not written in UTF-8")
    if any(c < " " and c != "\t" or "\x7f" <= c < "\xa0" for c in line):
        raise WrongLesson("it holds a control character")


def _parts(reason: str) -> tuple[str, dict[str, str]]:
    """The reason alone, and what stands behind each mark. The last mark of a kind counts; one before it is a word of the text."""
    found = sorted(
        (at, mark) for mark in _MARKS for at in _places(reason, mark)
        if at == 0 or at > 1 and reason[at - 1] == " " and reason[at - 2] in _BEFORE_A_MARK)
    said: dict[str, str] = {}
    end = len(reason)
    for at, mark in reversed(found):
        if _MARKS[mark] in said:
            break
        said[_MARKS[mark]] = reason[at + len(mark):end].strip().rstrip(" .")
        end = at
    return reason[:end].rstrip(" ."), said


def _places(text: str, mark: str) -> list[int]:
    found, at = [], text.find(mark)
    while at >= 0:
        found.append(at)
        at = text.find(mark, at + len(mark))
    return found


def _overruled(reason: str) -> tuple[tuple[str, ...], str]:
    if not reason.startswith(_OVERRULED):
        return (), reason
    names, closed, rest = reason.removeprefix(_OVERRULED).partition("]")
    ids = tuple(name.strip() for name in names.split(","))
    if not closed or not all(is_hex(one, ID_LETTERS) for one in ids):
        raise WrongLesson("`[overruled by ..]` names no lesson")
    return ids, rest.strip()


def _lesson(line: str, below: str) -> Lesson:
    _refuse_strange(line)
    _refuse_strange(below)
    sentence = line[2:].strip()
    said, _, count = below.strip().rpartition(_USED)
    reason, _, day = said.rpartition(" · ")
    used = count.removesuffix(" · user")
    if not sentence:
        raise WrongLesson("it says nothing")
    if not is_number(used, 9) or not is_date(day):
        raise WrongLesson("its second line does not end with ` · 2026-01-31 · used 0`")
    raw = f"{line.rstrip()}\n{below.rstrip()}"
    if found := find_values(raw):
        raise WrongLesson(f"it holds what looks like a password or a key ({found[0].kind})", found[0].kind)
    by, reason = _overruled(reason.removeprefix(_REASON).strip())
    why, marked = _parts(reason)
    files = tuple(name for part in marked.get("files", "").split(",") if (name := part.strip()))
    return Lesson(
        lesson_id(sentence), sentence, why, day, files, marked.get("when", ""), marked.get("held_by", ""), by, int(used), count != used, raw)


def _lines(data: bytes) -> tuple[list[str], str]:
    """The lines that are read, and why the rest is not."""
    if b"\0" in data[:MOST_BYTES]:
        return [], "the file is no text in UTF-8"
    head = data if len(data) <= MOST_BYTES else data[:data.rfind(b"\n", 0, MOST_BYTES) + 1]
    lines = head.decode("utf-8", "surrogateescape").removeprefix("\ufeff").split("\n", MOST_LINES)
    if not lines[-1]:
        lines.pop()  # nothing stands behind the last line end
    rest = f"the file is longer than {MOST_LINES} lines or {MOST_BYTES} bytes" if len(head) < len(data) or len(lines) > MOST_LINES else ""
    return [line.removesuffix("\r") for line in lines[:MOST_LINES]], rest


def read_lessons(data: bytes, *, place: str = "", project: str = "") -> LessonFile:
    lines, rest = _lines(data)
    lessons, unread, at = [], [], 0
    while at < len(lines):
        line, number = lines[at], at + 1
        at += 1
        if line.startswith("- ") and at < len(lines) and _is_reason(lines[at]):
            try:
                lessons.append(replace(_lesson(line, lines[at]), line=number, place=place, project=project))
            except WrongLesson as exc:
                unread.append(Unread(number, str(exc), exc.hidden))
            at += 1
        elif line.startswith("- "):
            unread.append(Unread(number, "no line `because:` stands below it"))
        elif _is_reason(line):
            unread.append(Unread(number, "no lesson stands above this `because:`"))
    if rest:
        unread.append(Unread(len(lines) + 1, f"{rest}; from here on nothing was read"))
    return LessonFile(tuple(lessons), tuple(unread))


def new_lesson(
    sentence: str, why: str, day: str, *, files: tuple[str, ...] = (), when: str = "", held_by: str = "", by_user: bool = False
) -> Lesson:
    """A lesson in its written form. It is read again at once, so nothing is written that would be read as something else."""
    sentence, why, when, held_by = (" ".join(text.split()) for text in (sentence, why, when, held_by))
    files = tuple(" ".join(name.split()) for name in files)
    if not sentence or not why:
        raise WrongLesson("a lesson needs a sentence and a reason")
    if max(len(sentence), len(why)) > MOST_SAID:
        raise WrongLesson(f"the sentence and the reason have at most {MOST_SAID} letters each")
    korean = any("가" <= c <= "힣" for c in sentence + why)
    marked = [("files:", ", ".join(files)), ("때:" if korean else "when:", when), ("반영:" if korean else "held by:", held_by)]
    reason = why
    for mark, text in marked:
        if text:
            reason += f"{' ' if reason[-1] in _BEFORE_A_MARK else '. '}{mark} {text}"
    lesson = _lesson(f"- {sentence}", f"  {_REASON} {reason} · {day}{_USED}0{' · user' if by_user else ''}")
    given = (sentence, why.rstrip(" ."), files, when.rstrip(" ."), held_by.rstrip(" ."), ())
    if given != (lesson.sentence, lesson.why, lesson.files, lesson.when, lesson.held_by, lesson.overruled_by):
        raise WrongLesson("a text would be read as something else: it begins with `[overruled by`, has a mark such as `files:` or `when:` "
                          "behind a full stop, or a file has a comma in its name")
    return lesson


def _named(data: bytes, one: str) -> list[Lesson]:
    found = [lesson for lesson in read_lessons(data).lessons if lesson.id == one]
    if not found:
        raise WrongLesson(f"no lesson here has the id {one}")
    if len({lesson.sentence for lesson in found}) > 1:
        raise WrongLesson(f"different lessons have the id {one} (lines {', '.join(str(lesson.line) for lesson in found)}): reword one of them")
    return found


def with_lesson(data: bytes, lesson: Lesson) -> bytes:
    """The file with this lesson behind all that stands there, in the line ends of the file."""
    if b"\0" in data:
        raise WrongLesson("the file is no text in UTF-8")
    if there := next((old for old in read_lessons(data).lessons if old.id == lesson.id), None):
        raise WrongLesson(f"a lesson with the id {lesson.id} stands in line {there.line} already")
    last = data.rfind(b"\n")
    end = b"\r\n" if last > 0 and data[last - 1:last] == b"\r" else b"\n"
    written = lesson.raw.encode("utf-8").replace(b"\n", end)
    if data and last != len(data) - 1:
        return data + end + written
    return data + written + end


def with_overruled(data: bytes, old: str, by: str) -> bytes:
    """The file with the lesson `old` marked as overruled by the lesson `by`. A lesson that was overruled before keeps both names."""
    if old == by or not is_hex(by, ID_LETTERS):
        raise WrongLesson("a lesson is overruled by another one, which is named by its id")
    known = {lesson.id: lesson.overruled_by for lesson in read_lessons(data).lessons}
    ahead, seen = [by], set[str]()
    while ahead:
        if (one := ahead.pop()) == old:
            raise WrongLesson(f"{by} is itself overruled by {old}")
        if one not in seen:
            seen.add(one)
            ahead += known.get(one, ())
    lines = data.split(b"\n")
    for lesson in _named(data, old):
        if by in lesson.overruled_by:
            continue
        front, mark, rest = lines[lesson.line].partition(_REASON.encode())
        if lesson.overruled_by:
            names, close, rest = rest.partition(b"]")
            lines[lesson.line] = front + mark + names + f", {by}".encode() + close + rest
        else:
            lines[lesson.line] = front + mark + f" {_OVERRULED}{by}]".encode() + (b"" if rest.startswith(b" ") else b" ") + rest
    return b"\n".join(lines)


def with_one_more_use(data: bytes, one: str) -> bytes:
    """The file after the same lesson was learned once more: the first place that says it counts one up."""
    lesson = _named(data, one)[0]
    lines = data.split(b"\n")
    front, mark, rest = lines[lesson.line].rpartition(_USED.encode())
    digits = len(rest) - len(rest.lstrip(b"0123456789"))
    lines[lesson.line] = front + mark + str(min(lesson.used + 1, _MOST_USED)).encode() + rest[digits:]
    return b"\n".join(lines)
