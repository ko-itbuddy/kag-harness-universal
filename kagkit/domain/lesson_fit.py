"""Which lessons fit the work at hand. The command and the hook ask this one function, so both show the same lessons.

There is no score. A lesson fits by one of the rules of `By`, and the rules stand in the order in which their lessons are shown. A hook loads
this module: it needs the standard library and nothing else.
"""

from __future__ import annotations

import unicodedata
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass
from enum import IntEnum

from kagkit.domain.alignment import content_words, forms, telling
from kagkit.domain.lesson_files import Lesson

# A pasted log may be the work: of a long one its beginning and its end count, and the steps have an end.
MOST_WORK, MOST_STEPS = 8_000, 400_000  # letters, and words looked at
SENTENCE = 40  # words. A line of a log is no sentence, and in a long one any two words stand together
MOST_ALONE = 8  # words of the work that are counted by themselves when nothing fits


class By(IntEnum):
    FILE = 1  # a file of the work is a file of the lesson
    PHRASE = 2  # all words of one of its occasions stand in one sentence of the work
    WORDS = 3  # two of its words that name a subject stand in one sentence of the work
    LETTERS = 4  # the work is one word, and the lesson has its letters


ASKED = tuple(By)  # somebody typed the words to find lessons
REQUEST = (By.FILE, By.PHRASE, By.WORDS)  # what a user asks an AI to do
TOOL = (By.FILE, By.PHRASE)  # an edit or a command, which share many words with every lesson

# What any work and any lesson says: two of these in common say nothing about the subject.
_ANY_WORK = frozenset(
    "add after again all also always and any are ask back because before both but call change check come create did does done each edit else ever every "
    "file files find first fix for from get give goes had has have here into its just keep last let like line look made make many may more most must name "
    "need never new next not nothing now off old once one only open other our out over own part place please put read really run same say see set should "
    "show some still such sure take tell than that the them then there these they thing this those time too try turn two under until update use very was "
    "way well were what when where which while who why will with without word work would write yes you your "
    "가장 각각 값 같은 같이 거의 결과 경우 계속 그냥 그대로 그리고 까지 나중 내용 누가 다른 다시 다음 대로 대신 동안 두번 때문 또는 마다 마지막 만약 많이 먼저 모두 모든 무엇 문제 "
    "미리 바로 반드시 방법 방식 부분 부터 사람 생각 서로 순서 스스로 실제 아니 아래 아직 아침 안에 앞에 앞으로 어떤 얼른 없는 없다 없이 여기 여러 오늘 위에 이미 이번 이상 이유 이제 이후 "
    "있는 있다 있으면 자기 자리 잠깐 전부 전에 정도 정말 제대로 조금 중간 지금 직접 처음 천천히 필요 하나 하면 한번 한다 항상 해야 해서 했다 혹시 확실 후에".split()
)
_OF_ANY_WORK = ("고쳐", "고치", "고친", "고칠", "고침", "만드", "만든", "만들", "바꾸", "바꾼", "바꿀", "바꿔", "보여", "않", "넣")  # with any ending
_DOING = frozenset("변경 사용 수정 시작 실행 완료 작성 작업 적용 진행 처리 추가 필요 확인".split())  # with any ending of 하다 or 되다
_ENDINGS_OF_DOING = frozenset("하한할함합해했되된될됨됩돼됐")


@dataclass(frozen=True)
class Fit:
    lesson: Lesson
    by: By


@dataclass(frozen=True)
class Fitting:
    fits: tuple[Fit, ...]  # those in force, best first
    searched: int  # how many are in force
    overruled: int  # how many fit and are overruled: they are not shown
    alone: tuple[tuple[str, int], ...]  # when nothing fits: words of the work that stand in lessons, and in how many
    cut: bool  # the work was too long to be compared whole


def _parts(path: str) -> list[str]:
    return [p for p in path.strip().replace("\\", "/").split("/") if p not in ("", ".")]


def same_file(one: str, other: str) -> int:
    """How many parts at the end of both paths agree, when the shorter one agrees whole; else 0."""
    a, b = _parts(one), _parts(other)
    short = min(len(a), len(b))
    return short if short and a[-short:] == b[-short:] else 0


def _text(lesson: Lesson) -> str:
    said = " ".join((lesson.sentence, lesson.why, lesson.when, *lesson.files, lesson.held_by))
    return unicodedata.normalize("NFC", said).casefold()


def _stem(word: str) -> str:
    """`저장` for `저장하고` and `저장된`: the noun in front of an ending of 하다 or 되다."""
    return word if word.isascii() else next((word[:n] for n in range(2, len(word)) if word[n] in _ENDINGS_OF_DOING), word)


def _names_a_subject(word: str) -> bool:
    if word.isdigit() or len(word) < (3 if word.isascii() else 2):
        return False
    return not (word in _ANY_WORK or _stem(word) in _DOING or word.startswith(_OF_ANY_WORK))


def _occasions(when: str) -> Iterator[tuple[str, ...]]:
    """The words of each occasion. What stands in brackets explains it, and one word alone is met too often."""
    depth, kept = 0, []
    for c in when:
        depth += c == "("
        if not depth:
            kept.append(c)
        depth -= c == ")" and depth > 0
    for part in "".join(kept).split(","):
        if len(words := telling(content_words(part))) > 1:
            yield tuple(words)


class _Index:
    """Which entries hold which word, so that a sentence costs what it finds and not all lessons.

    Two words meet when they are forms of one English word, or when a Korean one begins with the other: `환불` and `환불받고`."""

    def __init__(self, entries: Iterable[Iterable[str]]) -> None:
        self._whole: dict[str, list[tuple[int, str]]] = defaultdict(list)
        self._begun: dict[str, list[tuple[int, str]]] = defaultdict(list)
        self.steps = 0
        for n, words in enumerate(entries):
            for word in words:
                stem = _stem(word)
                for form in forms(word) if word.isascii() else (stem,):
                    self._whole[form].append((n, word))
                for end in () if word.isascii() else range(2, len(stem)):
                    self._begun[stem[:end]].append((n, word))

    def _found(self, word: str) -> Iterator[list[tuple[int, str]]]:
        stem = _stem(word)
        for form in forms(word) if word.isascii() else (stem[:end] for end in range(2, len(stem) + 1)):
            yield self._whole.get(form, [])
        yield self._begun.get(stem, [])

    def met(self, words: Collection[str]) -> dict[int, int]:
        """Entry -> how many of its words the sentence says, each with a word of its own. Once the steps are used up, what was found till then."""
        pairs: dict[int, tuple[set[str], set[str]]] = {}
        for word in words:
            for found in self._found(word):
                self.steps += len(found) + 1
                if self.steps > MOST_STEPS:
                    break
                for n, own in found:
                    here, theirs = pairs.setdefault(n, (set(), set()))
                    here.add(word)
                    theirs.add(own)
        return {n: min(len(here), len(theirs)) for n, (here, theirs) in pairs.items()}


def _sentences(work: str) -> Iterator[list[str]]:
    for mark in (". ", "?", "!", ";", "。", "…"):
        work = work.replace(mark, "\n")
    seen = set()
    for line in work.split("\n"):
        words = telling(content_words(line))
        for at in range(0, len(words), SENTENCE):
            piece = words[at:at + SENTENCE]
            if len(piece) > 1 and frozenset(piece) not in seen:
                seen.add(frozenset(piece))
                yield piece


def _only_word(work: str) -> str:
    """The one word that the work is, "" for more. `refund.py` is typed as one, and so is a word of a script that `content_words` does not know."""
    words = telling(content_words(work))
    if len(words) != 1:
        words = work.split()
    return words[0].strip(".,:;?!\"'`()") if len(words) == 1 else ""


def _with_letters(word: str, texts: Sequence[str]) -> set[int]:
    """The lessons that have these letters, so that the count is the one of a search in the file. Else those with another form of the word."""
    for form in forms(word):
        if found := {n for n, text in enumerate(texts) if form in text}:
            return found
    return set()


def _in_force(lessons: Sequence[Lesson]) -> dict[int, int | None]:
    """Lesson -> the one that holds in its place, itself where nothing overruled it, None where that one is not here or a circle has none."""
    at = {lesson.id: n for n, lesson in enumerate(lessons)}
    holds: dict[int, int | None] = {}
    for first in range(len(lessons)):
        now: int | None = first
        way = []
        while now is not None and now not in holds:  # each lesson is looked at once, however long the chain is
            way.append(now)
            by = lessons[now].overruled_by
            holds[now] = None if by else now
            now = next((at[one] for one in reversed(by) if one in at), None) if by else now
        for n in way:
            holds[n] = None if now is None else holds[now]
    return holds


def _once(lessons: Iterable[Lesson]) -> list[Lesson]:
    """A sentence that stands in two places is one lesson, and overruled when one of the places says so."""
    there: dict[str, Lesson] = {}
    for lesson in lessons:
        if lesson.sentence not in there or lesson.overruled_by and not there[lesson.sentence].overruled_by:
            there[lesson.sentence] = lesson
    return list(there.values())


def _by_sentences(lessons: Sequence[Lesson], work: str, rules: Collection[By]) -> tuple[list[tuple[int, By]], bool]:
    """The lessons that a sentence of the work finds, and whether the steps were enough."""
    occasions = [(n, words) for n, lesson in enumerate(lessons) for words in _occasions(unicodedata.normalize("NFC", lesson.when))] if By.PHRASE in rules else []
    said = (unicodedata.normalize("NFC", f"{lesson.sentence} {lesson.why} {lesson.when}") for lesson in lessons) if By.WORDS in rules else ()
    by_occasion, by_words = _Index(words for _, words in occasions), _Index(filter(_names_a_subject, telling(content_words(text))) for text in said)
    found = []
    for sentence in _sentences(work):
        found += [(occasions[n][0], By.PHRASE) for n, many in by_occasion.met(sentence).items() if many == len(occasions[n][1])]
        found += [(n, By.WORDS) for n, many in by_words.met([word for word in sentence if _names_a_subject(word)]).items() if many > 1]
        if max(by_occasion.steps, by_words.steps) > MOST_STEPS:
            return found, False
    return found, True


def _alone(lessons: Sequence[Lesson], texts: Sequence[str], work: str) -> Iterator[tuple[str, int]]:
    for word in list(dict.fromkeys(filter(_names_a_subject, telling(content_words(work)))))[:MOST_ALONE]:
        if count := sum(word in text and not lesson.overruled_by for text, lesson in zip(texts, lessons)):
            yield word, count


def fitting(lessons: Iterable[Lesson], work: str, files: Sequence[str] = (), *, rules: Collection[By] = ASKED) -> Fitting:
    """`lessons`: all that apply here, those of the project and those for all projects.

    A lesson that is overruled gives its place to the one that holds now: that one is about the same occasion."""
    there = _once(lessons)
    work = unicodedata.normalize("NFC", work).casefold()
    cut = len(work) > MOST_WORK
    if cut:
        work = f"{work[:MOST_WORK // 2]}\n{work[-(MOST_WORK // 2):]}"
    found, whole = _by_sentences(there, work, rules)
    if By.FILE in rules:
        found += [(n, By.FILE) for n, lesson in enumerate(there) if any(same_file(mine, asked) for mine in lesson.files for asked in files)]
    texts = [_text(lesson) for lesson in there] if By.LETTERS in rules and work.strip() else []
    if texts and (word := _only_word(work)):
        found += [(n, By.LETTERS) for n in _with_letters(word, texts)]

    holds, shown = _in_force(there), dict[int, By]()
    for n, rule in found:
        if (now := holds[n]) is not None:
            shown[now] = min(rule, shown.get(now, rule))
    order = sorted(shown, key=lambda n: there[n].day, reverse=True)
    order.sort(key=lambda n: (shown[n], not there[n].project))
    return Fitting(
        tuple(Fit(there[n], shown[n]) for n in order), sum(not lesson.overruled_by for lesson in there), len({n for n, _ in found if holds[n] != n}),
        tuple(_alone(there, texts, work)) if texts and not order else (), cut or not whole)
