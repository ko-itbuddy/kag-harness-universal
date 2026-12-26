"""A key that a knowledge base holds is in no output of any command, wherever it stands: in the id of a row, in the name
of a function, a source or a knowledge base, in a group, or in an item of a linked knowledge base.

`answer.py` and `query.py` with all their options are walked in tests/test_keys_stay_hidden.py.
"""

from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import tests  # noqa: E402,F401 - settings of its own
from kagkit.domain import redaction  # noqa: E402
from kagkit.domain.redaction import MASK, mask_output  # noqa: E402
from kagkit.domain.shell_words import WITHHELD, quoted  # noqa: E402
from kagkit.domain.told import option_in_text, to_copy  # noqa: E402
from scripts._output import plain_output  # noqa: E402
from tests.test_keys_stay_hidden import INVENTED  # noqa: E402
from tests.test_peers import run  # noqa: E402

IN_NAME = "sk" + "-" + "a1b2" * 6  # invented too, and of the letters that the name of a KB may have
SOURCE, KB_NAME, OTHER, FN = f"app-{INVENTED}", f"house-{IN_NAME}", f"other-{IN_NAME}", f"caller_{INVENTED}"
MINUTES = f"minutes {INVENTED}"
NODE = f"fn.{SOURCE}/lamp.py::{FN}"
DECISION = f"decision.{INVENTED}"
# command -> how it is called here, and whether it has to show a masked key: without one nothing was tried.
WALK: dict[str, list[tuple[tuple[str, ...], bool]]] = {
    "answer": [((FN,), True), ((FN, "--format", "json"), True), (("--group", NODE), True), (("--group-of", NODE), True),
               (("--group-of", NODE, "--format", "json"), True), (("open the lamp",), True), (("--type", "decision", "--format", "json"), True)],
    "query": [((FN,), True), (("--group-of", NODE), True), (("--group", NODE), True), (("--type", "decision"), True), (("--type", "decision", "--json"), True)],
    "ask": [((FN,), True), ((FN, "--json"), True)],
    "group": [(("--status",), False), (("--dry-run",), False), (("--dry-run", "--json"), False)],
    "check": [((), True)],
    "review": [(("next",), True), (("add", "--row-key", f"node:{DECISION}x", "--verdict", "pass", "--reason", "x"), True)],
    "promote": [((f"node:{DECISION}",), True)],
    "delete": [(("--list",), True), ((f"node:{DECISION}", "--reason", "x"), True), ((f"node:{DECISION}x", "--reason", "x"), True)],
    "restore": [((f"node:decision.gone_{INVENTED}",), True)],
    "record": [(("node", "--json", json.dumps({"id": DECISION, "type": f"none {INVENTED}", "label": "x", "summary": "x", "attrs_json": "{}", "origin": "agent", "confidence": "heuristic"})), True)],
    "words": [(("--row", NODE, "--add", "bulb"), True), (("--row", f"{NODE}x", "--add", "bulb"), True), (("--missing",), False)],
    "read_documents": [((), False), (("--next", "--show"), False), (("--document", f"{SOURCE}:x.md"), True)],
    "link": [(("list",), True), (("find", OTHER, "lamp"), True), (("scan", OTHER), False)],
    "peers": [(("list",), True), (("name",), True), (("find", "lamp"), False)],
    "default": [((), True)],
    "doctor": [((), False), (("--json",), False)],
    "fetch": [((), True)], "ingest": [((), True)], "extract": [((), False)], "refresh": [((), False)],
    "map": [(("--servers", "off"), True), (("--servers", "off", "--gaps", "--json"), False)],
    "ddl": [(("--dry-run",), False)],
    "sync": [(("plan",), True), (("once",), False), (("schedule",), False)],
    "add_source": [((SOURCE, "../nowhere", "--kind", "code"), True)],
    "cache": [(("stats",), False)], "trust": [(("--list",), False)], "eval": [((), False)],
    "migrate": [((), False), (("--format",), False)], "push_check": [(("--status",), False)],
    "connect": [(("jira", "status"), False)], "design_unit": [(("status",), False)],
    "import_items": [((f"{INVENTED}.json",), True)],
    "own_reader": [(("list",), False)],
    "update": [((), True)], "build": [((), False)],
    "clone": [((f"nothing-{INVENTED}", "--name", "x"), True)],
}
LEFT_OUT = {
    "anc": "prints only its own words, and starts the other commands", "move_wiki": "prints paths, names of sources and counts, no text of a row", "init": "makes a new KB, and prints its own words", "split": "prints counts, names of attributes and paths; the texts go into the file, tests/test_split.py", "install": "settings of the AI tools",
    "log": "needs a KB with the pack work-log; test_log_write walks its verbs with a key",
    "lsp": "language servers", "pack": "a pack has no rows", "project": "files of the program", "release_notes": "text of the program",
    "security_audit": "names places, never values", "skill_share": "skills of the program", "collab": "talks to other spaces", "reader": "a model of the user",
    "self": "versions and folders of the program; it opens no KB",
    "show_times": "names, times and counts; tests/test_debug_log.py looks into the log itself",
    "open_ai": "prints its own words, paths in ~/anchorwiki and what the user typed; it reads no row of a KB, and would start an AI tool here",
}
NO_KB = {"clone", "default", "doctor", "peers add", "peers list", "peers find", "link find"}
NO_LAYER = {"anc"}


def commands() -> list[str]:
    return [p.stem for p in sorted((ROOT / "scripts").glob("[a-z]*.py"))]


class EveryOutputTest(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls) -> None:
        top = Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        cls.enterClassContext(mock.patch.dict(os.environ, KAG_CONFIG_DIR=str(top / "c"), KAG_CACHE_DIR=str(top / "k"),
                                              HOME=str(top / "h"), USERPROFILE=str(top / "h")))  # `clone` makes a folder there
        (top / "h").mkdir()
        cls.kb, app = str(top / "kb"), top / "app"
        app.mkdir()
        names = [FN, "one", "two", "three"]
        body = "\n\n".join(f"def {n}(x):\n    return " + " or ".join(f"{m}(x)" for m in names if m != n) + "\n" for n in names)
        (app / "lamp.py").write_text(body, encoding="utf-8")
        for step in (("init", "-q"), ("add", "-A"), ("commit", "-qm", "x")):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *step], cwd=app, check=True)
        (top / "minutes").mkdir()
        (top / "minutes" / "a.md").write_text(f"# House\n\n## Lamp\n\nThe lamp opens with {INVENTED} at night.\n", encoding="utf-8")
        with mock.patch.object(redaction, "_TOKEN", re.compile(r"(?!)")):  # as a version did that knew no such keys
            for kb, name in ((cls.kb, KB_NAME), (str(top / "other"), OTHER)):
                cls.ok(kb, "init", "--pack", str(ROOT / "packs" / "code-repo"), "--name", name, "--visibility", "private")
                cls.ok(kb, "add_source", SOURCE, str(app), "--kind", "code")
                cls.ok(kb, "add_source", MINUTES, str(top / "minutes"), "--kind", "minutes")
                toml = Path(kb, "kb.toml")
                toml.write_text('grouper = "by-calls"\n' + toml.read_text(encoding="utf-8") + f'\n[fallback_ok]\n"{SOURCE}" = "invented"\n', encoding="utf-8")
                for script, *args in (("fetch",), ("ingest",), ("extract",), ("map", "--servers", "off"), ("build",)):
                    cls.ok(kb, script, *args)
                for name_ in (DECISION, f"decision.gone_{INVENTED}"):
                    row = {"id": name_, "type": "decision", "label": f"open the lamp {INVENTED}", "summary": f"with {INVENTED}", "origin": "agent", "confidence": "heuristic",
                           "attrs_json": json.dumps({"state": "valid", "decided_on": "2026-01-05", "decided_by": "owner"})}
                    cls.ok(kb, "record", "node", "--json", json.dumps(row), "--evidence", f"{MINUTES}:a.md:House > Lamp")
                cls.ok(kb, "delete", f"node:decision.gone_{INVENTED}", "--reason", INVENTED, "--apply")
                cls.ok(kb, "group")
                cls.ok(kb, "build")
            cls.ok(cls.kb, "peers", "add", str(top / "other"))
            cls.ok(cls.kb, "link", "add", DECISION, OTHER, DECISION, "--rel", "same_as")
            cls.ok(cls.kb, "build")

    @classmethod
    def call(cls, kb: str, script: str, *args: str) -> tuple[int, str]:
        here = () if script in NO_KB or f"{script} {args[0] if args else ''}" in NO_KB else ("--kb", kb)
        command = __import__(f"scripts.{script}", fromlist=["main"])
        code, *said = run(command, *args, *here)
        return code, "".join(map(str, said))

    @classmethod
    def ok(cls, kb: str, script: str, *args: str) -> None:
        code, said = cls.call(kb, script, *args)
        assert code == 0, (script, args, said[-1500:])

    def test_no_command_shows_the_key(self) -> None:
        for script, ways in WALK.items():
            for args, shows in ways:
                with self.subTest(script=script, args=[a.replace(INVENTED, "KEY") for a in args]):
                    code, said = self.call(self.kb, script, *args)
                    self.assertNotIn("unrecognized arguments", said)
                    self.assertNotIn("invalid choice", said)
                    self.assertFalse(INVENTED in said or IN_NAME in said, said.replace(INVENTED, "<<KEY>>").replace(IN_NAME, "<<NAME>>")[:1500])
                    if shows:
                        self.assertTrue(MASK in said or WITHHELD in said, (code, said[:1500]))
                    if {"json", "--json"} & {*args} and script != "record":
                        json.loads(said[said.index("{"):said.rindex("}") + 1])

    def test_every_command_is_walked_or_has_a_reason(self) -> None:
        self.assertEqual(set(commands()), set(WALK) | set(LEFT_OUT))

    def test_only_the_question_of_trust_is_shown_in_full(self) -> None:
        users = [p.name for p in sorted((ROOT / "scripts").glob("*.py")) if "in_full" in p.read_text(encoding="utf-8")]
        self.assertEqual(users, ["_output.py", "trust.py"])

    def test_every_command_prints_through_the_one_place(self) -> None:
        for name in commands():
            main = next(n for n in ast.parse((ROOT / "scripts" / f"{name}.py").read_text(encoding="utf-8")).body if isinstance(n, ast.FunctionDef) and n.name == "main")
            through = {c.func.id for d in (*main.decorator_list, *(i.context_expr for n in ast.walk(main) if isinstance(n, ast.With) for i in n.items))
                       for c in ast.walk(d) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
            self.assertEqual(bool(through & {"plain_output", "closes_snapshots"}), name not in NO_LAYER, name)


class MaskOutputTest(unittest.TestCase):
    def test_a_key_that_is_glued_to_something(self) -> None:
        for before in ("caller_", "x ", "키", "", "a\n", "a\\n", "::", "("):
            self.assertEqual(mask_output(f"{before}{INVENTED}"), before + MASK)

    def test_plain_words_behind_an_underscore_are_no_key(self) -> None:
        for text in ("test_sk-learn-classifier-of-orders", "docs_sk-SK_introduction-to-orders-and-refunds.md", "fn.shop/desk_sk-order-close-and-refund-days.py",
                     "주문sk-order-close-and-refund-days", "x_xoxb-old-robot-channel", "x_xoxb-old-robot-channel_2026", "a\\nsk-order-close-and-refund-days"):
            self.assertEqual(mask_output(text), text)
            self.assertEqual(quoted(text, False).strip("'"), text)
        for key in (INVENTED, IN_NAME, "xo" + "xb-" + "1234-a1B2c3D4", "glp" + "at-" + "aBcD" * 6, "sk" + "-" + "order" * 5):
            for before in ("caller_", "주문", "a\\n") if key[-5:] != "order" else ("", " ", "/"):  # a plain start asks for no more than it did
                self.assertEqual(mask_output(before + key), before + MASK)

    def test_names_stay(self) -> None:
        for text in ("task-risk-assessment-of-the-long-winter-night", "def reset(password: str, token: str) -> None:", "password = load_password(user)",
                     "fn.app/a.py::caller_one", "sha256:" + "0f" * 32, "https://example.invalid/a@b"):
            self.assertEqual(mask_output(text), text)

    def test_json_stays_json(self) -> None:
        block = "-----BEGIN PRIVATE" + " KEY-----\nabc\n"  # without an end
        value = {"a": f"line\n{INVENTED}", "b": block, "c": "a \"quote\" and \\n 가", "d": [f"키{INVENTED}", 1, None]}
        for form in ({}, {"indent": 2}, {"ensure_ascii": False}):
            said = json.loads(mask_output(json.dumps(value, **form) + "\n"))
            self.assertEqual(said, {"a": f"line\n{MASK}", "b": MASK, "c": value["c"], "d": [f"키{MASK}", 1, None]})

    def test_a_command_to_copy_holds_no_masked_value(self) -> None:
        self.assertEqual(quoted(f"node:{NODE}", False), f"'{WITHHELD}'")
        for make in (to_copy, option_in_text):
            self.assertEqual(make("--group-of", NODE, "by its id"), "by its id")
        self.assertEqual(quoted("fn.app/a.py::one", False), "fn.app/a.py::one")

    def test_a_key_block_hides_itself_and_no_line_of_ours(self) -> None:
        head, end = "-----BEGIN PRIVATE" + " KEY-----", "-----END PRIVATE" + " KEY-----"
        body = "\n".join(["MIIEvQIBADANBgkqhkiG9w0BAQEFAASC", "AbCd0123456789+/AbCd0123456789+/", "Zz09=="])
        for text, said in (
            (f"row a {head}\nFAIL C9 is wrong\nrow b", f"row a {MASK}\nFAIL C9 is wrong\nrow b"),  # no end at all
            (f"row a {head}\nFAIL C9 is wrong\nrow b {end}\nrow c", f"row a {MASK}\nFAIL C9 is wrong\nrow b {end}\nrow c"),  # the end in another row
            (f"row a\n{head}\n{body}\n{end}\nrow b", f"row a\n{MASK}\nrow b"),
            (f"| {head}\n" + "".join(f"| {line}\n" for line in body.splitlines()) + f"| {end}\n| row b", f"| {MASK}\n| row b"),
        ):
            self.assertEqual(mask_output(text), said)

    def test_a_key_block_is_hidden_in_every_layout(self) -> None:
        one, two, last = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC", "AbCd0123456789+/AbCd0123456789+/", "Zz09=="
        head, end = "-----BEGIN RSA PRIVATE" + " KEY-----", "-----END RSA PRIVATE" + " KEY-----"
        pgp = "-----BEGIN PGP PRIVATE" + " KEY BLOCK-----"
        plain = [head, one, two, last, end]
        for name, lines in {
            "plain": plain,
            "encrypted": [head, "Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-128-CBC,00FF", "", one, two, last, end],
            "pgp": [pgp, "Version: GnuPG v2", "Comment: x", "", one, two, last, "=aB3d", pgp.replace("BEGIN", "END")],
            "numbered": [f"{i}: {line}" for i, line in enumerate(plain, 9)],
            "numbered with a tab": [f"  {i}\t{line}" for i, line in enumerate(plain, 9)],
            "in code": [f'"{line}\\n" +' for line in plain],
            "in a list": [f"    '{line}'," for line in plain],
            "diff": [f"+{line}" for line in plain],
            "diff with room": [f"+    {line}" for line in plain],
            "quoted mail": [f"> {line}" for line in plain],
            "windows": [f"{line}\r" for line in plain],
            "no end": [head, one, two],
            "one line": ["\\n".join(plain)],
            "in json": [json.dumps({"key": "\n".join(plain)})],
        }.items():
            with self.subTest(name):
                said = mask_output("\n".join(["row a", *lines, "FAIL C9 is wrong"]))
                for piece in (one, two, last, "=aB3d"):
                    self.assertNotIn(piece, said)
                self.assertTrue(said.startswith("row a\n") and said.endswith("\nFAIL C9 is wrong"), said)

    def test_a_key_block_in_a_copied_log_is_hidden(self) -> None:
        full = ["MIIEvQIBADANBgkqhkiG9w0BAQEFAASC" * 2, "AbCd0123456789+/AbCd0123456789+/" * 2, "Qx7+" * 16]
        head, end = "-----BEGIN RSA PRIVATE" + " KEY-----", "-----END RSA PRIVATE" + " KEY-----"
        pgp = "-----BEGIN PGP PRIVATE" + " KEY BLOCK-----"
        blocks = {
            "whole": [head, *full, "Zz09==", end],
            "no short line": [head, *full, end],
            "no end": [head, *full],
            "encrypted": [head, "Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-128-CBC,00FF", "", *full, "Zz09==", end],
            "pgp": [pgp, "Version: GnuPG v2", "", *full, "Zz09==", "=aB3d", pgp.replace("BEGIN", "END")],
        }
        for front in ("", "2026-01-02 00:01:02 INFO ", "web_1  | ", "src/a.txt:12: "):
            for behind in ("", "   # line", " (copied)"):
                for name, lines in blocks.items():
                    with self.subTest(name, front=front, behind=behind):
                        said = mask_output("\n".join([*(front + line + behind for line in lines), "FAIL C9 is wrong"]))
                        for piece in (*full, "Zz09==", "=aB3d"):
                            self.assertNotIn(piece, said)
                        self.assertTrue(said.endswith("\nFAIL C9 is wrong"), said)

    def test_an_id_below_an_unfinished_key_stays(self) -> None:
        head = "-----BEGIN PRIVATE" + " KEY-----"
        rows = "".join(f"\nFAIL C9 {'0a1b2c3d' * n} is not there" for n in (5, 8))
        self.assertEqual(mask_output(f"row a {head}{rows}\nrow b"), f"row a {MASK}{rows}\nrow b")

    def test_a_key_whose_first_digit_comes_late_is_hidden(self) -> None:
        for start in ("sk-", "glpat-", "figd_", "pypi-", "ATATT"):
            for front in ("", "_", "\\n"):
                key = start + "abcdefgh" * 12 + "7" + "qrst" * 5
                self.assertNotIn("7qrst", mask_output(f"name{front or ' '}{key} end"), (start, front))
                for many in (300, 5_000):  # a long word before the key, and one inside it that no short look can judge
                    self.assertNotIn("7qrst", mask_output(f"{'w' * many}{front or ' '}{key} end"), (start, front, many))
                    self.assertNotIn("7qrst", mask_output(f"name{front or ' '}{start}{'w' * many}7{'qrst' * 5} end"), (start, front, many))

    def test_a_row_of_brackets_does_not_end_the_command(self) -> None:
        key = "gh" + "p_" + "a1B2" * 9
        for sign in "[{":
            self.assertNotIn(key, mask_output(f"{sign * 20_000} {key}"))

    def test_a_crash_names_no_key(self) -> None:
        with mock.patch.object(sys, "excepthook", sys.excepthook), contextlib.redirect_stderr(io.StringIO()) as said:
            try:
                with plain_output():
                    raise RuntimeError(f"no row {INVENTED}")
            except RuntimeError as exc:
                sys.excepthook(type(exc), exc, exc.__traceback__)
        self.assertIn(f"no row {MASK}", said.getvalue())
        self.assertNotIn(INVENTED, said.getvalue())


if __name__ == "__main__":
    unittest.main()
