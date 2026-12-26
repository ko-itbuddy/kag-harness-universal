"""Tests for opt-in local document auto-commit without bypassing hooks or signing."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import tests  # noqa: F401 - settings of its own
from kagkit.adapters.vcs import auto_commit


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


def _init_repo(top: Path) -> tuple[Path, Path]:
    repo = top / "repo"
    notes = repo / "notes"
    notes.mkdir(parents=True)
    (repo / ".gitignore").write_text("ignored.md\n", encoding="utf-8")
    (notes / "a.md").write_text("# v1\n", encoding="utf-8")
    (repo / "outside.txt").write_text("orig\n", encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo, notes


class AutoCommitTest(unittest.TestCase):
    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = self.top / "cfg"
        self.enterContext(mock.patch.dict(os.environ, {"KAG_CONFIG_DIR": str(self.cfg)}))

    def test_disabled_by_default(self) -> None:
        repo, notes = _init_repo(self.top)
        (notes / "a.md").write_text("# v2\n", encoding="utf-8")
        res = auto_commit.auto_commit_folder(repo, notes)
        self.assertFalse(res.committed)
        self.assertIn("disabled", res.reason)

    def test_commits_only_folder_docs_and_keeps_outside_staging(self) -> None:
        repo, notes = _init_repo(self.top)
        auto_commit.set_auto_commit(repo, notes, True)
        (repo / "outside.txt").write_text("staged outside\n", encoding="utf-8")
        _git(repo, "add", "outside.txt")
        (notes / "a.md").write_text("# v2\n", encoding="utf-8")
        (notes / "script.py").write_text("print(1)\n", encoding="utf-8")
        (notes / "ignored.md").write_text("skip\n", encoding="utf-8")
        (notes / "big.md").write_bytes(b"a" * (auto_commit._MAX_FILE_BYTES + 1))

        res = auto_commit.auto_commit_folder(repo, notes)
        self.assertTrue(res.committed, res.reason)
        self.assertEqual(res.files, ("notes/a.md",))
        self.assertEqual(_git(repo, "show", f"{res.commit}:notes/a.md"), "# v2")
        self.assertIn("AnchorWiki", _git(repo, "log", "-1", "--format=%B", res.commit))
        self.assertIn("notes/a.md", _git(repo, "log", "-1", "--format=%B", res.commit))
        self.assertEqual(_git(repo, "diff", "--cached", "--name-only"), "outside.txt")
        self.assertEqual(_git(repo, "show", f"{res.commit}:outside.txt"), "orig")

    def test_refuses_active_pre_commit_and_commit_msg_hooks(self) -> None:
        repo, notes = _init_repo(self.top)
        auto_commit.set_auto_commit(repo, notes, True)
        (notes / "a.md").write_text("# v2\n", encoding="utf-8")
        for hook_name in ("pre-commit", "commit-msg"):
            hook = repo / ".git" / "hooks" / hook_name
            hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            hook.chmod(0o755)
            res = auto_commit.auto_commit_folder(repo, notes)
            self.assertFalse(res.committed)
            self.assertIn(hook_name, res.reason)
            hook.unlink()

    def test_refuses_signed_repo(self) -> None:
        repo, notes = _init_repo(self.top)
        auto_commit.set_auto_commit(repo, notes, True)
        _git(repo, "config", "commit.gpgsign", "true")
        (notes / "a.md").write_text("# v2\n", encoding="utf-8")
        res = auto_commit.auto_commit_folder(repo, notes)
        self.assertFalse(res.committed)
        self.assertIn("signing", res.reason)

    def test_deleted_files_are_not_committed(self) -> None:
        repo, notes = _init_repo(self.top)
        auto_commit.set_auto_commit(repo, notes, True)
        (notes / "a.md").unlink()
        res = auto_commit.auto_commit_folder(repo, notes)
        self.assertFalse(res.committed)
        self.assertEqual(res.deleted, ("notes/a.md",))

    def test_refuses_merge_in_progress_and_detached_head(self) -> None:
        repo, notes = _init_repo(self.top)
        auto_commit.set_auto_commit(repo, notes, True)
        head = _git(repo, "rev-parse", "HEAD")
        (notes / "a.md").write_text("# v2\n", encoding="utf-8")

        merge_head = repo / ".git" / "MERGE_HEAD"
        merge_head.write_text(head + "\n", encoding="utf-8")
        res = auto_commit.auto_commit_folder(repo, notes)
        self.assertFalse(res.committed)
        self.assertIn("MERGE_HEAD", res.reason)
        merge_head.unlink()

        _git(repo, "checkout", "--quiet", "--detach", head)
        res = auto_commit.auto_commit_folder(repo, notes)
        self.assertFalse(res.committed)
        self.assertIn("detached", res.reason)

    def test_stops_on_secret_or_key_file(self) -> None:
        repo, notes = _init_repo(self.top)
        auto_commit.set_auto_commit(repo, notes, True)
        before = _git(repo, "rev-parse", "HEAD")
        (notes / ".env").write_text("FOO=bar\n", encoding="utf-8")
        res = auto_commit.auto_commit_folder(repo, notes)
        self.assertFalse(res.committed)
        self.assertIn("refused key/secret file", res.reason)
        self.assertEqual(_git(repo, "rev-parse", "HEAD"), before)
        (notes / ".env").unlink()

        fake_secret = "-----BEGIN OPENSSH " + "PRIVATE KEY-----\nAAAA\n"
        (notes / "leak.md").write_text(fake_secret, encoding="utf-8")
        res = auto_commit.auto_commit_folder(repo, notes)
        self.assertFalse(res.committed)
        self.assertIn("secret", res.reason)
        self.assertEqual(_git(repo, "rev-parse", "HEAD"), before)

    def test_skips_symlink_pointing_outside_folder(self) -> None:
        repo, notes = _init_repo(self.top)
        auto_commit.set_auto_commit(repo, notes, True)
        secret_file = self.top / "outside.md"
        secret_file.write_text("external\n", encoding="utf-8")
        (notes / "link.md").symlink_to(secret_file)
        res = auto_commit.auto_commit_folder(repo, notes)
        self.assertFalse(res.committed)
        self.assertIn("notes/link.md", res.skipped)


if __name__ == "__main__":
    unittest.main()
