"""Tests for opt-in, validated, fast-forward-only wiki auto-pull."""

from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import tomllib
import unittest
from collections.abc import Sequence
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import tests  # noqa: F401 - settings of its own
from kagkit.adapters.clock import SystemClock
from kagkit.adapters.codec.sqldump import SqlDumpCodec
from kagkit.adapters.pack_toml import TomlPackLoader
from kagkit.adapters.store.first import RowsFirst
from kagkit.adapters.store.living_codec import LivingCodec
from kagkit.adapters.vcs import auto_pull
from kagkit.adapters.vcs.git_env import run_git
from kagkit.ports.rows import Why
from scripts import answer, query

ROOT = Path(__file__).resolve().parents[1]
KB_TOML = 'pack = "packs/code-repo"\nstore = "sqlite"\ncodec = "sqldump-5"\ncache = "sqlite-cache"\n'


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    done = subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _node(node_id: str, label: str, summary: str, node_type: str = "policy_rule") -> dict[str, str]:
    return {
        "id": node_id,
        "type": node_type,
        "label": label,
        "summary": summary,
        "attrs_json": "{}",
        "origin": "owner",
        "confidence": "heuristic",
    }


def _edge(src: str, rel: str, dst: str) -> dict[str, str]:
    return {"src": src, "rel": rel, "dst": dst, "origin": "agent", "confidence": "heuristic"}


def _write_rows(kb: Path, nodes: list[dict[str, str]], edges: Sequence[dict[str, str]] = ()) -> None:
    pack = TomlPackLoader().load(str(ROOT / "packs" / "code-repo"))
    clock = SystemClock()
    codec = LivingCodec(SqlDumpCodec("sqldump-5", clock=clock), RowsFirst(lambda: None, pack), clock)
    dumps = str(kb / "dumps")
    with codec.change(dumps) as unit:
        if nodes:
            unit.put("node", nodes)
        if edges:
            unit.put("edge", list(edges))
        refused = unit.keep(Why(whole=True))
    if refused:
        raise AssertionError(f"failed to write fixture rows: {refused}")


def _setup_wiki_repo(top: Path, *, at_root: bool = False, with_sql: bool = False) -> tuple[Path, Path, Path]:
    remote = top / "remote.git"
    _git(top, "init", "--bare", "-b", "main", str(remote))
    local = top / "local"
    _git(top, "clone", str(remote), str(local))
    kb = local if at_root else local / "kb"
    (kb / "dumps").mkdir(parents=True, exist_ok=True)
    (kb / "kb.toml").write_text(KB_TOML, encoding="utf-8")
    if with_sql:
        _write_rows(
            kb,
            [
                _node("rule.alpha", "Alpha rule", "Initial alpha policy."),
                _node("fn.app/a.py::run", "run", "Runs alpha.", node_type="function"),
            ],
            [_edge("fn.app/a.py::run", "implements", "rule.alpha")],
        )
    else:
        (kb / "dumps" / "note.txt").write_text("v1\n", encoding="utf-8")
    _git(local, "add", ".")
    _git(local, "commit", "-m", "init")
    _git(local, "push", "-u", "origin", "main")
    peer = top / "peer"
    _git(top, "clone", str(remote), str(peer))
    return remote, local, peer


def _commit_and_push(peer: Path, message: str) -> str:
    _git(peer, "add", "-A")
    _git(peer, "commit", "-m", message)
    _git(peer, "push")
    return _git(peer, "rev-parse", "HEAD")


def _fetch(local: Path) -> str:
    _git(local, "fetch", "origin")
    return "refs/remotes/origin/main"


class AutoPullTest(unittest.TestCase):
    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = self.top / "cfg"
        self.cache = self.top / "cache"
        self.enterContext(mock.patch.dict(os.environ, {"KAG_CONFIG_DIR": str(self.cfg), "KAG_CACHE_DIR": str(self.cache)}))
        self.enterContext(mock.patch("kagkit.adapters.vcs.git_env.is_trusted", return_value=True))

    def test_disabled_by_default_and_kb_toml_cannot_enable_it(self) -> None:
        _, local, peer = _setup_wiki_repo(self.top)
        kb = local / "kb"
        self.assertFalse(auto_pull.is_auto_pull_enabled(kb))
        (peer / "kb" / "kb.toml").write_text(KB_TOML + "auto_pull = true\n", encoding="utf-8")
        _commit_and_push(peer, "try enabling")
        tracking = _fetch(local)
        self.assertEqual(auto_pull.try_auto_pull(local, kb, tracking), auto_pull.AutoPullResult(False, ""))
        self.assertFalse(auto_pull.is_auto_pull_enabled(kb))

    def test_clean_fast_forward_pulls_skips_hooks_and_announces(self) -> None:
        _, local, peer = _setup_wiki_repo(self.top, with_sql=True)
        kb = local / "kb"
        hook = local / ".git" / "hooks" / "post-merge"
        marker = self.top / "hook-ran"
        hook.write_text(f"#!/bin/sh\necho ran > '{marker}'\n", encoding="utf-8")
        hook.chmod(0o755)
        auto_pull.set_auto_pull(kb, True)
        _write_rows(peer / "kb", [_node("rule.beta", "Beta rule", "Added beta policy.")])
        expected = _commit_and_push(peer, "add beta")
        tracking = _fetch(local)
        res = auto_pull.try_auto_pull(local, kb, tracking)
        self.assertTrue(res.pulled, res.note)
        self.assertIn(expected[:8], res.note)
        self.assertEqual(_git(local, "rev-parse", "HEAD"), expected)
        self.assertFalse(marker.exists(), "git hooks must never run during auto-pull")

    def test_refuses_dirty_ahead_detached_and_in_progress_merge(self) -> None:
        _, local, peer = _setup_wiki_repo(self.top)
        kb = local / "kb"
        auto_pull.set_auto_pull(kb, True)
        (peer / "kb" / "dumps" / "note.txt").write_text("v2\n", encoding="utf-8")
        _commit_and_push(peer, "update")
        tracking = _fetch(local)
        before = _git(local, "rev-parse", "HEAD")

        (kb / "dumps" / "untracked.txt").write_text("dirty\n", encoding="utf-8")
        res = auto_pull.try_auto_pull(local, kb, tracking, validate=lambda _: None)
        self.assertFalse(res.pulled)
        self.assertIn("uncommitted", res.note)
        (kb / "dumps" / "untracked.txt").unlink()

        merge_head = local / ".git" / "MERGE_HEAD"
        merge_head.write_text(before + "\n", encoding="utf-8")
        res = auto_pull.try_auto_pull(local, kb, tracking, validate=lambda _: None)
        self.assertFalse(res.pulled)
        self.assertIn("MERGE_HEAD", res.note)
        merge_head.unlink()

        _git(local, "checkout", "--quiet", "--detach", before)
        res = auto_pull.try_auto_pull(local, kb, tracking, validate=lambda _: None)
        self.assertFalse(res.pulled)
        self.assertIn("detached", res.note)
        _git(local, "checkout", "--quiet", "main")

        (kb / "dumps" / "local.txt").write_text("mine\n", encoding="utf-8")
        _git(local, "add", ".")
        _git(local, "commit", "-m", "local only")
        res = auto_pull.try_auto_pull(local, kb, tracking, validate=lambda _: None)
        self.assertFalse(res.pulled)
        self.assertIn("unpushed", res.note)

    def test_refuses_unbuildable_commit_with_dangling_edge(self) -> None:
        _, local, peer = _setup_wiki_repo(self.top, with_sql=True)
        kb = local / "kb"
        auto_pull.set_auto_pull(kb, True)
        before = _git(local, "rev-parse", "HEAD")
        removed = False
        for sql_file in (peer / "kb" / "dumps").rglob("*.sql"):
            lines = sql_file.read_text(encoding="utf-8").splitlines(keepends=True)
            kept = [line for line in lines if not (line.startswith('INSERT INTO "node"') and "'rule.alpha'" in line)]
            if len(kept) != len(lines):
                sql_file.write_text("".join(kept), encoding="utf-8")
                removed = True
        self.assertTrue(removed, "fixture node row must be present")
        _commit_and_push(peer, "delete referenced node")
        tracking = _fetch(local)
        res = auto_pull.try_auto_pull(local, kb, tracking)
        self.assertFalse(res.pulled)
        self.assertIn("failed validation", res.note)
        self.assertEqual(_git(local, "rev-parse", "HEAD"), before)

    def test_refuses_commit_that_deletes_dumps_folder(self) -> None:
        _, local, peer = _setup_wiki_repo(self.top, with_sql=True)
        kb = local / "kb"
        auto_pull.set_auto_pull(kb, True)
        before = _git(local, "rev-parse", "HEAD")
        _git(peer, "rm", "-r", "kb/dumps")
        _commit_and_push(peer, "remove dumps")
        tracking = _fetch(local)
        res = auto_pull.try_auto_pull(local, kb, tracking)
        self.assertFalse(res.pulled)
        self.assertIn("dumps", res.note)
        self.assertEqual(_git(local, "rev-parse", "HEAD"), before)

    def test_refuses_files_outside_dumps_at_repo_root_and_subfolder(self) -> None:
        root_top = self.top / "at-root"
        root_top.mkdir()
        _, local, peer = _setup_wiki_repo(root_top, at_root=True)
        auto_pull.set_auto_pull(local, True)
        before = _git(local, "rev-parse", "HEAD")
        (peer / ".gitattributes").write_text("* text=auto\n", encoding="utf-8")
        (peer / "run.py").write_text("print(1)\n", encoding="utf-8")
        _commit_and_push(peer, "add root files")
        tracking = _fetch(local)
        res = auto_pull.try_auto_pull(local, local, tracking, validate=lambda _: None)
        self.assertFalse(res.pulled)
        self.assertIn("outside dumps/", res.note)
        self.assertEqual(_git(local, "rev-parse", "HEAD"), before)

        sub_top = self.top / "in-sub"
        sub_top.mkdir()
        _, sub_local, sub_peer = _setup_wiki_repo(sub_top)
        kb = sub_local / "kb"
        auto_pull.set_auto_pull(kb, True)
        sub_before = _git(sub_local, "rev-parse", "HEAD")
        (sub_peer / "app.py").write_text("print(1)\n", encoding="utf-8")
        _commit_and_push(sub_peer, "touch outside wiki")
        res = auto_pull.try_auto_pull(sub_local, kb, _fetch(sub_local), validate=lambda _: None)
        self.assertFalse(res.pulled)
        self.assertIn("outside kb/dumps/", res.note)
        self.assertEqual(_git(sub_local, "rev-parse", "HEAD"), sub_before)

        (sub_peer / "kb" / "kb.toml").write_text(KB_TOML + 'name = "changed"\n', encoding="utf-8")
        _commit_and_push(sub_peer, "change kb.toml")
        res = auto_pull.try_auto_pull(sub_local, kb, _fetch(sub_local), validate=lambda _: None)
        self.assertFalse(res.pulled)
        self.assertIn("outside kb/dumps/", res.note)
        self.assertEqual(_git(sub_local, "rev-parse", "HEAD"), sub_before)

    def test_merges_only_validated_commit_when_upstream_moves(self) -> None:
        _, local, peer = _setup_wiki_repo(self.top, with_sql=True)
        kb = local / "kb"
        auto_pull.set_auto_pull(kb, True)
        _write_rows(peer / "kb", [_node("rule.first", "First", "First update.")])
        commit_a = _commit_and_push(peer, "commit a")
        tracking = _fetch(local)

        def move_upstream(_: Path) -> str | None:
            _write_rows(peer / "kb", [_node("rule.second", "Second", "Second update.")])
            _commit_and_push(peer, "commit b")
            _fetch(local)
            return None

        res = auto_pull.try_auto_pull(local, kb, tracking, validate=move_upstream)
        self.assertTrue(res.pulled, res.note)
        self.assertEqual(_git(local, "rev-parse", "HEAD"), commit_a)
        self.assertIn(commit_a[:8], res.note)

    def test_config_round_trips_newline_and_quotes(self) -> None:
        weird = '/tmp/wiki-"one"\nsecond'
        auto_pull._write_enabled({weird})
        parsed = tomllib.loads((self.cfg / "auto-pull.toml").read_text(encoding="utf-8"))
        self.assertEqual(parsed["wikis"], [{"path": weird, "enabled": True}])

    def test_query_and_answer_show_pulled_node_immediately(self) -> None:
        _, local, peer = _setup_wiki_repo(self.top, with_sql=True)
        kb = local / "kb"
        auto_pull.set_auto_pull(kb, True)

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(query.main(["alpha", "--kb", str(kb)]), 0, err.getvalue())
        self.assertIn("rule.alpha", out.getvalue())

        _write_rows(peer / "kb", [_node("rule.zephyr", "Zephyr policy", "Fresh zephyr rule from remote.")])
        sha_zephyr = _commit_and_push(peer, "add zephyr")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(query.main(["zephyr", "--kb", str(kb)]), 0, err.getvalue())
        self.assertIn("rule.zephyr", out.getvalue())
        self.assertIn(sha_zephyr[:8], err.getvalue())

        _write_rows(peer / "kb", [_node("rule.quasar", "Quasar policy", "Fresh quasar rule from remote.")])
        sha_quasar = _commit_and_push(peer, "add quasar")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(answer.main(["quasar", "--kb", str(kb), "--format", "json"]), 0, err.getvalue())
        packet = json.loads(out.getvalue())
        self.assertIn("rule.quasar", {row["id"] for row in packet["facts"]})
        self.assertIn(sha_quasar[:8], err.getvalue())

    def test_run_git_allows_diff_without_duplicate_fixed_options(self) -> None:
        _, local, _ = _setup_wiki_repo(self.top)
        cp = run_git(local, ["diff", "--name-only", "-z", "HEAD..HEAD"], text=True)
        self.assertEqual(cp.returncode, 0)


if __name__ == "__main__":
    unittest.main()
