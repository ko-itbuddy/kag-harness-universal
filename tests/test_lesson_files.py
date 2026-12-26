"""A file of lessons in its two-line form: what is read, what is told, and that a change leaves every other byte as it was."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import tests  # noqa: E402, F401 - settings of its own
from kagkit.adapters.file_lock import try_lock  # noqa: E402
from kagkit.adapters.lesson_change import change_lesson_file, lock_of  # noqa: E402
from kagkit.domain import lesson_files  # noqa: E402
from kagkit.domain.lesson_files import (  # noqa: E402
    WrongLesson, copies, lesson_id, new_lesson, read_lessons, with_lesson, with_one_more_use, with_overruled,
)
from tests.effort import grows_with_the_size_only  # noqa: E402

HOLIDAY = "공휴일이 든 주로 먼저 시험한다"
ROUND = "Round the total once, at the very end"
FILE = f"""\ufeff# Lessons

Written by hand and by programs.

- {HOLIDAY}
  because: 환불 기한이 하루 짧았다. files: src/refund.py, src/days.py. 때: 날짜 계산, 환불 기한 (주말도). 반영: payments · 2026-12-14 · used 1
- {ROUND}
\tbecause: [overruled by 9c01ab, 77aa10] each line was rounded (2026-12-01). when: sum of an order, tax · 2026-12-02 · used 12 · user   
- just a point of a list

  because: a reason that lost its lesson · 2026-12-02 · used 0
- a lesson without a day
  because: somebody forgot it · used 0
"""


def raw(text: str) -> bytes:
    return text.encode("utf-8", "surrogateescape")


class TestReading(unittest.TestCase):
    def test_each_part_of_the_form(self) -> None:
        first, second = read_lessons(raw(FILE), place="shop/lessons.md", project="shop").lessons
        self.assertEqual(
            (first.sentence, first.why, first.files, first.when, first.held_by, first.day, first.used, first.by_user, first.overruled_by),
            (HOLIDAY, "환불 기한이 하루 짧았다", ("src/refund.py", "src/days.py"), "날짜 계산, 환불 기한 (주말도)", "payments", "2026-12-14", 1, False, ()))
        self.assertEqual((first.line, first.place, first.project, first.id), (5, "shop/lessons.md", "shop", lesson_id(HOLIDAY)))
        self.assertEqual(
            (second.why, second.when, second.used, second.by_user, second.overruled_by, second.line),
            ("each line was rounded (2026-12-01)", "sum of an order, tax", 12, True, ("9c01ab", "77aa10"), 7))

    def test_what_looks_like_a_lesson_and_is_none_is_told_with_its_line(self) -> None:
        self.assertEqual([one.line for one in read_lessons(raw(FILE)).unread], [9, 11, 12])

    def test_the_id_is_the_one_that_marks_in_skills_carry(self) -> None:
        self.assertEqual(lesson_id("abc"), "a9993e")  # the first six digits of the SHA-1 that its standard gives for `abc`

    def test_a_mark_inside_of_a_sentence_is_a_word(self) -> None:
        said = "실패할 때: 두 번 불렀다, two files: a and b"
        (one,) = read_lessons(raw(f"- x\n  because: {said} · 2026-12-02 · used 0\n")).lessons
        self.assertEqual((one.why, one.when, one.files), (said, "", ()))

    def test_the_last_mark_of_a_kind_counts(self) -> None:
        (one,) = read_lessons(raw("- x\n  because: He wrote. when: at noon. files: a.py. when: refund day · 2026-12-02 · used 0\n")).lessons
        self.assertEqual((one.why, one.files, one.when), ("He wrote. when: at noon", ("a.py",), "refund day"))

    def test_line_ends_make_no_other_lesson(self) -> None:
        unix, windows = (read_lessons(raw(text)) for text in (FILE, FILE.replace("\n", "\r\n")))
        self.assertEqual(unix, windows)

    def test_only_the_count_is_left_out_of_what_is_hashed(self) -> None:
        def hashed(tail: str) -> str:
            return read_lessons(raw(f"- x\n  because: y · 2026-12-02 · {tail}\n")).lessons[0].to_hash

        self.assertEqual(hashed("used 0"), hashed("used 31"))
        self.assertEqual(hashed("used 0 · user"), hashed("used 31 · user"))
        self.assertNotEqual(hashed("used 0"), hashed("used 0 · user"))

    def test_strange_text_is_told_and_never_repeated(self) -> None:
        value = "hunter" + "2hunter2"
        for reason, said in (
            (f"password={value}", "looks like a password"), ("\x1b[2J gone", "control character"), ("\udcff\udcfe", "UTF-8"),
            ("[overruled by somebody] y", "names no lesson"), ("[overruled by 9c01ab y", "names no lesson"), ("y" * 5000, "longer than"),
        ):
            with self.subTest(said):
                found = read_lessons(raw(f"- x\n  because: {reason} · 2026-12-02 · used 0\n- z\n  because: y · 2026-12-02 · used 0\n"))
                self.assertEqual(([one.sentence for one in found.lessons], [one.line for one in found.unread]), (["z"], [1]))
                self.assertIn(said, found.unread[0].why)
                self.assertNotIn(value, found.unread[0].why)

    def test_a_lesson_in_the_first_line_of_a_file_of_windows(self) -> None:
        self.assertEqual([one.sentence for one in read_lessons(raw("\ufeff- x\n  because: y · 2026-12-02 · used 0\n")).lessons], ["x"])

    def test_a_file_in_another_encoding_is_told(self) -> None:
        found = read_lessons("- x\n  because: y · 2026-12-02 · used 0\n".encode("utf-16"))
        self.assertEqual((found.lessons, len(found.unread)), ((), 1))
        with self.assertRaises(WrongLesson):
            with_lesson("- x\n".encode("utf-16"), new_lesson("a", "b", "2026-12-26"))


class TestCopiesInTheLog(unittest.TestCase):
    def test_a_line_with_the_sentence_of_a_lesson_is_its_copy_whatever_it_says_beside_it(self) -> None:
        lessons = read_lessons(raw(
            "- Try a long  week first\n  because: a day was short · 2026-12-14 · used 0\n"
            "- Take the utc day\n  because: [overruled by 9c01ab] a month was short · 2026-12-15 · used 0\n")).lessons
        said = {"a": "Try a long week first", "b": " Try  a long week first ", "c": "Take the utc day", "d": "Try a long week", "e": ""}
        self.assertEqual(copies(said, lessons), {"a": lessons[0].id, "b": lessons[0].id, "c": lessons[1].id})
        self.assertEqual(copies(said, lessons[1:]), {"c": lessons[1].id})  # the first file is away
        self.assertEqual(copies(said, ()), {})


class TestForeignFiles(unittest.TestCase):
    """Who can write the file decides what stands in it. Steps are counted, no clock is read."""

    def test_the_work_grows_with_the_file_only(self) -> None:
        for name, text in (
            ("lessons", "- x {0}\n  because: y. files: a.py. when: b c · 2026-12-02 · used 0\n"), ("points", "- "), ("reasons", "  because:\n"),
            ("marks", "- x\n  because: " + ". when: a. files: b" * 200 + " · 2026-12-02 · used 0\n"),
        ):
            with self.subTest(name):
                grows_with_the_size_only(self, lambda size, text=text: read_lessons(raw(text * size)), 30)

    def test_marks_in_one_line(self) -> None:
        grows_with_the_size_only(self, lambda size: lesson_files._parts(". when: a. files: b" * size), 20)

    def test_the_rest_of_a_file_that_is_too_long_is_told(self) -> None:
        one = "- x\n  because: y · 2026-12-02 · used 0\n"
        for limit, value in (("MOST_LINES", 4), ("MOST_BYTES", 2 * len(raw(one)) + 3)):
            with self.subTest(limit), mock.patch.object(lesson_files, limit, value):
                found = read_lessons(raw(one * 3))
                self.assertEqual((len(found.lessons), [u.line for u in found.unread]), (2, [5]))
                self.assertIn("longer than", found.unread[0].why)
                self.assertEqual(read_lessons(raw(one * 2)).unread, ())
                changed = with_lesson(raw(one * 3), new_lesson("a", "b", "2026-12-26"))
                self.assertTrue(changed.startswith(raw(one * 3)))


class TestWriting(unittest.TestCase):
    NEW = new_lesson("Ask the bank for its calendar", "it closes on other days", "2026-12-26", files=("src/bank.py",), when="bank holiday, payout day")

    def test_it_is_read_again_as_it_was_given(self) -> None:
        for korean in (False, True):
            given = dict(files=("src/a.py", "b.py"), when="환불 기한, 날짜 계산" if korean else "refund day", held_by="payments", by_user=True)
            lesson = new_lesson("  달력을\n먼저 본다" if korean else "Look  first", "하루 짧았다." if korean else "one day short", "2026-12-26", **given)
            (read,) = read_lessons(with_lesson(b"", lesson)).lessons
            self.assertEqual((read.files, read.when, read.held_by, read.by_user, read.raw), (*given.values(), lesson.raw))
            self.assertEqual("때:" in lesson.raw and "반영:" in lesson.raw, korean)
            self.assertEqual("when:" in lesson.raw and "held by:" in lesson.raw, not korean)

    def test_a_text_that_would_be_read_as_something_else_is_refused(self) -> None:
        for sentence, why, more in (
            ("a", "[overruled by 9c01ab] b", {}), ("a", "b. files: c.py", {}), ("a", "b. 때: c", {}), ("a", "b", {"files": ("c,d.py",)}),
            ("a", "b", {"when": "c. held by: d"}), ("", "b", {}), ("a", " ", {}), ("a" * 301, "b", {}), ("a", "b" * 301, {}),
            ("a", "password=" + "hunter" + "2hunter2", {}),
        ):
            with self.subTest(sentence=sentence[:9], why=why[:9], more=more), self.assertRaises(WrongLesson):
                new_lesson(sentence, why, "2026-12-26", **more)
        with self.assertRaises(WrongLesson):
            new_lesson("a", "b", "26.12.2026")

    def test_a_new_lesson_stands_behind_all_and_changes_nothing_else(self) -> None:
        for name, before in (
            ("as it is", FILE), ("windows", FILE.replace("\n", "\r\n")), ("no line end", FILE.rstrip()), ("windows, no line end", FILE.rstrip().replace("\n", "\r\n")),
            ("no lesson", "# Lessons\n\nNone yet.\n"), ("one line", "# Lessons"), ("not UTF-8", FILE + "\udcff\udcfe\n"), ("empty", ""),
        ):
            with self.subTest(name):
                after = with_lesson(raw(before), self.NEW)
                self.assertTrue(after.startswith(raw(before)))
                added = after[len(raw(before)):]
                self.assertEqual(added.strip(b"\r\n").replace(b"\r\n", b"\n"), raw(self.NEW.raw))
                self.assertEqual(added.count(b"\r\n"), added.count(b"\n") if "\r\n" in before else 0)
                self.assertEqual(after.endswith(b"\n"), before.endswith("\n") or not before)
                self.assertEqual(read_lessons(after).lessons[-1].sentence, self.NEW.sentence)

    def test_the_same_lesson_is_not_written_twice(self) -> None:
        with self.assertRaisesRegex(WrongLesson, "stands in line 1 already"):
            with_lesson(with_lesson(b"", self.NEW), self.NEW)

    def _only(self, before: str, after: bytes, old: str, new: str) -> None:
        """Nothing but `old`, which stands there once, became `new`."""
        self.assertEqual(before.count(old), 1)
        self.assertEqual(after, raw(before.replace(old, new)))

    def test_overruled_and_counted_leave_every_other_byte(self) -> None:
        for name, before in (("unix", FILE), ("windows", FILE.replace("\n", "\r\n")), ("no line end", FILE.rstrip()), ("not UTF-8", "\udcff\n" + FILE)):
            with self.subTest(name):
                one, other = lesson_id(HOLIDAY), lesson_id(ROUND)
                self._only(before, with_overruled(raw(before), one, "0a1b2c"), "because: 환불", "because: [overruled by 0a1b2c] 환불")
                self._only(before, with_overruled(raw(before), other, "0a1b2c"), "9c01ab, 77aa10]", "9c01ab, 77aa10, 0a1b2c]")
                self.assertEqual(with_overruled(raw(before), other, "77aa10"), raw(before))
                self._only(before, with_one_more_use(raw(before), one), "used 1\r\n" if "\r" in before else "used 1\n", "used 2\r\n" if "\r" in before else "used 2\n")
                self._only(before, with_one_more_use(raw(before), other), "used 12 · user", "used 13 · user")

    def test_two_lessons_never_overrule_each_other(self) -> None:
        a, b, c = (new_lesson(text, "why", "2026-12-26") for text in "abc")
        data = with_lesson(with_lesson(with_lesson(b"", a), b), c)
        data = with_overruled(with_overruled(data, a.id, b.id), b.id, c.id)
        for old, by in ((c.id, a.id), (c.id, b.id), (a.id, a.id), (a.id, "no id"), ("ffffff", a.id)):
            with self.subTest(old=old, by=by), self.assertRaises(WrongLesson):
                with_overruled(data, old, by)

    def test_one_id_for_two_lessons_changes_neither(self) -> None:
        with mock.patch.object(lesson_files, "lesson_id", lambda sentence: "0a1b2c"):
            with self.assertRaisesRegex(WrongLesson, "lines 5, 7"):
                with_one_more_use(raw(FILE), "0a1b2c")


class TestTheFileOnTheDisk(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.place = self.home / "lessons.md"
        self.enterContext(mock.patch.dict(os.environ, {"KAG_CACHE_DIR": str(self.home / "cache")}))

    def _add(self, name: str) -> bytes:
        return change_lesson_file(self.place, lambda data: with_lesson(data, new_lesson(name, "why", "2026-12-26")))

    def _names(self) -> list[str]:
        return [lesson.sentence for lesson in read_lessons(self.place.read_bytes()).lessons]

    def test_a_new_file_and_nothing_left_beside_it(self) -> None:
        self.assertEqual(self._add("a"), self.place.read_bytes())
        self._add("b")
        self.assertEqual((self._names(), sorted(p.name for p in self.home.iterdir())), (["a", "b"], ["cache", "lessons.md"]))

    def test_a_refused_change_writes_nothing(self) -> None:
        with self.assertRaises(WrongLesson):
            change_lesson_file(self.place, lambda data: with_one_more_use(data, "0a1b2c"))
        self.assertFalse(self.place.exists())

    def test_a_folder_that_is_away_is_not_made(self) -> None:
        self.place = self.home / "disk" / "lessons.md"
        with self.assertRaises(FileNotFoundError):
            self._add("a")
        self.assertFalse(self.place.parent.exists())

    @unittest.skipIf(os.name == "nt", "a link needs a right of its own there")
    def test_what_a_link_points_at_is_left_alone(self) -> None:
        (self.home / "other.md").write_bytes(b"mine\n")
        self.place.symlink_to(self.home / "other.md")
        with self.assertRaises(ValueError):
            self._add("a")
        self.assertEqual((self.home / "other.md").read_bytes(), b"mine\n")

    def test_the_lock_is_held_from_reading_to_writing(self) -> None:
        def change(data: bytes) -> bytes:
            with lock_of(self.place).open("a+b") as other:
                self.assertFalse(try_lock(other))
            return data + b"x\n"

        change_lesson_file(self.place, change)
        with lock_of(self.place).open("a+b") as other:
            self.assertTrue(try_lock(other))

    def test_a_program_without_the_lock_loses_nothing(self) -> None:
        self._add("a")
        between = iter([True, False])

        def change(data: bytes) -> bytes:
            if next(between):
                self.place.write_bytes(with_lesson(data, new_lesson("of the editor", "why", "2026-12-26")))
            return with_lesson(data, new_lesson("b", "why", "2026-12-26"))

        change_lesson_file(self.place, change)
        self.assertEqual(self._names(), ["a", "of the editor", "b"])

    def test_programs_that_write_at_once_lose_nothing(self) -> None:
        work = (
            "import sys; sys.path.insert(0, sys.argv[1])\n"
            "from pathlib import Path\n"
            "from kagkit.adapters.lesson_change import change_lesson_file\n"
            "from kagkit.domain.lesson_files import new_lesson, with_lesson\n"
            "for n in range(8):\n"
            "    new = new_lesson(f'{sys.argv[3]}{n}', 'why', '2026-12-26')\n"
            "    change_lesson_file(Path(sys.argv[2]), lambda data: with_lesson(data, new))\n")
        running = [subprocess.Popen([sys.executable, "-c", work, str(ROOT), str(self.place), name]) for name in "abc"]
        self.assertEqual([one.wait() for one in running], [0, 0, 0])
        self.assertEqual(sorted(self._names()), [f"{name}{n}" for name in "abc" for n in range(8)])


class TestWhatAHookLoads(unittest.TestCase):
    def test_the_standard_library_and_our_own_domain_only(self) -> None:
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); before = set(sys.modules)\n"
            "import kagkit.domain.lesson_files\n"
            "new = set(sys.modules) - before\n"
            "print(sorted(n for n in new if n.split('.')[0] not in sys.stdlib_module_names and n not in ('kagkit', 'kagkit.domain') and not n.startswith('kagkit.domain.')))")
        said = subprocess.run([sys.executable, "-I", "-S", "-c", code, str(ROOT)], capture_output=True, text=True)
        self.assertEqual((said.returncode, said.stdout.strip()), (0, "[]"), said.stderr)


if __name__ == "__main__":
    unittest.main()
