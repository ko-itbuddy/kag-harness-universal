"""Which lessons fit the work: invented lessons and requests in Korean and English, and requests that must find nothing."""

from __future__ import annotations

import subprocess
import sys
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import tests  # noqa: E402, F401 - settings of its own
from kagkit.domain import lesson_fit  # noqa: E402
from kagkit.domain.lesson_files import Lesson, lesson_id, read_lessons  # noqa: E402
from kagkit.domain.lesson_fit import REQUEST, TOOL, By, fitting, same_file  # noqa: E402
from tests.effort import grows_with_the_size_only, steps  # noqa: E402

LESSONS = """\
- 공휴일이 든 주로 먼저 시험한다
  because: 환불 기한이 하루 짧았다. files: src/refund.py. 때: 날짜 계산, 환불 기한 · 2026-12-01 · used 0
- 쿠폰은 주문 하나에 한 장만 쓰이는지 확인한다
  because: 같은 쿠폰이 두 번 빠졌다. 때: 쿠폰 적용, 할인 금액 · 2026-12-02 · used 0
- 메일을 보내기 전에 받는 사람 수를 화면에 보여 준다
  because: 시험용 메일이 모든 회원에게 나갔다. 때: 메일 발송, 회원에게 알림 · 2026-12-03 · used 0
- 재고는 창고에서 나간 뒤가 아니라 주문할 때 줄인다
  because: 마지막 한 개가 두 사람에게 팔렸다. files: src/stock.py. 때: 재고 수량, 주문 저장 · 2026-12-04 · used 0
- 새 화면은 글자를 크게 한 휴대폰으로도 연다
  because: 결제 버튼이 화면 밖으로 밀렸다. 때: 화면 추가, 버튼 위치 · 2026-12-05 · used 0
- 영수증 번호는 데이터베이스가 정하게 한다
  because: 서버 두 대가 같은 번호를 만들었다. 때: 영수증 번호, 번호 매기기 · 2026-12-06 · used 0
- 외부 결제사의 응답은 열 초까지만 기다린다
  because: 결제사가 멈추자 가게 전체가 멈췄다. 때: 결제 연동, 외부 호출 · 2026-12-07 · used 0
- Round the total once, at the very end
  because: each line was rounded and the invoice was one cent off. files: src/invoice.py. when: invoice total, tax rounding · 2026-12-08 · used 0
- Keep the old column until every server runs the new version
  because: the deploy ran for ten minutes and the old servers failed to write. when: drop a column, database migration · 2026-12-09 · used 0
- Log the id of an order, never the address of a customer
  because: a support export carried home addresses. when: add logging, support export · 2026-12-10 · used 0
- Search in small letters on both sides
  because: "Tea" was not found for "tea". when: product search, search filter · 2026-12-11 · used 0
- Compare prices as whole cents
  because: 0.1 + 0.2 was not 0.3 in the cart. when: price comparison, cart total · 2026-12-12 · used 0
"""
# Request -> the numbers of the lessons that fit. Two have one more than a person would name, since two words of a subject are enough:
# 12 for the cent of an invoice, and 9 for the column of a list.
REQUESTS: dict[str, tuple[int, ...]] = {
    "환불 날짜 계산을 고쳐 줘": (1,), "환불 기한을 7일로 바꾸자": (1,), "쿠폰을 적용하면 할인 금액이 틀려": (2,), "회원에게 메일 발송하는 기능 추가": (3,),
    "주문을 저장할 때 재고 수량도 바꿔": (4,), "상품 화면을 추가하고 버튼 위치를 맞춰 줘": (5,), "영수증 번호가 겹친다": (6,), "외부 결제사를 연동한다": (7,),
    "The invoice total is wrong by a cent": (8, 12), "Write the database migration that drops the column": (9,), "Add logging to the support export": (10,),
    "The product search misses capital letters": (11,), "Fix the price comparison in the cart": (12,),
    "계속해": (), "좋아, 그렇게 해 줘": (), "README 오타를 고쳐 줘": (), "Go on with the next step": (), "Rename this function and run the tests": (),
    "뉴스레터 문구를 다듬어 줘": (), "브랜치를 합치고 푸시해": (),
    "공휴일에는 환불을 어떻게 세는지 알려 줘": (1,), "할인 쿠폰을 두 번 쓸 수 있는지 봐줘": (2,), "창고 재고가 음수로 나온다": (4,), "결제 버튼이 안 보여": (5,),
    "결제사 응답이 느려서 멈춘다": (7,), "Tax rounding on the invoice page": (8,), "Can we drop the column now?": (9,), "What does the search filter do with small letters?": (11,),
    "주문 목록에서 회원 이름을 빼 줘": (), "번호판 인식을 시험해 보자": (), "화면 설명서를 영어로 옮겨 줘": (), "Keep the version number in the footer": (),
    "The server list needs a new column": (9,), "Write a letter to the customer": (), "사용자 안내문을 다시 써 줘": (), "Is the total number of tests in the log?": (),
}
STORE = read_lessons(LESSONS.encode()).lessons


def one(sentence: str, **more: object) -> Lesson:
    return Lesson(**{"id": lesson_id(sentence), "sentence": sentence, "day": "2026-12-01", **more})  # type: ignore[arg-type]


def said(lessons: list[Lesson] | tuple[Lesson, ...], work: str, files: tuple[str, ...] = (), **how: object) -> list[tuple[str, By]]:
    return [(fit.lesson.sentence, fit.by) for fit in fitting(lessons, work, files, **how).fits]  # type: ignore[arg-type]


class TestRequests(unittest.TestCase):
    def test_each_request_finds_its_lessons_and_no_other(self) -> None:
        for work, numbers in REQUESTS.items():
            with self.subTest(work):
                self.assertEqual({STORE.index(fit.lesson) + 1 for fit in fitting(STORE, work, rules=REQUEST).fits}, set(numbers))

    def test_a_spelling_of_macos_finds_the_same(self) -> None:
        apart = [one(unicodedata.normalize("NFD", lesson.sentence), when=unicodedata.normalize("NFD", lesson.when), why=lesson.why) for lesson in STORE]
        for work in ("환불 기한을 7일로 바꾸자", "쿠폰"):
            with self.subTest(work):
                self.assertEqual(len(said(apart, unicodedata.normalize("NFD", work))), len(said(STORE, work)))
                self.assertTrue(said(apart, work))


class TestRules(unittest.TestCase):
    def test_a_tool_needs_a_file_or_a_whole_occasion(self) -> None:
        self.assertEqual(said(STORE, "창고 재고가 음수로 나온다", rules=TOOL), [])
        self.assertEqual([by for _, by in said(STORE, "grep 'support export' app.log", rules=TOOL)], [By.PHRASE])
        self.assertEqual([by for _, by in said(STORE, "", ("/home/me/shop/src/refund.py",), rules=TOOL)], [By.FILE])

    def test_words_of_two_sentences_do_not_meet(self) -> None:
        self.assertEqual(said(STORE, "창고를 청소했다. 재고 목록은 그대로다", rules=REQUEST), [])
        self.assertEqual(said(STORE, "\n".join(["창고", *["x y z"] * 3, "재고"]), rules=REQUEST), [])

    def test_two_words_of_any_work_are_no_subject(self) -> None:
        lessons = [one("먼저 확인하고 다시 실행한다", why="추가한 부분을 수정했다"), one("Always check the file first, then run it again")]
        for work in ("먼저 확인하고 다시 실행해 줘", "check the file and run it again", "추가한 부분을 수정하고 확인해"):
            with self.subTest(work):
                self.assertEqual(said(lessons, work, rules=REQUEST), [])

    def test_one_word_twice_is_one_word(self) -> None:
        self.assertEqual(said([one("환불 환불금 환불액")], "환불 목록을 보자", rules=REQUEST), [])
        self.assertEqual(said([one("환불 목록")], "환불 환불금 환불액", rules=REQUEST), [])
        self.assertEqual(said([one("x", when="환불 환불금")], "환불 목록", rules=TOOL), [])

    def test_words_meet_in_their_forms(self) -> None:
        for lesson, work, fits in (
            ("저장하고 배포한다", "배포된 화면의 저장된 값", True), ("환불 정책", "환불받고 정책을 읽는다", True), ("환불받고 정책을 읽는다", "환불 정책", True), ("refunds are cached", "caching a refund", True),
            ("사용량 계산서", "사용자 계산기", False), ("a class of its kind", "classic kindness", False),
        ):
            with self.subTest(work):
                self.assertEqual(bool(said([one(lesson)], work, rules=REQUEST)), fits)

    def test_what_stands_in_brackets_is_no_part_of_an_occasion(self) -> None:
        for when in ("환불 기한 (휴일, 주말)", "(휴일) 환불 기한", ") 환불 기한", "휴일, 환불 (늦은) 기한"):
            with self.subTest(when):
                self.assertEqual([by for _, by in said([one("x", when=when)], "환불하는 기한", rules=TOOL)], [By.PHRASE])

    def test_the_order(self) -> None:
        lessons = [
            one("창고 재고 1", day="2026-12-01"), one("창고 재고 2", day="2026-12-09"), one("창고 재고 3", day="2026-12-02", project="shop"),
            one("a", when="재고 창고", day="2026-11-01"), one("b", files=("src/stock.py",), day="2026-10-01"), one("c", files=("stock.py",), day="2026-10-02"),
        ]
        self.assertEqual(
            said(lessons, "창고와 재고", ("src/stock.py",)),
            [("c", By.FILE), ("b", By.FILE), ("a", By.PHRASE), ("창고 재고 3", By.WORDS), ("창고 재고 2", By.WORDS), ("창고 재고 1", By.WORDS)])

    def test_a_file_is_the_same_by_the_end_of_its_path(self) -> None:
        for mine, asked, parts in (("src/a.py", "/x/src/a.py", 2), ("a.py", "src\\a.py", 1), ("lib/a.py", "src/a.py", 0), ("", "a.py", 0), ("ba.py", "a.py", 0)):
            with self.subTest(mine=mine, asked=asked):
                self.assertEqual(same_file(mine, asked), parts)


class TestOneWord(unittest.TestCase):
    def test_as_many_as_a_search_in_the_file_finds(self) -> None:
        blocks = ["- " + block for block in LESSONS.casefold().split("- ")[1:]]
        for word in ("환불", "시험", "번호", "결제", "server", "Cart", "0.3", "refund.py"):
            with self.subTest(word):
                self.assertEqual(len(said(STORE, word)), sum(word.casefold() in block for block in blocks))

    def test_only_when_somebody_typed_it_to_find_lessons(self) -> None:
        self.assertEqual(said(STORE, "환불", rules=REQUEST), [])

    def test_words_of_asking_and_an_ending_do_not_hide_it(self) -> None:
        for work in ("환불을 어떻게 해?", "환불받고", "'환불'"):
            with self.subTest(work):
                self.assertEqual(said(STORE, work), said(STORE, "환불"))

    def test_a_script_that_has_no_words_of_ours(self) -> None:
        self.assertEqual(said([one("返金は七日以内")], "返金"), [("返金は七日以内", By.LETTERS)])


class TestWhatIsCounted(unittest.TestCase):
    def test_nothing_fits_and_the_words_that_would(self) -> None:
        found = fitting(STORE, "영수증과 쿠폰을 달력에 적는다")
        self.assertEqual((found.fits, found.searched, found.alone), ((), 12, (("영수증", 1), ("쿠폰", 1))))
        self.assertEqual(fitting(STORE, "영수증과 쿠폰을 달력에 적는다", rules=REQUEST).alone, ())
        self.assertEqual(fitting((), "환불"), lesson_fit.Fitting((), 0, 0, (), False))
        self.assertEqual(fitting(STORE, "  ").fits, ())

    def test_the_one_that_holds_now_comes_in_place_of_the_overruled(self) -> None:
        new = one("일주일을 준다", day="2026-12-20")
        old = one("환불 기한은 닷새다", overruled_by=(new.id,))
        gone = one("환불 기한은 사흘이다", overruled_by=("0a1b2c",))
        found = fitting([gone, old, new], "환불 기한을 고친다")
        self.assertEqual(([fit.lesson for fit in found.fits], found.searched, found.overruled), ([new], 1, 2))

    def test_of_two_that_overruled_it_the_last_one_that_is_here(self) -> None:
        new = one("일주일을 준다")
        for by in ((new.id, "0a1b2c"), ("0a1b2c", new.id)):
            with self.subTest(by=by):
                self.assertEqual([fit.lesson for fit in fitting([one("환불 기한은 닷새다", overruled_by=by), new], "환불 기한").fits], [new])
        first = one("닷새를 준다")
        self.assertEqual([fit.lesson for fit in fitting([one("환불 기한은 사흘이다", overruled_by=(first.id, new.id)), first, new], "환불 기한").fits], [new])

    def test_a_circle_ends(self) -> None:
        a, b = (one(text, overruled_by=(lesson_id(other),)) for text, other in (("환불 기한 1", "환불 기한 2"), ("환불 기한 2", "환불 기한 1")))
        found = fitting([a, b], "환불 기한")
        self.assertEqual((found.fits, found.searched, found.overruled), ((), 0, 2))

    def test_a_sentence_in_two_files_counts_once(self) -> None:
        here, there = one("환불 기한", place="a"), one("환불 기한", place="b")
        self.assertEqual([fit.lesson.place for fit in fitting([here, there], "환불 기한").fits], ["a"])
        found = fitting([here, one("환불 기한", place="b", overruled_by=("0a1b2c",))], "환불 기한")
        self.assertEqual((found.fits, found.searched, found.overruled), ((), 0, 1))


class TestLongWork(unittest.TestCase):
    """Who writes the work or the lessons decides how much there is to compare. Steps are counted, no clock is read."""

    def test_the_beginning_and_the_end_of_a_long_one_count(self) -> None:
        log = "\n".join(f"line {n} ok" for n in range(5000))
        for work in (f"환불 기한을 고쳐 줘\n{log}", f"{log}\n환불 기한을 고쳐 줘"):
            found = fitting(STORE, work, rules=REQUEST)
            self.assertEqual(([STORE.index(fit.lesson) + 1 for fit in found.fits], found.cut), ([1], True))
        self.assertFalse(fitting(STORE, "환불 기한을 고쳐 줘").cut)

    def test_a_line_without_an_end_is_no_sentence(self) -> None:
        between = " ".join(f"w{n}" for n in range(lesson_fit.SENTENCE))
        self.assertEqual(said(STORE, f"창고 {between} 재고", rules=REQUEST), [])
        self.assertEqual(len(said(STORE, f"{between} 창고 재고", rules=REQUEST)), 1)

    def test_the_steps_grow_with_the_lessons_only(self) -> None:
        def many(size: int) -> None:
            fitting([one(f"환불 기한 창고 {n}", when="환불 기한, 창고 재고") for n in range(size)], "환불 기한과 창고 재고를 고친다")

        grows_with_the_size_only(self, many, 30)
        def chain(size: int) -> None:
            names = [f"환불 기한 {n}" for n in range(size)]
            found = fitting([one(name, overruled_by=(lesson_id(newer),)) for name, newer in zip(names, names[1:])] + [one(names[-1])], "환불 기한")
            self.assertEqual(([fit.lesson.sentence for fit in found.fits], found.overruled), ([names[-1]], size - 1))

        grows_with_the_size_only(self, chain, 30)
        grows_with_the_size_only(self, lambda size: list(lesson_fit._occasions("환불 기한 (" * size + ") a, " * size)), 30)

    def test_the_steps_have_an_end_and_it_is_told(self) -> None:
        lessons = [one(f"환불 기한 창고 {n}") for n in range(300)]
        work = "\n".join(f"환불 기한 창고 w{n}" for n in range(400))
        with mock.patch.object(lesson_fit, "MOST_STEPS", 3000):
            self.assertTrue(fitting(lessons, work, rules=REQUEST).cut)
            few = steps(lambda: fitting(lessons, work, rules=REQUEST))
        self.assertLess(few, steps(lambda: fitting(lessons, work, rules=REQUEST)) // 3)

    def test_one_sentence_has_an_end_too_and_what_was_found_stays(self) -> None:
        names = [f"n{n}" for n in range(30)]
        lessons = [one(f"{' '.join(names)} {n}") for n in range(100)]
        whole = steps(lambda: lesson_fit._Index([names] * 100).met(names))
        with mock.patch.object(lesson_fit, "MOST_STEPS", 350):
            found = fitting(lessons, " ".join(names), rules=(By.WORDS,))
            few = steps(lambda: lesson_fit._Index([names] * 100).met(names))
        self.assertEqual((len(found.fits), found.cut), (100, True))
        self.assertLess(few, whole - 25 * 100 * 3)  # 27 of 30 words were not looked at, each stands in 100 lessons


class TestWhatAHookLoads(unittest.TestCase):
    def test_the_standard_library_and_our_own_domain_only(self) -> None:
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); before = set(sys.modules)\n"
            "import kagkit.domain.lesson_files, kagkit.domain.lesson_fit\n"
            "new = set(sys.modules) - before\n"
            "print(sorted(n for n in new if n.split('.')[0] not in sys.stdlib_module_names and n not in ('kagkit', 'kagkit.domain') and not n.startswith('kagkit.domain.')))")
        done = subprocess.run([sys.executable, "-I", "-S", "-c", code, str(ROOT)], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "[]"), done.stderr)


if __name__ == "__main__":
    unittest.main()
