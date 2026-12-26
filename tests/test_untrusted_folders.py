"""A KB or a source folder from someone else must not start programs, move files or show files of the user.

All folders are invented and made in a temporary place; "a program ran" is an empty marker file.
"""

from __future__ import annotations

import ast
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for place in (str(ROOT), str(ROOT / "tests")):
    if place not in sys.path:
        sys.path.insert(0, place)

import tests  # noqa: E402, F401 - settings of its own
from folders import keep_dumps_in_git, remove_tree  # noqa: E402
from hosted import HOST  # noqa: E402
from test_fresh_read import GitKBCase, commit_push, git  # noqa: E402

from tests.living_codec import WikiCodec, said_by_files  # noqa: E402
from kagkit.adapters.evidence.paper_adapter import PaperEvidenceAdapter  # noqa: E402
from kagkit.adapters.evidence.web_adapter import WebEvidenceAdapter  # noqa: E402
from kagkit.adapters.fs import LocalFS  # noqa: E402
from kagkit.adapters.vcs import git_env, git_facts, trust  # noqa: E402
from kagkit.adapters.vcs.all_settings import short_name  # noqa: E402
from kagkit.adapters.vcs.git_env import question_about  # noqa: E402
from kagkit.adapters.vcs.git_vcs import GitVersionControl  # noqa: E402
from kagkit.adapters.vcs.inside import write_unit  # noqa: E402
from kagkit.adapters.vcs.none_vcs import NoneVersionControl  # noqa: E402
from kagkit.adapters.vcs.source_files import files_under  # noqa: E402
from kagkit.adapters.vcs.worktree_snapshot import GitWorktreeSnapshotter  # noqa: E402
from kagkit.domain.model import Anchor, Locator, Rows, Source, SourceUnreachableError, UntrustedRepositoryError  # noqa: E402

LINE = re.compile(r"^  ([0-9a-f]{64} .+)$", re.MULTILINE)
MODES = unittest.skipUnless(os.name == "posix", "Windows has no modes that close a file or a folder")
# How plain git starts what stands under a key: a marker that cannot fire there would prove nothing.
STARTED_BY = {
    "core.sshCommand": ("ls-remote", "ssh://git.example.invalid/x"),
    "core.fsmonitor": ("status",),
    "diff.external": ("diff", "HEAD~1", "HEAD"),
    "diff.x.textconv": ("diff", "HEAD~1", "HEAD", "--", "code/app.py"),
    "filter.x.clean": ("hash-object", "--path=code/app.py", "code/app.py"),
    "filter.x.smudge": ("cat-file", "--filters", "HEAD:code/app.py"),
    "remote.origin.uploadpack": ("ls-remote", "origin"),
}


def link(at: Path, to: Path) -> None:
    try:
        at.symlink_to(to, target_is_directory=(at.parent / to).is_dir())
    except OSError as exc:
        raise unittest.SkipTest(f"no links here: {exc}") from exc


class Case(GitKBCase):
    """`self.user` is the folder that came from someone else; `self.settings` holds the user's own lists."""

    own_process = True  # what a command starts, says at a crash and leaves behind is what is tested

    def setUp(self) -> None:
        super().setUp()
        self.marks = self.tmp / "marks"
        self.marks.mkdir()
        self.settings = self.global_config.parent
        self.list = self.settings / "trusted-folders.txt"

    def mark(self, name: str, then: str = "") -> str:
        """A line for the shell of git that leaves a marker. It was started once by git, so it can."""
        line = f"touch '{(self.marks / name).as_posix()}'; {then or 'true'}"
        there = self.ran()
        self.started("-c", f"alias.fire=!{line}", "fire")
        self.assertIn(name, self.ran(), "the marker does not work")
        if name not in there:
            (self.marks / name).unlink()
        return line

    def started(self, *args: str, folder: Path | None = None) -> None:
        """Plain git, without what the program does to be safe. Whether it ends well is not asked."""
        subprocess.run(["git", *args], cwd=folder or self.tmp, stdin=subprocess.DEVNULL, capture_output=True, check=False)

    def ran(self) -> list[str]:
        return sorted(p.name for p in self.marks.iterdir())

    def own_setting(self, key: str, value: str) -> None:
        git(self.tmp, "config", "--file", str(self.global_config), "--add", key, value)

    def use(self, folder: Path | None = None, branch: str = "main") -> str:
        """All that a command does with a source: snapshot, fetch, list, read. Returns the refusal."""
        source = Source("app", "code", str(folder or self.user / "code"), branch)
        said: list[str] = []
        snapshotter = GitWorktreeSnapshotter(lambda message: said.append(f"WARN {message}"))
        try:
            for step in (
                lambda: snapshotter.snapshot("app", source.location, branch, kb_dir="", require_path=True),
                lambda: self.read_all(source),
            ):
                try:
                    with redirect_stderr(io.StringIO()):
                        step()
                except (SourceUnreachableError, RuntimeError) as exc:
                    said.append(str(exc))
        finally:
            snapshotter.close()
        return "\n | ".join(said)

    @staticmethod
    def read_all(source: Source) -> None:
        vcs = GitVersionControl()
        ok, info = vcs.fetch(source)
        if not ok:
            raise RuntimeError(info)
        sha = vcs.head(source)
        paths = [p for p in vcs.list_files(source, sha) if p.endswith(("app.py", "a.py"))]
        vcs.show(source, sha, paths[0])
        vcs.read_files(source, sha, paths)
        vcs.versions(source, paths[0])
        vcs.commits_of(source, paths[0])
        vcs.paths_ever(source)

    def accept(self, said: str) -> str:
        """What the user does after such a message: add the line it shows."""
        line = LINE.findall(said)[0]
        with self.list.open("a", encoding="utf-8") as out:
            out.write(line + "\n")
        self.list.chmod(0o600)
        return line

    def with_submodule(self) -> Path:
        """The checkout of a submodule in `self.user`, whose repository has a newer commit."""
        part = self.tmp / "part.git"
        git(self.tmp, "init", "-q", "-b", "main", str(part))
        (part / "a.py").write_text("a = 1\n", encoding="utf-8")
        (part / ".gitattributes").write_text("*.py filter=x\n", encoding="utf-8")
        git(part, "add", ".")
        git(part, "commit", "-qm", "part")
        allow = ("-c", "protocol.file.allow=always")
        git(self.author, *allow, "submodule", "--quiet", "add", f"{HOST}part.git", "code/part")
        for key, value in (("fetchRecurseSubmodules", "true"), ("ignore", "none")):
            git(self.author, "config", "-f", ".gitmodules", f"submodule.code/part.{key}", value)
        commit_push(self.author, {}, "with a part")
        git(self.user, *allow, "pull", "-q")
        git(self.user, *allow, "submodule", "--quiet", "update", "--init")
        (part / "a.py").write_text("a = 2\n", encoding="utf-8")
        git(part, "commit", "-qam", "newer")
        git(self.author / "code" / "part", *allow, "pull", "-q", "origin", "main")
        commit_push(self.author, {}, "newer part")
        return self.user / "code" / "part"


class TestSettingsOfTheFolder(Case):
    def test_any_setting_a_clone_does_not_have_stops_git_and_is_named(self) -> None:
        commit_push(self.author, {".gitattributes": "*.py filter=x diff=x\n", "code/app.py": "x = 2\n"}, "attributes")
        git(self.user, "pull", "-q")
        run, fired = self.mark("RAN"), set()
        for key, value in {
            "core.sshCommand": run,
            "core.gitProxy": run,
            "core.askPass": run,
            "core.alternateRefsCommand": run,
            "core.fsmonitor": run,
            "core.pager": run,
            "core.editor": run,
            "core.attributesFile": "/opt/x",
            "alias.fetch": f"!{run}",
            "credential.helper": "store",
            "credential.https://git.example.invalid.helper": f"!{run}",
            "diff.external": run,
            "diff.x.textconv": run,
            "filter.x.smudge": self.mark("RAN", "cat"),
            "filter.x.clean": self.mark("RAN", "cat"),
            "filter.x.process": run,
            "filter.lfs.smudge": self.mark("RAN", "cat"),
            "gpg.program": run,
            "hook.x.command": run,
            "http.proxy": "http://127.0.0.1:9",
            "http.sslVerify": "false",
            "http.https://git.example.invalid.extraHeader": "X: 1",
            "http.saveCookies": "true",
            "include.path": "/opt/x",
            "includeIf.gitdir:/tmp/**.path": "/opt/x",
            "lfs.url": "https://other.example.invalid/x",
            "lfs.storage": "/opt/x",
            "merge.x.driver": run,
            "protocol.ext.allow": "always",
            "remote.origin.proxy": "http://127.0.0.1:9",
            "remote.origin.lfsurl": "https://other.example.invalid/x",
            "remote.origin.uploadpack": self.mark("RAN", "git-upload-pack"),
            "remote.origin.vcs": "x",
            "remote.other.url": f"ext::sh -c {run}",
            "remote.two.url": str(self.tmp / "author"),
            "remote.three.url": (self.tmp / "author").as_uri(),
            "remote.four.url": "-oProxyCommand=x:y",
            "remote.five.url": "ssh://-oProxyCommand=x@git.example.invalid/y",
            "remote.--upload-pack=x.fetch": "+refs/heads/*:refs/remotes/x/*",
            "branch.main.pushRemote": "--upload-pack=x",
            "submodule.x.update": f"!{run}",
            "url.ext::sh .insteadOf": "https://",
            "url.https://other.example.invalid/.insteadOf": "https://git.example.invalid/",
            "some.new": "setting",
            # Next to settings that need no question:
            "blame.ignoreRevsFile": "/opt/x",
            "BLAME.ignoreRevsFile": "../author/code/app.py",
            "blame.ignorerevsfile": "~/x",
            "gitflow.path.hooks": "/opt/x",
            "gitflow.feature.finish.command": run,
            "gpg.ssh.program": run,
            "gpg.ssh.allowedSignersFile": "/opt/x",
            "gui.x.cmd": run,
            "guitool.x.cmd": run,
            "remote.pushDefault": "--upload-pack=x",
            "core.excludesFile": "/opt/x",
            "credential.https://git.example.invalid.useHttpPath": "true",
            "lfs.https://git.example.invalid/x.locksverify": run,
        }.items():
            with self.subTest(key):
                git(self.user, "config", key, value)
                try:
                    if key in STARTED_BY:
                        self.started(*STARTED_BY[key], folder=self.user)
                        self.assertEqual(self.ran(), ["RAN"], "plain git does not start it either")
                        (self.marks / "RAN").unlink()
                        fired.add(key)
                    said = self.use()
                    self.assertEqual(self.ran(), [])
                    self.assertIn(short_name(key).lower(), said.lower())
                    if key in ("remote.--upload-pack=x.fetch", "url.ext::sh .insteadOf"):  # shortened in the message
                        self.assertNotIn(key.lower(), said.lower())
                        note = f"   <- the first {len(key)} characters are the name" if "=" in key else ""
                        self.assertIn(f"  {key} = {value}{note}".lower(), question_about(self.user).whole.lower().splitlines())
                    self.assertIn(str(self.list), said)
                    self.assertNotIn("touch", said)  # the key, never the value
                finally:
                    git(self.user, "config", "--unset", key)
                    for left in self.marks.iterdir():
                        left.unlink()
        self.assertEqual(fired, set(STARTED_BY))
        self.assertEqual(self.use(), "")

    def test_the_message_says_what_it_is_and_what_to_do(self) -> None:
        git(self.user, "config", "core.sshCommand", "ssh -i mine")
        said = self.use()
        self.assertIn("you, or a tool you use, wrote them", said)
        self.assertRegex(said, r"(?s)scripts/trust\.py --kb .*To accept it, add this line to ")
        for address in (self.author.as_uri(), str(self.author), "../author"):
            folder = self.tmp / "copy"
            git(self.tmp, "clone", "-q", f"{HOST}remote.git", str(folder))
            git(folder, "remote", "set-url", "origin", address)
            with self.subTest(address):
                said = self.use(folder)
                self.assertIn("is a folder on this computer", said)
                self.assertIn("git remote set-url <remote> <address on the server>", said)
                self.assertNotIn("a plain clone does not have", said)
                git(folder, "config", "core.sshCommand", "ssh -i mine")
                both = self.use(folder)
                self.assertIn("is a folder on this computer", both)
                self.assertIn("a plain clone does not have (core.sshcommand)", both)
            remove_tree(folder)

    def test_an_address_may_only_use_known_ways_to_a_server(self) -> None:
        """`GIT_ALLOW_PROTOCOL` reaches git: an address that names a helper program is not followed."""
        with mock.patch.dict(os.environ):
            os.environ.pop("GIT_ALLOW_PROTOCOL", None)
            self.assertEqual(git_env._prepared(self.user, ["fetch", "origin"])[1]["GIT_ALLOW_PROTOCOL"], "file:git:http:https:ssh")
            cp = git_env.run_git(self.user, ["ls-remote", f"ext::sh -c {self.mark('RAN')}"], text=True)
            self.assertIn("not allowed", cp.stderr)
            self.assertEqual(self.ran(), [])
            os.environ["GIT_ALLOW_PROTOCOL"] = "https"  # the user's own rule stays
            self.assertEqual(git_env._prepared(self.user, ["fetch", "origin"])[1]["GIT_ALLOW_PROTOCOL"], "https")
            del os.environ["GIT_ALLOW_PROTOCOL"]
            self.own_setting("protocol.allow", "never")
            self.assertNotIn("GIT_ALLOW_PROTOCOL", git_env._prepared(self.user, ["fetch", "origin"])[1])

    def test_the_audit_says_it_and_ends_with_4(self) -> None:
        from scripts import security_audit

        git(self.user, "config", "core.sshCommand", self.mark("RAN"))
        out = io.StringIO()
        with mock.patch.object(security_audit, "ROOT", self.user), redirect_stderr(out):
            self.assertEqual(security_audit.main([]), 4)
        self.assertIn("nothing was checked", out.getvalue())
        self.assertEqual(len(LINE.findall(out.getvalue())), 1)

    def test_a_plan_never_calls_a_source_current(self) -> None:
        self.register()
        shown = self.ok("sync", "plan")
        self.assertRegex(shown, r"(?m)^app .* nothing to do as of the last fetch, not checked now$")
        self.assertNotIn("current", shown)
        git(self.user, "config", "core.sshCommand", self.mark("RAN"))
        for options in ((), ("--json",), ("--mode", "manual")):
            done = self.cli("sync", "plan", *options)
            self.assertEqual(done.returncode, 4, done.stderr)
            self.assertEqual(done.stdout.count("REFUSED, not read"), 2)  # both sources lie in that checkout
            self.assertIn("core.sshcommand", done.stderr)
            self.assertNotIn("Traceback", done.stderr)
        self.accept(done.stderr)
        self.ok("sync", "plan")
        self.assertEqual(self.ran(), [])

    def test_a_kb_branch_that_follows_an_address(self) -> None:
        """`gh pr checkout` writes the address of a fork where the name of a remote stands."""
        def note() -> tuple[str | None, str]:
            out = io.StringIO()
            with redirect_stderr(out):
                return GitWorktreeSnapshotter(lambda message: None).check_kb_repo(str(self.user)), out.getvalue()

        git(self.user, "config", "branch.main.remote", f"{HOST}remote.git")
        self.assertEqual(note()[0], None)
        commit_push(self.author, {"code/app.py": "x = 2\n"}, "newer")
        self.assertIn("is behind", note()[0])
        git(self.user, "pull", "-q", "origin", "main")
        commit_push(self.user, {"code/app.py": "x = 3\n"}, "ahead")
        git(self.author, "push", "-qf", "origin", "HEAD:main")
        self.assertEqual(note()[0], None)
        git(self.user, "config", "branch.main.remote", "https://other.example.invalid/gone.git")
        with mock.patch.dict(os.environ, {"GIT_ALLOW_PROTOCOL": "file"}):  # no network in a test
            text, said = note()
        self.assertIn("could not be checked", text)
        self.assertIn("first contact with other.example.invalid", said)

    def test_a_checkout_that_lies_elsewhere(self) -> None:
        git(self.user, "config", "core.worktree", str(self.author))
        self.assertIn("not started", self.use())

    def test_what_is_switched_off_needs_no_question(self) -> None:
        hooks = self.user / "own-hooks"
        for folder in (hooks, self.user / ".git" / "hooks"):
            folder.mkdir(exist_ok=True)
            for name in ("post-checkout", "reference-transaction", "post-index-change", "pre-auto-gc"):
                (folder / name).write_text(f"#!/bin/sh\n{self.mark('RAN')}\n", encoding="utf-8")
                (folder / name).chmod(0o755)
        git(self.user, "config", "core.hooksPath", str(hooks))  # husky does this
        git(self.user, "config", "gc.auto", "1")
        commit_push(self.author, {"code/more.py": "x = 1\n"}, "something to fetch")
        git(self.user, "update-ref", "refs/heads/other", "HEAD")
        self.assertEqual(self.ran(), ["RAN"], "plain git does not start them either")
        (self.marks / "RAN").unlink()
        self.assertEqual(self.use(), "")
        self.assertEqual(self.ran(), [])

    def test_a_setting_for_one_worktree_only_is_found(self) -> None:
        git(self.user, "config", "extensions.worktreeConfig", "true")
        git(self.user, "config", "--worktree", "core.sshCommand", self.mark("RAN"))
        self.assertIn("core.sshcommand", self.use())

    def test_the_names_in_the_settings_are_no_options(self) -> None:
        """The remote of the KB's branch is what the folder says; it reached `git fetch` as an option."""
        evil = f"--upload-pack={self.mark('RAN', 'false')}"
        with (self.user / ".git" / "config").open("a", encoding="utf-8") as out:
            out.write(
                f'[branch "main"]\n\tremote = "{evil}"\n\tmerge = refs/heads/main\n'
                f'[remote "{evil}"]\n\turl = .\n\tfetch = +refs/heads/*:refs/remotes/x/*\n'
            )
        git(self.user, "update-ref", "refs/remotes/x/main", "HEAD")
        with self.assertRaises(SourceUnreachableError):
            GitWorktreeSnapshotter(lambda message: None).check_kb_repo(str(self.user))
        self.assertEqual(self.ran(), [])

    def test_git_inside_a_submodule_is_not_started(self) -> None:
        inner = self.with_submodule()
        for key, value in (("remote.origin.uploadpack", "git-upload-pack"), ("filter.x.clean", "cat")):
            git(inner, "config", key, self.mark("RAN", value))
        os.utime(inner / "a.py", (1, 1))
        self.assertNotIn("not started", self.use())
        self.assertEqual(self.ran(), [])
        self.assertIn("filter.x.clean", self.use(inner))  # as a source of its own it is looked at
        self.assertEqual(self.ran(), [])

    def test_the_settings_of_the_user_go_on_working(self) -> None:
        commit_push(self.author, {".gitattributes": "*.py filter=mine\n"}, "attributes")
        self.own_setting("filter.mine.smudge", self.mark("MINE", "cat"))
        self.own_setting("credential.helper", f"!{self.mark('X')}")
        self.own_setting("core.sshCommand", "ssh -v")
        self.own_setting("http.proxy", "http://127.0.0.1:9")
        self.assertEqual(self.use(), "")
        self.assertEqual(self.ran(), ["MINE"])

    def test_a_command_says_it_and_ends_with_4(self) -> None:
        self.register()
        git(self.user, "config", "core.sshCommand", self.mark("RAN"))
        done = self.cli("answer", "refund")
        self.assertEqual(done.returncode, 4, done.stderr)
        self.assertIn("core.sshcommand", done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        self.accept(done.stderr)
        self.ok("answer", "refund")

    def test_the_settings_are_read_once_a_command(self) -> None:
        source = Source("app", "code", str(self.user), "main")
        started = []
        real = subprocess.run
        with git_facts.command_scope(), mock.patch(
            "subprocess.run", lambda argv, *a, **k: started.append(argv) or real(argv, *a, **k)
        ):
            vcs = GitVersionControl()
            for name in ("code/app.py", "docs/guide.md"):
                vcs.show(source, "HEAD", name)
        self.assertEqual(sum("--show-scope" in argv for argv in started), 1)


def _apples_git() -> bool:
    """Whether this computer has the git that Apple ships."""
    if sys.platform != "darwin" or not os.access("/usr/bin/git", os.X_OK):
        return False
    said = subprocess.run(["/usr/bin/git", "--version"], capture_output=True, text=True, check=False)
    return said.returncode == 0 and "Apple Git" in said.stdout


class TestSettingsThatCameWithGit(Case):
    """Apple's git has a settings file beside its own programs and calls the scope of it "unknown"."""

    def setUp(self) -> None:
        super().setUp()
        self.prefix = self.lay_out(self.tmp / "developer" / "usr")

    @staticmethod
    def lay_out(prefix: Path) -> Path:
        (prefix / "libexec" / "git-core").mkdir(parents=True)
        (prefix / "share" / "git-core").mkdir(parents=True)
        (prefix / "share" / "git-core" / "gitconfig").write_text("[credential]\n\thelper = osxkeychain\n", encoding="utf-8")
        return prefix

    def said(self, origin: str, scope: str = "unknown", programs: Path | str | None = None, folder: Path | None = None) -> str:
        """The refusal when git lists one more setting of this scope and origin, and names this place for its programs."""
        real = subprocess.run
        programs = self.prefix / "libexec" / "git-core" if programs is None else programs

        def run(argv: list[str], *args: Any, **how: Any) -> subprocess.CompletedProcess[str]:
            if "--exec-path" in argv:
                return subprocess.CompletedProcess(argv, 0, f"{how['env'].get('GIT_EXEC_PATH', programs)}\n", "")
            done = real(argv, *args, **how)
            if "--show-scope" in argv:
                done.stdout = f"{scope}\0{origin}\0credential.helper\nosxkeychain\0{done.stdout}"
            return done

        with mock.patch("subprocess.run", run), mock.patch.dict(git_env._PROGRAMS_OF_GIT, clear=True):  # another git each time
            try:
                git_env._prepared(folder or self.user, ["status"])
            except UntrustedRepositoryError as exc:
                return str(exc)
        return ""

    def beside(self, prefix: Path | None = None) -> str:
        return f"file:{(prefix or self.prefix) / 'share' / 'git-core' / 'gitconfig'}"

    def test_its_own_file_is_no_question(self) -> None:
        self.assertEqual(self.said(self.beside()), "")
        with mock.patch.dict(os.environ, GIT_EXEC_PATH=str(self.tmp)):  # git sets it for its hooks
            self.assertEqual(self.said(self.beside()), "")

    def test_git_is_asked_once_where_it_is_installed(self) -> None:
        """The repository itself is looked at again each time; a git that was replaced is asked anew."""
        asked: list[str] = []
        real = git_env._ask

        def ask(cwd: Path, *args: str, **how: Any) -> subprocess.CompletedProcess[str]:
            asked.append(args[0])
            return real(cwd, *args, **how)

        program = self.tmp / ("git.cmd" if os.name == "nt" else "git")
        program.write_text(f'@"{git_env._program()}" %*\n' if os.name == "nt" else f'#!/bin/sh\nexec "{git_env._program()}" "$@"\n', encoding="utf-8")
        program.chmod(0o755)
        with mock.patch.object(git_env, "_ask", ask), mock.patch.object(git_env, "_program", lambda: str(program)), \
                mock.patch.dict(git_env._PROGRAMS_OF_GIT, clear=True):
            for _ in range(3):
                git_env._settings_beside_git(self.user)
                git_env.repository_at(self.user)
            self.assertEqual((asked.count("--exec-path"), asked.count("config") >= 3), (1, True), asked)
            os.utime(program, ns=(1, 1))
            git_env._settings_beside_git(self.user)
            self.assertEqual(asked.count("--exec-path"), 2)

    def test_a_folder_without_a_repository(self) -> None:
        plain = self.tmp / "no-repository"
        plain.mkdir()
        self.assertEqual(self.said(self.beside(), folder=plain), "")
        self.assertIn("not an ordinary checkout", self.said("file:/elsewhere", folder=plain))

    def test_the_same_file_with_the_scope_of_the_repository(self) -> None:
        """`include.path` in the repository can name it too."""
        for scope in ("local", "worktree", "submodule", "", "Unknown", "something new"):
            with self.subTest(scope):
                self.assertIn("credential.helper", self.said(self.beside(), scope))

    def test_any_other_origin_of_unknown_scope(self) -> None:
        own = self.beside()
        file = own.removeprefix("file:")
        for origin in (
            "", "file:", file, f"blob:{file}", "standard input:", f"standard input:{file}", "command line:",
            f"command line:{file}", f"FILE:{file}", f'file:"{file}"', f"file: {file}", f"{own} ", f"{own}.", f"{own}\n",
            f"{own}.d/x", f"file:{own}", "file:.git/config", "file:share/git-core/gitconfig", f"{own}\udcff",
            f"file:{os.path.relpath(file, self.user)}", self.beside(self.lay_out(self.tmp / "other")),
            f"file:{self.user / '.git' / 'config'}", f"file:{self.prefix / 'etc' / 'gitconfig'}",
        ):
            with self.subTest(origin):
                self.assertIn("credential.helper", self.said(origin))

    def test_a_git_that_does_not_say_where_it_lies(self) -> None:
        for programs in ("", "libexec/git-core", self.prefix, self.prefix / "libexec", self.prefix / "bin" / "git-core",
                         self.tmp / "gone" / "libexec" / "git-core"):
            with self.subTest(str(programs)):
                self.assertIn("credential.helper", self.said(self.beside(), programs=programs))

    def test_a_git_that_lies_in_the_repository(self) -> None:
        """A folder can be laid out like the place of git, and a git in it can be found through PATH."""
        linked = self.tmp / "linked"
        git(self.user, "worktree", "add", "-q", "-b", "side", str(linked))
        self.assertEqual(self.said(self.beside(), folder=linked), "")
        inside, hidden = self.lay_out(self.user / "usr"), self.lay_out(self.user / ".git" / "usr")
        for prefix, folder in ((inside, self.user), (inside, self.user / "code"), (hidden, self.user), (hidden, linked)):
            with self.subTest(prefix=prefix.parent.name, folder=folder.name):
                self.assertIn("credential.helper", self.said(self.beside(prefix), programs=prefix / "libexec" / "git-core", folder=folder))

    def test_links(self) -> None:
        way = self.tmp / "link"
        link(way, self.prefix)
        self.assertEqual(self.said(self.beside(way), programs=way / "libexec" / "git-core"), "")
        self.assertEqual(self.said(self.beside(), programs=way / "libexec" / "git-core"), "")
        for end in (" ", "."):  # Windows drops them, so it is the same file there; elsewhere a link makes it so
            same = self.prefix / "share" / "git-core" / f"gitconfig{end}"
            if os.name != "nt":
                same.symlink_to("gitconfig")
            self.assertIn("credential.helper", self.said(f"file:{same}"))
        out = self.user / "out"  # the repository leads to the file of git
        link(out, self.prefix)
        self.assertIn("credential.helper", self.said(self.beside(out)))
        settings = self.prefix / "share" / "git-core" / "gitconfig"  # the file of git leads into the repository
        settings.unlink()
        link(settings, self.user / "code" / "app.py")
        self.assertIn("credential.helper", self.said(self.beside()))

    def test_only_this_file_is_let_through(self) -> None:
        git(self.user, "config", "core.sshCommand", "touch x")
        said = self.said(self.beside())
        self.assertIn("core.sshcommand", said)
        self.assertNotIn("credential.helper", said)

    @unittest.skipUnless(_apples_git(), "Apple's own git is not on this computer")
    def test_with_the_real_one(self) -> None:
        with mock.patch.dict(os.environ, PATH=f"/usr/bin{os.pathsep}{os.environ['PATH']}"):
            os.environ.pop("GIT_CONFIG_NOSYSTEM", None)  # the other tests switch this file off with it
            listed = subprocess.run(
                ["git", "config", "--list", "--show-scope", "--show-origin", "-z"],
                cwd=self.tmp, capture_output=True, text=True, check=True).stdout
            if "unknown\0file:" not in listed:
                self.skipTest("this git of Apple reads no settings file of its own")
            file = listed.split("unknown\0file:", 1)[1].split("\0", 1)[0]
            self.assertEqual([s for s in self.use().split("\n | ") if s and not s.startswith("WARN")], [])
            self.assertIsNone(question_about(self.tmp))
            git(self.user, "config", "include.path", file)
            question = question_about(self.user)
            assert question is not None
            self.assertIn("include.path", question.why)


class TestMarksOfThisFile(unittest.TestCase):
    def test_only_what_needs_file_modes_is_left_out_on_windows(self) -> None:
        def marked(node: ast.FunctionDef) -> bool:
            return any(isinstance(d, ast.Name) and d.id == "MODES" for d in node.decorator_list)

        def needs_modes(node: ast.AST) -> bool:
            """Windows takes any mode; one that opens or closes a file to somebody does nothing there."""
            return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "chmod" and not (
                node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value in (0o600, 0o755))

        tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
        tests = [f for c in tree.body if isinstance(c, ast.ClassDef) for f in c.body if isinstance(f, ast.FunctionDef)]
        needing = {f.name for f in tests if any(map(needs_modes, ast.walk(f)))}
        self.assertTrue(needing)
        self.assertEqual({f.name for f in tests if marked(f)}, needing)


class TestSettingsGitCannotRead(unittest.TestCase):
    def test_the_message_says_what_git_said(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "broken"
            broken.write_text("[user\n", encoding="utf-8")
            with mock.patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(broken)):
                git_facts.forget()
                with self.assertRaisesRegex(SourceUnreachableError, r"\(exit \d+\): .*broken.*; git 2\.30 or newer"):
                    git_env.run_git(tmp, ["rev-parse", "HEAD"])
            git_facts.forget()


class TestTrustList(Case):
    def test_the_line_from_the_message_lets_this_folder_with_these_settings_through(self) -> None:
        git(self.user, "config", "remote.origin.uploadpack", self.mark("RAN", "git-upload-pack"))
        said = self.use()
        self.assertEqual(self.ran(), [])
        line = LINE.findall(said)[0]
        self.assertTrue(line.endswith(f" {self.user}"))
        for wrong in ("", f"# {line}", str(self.user), "z" + line[1:], f"{line}/code"):
            self.list.write_text(wrong + "\n", encoding="utf-8")
            self.assertIn("remote.origin.uploadpack", self.use(), wrong)
        self.assertEqual(self.ran(), [])
        self.list.write_text(line + "\n", encoding="utf-8")
        self.list.chmod(0o600)
        self.assertEqual(self.use(), "")
        self.assertEqual(self.ran(), ["RAN"])

    @MODES
    def test_a_list_that_others_may_write_lets_nothing_through(self) -> None:
        git(self.user, "config", "remote.origin.uploadpack", self.mark("RAN", "git-upload-pack"))
        self.accept(self.use())
        self.list.chmod(0o666)
        self.assertIn("remote.origin.uploadpack", self.use())
        self.assertEqual(self.ran(), [])
        self.list.chmod(0o600)
        self.assertEqual(self.use(), "")
        self.assertEqual(self.ran(), ["RAN"])

    def test_another_folder_put_there_later_is_asked_about_again(self) -> None:
        git(self.user, "config", "core.sshCommand", "ssh -i mine")
        self.accept(self.use())
        self.assertEqual(self.use(), "")
        git(self.user, "config", "user.name", "someone")  # an ordinary change is no reason
        self.assertEqual(self.use(), "")
        git(self.user, "config", "core.sshCommand", self.mark("RAN"))
        self.assertIn("core.sshcommand", self.use())
        git(self.user, "config", "core.sshCommand", "ssh -i mine")
        git(self.user, "config", "core.askPass", "x")
        self.assertIn("core.askpass", self.use())

    def test_a_name_that_cannot_be_shown_is_never_offered(self) -> None:
        for name in ("a\u202eb",) if os.name == "nt" else ("a\nb", "a\x1b[2Kb", "a\u202eb"):  # Windows has no names with the others
            folder = self.tmp / name
            shutil.copytree(self.user, folder)
            git(folder, "config", "core.sshCommand", "x")
            with self.subTest(name):
                said = self.use(folder / "code")
                self.assertIn("rename it first" if name != "a\nb" else "not started", said)
                self.assertEqual(LINE.findall(said), [])
                self.assertNotIn(name, said)


class TestOtherPlaces(Case):
    def test_git_folders_that_lead_elsewhere(self) -> None:
        mine = self.tmp / "mine"
        git(self.tmp, "clone", "-q", f"{HOST}remote.git", str(mine))
        commit_push(mine, {"code/diary.txt": "MY OWN\n"}, "mine")
        git(mine, "update-ref", "refs/remotes/origin/main", "HEAD~1")
        before = git(mine, "for-each-ref")
        real = self.user / ".git"
        kept = self.tmp / "kept"

        def pointer() -> None:
            real.write_text(f"gitdir: {mine}/.git\n", encoding="utf-8")

        def linked() -> None:
            link(real, mine / ".git")

        def common() -> None:
            shutil.copytree(kept, real)
            (real / "commondir").write_text(f"{mine}/.git\n", encoding="utf-8")

        def borrowed() -> None:
            shutil.copytree(kept, real)
            (real / "objects" / "info" / "alternates").write_text(f"{mine}/.git/objects\n", encoding="utf-8")

        def refs() -> None:
            shutil.copytree(kept, real)
            shutil.rmtree(real / "refs" / "remotes")
            link(real / "refs" / "remotes", mine / ".git" / "refs" / "remotes")

        real.rename(kept)
        for change, word in ((pointer, ".git leads to"), (linked, ".git leads to"), (common, "commondir leads to"),
                             (borrowed, "alternates leads to"), (refs, ".git/refs/remotes leads to")):
            with self.subTest(change.__name__):
                if real.is_dir() and not real.is_symlink():
                    remove_tree(real)
                else:
                    real.unlink(missing_ok=True)
                change()
                said = self.use()
                self.assertIn(word, said)
                self.assertEqual(git(mine, "for-each-ref"), before)

    def test_folders_that_other_commands_remove_meanwhile(self) -> None:
        """Every command adds a worktree of its own to the same repository and takes it out again."""
        git_dir = (self.user / ".git").resolve()
        real, gone = os.scandir, []

        def scandir(folder: Path) -> object:
            found = real(folder)
            if folder == git_dir / "worktrees":
                found = list(found)
                for entry in found:  # listed, and gone before anyone looks into it
                    shutil.rmtree(entry.path)
                    gone.append(entry.name)
            return found

        for name in ("kag-snapshot-a", "kag-snapshot-b"):
            (git_dir / "worktrees" / name / "logs").mkdir(parents=True)
        with mock.patch.object(git_env.os, "scandir", scandir):
            self.assertEqual(git_env._links_out(git_dir), [])
        self.assertEqual(len(gone), 2)
        self.assertEqual(self.use(), "")

    @MODES
    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads everything")
    def test_a_folder_that_cannot_be_read_is_refused(self) -> None:
        closed = self.user / ".git" / "worktrees" / "closed"
        closed.mkdir(parents=True)
        self.addCleanup(closed.chmod, 0o700)
        closed.chmod(0)
        with self.assertRaises(PermissionError):
            git_env._links_out((self.user / ".git").resolve())
        snapshotter = GitWorktreeSnapshotter(lambda message: None)
        self.addCleanup(snapshotter.close)
        with self.assertRaisesRegex(SourceUnreachableError, "cannot open the repository"):
            snapshotter.snapshot("app", str(self.user / "code"), "main", kb_dir="", require_path=True)

    def test_a_folder_that_is_denied_while_it_is_deleted(self) -> None:
        git_dir = (self.user / ".git").resolve()
        going = git_dir / "worktrees" / "going"
        going.mkdir(parents=True)
        for answers in ([PermissionError, PermissionError, FileNotFoundError], [PermissionError] * 11):
            real, left = os.scandir, list(answers)

            def scandir(folder: Path) -> object:
                if folder == going:
                    raise left.pop(0)("deleted just now")  # noqa: B023
                return real(folder)  # noqa: B023

            with self.subTest(len(answers)), mock.patch.object(git_env.os, "scandir", scandir), \
                    mock.patch.object(git_env.time, "sleep") as slept:
                if answers[-1] is FileNotFoundError:
                    self.assertEqual(git_env._links_out(git_dir), [])
                else:
                    with self.assertRaises(PermissionError):
                        git_env._links_out(git_dir)
                self.assertEqual(left, [])
                self.assertEqual(slept.call_count, len(answers) - 1)
                self.assertLessEqual(sum(call.args[0] for call in slept.call_args_list), 0.51)

    def test_a_pushed_link_in_the_place_of_the_source_folder(self) -> None:
        own = self.tmp / "own"
        own.mkdir()
        (own / "app.py").write_text("MY_OWN = 1\n", encoding="utf-8")
        shutil.rmtree(self.author / "code")
        link(self.author / "code", own)
        commit_push(self.author, {}, "a link")
        self.assertTrue(git(self.author, "ls-tree", "HEAD", "code").startswith("120000 "))
        if os.name == "nt":  # git says in each clone whether it makes links; without them the name of the target is a text
            git(self.user, "config", "core.symlinks", "false")
            snapshotter = GitWorktreeSnapshotter(lambda message: None)
            self.addCleanup(snapshotter.close)
            there = Path(snapshotter.snapshot("app", str(self.user / "code"), "main", kb_dir="", require_path=True))
            self.assertEqual((there.is_symlink(), there.read_text(encoding="utf-8")), (False, own.as_posix()))
            git(self.user, "config", "core.symlinks", "true")
        self.assertIn("leads out of the repository", self.use())

    def places_with(self, words: str, *folders: Path) -> list[Path]:
        """The files below these folders that hold the words: SQL files, databases and all else."""
        return [p for folder in folders for p in sorted(folder.rglob("*")) if p.is_file() and words.encode() in p.read_bytes()]

    def test_a_source_or_a_pack_somewhere_else_on_the_machine(self) -> None:
        """A KB from someone else must not read the user's folders, and their text must not get into it."""
        own = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "own"
        own.mkdir()
        (own / "diary.md").write_text("# Mine\n\nmy own words\n", encoding="utf-8")
        settings = self.kb / "kb.toml"  # as init makes it: with a database of this machine
        settings.write_text(settings.read_text(encoding="utf-8").replace('cache = "null"\n', ""), encoding="utf-8")
        there = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.dict(os.environ, KAG_CACHE_DIR=str(there / "mine")))
        self.ok("add_source", "notes", str(own), "--kind", "doc")  # a command of the user names it: accepted
        self.ok("fetch")
        self.ok("ingest")
        self.assertIn("my own words", self.ok("query", "words"))
        self.assertTrue(self.places_with("my own words", there))
        self.assertEqual(self.places_with("my own words", self.kb), [])
        self.list.unlink()  # the same KB on another machine
        there /= "other"
        os.environ["KAG_CACHE_DIR"] = str(there)
        for command, args in (("query", ("words",)), ("check", ()), ("fetch", ()), ("ingest", ())):
            done = self.cli(command, *args)
            self.assertEqual(done.returncode, 4, command + done.stderr)
            self.assertIn(str(own), done.stderr)
            self.assertNotIn("my own words", done.stdout + done.stderr)
            self.assertEqual(self.places_with("my own words", self.kb, there), [], command)
        self.accept(done.stderr)
        self.ok("ingest")
        self.list.unlink()
        shutil.copytree(ROOT / "packs" / "code-repo", own / "pack")
        WikiCodec().write(str(self.kb / "dumps"), Rows.empty())
        self._write_kb_toml(own / "pack")
        self.assertEqual(self.cli("query", "words").returncode, 4)

    def test_a_kb_in_the_home_folder_does_not_open_all_of_it(self) -> None:
        self.assertTrue(trust.may_read(self.kb, self.tmp / "user"))
        with mock.patch.object(Path, "home", return_value=self.tmp):
            self.assertFalse(trust.may_read(self.kb, self.tmp / "user"))
            self.assertTrue(trust.may_read(self.kb, self.kb / "notes"))

    def test_the_address_is_shown_before_the_first_contact(self) -> None:
        def said() -> str:
            out = io.StringIO()
            with redirect_stderr(out):
                GitVersionControl().fetch(Source("app", "code", str(self.user), "main"))
            return out.getvalue()

        real = subprocess.run
        seen: list[bool] = []

        def run(argv, *args, **kwargs):
            if "fetch" in argv:
                seen.append((self.settings / "contacted-hosts.txt").exists())
            return real(argv, *args, **kwargs)

        with mock.patch("subprocess.run", run):
            self.assertIn("first contact with git.example.invalid", said())
        self.assertEqual(seen, [True])
        self.assertEqual(said(), "")
        git(self.user, "remote", "set-url", "origin", "git@other.example.invalid:x/y.git")
        with mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "false"}):
            self.assertIn("first contact with other.example.invalid", said())


class TestValues(Case):
    def test_a_branch_or_commit_of_a_row_is_never_an_option(self) -> None:
        own = self.tmp / "own.txt"
        own.write_text("mine", encoding="utf-8")
        vcs = GitVersionControl()
        for bad in (f"--output={own}", "-x", "main:code/app.py", "main..HEAD", "@{-1}", "a b", ":/v1", "main\n"):
            src = Source("app", "code", str(self.user), bad)
            for call in (vcs.head, vcs.paths_ever, vcs.list_files, lambda s: vcs.commits_of(s, "code/app.py")):
                with self.subTest(bad), self.assertRaises(RuntimeError):
                    call(src)
            src = Source("app", "code", str(self.user), "main")
            for name in ("show", "blob_sha", "exists"):
                with self.subTest(bad, call=name), self.assertRaises(RuntimeError):
                    getattr(vcs, name)(src, bad, "code/app.py")
            self.assertIsNone(vcs.blob_at(src, bad, "code/app.py"))
            self.assertFalse(vcs.has_commit(src, bad))
            self.assertIsNone(vcs.ancestry(src, bad))
        self.assertEqual(own.read_text(encoding="utf-8"), "mine")

    @unittest.skipIf(os.name == "nt", "git on Windows opens no file with a colon in its name")
    def test_a_planted_commit_in_the_evidence_writes_nothing(self) -> None:
        self.register()
        (self.marks / "planted:code").mkdir()
        planted, written = f"--output={self.marks}/planted", self.marks / "planted:code" / "app.py"
        self.started("show", f"{planted}:code/app.py", folder=self.user)  # <commit>:<path>, as the program asked git once
        self.assertTrue(written.is_file(), "plain git does not write it either")
        written.unlink()
        codec = WikiCodec()
        rows = codec.read(str(self.kb / "dumps"))
        for row in rows.table("evidence"):
            anchor = json.loads(row["anchor_json"])
            if "commit" in anchor:
                row["anchor_json"] = json.dumps(dict(anchor, commit=planted), sort_keys=True)
        codec.write(str(self.kb / "dumps"), rows)
        for command, args in (("check", ()), ("query", ("refund",)), ("answer", ("refund",))):
            self.assertNotIn("Traceback", self.cli(command, *args).stderr)
        self.assertEqual([p for p in self.marks.rglob("*") if p.is_file()], [])

    def test_only_known_commands_and_options_are_started(self) -> None:
        for args in (["log", "--output=x", "HEAD"], ["log", "HEAD", "--output=x"], ["fetch", "--upload-pack=x", "origin"],
                     ["fetch", "origin", "--upload-pack=x"], ["push", "origin"],
                     ["blame", "-L:apply_refund:code/app.py", "HEAD"], ["blame", "-L1,+2", "HEAD"], ["blame", "-L1,2x", "HEAD"],
                     ["blame", "--contents=x", "HEAD"], ["blame", "--ignore-revs-file=x", "HEAD"], ["blame", "-S", "x", "HEAD"],
                     ["blame", "HEAD", "-L1,2"], ["log", "-L1,2", "HEAD"], ["diff-tree", "--output=x", "HEAD"],
                     ["diff-tree", "-O", "x", "HEAD"], ["diff-tree", "HEAD", "--stdin"], ["worktree", "prune"], ["show", "HEAD"]):
            with self.subTest(args), self.assertRaises(ValueError):
                git_env.run_git(self.user, args)

    def test_blame_does_not_follow_a_list_that_leads_out(self) -> None:
        """Git opens the list of commits to skip in any case, and people name it for all repositories."""
        ask = ["blame", "-L1,1", "HEAD", "--", "code/app.py"]
        first = git(self.user, "rev-parse", "HEAD")
        self.own_setting("blame.ignoreRevsFile", ".skip")
        (self.user / ".skip").write_text(f"{first}\n", encoding="utf-8")
        done = git_env.run_git(self.user / "code", ["blame", "-L1,1", "HEAD", "--", "app.py"], text=True)
        self.assertEqual((done.returncode, done.stdout.split()[0]), (0, first), done.stderr)
        self.assertIn("\nboundary\n", done.stdout)
        own = self.tmp / "own.txt"
        own.write_text("my own words\n", encoding="utf-8")
        (self.user / ".skip").unlink()
        link(self.user / ".skip", own)
        for folder in (self.user, self.user / "code"):
            with self.assertRaisesRegex(RuntimeError, "object name list") as raised:
                git_env.run_git(folder, ask)
            self.assertNotIn("my own", str(raised.exception))

    def test_a_long_answer_that_breaks_off_is_told(self) -> None:
        commits = self.tmp / "commits"
        head = git(self.user, "rev-parse", "HEAD")
        args = ["diff-tree", "--stdin", "--root", "-r", "-p", "-U0", "--format=%x01%H"]
        commits.write_text(f"{head}\n", encoding="ascii")
        with commits.open("rb") as given, git_env.stream_git(self.user, args, given) as answer:
            self.assertIn(b"+def apply_refund", answer.out.read())
            self.assertFalse(answer.failed)
        self.assertFalse(answer.failed)
        with git_env.stream_git(self.user, ["log", "--format=%H", head]) as answer:
            self.assertTrue(answer.failed, "not read to its end")
        with git_env.stream_git(self.user, ["log", "--format=%H", "0" * 40]) as answer:
            self.assertEqual(answer.out.read(), b"")
            self.assertTrue(answer.failed)
        with git_env.stream_git(self.user, ["cat-file", "blob", f"{head}:gone"]) as answer:
            self.assertTrue(answer.failed)

    def test_git_is_started_in_one_place(self) -> None:
        """The name of the program, in whatever form it reaches a call, stands in `git_env.py` only,
        and a file that begins to start programs has to be added here by someone who looked at it."""
        named, starting = [], set()
        for path in [p for top in ("kagkit", "scripts") for p in (ROOT / top).rglob("*.py")]:
            where = path.relative_to(ROOT).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.fullmatch(r"(?:.*[\\/])?git(?:\.exe)?", node.value):
                    named.append(where)
                called = ast.unparse(node) if isinstance(node, ast.Attribute) else ""
                if re.fullmatch(r"subprocess\.(run|Popen|call|check_call|check_output|getoutput|getstatusoutput)"
                                r"|os\.(system|popen|startfile|exec\w+|spawn\w+|posix_spawnp?)|asyncio\.create_subprocess_\w+", called):
                    starting.add(where)
                if isinstance(node, ast.ImportFrom) and node.module in ("subprocess", "os", "asyncio.subprocess"):
                    self.assertFalse([a.name for a in node.names if a.name != "PathLike"], f"{where}:{node.lineno}")
                if isinstance(node, ast.Import):
                    self.assertFalse([a.name for a in node.names if a.name in ("subprocess", "os") and a.asname], where)
        self.assertEqual(sorted(p for p in named if p != "kagkit/adapters/vcs/git_env.py"), [
            "kagkit/adapters/vcs/git_vcs.py",  # the name of the adapter
            "kagkit/domain/git_address.py",  # an address that begins with `git://`
            "kagkit/domain/log_lines.py",  # who wrote a line: `by: git`
            "kagkit/domain/personal_data.py",  # the user name in `git@host`, which is no person
            *["scripts/install.py"] * 3,  # whether it is installed
        ])
        self.assertEqual(starting, {
            "kagkit/adapters/collab/command.py",
            "kagkit/adapters/companions.py",  # `skillshare` and `claude` of a full folder of PATH list what they have, from the home folder
            "kagkit/adapters/connectors/github.py",  # `gh` of a full folder of PATH, calling the GitHub API
            "kagkit/adapters/grouper/child.py",  # this Python with scripts/group.py
            "kagkit/adapters/key_store.py",  # the key store of the system, by its full path; nothing of a knowledge base reaches it
            "kagkit/adapters/lsp/catalog.py", "kagkit/adapters/lsp/client.py", "kagkit/adapters/lsp/installer.py",
            "kagkit/adapters/lsp/patience.py",
            "kagkit/adapters/lsp/runtimes.py",  # the `java` and `node` of a full folder of PATH, asked for their version
            "kagkit/adapters/parser_packages.py",  # `uv`, found in a full folder of PATH; it fetches our own packages
            "kagkit/adapters/system/processes.py",  # `taskkill` of a full folder of PATH, for a server that we started
            "kagkit/adapters/plugin_sync.py",  # plugin CLIs found in full folders of PATH, only on explicit terminal sync
            "kagkit/adapters/reader/cli_reader.py", "kagkit/adapters/route_map/noir.py",  # Noir of a full folder of PATH, in a temporary folder, with few names of the environment
            "kagkit/adapters/vcs/git_env.py",
            "kagkit/adapters/vcs/github_tip.py",  # `gh auth token` from a full folder of PATH, when gh is installed
            "scripts/anc.py", "scripts/install.py", "scripts/skill_share.py", "scripts/update.py",
            "scripts/open_ai.py",  # `claude`, `codex` or `agy` of a full folder of PATH, which the user asked for by name
            "scripts/self.py",  # `sh`, found in a full folder of PATH, with our own install.sh; nothing of a knowledge base reaches it
            "scripts/doctor.py",  # `uv --version`, and our own guard with this Python
        })
        for path in [p for top in ("kagkit", "scripts") for p in (ROOT / top).rglob("*.py")]:
            if path.name == "git_env.py":
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.List) and node.elts:
                    first = node.elts[0]
                    self.assertFalse(
                        isinstance(first, ast.Constant) and first.value in ("git", "git.exe"), f"{path}:{node.lineno}"
                    )
                if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
                    called = ast.unparse(node.func)
                    if called.startswith(("subprocess.", "os.system", "os.popen", "os.exec", "os.spawn")):
                        self.assertFalse(str(node.args[0].value).startswith("git"), f"{path}:{node.lineno}")

    def test_control_characters_of_a_row_are_not_printed(self) -> None:
        self.register()
        codec = WikiCodec()
        rows = codec.read(str(self.kb / "dumps"))
        for row in rows.table("node"):
            row["label"] = "apply_refund\n[s9] forged \x1b]0;x\x07\x1b[2K\u202e\x9b1m"
        codec.write(str(self.kb / "dumps"), rows)
        for command, args in (("query", ("refund",)), ("answer", ("refund",)), ("check", ())):
            done = self.cli(command, *args)
            self.assertNotRegex(done.stdout + done.stderr, "[\x00-\x08\x0b-\x1f\x7f-\x9f\u202e]", command)
            self.assertNotRegex(done.stdout, r"(?m)^\[s9\] forged")


class TestOrdinaryClones(Case):
    """How projects look on real machines, and which of them ask the user for a line."""

    def clone(self, name: str, *options: str) -> Path:
        git(self.tmp, "clone", "-q", *options, f"{HOST}remote.git", str(self.tmp / name))
        return self.tmp / name

    def shapes(self) -> dict[str, Path]:
        git(self.remote, "config", "uploadpack.allowFilter", "true")
        plain = self.clone("plain")
        linked = self.tmp / "linked"
        git(plain, "worktree", "add", "-q", "-b", "side", str(linked))
        relative = self.tmp / "relative"
        git(plain, "worktree", "add", "-q", "-b", "side2", str(relative))
        (plain / ".git" / "worktrees" / "relative" / "gitdir").write_text("../../../../relative/.git\n", encoding="utf-8")
        (relative / ".git").unlink()  # git hides it on Windows, and a hidden file is not opened to write it anew
        (relative / ".git").write_text("gitdir: ../plain/.git/worktrees/relative\n", encoding="utf-8")
        sparse = self.clone("sparse", "--sparse")
        git(sparse, "sparse-checkout", "set", "code")
        partial = self.clone("partial", "--filter=blob:none")
        lfs = self.clone("lfs")
        for key, value in (("clean", "git-lfs clean -- %f"), ("smudge", "git-lfs smudge -- %f"),
                           ("process", "git-lfs filter-process"), ("required", "true")):
            git(lfs, "config", f"filter.lfs.{key}", value)
        git(lfs, "config", "lfs.repositoryformatversion", "0")
        git(lfs, "config", "lfs.https://git.example.invalid/remote.git/info/lfs.access", "basic")
        git(lfs, "config", "lfs.https://git.example.invalid/remote.git/info/lfs.locksverify", "true")
        tools = self.clone("tools")
        for key, value in {
            "core.hooksPath": ".husky/_", "branch.main.vscode-merge-base": "origin/main", "submodule.active": ".",
            "remote.origin.gh-resolved": "base", "user.email": "t@example.invalid", "pull.rebase": "true",
            "branch.main.rebase": "true", "push.autoSetupRemote": "true", "core.autocrlf": "input", "commit.gpgsign": "true",
            "branch.pr.remote": "https://github.example.invalid/a/b.git", "branch.pr.merge": "refs/pull/7/head",
            # git-flow, git-gui, scalar and habits of people
            "gitflow.branch.master": "main", "gitflow.prefix.feature": "feature/", "gitflow.prefix.versiontag": "",
            "gitflow.path.hooks": str(tools / ".git" / "hooks"), "gui.geometry": "887x427+156+156 171 192",
            "gui.encoding": "utf-8", "color.ui": "always", "color.diff": "always", "color.diff.old": "red bold",
            "diff.algorithm": "histogram", "branch.sort": "-committerdate", "remote.pushDefault": "origin",
            "gpg.format": "ssh", "windows.appendAtomically": "false", "commit.template": "~/.gitmessage",
            "blame.ignoreRevsFile": ".git-blame-ignore-revs",
            "am.keepCR": "true", "commitGraph.changedPaths": "true", "commitGraph.generationVersion": "1",
            "credential.https://dev.azure.com.useHttpPath": "true", "feature.experimental": "false",
            "feature.manyFiles": "false", "fetch.showForcedUpdates": "false", "fetch.unpackLimit": "1",
            "fetch.writeCommitGraph": "false", "gui.GCWarning": "false", "index.skipHash": "true",
            "index.threads": "true", "index.version": "4", "merge.renames": "true", "merge.stat": "false",
            "pack.useBitmaps": "false", "pack.usePathWalk": "true", "receive.autoGC": "false",
            "status.aheadBehind": "false", "log.excludeDecoration": "refs/prefetch/*",
            "core.untrackedCache": "true", "core.fsmonitor": "true",
            "branch.기능/환불(1).merge": "refs/heads/기능/환불(1)", "branch.기능/환불(1).remote": "origin",
        }.items():
            git(tools, "config", key, value)
        ssh = self.clone("ssh")
        self.own_setting(f"url.{self.tmp.as_uri()}/.insteadOf", "git@git.example.invalid:")
        git(ssh, "remote", "set-url", "origin", "git@git.example.invalid:remote.git")
        shallow = self.clone("shallow", "--depth", "1")
        part = self.with_submodule()
        return {
            "plain": plain, "linked worktree": linked, "relative worktree": relative, "sparse": sparse,
            "partial": partial, "shallow": shallow, "one branch": self.clone("one", "--single-branch"), "LFS": lfs,
            "tools": tools, "ssh address": ssh, "with a submodule": self.user, "the submodule": part,
        }

    def test_they_work_without_a_question(self) -> None:
        for name, folder in self.shapes().items():
            with self.subTest(name):
                said = [s for s in self.use(folder).split("\n | ") if s and not s.startswith("WARN")]
                self.assertEqual(said, [])
        self.assertFalse(self.list.exists())

    def test_what_starts_a_program_needs_one_line_once(self) -> None:
        for name, settings in {
            "deploy key": {"core.sshCommand": "ssh -i ~/.ssh/deploy -o IdentitiesOnly=yes"},
            "login helper": {"credential.helper": "!aws codecommit credential-helper $@", "credential.UseHttpPath": "true"},
            "encrypted files": {"filter.crypt.smudge": "cat", "filter.crypt.clean": "cat", "diff.crypt.textconv": "cat"},
            "proxy": {"http.proxy": "http://127.0.0.1:9"},
        }.items():
            with self.subTest(name):
                folder = self.clone(name.replace(" ", "-"))
                for key, value in settings.items():
                    git(folder, "config", key, value)
                said = self.use(folder)
                for key in settings:
                    self.assertIn(key.lower(), said.lower())
                self.assertEqual(len(set(LINE.findall(said))), 1)
                self.accept(said)
                self.assertEqual(self.use(folder), "")

    def test_lfs_addresses_in_the_repository_are_not_followed(self) -> None:
        plain = "[lfs]\n\tfetchexclude = *.bin\n"
        commit_push(self.author, {".lfsconfig": plain, ".gitattributes": "*.py filter=mine\n"}, "lfs")
        self.own_setting("filter.mine.smudge", f"echo \"skip=$GIT_LFS_SKIP_SMUDGE\" >> '{self.marks.as_posix()}/env'; cat")
        self.assertEqual(self.use(), "")
        self.assertEqual((self.marks / "env").read_text(encoding="utf-8").split(), ["skip="])
        commit_push(self.author, {".lfsconfig": f"{plain}\turl = https://other.example.invalid/x\n"}, "elsewhere")
        said = self.use()
        self.assertIn("other.example.invalid", said)
        self.assertEqual((self.marks / "env").read_text(encoding="utf-8").split()[-1], "skip=1")
        self.accept(said)
        self.assertEqual(self.use(), "")


def _png() -> bytes:
    return b"\x89PNG\r\n\x1a\n" + (13).to_bytes(4, "big") + b"IHDR" + (64).to_bytes(4, "big") * 2 + b"\x08\x02" + bytes(7)


def _source(name: str = "s1") -> dict[str, object]:
    return {"name": name, "kind": "doc", "location": "../docs", "main_branch": None, "settings_json": "{}"}


class Folder(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.kb = self.tmp / "kb"
        self.dumps = self.kb / "dumps"
        self.kb.mkdir()
        self.codec = WikiCodec()
        rows = Rows.empty()
        rows.upsert("source", _source())
        self.codec.write(str(self.dumps), rows)
        self.before = self.content()

    def content(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in self.dumps.iterdir()}

    def link(self, at: Path, to: Path) -> None:
        link(at, to)


class TestJournal(Folder):
    def journal(self, committed: str, files: dict[str, str]) -> Path:
        folder = self.kb / ".state" / "dumps-journal"
        folder.mkdir(parents=True)
        for name, text in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text, encoding="utf-8")
        (folder / "COMMIT").write_text(committed, encoding="utf-8")
        return folder

    def refused(self) -> str:
        with self.assertRaises(ValueError) as raised:
            self.codec.read(str(self.dumps))
        self.assertEqual(self.content(), self.before)
        self.assertTrue((self.kb / ".state" / "dumps-journal").exists(), "left there to be looked at")
        return str(raised.exception)

    def test_only_dump_files_are_moved(self) -> None:
        outside = self.tmp / "outside.txt"
        for committed, files in {
            "../../planted.txt": {"../../planted.txt": "x"},
            str(outside): {"node.sql": ""},
            "node.sql other.sql": {"node.sql": "", "other.sql": ""},
            "node.sql": {"node.sql": "", "run.sh": ""},
            "../kb.toml": {"node.sql": ""},
        }.items():
            with self.subTest(committed):
                folder = self.journal(committed, files)
                self.assertIn("nothing was moved", self.refused())
                self.assertFalse(outside.exists() or (self.tmp / "planted.txt").exists())
                for path in sorted(folder.rglob("*"), reverse=True):
                    path.unlink()
                folder.rmdir()

    def test_no_links(self) -> None:
        own = self.tmp / "own.txt"
        own.write_text("mine", encoding="utf-8")
        folder = self.journal("node.sql", {})
        self.link(folder / "node.sql", own)
        self.refused()

    def test_a_state_folder_that_is_a_link(self) -> None:
        elsewhere = self.tmp / "elsewhere"
        (self.kb / ".state").rename(elsewhere)
        self.link(self.kb / ".state", elsewhere)
        with self.assertRaisesRegex(ValueError, "link"):
            self.codec.read(str(self.dumps))

    def test_a_write_that_was_committed_is_still_finished(self) -> None:
        keep_dumps_in_git(self.kb)
        text = self.before["source.sql"].decode().replace("'s1'", "'s2'")
        self.journal("source.sql\nnode.sql", {"source.sql": text})  # node.sql had been moved already
        self.assertEqual([s["name"] for s in self.codec.read(str(self.dumps)).table("source")], ["s2"])
        self.assertFalse((self.kb / ".state" / "dumps-journal").exists())


class TestDumpsAreData(Folder):
    def test_a_dump_that_is_a_link_is_refused(self) -> None:
        own = self.tmp / "own.txt"
        own.write_text("my own words", encoding="utf-8")
        (self.dumps / "node.sql").unlink()
        self.link(self.dumps / "node.sql", own)
        for read in (
            lambda: self.codec.read(str(self.dumps)),
            lambda: self.codec.look(str(self.dumps), "node").__enter__(),
            lambda: self.codec.fingerprint(str(self.dumps)),
        ):
            with self.assertRaisesRegex(ValueError, "link") as raised:
                read()
            self.assertNotIn("my own", str(raised.exception))

    def test_an_error_does_not_repeat_the_line(self) -> None:
        good = self.before["source.sql"].decode().strip()
        for line in ("my own words", good.replace("NULL", "words"), good.replace("NULL", "NULL words"),
                     good.replace("NULL", "char(10) || words"), good.replace('INTO "source"', 'INTO "words"')):
            (self.dumps / "source.sql").write_text(line + "\n", encoding="utf-8")
            with self.subTest(line), self.assertRaises(ValueError) as raised:
                self.codec.read(str(self.dumps))
            self.assertRegex(str(raised.exception), r"source\.sql:1")
            self.assertNotIn("words", str(raised.exception))

    def test_sql_in_a_dump_is_never_executed(self) -> None:
        good = self.before["source.sql"].decode().strip()
        target = self.tmp / "made.db"
        opened, ran = sqlite3.connect, []

        def listened(*given: Any, **named: Any) -> sqlite3.Connection:
            connection = opened(*given, **named)
            connection.set_trace_callback(ran.append)
            return connection

        for line, sql in ((f"ATTACH DATABASE '{target}' AS x;", str(target)), (f"{good} DROP TABLE node;", "DROP TABLE node"),
                          (good.replace("NULL", "(SELECT 1)"), "(SELECT 1)"), (good.replace("NULL", "load_extension('x')"), "load_extension")):
            (self.dumps / "source.sql").write_text(line + "\n", encoding="utf-8")
            with self.subTest(line, by="the parser"), self.assertRaises(ValueError), \
                    mock.patch.object(sqlite3, "connect", side_effect=AssertionError("a database was opened")):
                said_by_files(str(self.dumps))
            with self.subTest(line, by="a command"), mock.patch.object(sqlite3, "connect", listened):
                for codec in (self.codec, WikiCodec()):
                    with self.assertRaises(ValueError):
                        codec.read(str(self.dumps))
                self.assertTrue(ran, "nothing was listened to")
                self.assertEqual([one for one in ran if sql in one], [])
        self.assertFalse(target.exists())


class TestLinksOutOfAFolder(Folder):
    def setUp(self) -> None:
        super().setUp()
        self.own = self.tmp / "own"
        self.own.mkdir()
        (self.own / "note.md").write_text("my own words", encoding="utf-8")
        self.docs = self.tmp / "docs"
        self.docs.mkdir()
        (self.docs / "real.md").write_text("# Real\n", encoding="utf-8")
        self.link(self.docs / "one.md", self.own / "note.md")
        self.link(self.docs / "all", self.own)
        self.link(self.docs / "same.md", self.docs / "real.md")

    def test_only_what_lies_in_the_folder_is_listed(self) -> None:
        wanted = ["real.md", "same.md"]
        self.assertEqual([p.name for p in files_under(self.docs, "*.md")], wanted)
        self.assertEqual([Path(p).name for p in LocalFS(ROOT).list_files(str(self.docs), "*.md")], wanted)
        self.assertEqual(NoneVersionControl().list_files(Source("d", "doc", str(self.docs), None)), wanted)

    def test_a_web_snapshot_that_is_a_link(self) -> None:
        web = WebEvidenceAdapter(str(self.docs))
        source = Source("w", "web", "https://example.invalid", None)
        for name in ("one.md", "all/note.md", "../own/note.md"):
            with self.subTest(name), self.assertRaises(FileNotFoundError):
                web.read(source, Locator("web", {}), Anchor("web", {"snapshot": name}))

    def test_a_paper_that_is_a_link(self) -> None:
        source, place = Source("p", "paper", str(self.docs), None), Locator("paper", {"doi": "one.md", "page": 1, "paragraph": 1})
        for name in ("one.md", "all/note.md", "../own/note.md"):
            with self.subTest(name), self.assertRaises(FileNotFoundError):
                PaperEvidenceAdapter().read(source, place, Anchor("paper", {"file": name}))

    def test_a_kb_whose_folders_lead_out_is_refused(self) -> None:
        (self.kb / "kb.toml").write_text('pack = "packs/code-repo"\n', encoding="utf-8")
        for name, target in (("snapshots", self.own), ("kb.db", self.own / "note.md")):
            self.link(self.kb / name, target)
            with self.assertRaisesRegex(ValueError, "leads out"):
                LocalFS(ROOT).read_kb_config(str(self.kb))
            (self.kb / name).unlink()

    def test_a_folder_of_the_kb_the_user_keeps_elsewhere(self) -> None:
        (self.kb / "kb.toml").write_text('pack = "packs/code-repo"\n', encoding="utf-8")
        self.link(self.kb / "snapshots", self.own)
        with mock.patch.dict(os.environ, {"KAG_CONFIG_DIR": str(self.tmp / "settings")}):
            with self.assertRaises(ValueError) as raised:
                LocalFS(ROOT).read_kb_config(str(self.kb))
            (self.tmp / "settings").mkdir(mode=0o700)
            trust.trust_file().write_text(LINE.findall(str(raised.exception))[0] + "\n", encoding="utf-8")
            trust.trust_file().chmod(0o600)
            LocalFS(ROOT).read_kb_config(str(self.kb))

    def test_a_unit_file_is_not_written_through_a_link(self) -> None:
        self.link(self.docs / "TEAM-1.unit.md", self.own / "note.md")
        for folder, name in ((self.docs, "TEAM-1.unit.md"), (self.docs, "all/new.unit.md")):
            with self.assertRaisesRegex(ValueError, "link"):
                write_unit(folder, name, "x")
        self.assertEqual((self.own / "note.md").read_text(encoding="utf-8"), "my own words")
        self.assertEqual([p.name for p in self.own.iterdir()], ["note.md"])

    def test_no_connector_writes_through_a_link(self) -> None:
        from kagkit.adapters.cache.image_cache import DesignImageCache
        from kagkit.adapters.connectors.confluence import ConfluenceConnector
        from kagkit.adapters.connectors.figma import FigmaConnector
        from kagkit.adapters.connectors.jira import JiraConnector

        def figma(url: str, headers: dict[str, str]) -> dict:
            if "/images/" in url:
                return {"images": {"12:34": "https://img.example.invalid/x.png"}}
            return {"version": "1", "nodes": {"12:34": {"document": {"name": "X", "type": "COMPONENT", "children": []}}}}

        def confluence(url: str, headers: dict[str, str]) -> dict:
            return {"title": "X", "version": {"number": 7}, "body": {"storage": {"value": "<p>x</p>"}}, "metadata": {}}

        def jira(url: str, headers: dict[str, str]) -> dict:
            return {"fields": {"summary": "X", "status": {"name": "Open"}, "updated": "2026-12-21T10:00:00Z"}}

        cache = DesignImageCache(self.tmp / "cache")
        common = {"token": "fake-for-test", "http_get_bytes": lambda url, headers: _png(), "image_cache": cache}
        connectors = {
            "https://www.figma.com/design/K/App?node-id=12-34": FigmaConnector(http_get_json=figma, **common),
            "https://docs.example.invalid/wiki/spaces/E/pages/5/X": ConfluenceConnector(
                base_url="https://docs.example.invalid/wiki", email="t@example.invalid", http_get_json=confluence, **common),
            "TEAM-1": JiraConnector(
                base_url="https://jira.example.invalid", email="t@example.invalid", http_get_json=jira, **common),
        }
        for address, connector in connectors.items():
            with self.subTest(connector.kind):
                folder = self.tmp / connector.kind
                target = connector.parse_target(address)
                connector.sync_unit(target, source_name="s", source_dir=str(folder))
                (unit,) = folder.iterdir()
                unit.unlink()
                self.link(unit, self.own / "note.md")
                with self.assertRaisesRegex(ValueError, "link"):
                    connector.sync_unit(target, source_name="s", source_dir=str(folder))
                self.assertEqual((self.own / "note.md").read_text(encoding="utf-8"), "my own words")

    def test_an_export_does_not_write_through_a_link(self) -> None:
        from kagkit.adapters.cache.image_cache import DesignImageCache
        from scripts import design_unit

        text = "---\nunit_id: x\ntitle: X\nunit_kind: component\nversion: 1\n---\n\nbody\n"
        (self.docs / "x.unit.md").write_text(text, encoding="utf-8")
        ready = mock.Mock(kb_dir=self.kb, dump_dir=self.dumps)
        out = self.tmp / "out"

        def export() -> int:
            with mock.patch.object(design_unit, "load_kb_context", return_value=ready), \
                    mock.patch.object(design_unit, "resolve_source_dir", return_value=str(self.docs)), \
                    mock.patch.object(design_unit, "make_asset_cache", return_value=DesignImageCache(self.tmp / "cache")), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                return design_unit.main(["export-bundle", "--kb", str(self.kb), "--source", "s", "--out", str(out)])

        self.assertEqual(export(), 0)
        (unit,) = out.iterdir()
        for name in ("doc.md", "meta.json"):
            (unit / name).unlink()
            self.link(unit / name, self.own / "note.md")
            with self.subTest(name), self.assertRaisesRegex(ValueError, "link"):
                export()
            (unit / name).unlink()
            self.assertEqual(export(), 0)
        shutil.rmtree(unit)
        self.link(unit, self.own)
        with self.assertRaisesRegex(ValueError, "link"):
            export()
        self.assertEqual({p.name: p.read_text(encoding="utf-8") for p in self.own.iterdir()}, {"note.md": "my own words"})

    def test_nothing_is_written_through_a_link(self) -> None:
        stamp = self.kb / ".state" / "fetch-stamp.json"
        self.link(Path(f"{stamp}.{os.getpid()}-{threading.get_ident()}.tmp"), self.own / "note.md")
        with self.assertRaisesRegex(ValueError, "link"):
            LocalFS(ROOT).write_json(str(stamp), {})
        self.assertEqual((self.own / "note.md").read_text(encoding="utf-8"), "my own words")


class TestStateFolder(Case):
    def run_main(self, name: str, *args: str) -> tuple[int, str]:
        from importlib import import_module

        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = import_module(f"scripts.{name}").main(list(args))
        return code, out.getvalue()

    def test_a_new_kb_ignores_it(self) -> None:
        home = self.tmp / "team"
        git(self.tmp, "init", "-q", "-b", "main", str(home))
        kb = home / "kb"
        kb.mkdir()
        (kb / ".gitignore").write_text("mine.txt", encoding="utf-8")
        self.assertEqual(self.run_main("init", "--pack", "packs/code-repo", "--kb", str(kb))[0], 0)
        self.assertEqual((kb / ".gitignore").read_text(encoding="utf-8"), "mine.txt\n.state/\nkb.db\nkb.db-*\n")
        WikiCodec().read(str(kb / "dumps"))
        self.assertTrue((kb / ".state").is_dir())
        for name in ("kb.db", "kb.db-wal", "kb.db-shm"):
            (kb / name).write_bytes(b"built")
        git(home, "add", "-A")
        kept = git(home, "ls-files")
        self.assertNotIn(".state", kept)
        self.assertNotIn("kb.db", kept)
        self.assertIn("kb/dumps/", kept)

    def test_a_second_init_adds_no_line_twice(self) -> None:
        kb = self.tmp / "new" / "kb"
        for extra in ([], ["--force"]):
            self.assertEqual(self.run_main("init", "--pack", "packs/code-repo", "--kb", str(kb), *extra)[0], 0)
        self.assertEqual((kb / ".gitignore").read_text(encoding="utf-8"), ".state/\nkb.db\nkb.db-*\n")

    def test_check_warns_when_git_keeps_it(self) -> None:
        home = self.tmp / "team"
        git(self.tmp, "init", "-q", "-b", "main", str(home))
        kb = home / "kb"
        self.run_main("init", "--pack", "packs/code-repo", "--kb", str(kb))
        WikiCodec().read(str(kb / "dumps"))
        self.assertNotIn("one machine only", self.run_main("check", "--kb", str(kb))[1])
        git(home, "add", "-f", "kb/.state")
        self.assertIn("one machine only", self.run_main("check", "--kb", str(kb))[1])


class TestEvidenceNobodyReads(Case):
    def test_it_is_unchecked_and_never_current(self) -> None:
        self.register()
        pack = self.tmp / "own-pack"
        shutil.copytree(ROOT / "packs" / "code-repo", pack)
        kinds = pack / "evidence.toml"
        kinds.write_text(kinds.read_text(encoding="utf-8").replace('adapter = "code"', 'adapter = "elsewhere"'), encoding="utf-8")
        before = self.cli("answer", "--format", "json", "apply_refund")
        self.assertIn("fn.app/app.py::apply_refund", before.stdout)
        self._write_kb_toml(pack)
        after = self.cli("query", "apply_refund")
        self.assertEqual(after.returncode, 0, after.stderr)
        self.assertIn("could not check", after.stdout)
        self.assertIn("[s1] 0 node(s)", after.stdout)

    def test_a_claim_with_it_is_not_taken(self) -> None:
        from kagkit.adapters.pack_toml import TomlPackLoader
        from kagkit.application.evidence_gate_uc import stale_evidence

        rows = Rows.empty()
        rows.upsert("source", _source())
        WikiCodec().write(str(self.kb / "dumps"), rows)
        said = stale_evidence(
            LocalFS(ROOT), WikiCodec(), TomlPackLoader().load(str(ROOT / "packs" / "code-repo")), {},
            [{"source": "s1", "kind": "doc", "locator_json": "{}", "anchor_json": "{}"}],
            kb_dir=str(self.kb), dump_dir=str(self.kb / "dumps"),
        )
        self.assertEqual(len(said), 1)
        self.assertIn("cannot be checked", said[0])


if __name__ == "__main__":
    unittest.main()
