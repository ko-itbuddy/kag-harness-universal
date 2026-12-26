"""A verdict of a person comes from a typed answer in a terminal and from nowhere else."""

from __future__ import annotations

import ast
import importlib
import json
import shutil
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from kagkit.adapters.pack_toml import TomlPackLoader
from kagkit.adapters.store.sqlite_store import faults_of  # noqa: E402
from kagkit.application.gateway import apply_gateway_changes, record_row
from kagkit.application.review_uc import add_review_verdict, review_items
from kagkit.application.words_uc import judge_words
from kagkit.domain.model import Change
from kagkit.domain.pack_schema import lint_pack
from kagkit.domain.row_hash import checked_by_person, compute_row_sha256, confirmed_problems, latest_verdicts
from scripts import answer, promote, record, review, words
from scripts._wiring import load_kb_context
from tests.test_confirmed_by import Typed
from tests.test_links import API, POLICY, LinkCase
from tests.test_peers import ROOT, a_node, run
from kagkit.domain.model import normalize_row  # noqa: E402
from tests.hashes import read_of, sha_of  # noqa: E402
from tests.living_codec import read_rows, write_rows  # noqa: E402

BARE = "node:rule.bare"
SPELLED = ("person", "Person", " person", "person\n", "PERSON ", "\uff50erson", "per\u200bson")

# Every command, so that a new one cannot be forgotten: it fails here until somebody says what it does.
WRITES = {
    "add_source", "ddl", "delete", "extract", "group", "import_items", "ingest", "init", "link", "log", "map", "migrate", "move_wiki", "promote",
    "read_documents", "record", "refresh", "restore", "review", "split", "sync", "update", "words",
}
WRITES_NO_ROWS = {
    "anc", "answer", "ask", "build", "cache", "check", "clone", "collab", "connect", "default", "design_unit", "doctor", "eval", "fetch", "install",
    "lsp", "open_ai", "own_reader", "pack", "peers", "project", "push_check", "query", "reader", "release_notes", "security_audit", "self", "show_times", "skill_share", "trust",
}


class OnlyAPersonTest(LinkCase):
    def setUp(self) -> None:
        super().setUp()
        self.at = ("--kb", str(self.plan))
        row = a_node(BARE.removeprefix("node:"), label="bare", summary="cites nothing", attrs_json=json.dumps({"doc_id": "x.md"}))
        self.ctx = load_kb_context(str(self.plan), sources="skip")
        self.dumps = str(self.ctx.dump_dir)
        rows = self.rows()  # a row that cites nothing can only be one stored earlier
        rows.upsert("node", normalize_row("node", row))
        self.assertFalse(write_rows(self.ctx.codec, self.dumps, rows))

    def rows(self):  # noqa: ANN201
        return read_rows(load_kb_context(str(self.plan), sources="skip").codec, self.dumps)  # a command may have moved the format

    def reviews(self) -> list[tuple[str, int, str]]:
        return [(r["row_key"], int(r["round"]), r["reviewer_checklist_version"]) for r in self.rows().table("review")]

    def forged(self, by: str = "person", key: str = BARE, number: int = 1) -> dict[str, object]:
        sha = json.loads(self.ok(review, "next", "--row-key", key, *self.at))["row_sha256"]
        return {"row_key": key, "round": number, "verdict": "pass", "row_sha256": sha, "reason": "x",
                "reviewer_checklist_version": by, "reviewed_at": "2026-01-01T00:00:00+00:00"}

    def by_a_person(self, key: str = BARE, verdict: str = "pass") -> None:
        with mock.patch.object(sys, "stdin", Typed(key + "\n")):
            self.ok(review, "add", "--row-key", key, "--verdict", verdict, "--reason", "I know it", "--by-person", *self.at)

    def test_record_takes_no_review(self) -> None:
        for by in (*SPELLED, "1"):
            with self.subTest(by):
                code, said = run(record, "review", "--json", json.dumps(self.forged(by)), *self.at)
                self.assertNotEqual(code, 0, said)
                self.assertIn("review.py next", said)
        for table, given in (("review", [self.forged()]), ("node", [self.forged()]), ("REVIEW", self.forged()), ("review ", self.forged()),
                             ("deleted_row", self.forged()), ("row_time", self.forged())):
            with self.subTest(table):
                self.assertNotEqual(run(record, table, "--json", json.dumps(given), *self.at)[0], 0)
        self.assertEqual(self.reviews(), [])
        self.assertNotEqual(run(promote, BARE, *self.at)[0], 0)

    def test_record_does_not_say_what_was_migrated(self) -> None:
        before = self.rows().table("schema_migration")
        row = {"version": 9999, "pack": self.ctx.pack.name, "applied_at": "2026-01-01T00:00:00+00:00", "sha256": "0" * 64}
        code, said = run(record, "schema_migration", "--json", json.dumps(row), *self.at)
        self.assertEqual((code, "migrate.py" in said), (2, True), said)
        self.assertEqual(self.rows().table("schema_migration"), before)

    def test_the_gateway_takes_it_only_from_who_asked(self) -> None:
        for by in SPELLED:
            with self.subTest(by):
                rows, given = self.rows(), self.forged(by)
                for by_tool in (False, True):
                    done = apply_gateway_changes(rows, [Change("upsert", "review", given)], self.ctx.pack, faults_of, by_tool=by_tool)[1]
                    self.assertFalse(done.ok)
                    self.assertIn("--by-person", done.error)
                self.assertFalse(record_row(self.ctx.codec, self.dumps, self.ctx.pack, faults_of, "review", given).ok)
        self.assertEqual(self.reviews(), [])

    def test_the_checklist_of_a_pack_cannot_be_called_so(self) -> None:
        for name in SPELLED:
            with self.subTest(name):
                pack = replace(self.ctx.pack, checklist_version=name)
                self.assertTrue(any("checklist_version" in e for e in lint_pack(pack)))
                done = add_review_verdict(self.ctx.codec, self.ctx.clock, self.dumps, pack, faults_of, row_key=f"node:{POLICY}", expected_sha256=sha_of(self.dumps, f"node:{POLICY}"), verdict="pass", reason="x")
                self.assertFalse(done.ok)
                self.assertIn("checklist_version", done.error)
                folder = self.tmp / "pack"
                shutil.copytree(ROOT / "packs" / "policy-docs", folder, dirs_exist_ok=True)
                text = (ROOT / "packs" / "policy-docs" / "pack.toml").read_text(encoding="utf-8")
                (folder / "pack.toml").write_text(text.replace('checklist_version = "1"', f"checklist_version = {json.dumps(name)}"), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "checklist_version.*Write another value"):
                    TomlPackLoader().load(str(folder))
        self.ok(words, "--row", POLICY, "--add", "money back", *self.at)
        waits = json.loads(self.ok(words, "--review", *self.at))
        key = next(f"term:{t['term']}|{t['concept']}" for t in self.rows().table("term") if t["term"] == "money back")
        verdict = {**self.forged(key=key), "row_key": key}
        self.assertTrue(waits)
        self.assertTrue(judge_words(self.ctx.codec, self.ctx.clock, self.dumps, replace(self.ctx.pack, checklist_version="person"), faults_of, [verdict]))
        self.assertEqual(self.reviews(), [])
        self.assertEqual(judge_words(self.ctx.codec, self.ctx.clock, self.dumps, self.ctx.pack, faults_of, [verdict]), [])  # it says `person`, and nobody listens
        self.assertEqual([by for _, _, by in self.reviews()], [self.ctx.pack.checklist_version])

    def test_a_typed_answer_still_counts_and_stays(self) -> None:
        self.by_a_person()
        self.ok(promote, BARE, *self.at)
        self.assertEqual(self.reviews(), [(BARE, 1, "person")])
        self.assertIn(BARE, checked_by_person(self.rows()))

    def by_a_model(self, verdict: str = "pass") -> tuple[int, str]:
        return run(review, "add", "--row-key", f"node:{POLICY}", *read_of(self.plan, f"node:{POLICY}"), "--verdict", verdict, "--reason", "x", *self.at)

    def test_what_a_person_refuted_no_model_passes(self) -> None:
        key = f"node:{POLICY}"
        self.by_a_person(key, "refuted")
        for command in (self.by_a_model, lambda: run(promote, key, *self.at)):
            code, said = command()
            self.assertEqual((code, "a person refuted" in said), (1, True), said)
        self.assertEqual(self.by_a_model("unresolved")[0], 0)  # it may say so, and nothing follows from it
        self.assertEqual(latest_verdicts(self.rows())[key]["verdict"], "refuted")
        self.assertNotIn(key, {i.row_key for i in review_items(self.rows(), "node")})
        self.assertEqual(run(promote, key, *self.at)[0], 1)

    def test_a_person_can_take_it_back(self) -> None:
        key = f"node:{POLICY}"
        self.by_a_person(key, "refuted")
        self.by_a_person(key, "unresolved")
        code, said = self.by_a_model()
        self.assertEqual(code, 0, said)
        self.by_a_person(key, "refuted")
        self.by_a_person(key)
        self.ok(promote, key, *self.at)
        self.assertIn(key, checked_by_person(self.rows()))

    def test_it_holds_only_for_what_the_row_said(self) -> None:
        key = f"node:{POLICY}"
        before = self.rows().get("node", (POLICY,))
        self.by_a_person(key, "refuted")
        self.ok(record, "node", "--json", json.dumps({**before, "summary": "said in another way"}), *self.at)
        code, said = self.by_a_model()
        self.assertEqual(code, 0, said)
        self.ok(promote, key, *self.at)
        self.ok(record, "node", "--json", json.dumps({**before, "confidence": "heuristic"}), *self.at)
        self.assertEqual(latest_verdicts(self.rows())[key]["verdict"], "refuted")  # the same words again, the same answer
        self.assertEqual(self.by_a_model()[0], 1)

    def test_one_stored_before_is_shown_refuted_and_stays(self) -> None:
        key = f"node:{POLICY}"
        self.by_a_person(key, "refuted")
        rows = self.rows()
        row = rows.get("node", (POLICY,))
        sha = compute_row_sha256("node", row, [e for e in rows.table("evidence") if e["row_key"] == key])
        rows.upsert("review", {"row_key": key, "round": 2, "verdict": "pass", "row_sha256": sha, "reason": "x",
                               "reviewer_checklist_version": "1", "reviewed_at": "2026-02-01T00:00:00+00:00"})
        rows.upsert("node", {**row, "confidence": "confirmed"})
        write_rows(self.ctx.codec, self.dumps, rows)
        files = {p.name: p.read_bytes() for p in Path(self.dumps).glob("*.sql")}
        packet = json.loads(self.ok(answer, "refund", "--format", "json", *self.at))
        self.assertNotIn(POLICY, {f["id"] for f in packet["facts"] if f["confidence"] == "confirmed"})
        self.assertIn("a person refuted it: record it again as 'heuristic'", confirmed_problems(self.rows())[key])
        self.assertEqual({p.name: p.read_bytes() for p in Path(self.dumps).glob("*.sql")}, files)
        self.assertEqual(run(promote, key, *self.at)[0], 1)
        self.ok(record, "node", "--json", json.dumps({**row, "confidence": "heuristic"}), *self.at)  # what the check says to do
        self.assertEqual(confirmed_problems(self.rows()), {})

    def test_no_command_that_writes_brings_one(self) -> None:
        there = {p.stem for p in (ROOT / "scripts").glob("*.py") if not p.stem.startswith("_")}
        self.assertEqual(there, WRITES | WRITES_NO_ROWS)
        self.by_a_person()
        before = self.reviews()
        file = self.tmp / "given.json"
        answers = self.tmp / "answers.jsonl"
        answers.write_text(json.dumps({"type": "policy", "label": "Refunds", "by_person": True, "confidence": "confirmed"}), encoding="utf-8")
        file.write_text(json.dumps([{**self.forged(key=f"node:{POLICY}"), "by_person": True}]), encoding="utf-8")
        items = self.tmp / "items.json"
        said = {"by": "person", "on": "2026-11-02", "verdict": "pass", "reason": "x", "saw": "x"}
        items.write_text(json.dumps({"format": 1, "tool": "old-wiki", "items": [{"ref": "a", "kind": "policy_rule", "name": "a", "review": said}]}), encoding="utf-8")
        edge = f"edge:{POLICY}|ext.refers_to|ext.kb.shop/{API}"
        commands: list[tuple[str, tuple[str, ...], int | None]] = [  # the last: the exit code, None where it says nothing here
            ("record", ("review", "--json", json.dumps(self.forged(key=f"node:{POLICY}"))), 2),
            ("words", ("--row", POLICY, "--add", "refund day"), 0),
            ("words", ("--judge", str(file)), 1),
            ("add_source", ("more", str(self.plan / "docs"), "--kind", "doc"), 0),
            ("link", ("add", POLICY, "shop", API), 0),
            ("link", ("scan", "shop", "--apply"), 0),
            ("link", ("remove", POLICY, "shop", API, "--reason", "person"), 0),
            ("restore", (edge, "--apply"), 0),
            ("review", ("add", "--row-key", f"node:{POLICY}", *read_of(self.plan, f"node:{POLICY}"), "--verdict", "pass", "--reason", "person"), 0),
            ("review", ("add", "--row-key", f"node:{POLICY}", "--verdict", "pass", "--reason", "x", "--by-person"), None),
            ("promote", (f"node:{POLICY}",), None),
            ("delete", (BARE, "--reason", "x", "--apply"), 0),
            ("restore", (BARE, "--apply"), 0),
            ("group", (), None), ("ingest", (), None), ("extract", (), None), ("refresh", (), None), ("sync", ("once",), None),
            ("map", (), None), ("ddl", (), None), ("migrate", ("--ids", "--apply"), None), ("migrate", ("--format",), None),
            ("update", ("--full",), None),
            ("init", ("--pack", "packs/policy-docs"), 1),
            ("move_wiki", ("--to", str(self.tmp / "moved"), "--apply"), 0),
            ("import_items", (str(items), "--apply"), 0), ("import_items", (str(items), "--apply", "--with-reviews"), 4),
            ("read_documents", ("--answers", str(answers)), 1),
            ("split", ("--row", POLICY, "--out", str(self.tmp / "chosen.md")), None),
            ("split", ("--apply", str(self.tmp / "chosen.md"), "--to", str(self.tmp / "part")), None),
            ("log", ("confirm", "k3f9"), None), ("log", ("share", "k3f9", "--to", str(self.plan)), None), ("log", ("index",), None),  # with days in it: tests/test_log_write.py
        ]
        self.assertEqual({name for name, _, _ in commands}, WRITES)
        for name, args, wanted in commands:
            with self.subTest(name, args=args[:2]):
                code, said = run(importlib.import_module(f"scripts.{name}"), *args, *self.at)
                self.assertNotIn("Traceback", said)
                if wanted is not None:
                    self.assertEqual(code, wanted, said)
                self.assertLessEqual({r for r in self.reviews() if "person" in r[2].lower()}, set(before), said)
        self.assertLessEqual(set(self.reviews()), {(f"node:{POLICY}", 1, self.ctx.pack.checklist_version)})  # an old pass does not come back with its row
        self.assertIn(f"node:{POLICY}", [key for key, _, _ in self.reviews()])  # a model's own verdict came in

    def test_one_place_alone_says_that_a_person_answered(self) -> None:
        found = set()
        for path in [*(ROOT / "kagkit").rglob("*.py"), *(ROOT / "scripts").glob("*.py")]:
            for call in (n for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))) if isinstance(n, ast.Call)):
                named = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")
                if named in ("add_review_verdict", "record_row", "apply_gateway_changes") and any(k.arg in ("by_person", None) for k in call.keywords):
                    found.add(path.relative_to(ROOT).as_posix())
        self.assertEqual(found, {
            "scripts/review.py", "kagkit/application/review_uc.py", "kagkit/application/gateway.py",
            "kagkit/application/log_add_uc.py",  # `log.py confirm`, after the id was typed in a terminal: tests/test_log_write.py
        })


class AddressByHandTest(LinkCase):
    def test_record_does_not_say_that_a_repository_is_public(self) -> None:
        for number, visibility in enumerate(("public", "private")):
            kb = self.new_kb(f"open{number}", "--name", f"open{number}", "--visibility", visibility)
            place = {"address": "https://git.example.org/customer/plan", "folder": "", "public": True}
            row = {"name": "docs", "kind": "doc", "location": "docs", "main_branch": None, "settings_json": json.dumps({"repository": place})}
            code, said = run(record, "source", "--json", json.dumps(row), "--kb", str(kb))
            self.assertNotEqual(code, 0, said)
            self.assertIn("it is read from the folder", said)
            self.assertIn("add_source.py docs --address", said)
            self.assertNotIn("customer", said)
            self.assertEqual(read_rows(load_kb_context(str(kb), sources="skip").codec, str(kb / "dumps")).table("source"), [])

    def test_what_is_there_can_be_given_back(self) -> None:
        ctx = load_kb_context(str(self.plan), sources="skip")
        place = {"address": "https://git.example.org/a/b", "folder": "", "public": True}
        kept = next(s for s in read_rows(ctx.codec, str(ctx.dump_dir)).table("source") if s["name"] == "docs")
        kept = {**kept, "settings_json": json.dumps({"repository": place})}
        self.assertTrue(record_row(ctx.codec, str(ctx.dump_dir), ctx.pack, faults_of, "source", kept).ok)  # as add_source.py --address does
        changed = {**kept, "settings_json": json.dumps({"repository": place, "note": "x"})}
        self.ok(record, "source", "--json", json.dumps(changed), "--kb", str(self.plan))
        other = {**kept, "settings_json": json.dumps({"repository": {**place, "address": "https://git.example.org/a/c"}})}
        self.assertNotEqual(run(record, "source", "--json", json.dumps(other), "--kb", str(self.plan))[0], 0)


del LinkCase

if __name__ == "__main__":
    unittest.main()
