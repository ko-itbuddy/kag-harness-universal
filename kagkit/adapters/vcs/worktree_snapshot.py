"""SourceSnapshotter adapter: fetch origin, then read from a detached temporary worktree.

The user's checkout and branches are never touched. Only the directories created by
this object are ever removed.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from contextlib import suppress
from contextvars import copy_context
from functools import partial
from pathlib import Path
from typing import NoReturn

from kagkit.adapters.cache.passing_folder import let_go, make_folder
from kagkit.adapters.fs import within_reach
from kagkit.adapters.system import names_here
from kagkit.adapters.vcs import auto_pull, git_facts, server_turns
from kagkit.adapters.vcs.commit_date import from_seconds
from kagkit.adapters.vcs.github_tip import GitHubTipLookup
from kagkit.adapters.vcs.git_env import (
    _Repository,
    is_address,
    not_accepted,
    repository_at,
    run_git,
)
from kagkit.adapters.vcs.git_vcs import know_commit, know_listing, plain_ref
from kagkit.adapters.vcs.inside import is_inside
from kagkit.adapters.vcs.objects import objects_in
from kagkit.adapters.vcs.submodules import pins, placed_in
from kagkit.adapters.vcs.trust import in_powershell, shown
from kagkit.domain.left_out import LeftOut
from kagkit.domain.model import SourceUnreachableError, UntrustedRepositoryError
from kagkit.domain.shell_words import quoted
from kagkit.domain.signs import is_commit
from kagkit.domain.told import one_line
from kagkit.ports.protocols import RemoteTipLookup

_TIMEOUT_SECONDS = 120
# Lines of .lfsconfig that name no address: which files to load, and how many at once.
_PLAIN_LFS = re.compile(r"\[lfs\]|[#;].*|(?:fetchinclude|fetchexclude|concurrenttransfers)\s*=[^\\]*", re.IGNORECASE)


_TRIES = 3  # git lists all worktrees when it adds or removes one, and stops when another command removes one just then


_FETCH = ("fetch", "--quiet", "--no-prune", "--no-tags", "--refmap=")


def _short(branch: str | None) -> str:
    """The remote branch a source names, "" for the default one."""
    return "" if branch in (None, "", "HEAD") else branch.removeprefix("origin/")


def _there(path: Path) -> bool:
    """As `exists`, which hides a missing permission in newer versions of Python and raises it in older ones."""
    try:
        path.stat()
    except PermissionError:
        raise
    except (OSError, ValueError):
        return False
    return True


def _is_empty(folder: Path) -> bool:
    try:
        return folder.is_dir() and all(p.name == ".git" for p in folder.iterdir())
    except PermissionError:
        return False


class GitWorktreeSnapshotter:
    def __init__(
        self,
        warn: Callable[[str], None],
        tip_lookup: RemoteTipLookup | None = None,
        validate_kb: Callable[[Path], str | None] | None = None,
    ) -> None:
        self._warn = warn
        self._tip_lookup: RemoteTipLookup = tip_lookup if tip_lookup is not None else GitHubTipLookup()
        self._validate_kb = validate_kb
        self.kb_pulled = False
        self._trees: dict[tuple[Path, str], tuple[Path, str, str]] = {}
        self._default_branches: dict[Path, str] = {}
        self._created: list[tuple[Path, Path]] = []
        self._pinned: dict[Path, str] = {}
        self._kb_repo: Path | None = None
        self._kb_notes: dict[str, str | None] = {}
        self._tips: dict[tuple[Path, str], str] = {}  # what origin said in this command
        self._unreachable: dict[Path, str] = {}
        self._read: dict[str, tuple[str, str]] = {}
        self._branches: dict[str, str] = {}  # source -> the branch that was read for it
        self._large_files: dict[tuple[Path, str], str] = {}  # why those of a commit were not loaded
        self._listings: dict[tuple[Path, str], bytes] = {}  # all files of a commit: its id says for good which
        self._left: dict[str, LeftOut] = {}
        self._untracked: set[str] = set()  # sources whose folder no git keeps
        self._places: list[Path] = []  # the folders of all sources of the command
        self._branches_of: dict[Path, set[str]] = {}  # repository -> the branches its sources name
        self._in_use: dict[Path, set[str]] = {}  # repository -> the branches that run, as its sources have them written
        self._refs_moved = False

    def _git(
        self, repo: Path, *args: str, env: dict[str, str] | None = None, given: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        try:
            return run_git(
                repo, list(args), env, text=True, encoding="utf-8", errors="replace", timeout=_TIMEOUT_SECONDS, input=given
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return subprocess.CompletedProcess(list(args), 127, "", str(exc))

    def _require(self, name: str, repo: Path, what: str, *args: str, env: dict[str, str] | None = None) -> str:
        cp = self._git(repo, *args, env=env)
        if cp.returncode != 0:
            self._fail(name, f"{what}: {cp.stderr.strip()}")
        return cp.stdout.strip()

    def _fail(self, name: str, reason: str) -> NoReturn:
        reason = re.sub(r"://[^/@\s']+@", "://", reason)
        raise SourceUnreachableError(
            f"source {name!r}: cannot read the latest remote state ({reason}); local content was not used"
        )

    def _repo_root(self, name: str, location: Path) -> Path | None:
        try:
            return self._repo_of(name, location)
        except PermissionError:
            if not within_reach(location):  # nothing in it can be read, so nothing can be taken for the state of an origin
                return None
            # It may be a repository with an origin: nobody can say, so it is not read as a plain folder
            raise SourceUnreachableError(f"source {name!r}: this computer does not allow opening its folder {str(location)!r}. Check the permissions of the folder") from None

    def _repo_of(self, name: str, location: Path) -> Path | None:
        _there(location)
        probe = location if location.is_dir() else location.parent
        while not probe.exists():
            probe = probe.parent
        try:
            if repo := repository_at(probe):
                return repo.top.resolve()
            git_found_none = True
        except OSError:
            git_found_none = False  # git is asked below, and what it says is told
        if git_found_none and not self._has_dot_git(probe):
            return None  # nothing to tell, and asking again would get the same answer
        cp = self._git(probe, "rev-parse", "--show-toplevel")
        if cp.returncode == 0:
            return Path(cp.stdout.strip()).resolve()
        if self._has_dot_git(probe):
            self._fail(name, f"git cannot open the repository: {cp.stderr.strip()}")
        return None

    def _has_dot_git(self, probe: Path) -> bool:
        return any(_there(d / ".git") for d in (probe, *probe.parents))

    def snapshot(
        self, name: str, location: str, branch: str | None, *, kb_dir: str, require_path: bool
    ) -> str | None:
        """The path to read instead of `location`, or None when the folder itself is read: no git keeps it, or
        it holds exactly the committed state that is wanted. From a repository only committed content is read."""
        target = Path(location).resolve()
        repo = self._repo_root(name, target)
        if repo is None:
            with suppress(PermissionError):  # whoever reads it says that it is out of reach
                if _there(target):
                    self._untracked.add(name)
            return None
        if repo == self._kb_repo and is_inside(Path(kb_dir), target):
            return None  # what AnchorWiki itself wrote into the KB, as the days of the log: read as its rows are, before a commit too
        if repo != self._kb_repo and (outer := self._outer_of(name, repo)):
            return self._pinned_by(name, repo, outer, target, branch, kb_dir=kb_dir, require_path=require_path)
        # A source in the KB's own repository moves with the KB: the commit here is read, not that of origin.
        if repo == self._kb_repo or not self._has_origin(repo):
            return self._committed(name, repo, target, branch, kb_dir=kb_dir, require_path=require_path)
        rel = target.relative_to(repo).as_posix()
        tree, commit, remote_branch = self._tree(name, repo, branch)
        if require_path and not (tree / rel).exists():
            self._fail(name, f"path {rel!r} does not exist on origin/{remote_branch}")
        if not is_inside(tree, tree / rel):
            self._fail(name, f"path {rel!r} on origin/{remote_branch} is a link that leads out of the repository")
        if said := self._large_files.pop((repo, commit), ""):
            self._warn(f"source {name!r}: {said}")
        here = self._commits(repo, (commit, "HEAD", f"refs/heads/{remote_branch}"))
        ahead = dict.fromkeys(there for there, _ in here.values() if there != commit)
        self._note_left_out(name, repo, target, kb_dir, commit, tuple(ahead))
        self._say_submodules(name, repo, rel, commit, kb_dir)
        if (repo, commit) in self._listings:
            know_listing(tree, commit, "" if rel == "." else rel, self._listings[repo, commit])
        know_commit(tree.resolve(), "HEAD", commit)
        self._branches[name] = remote_branch
        self._note_read(name, repo, commit, here.get(commit))
        return str(tree / rel)

    def _committed(
        self, name: str, repo: Path, target: Path, branch: str | None, *, kb_dir: str, require_path: bool
    ) -> str | None:
        """A source without a pushed state to read: the commit that is checked out, or of the branch it names."""
        rel = target.relative_to(repo).as_posix()
        wanted = _short(branch).removeprefix("refs/heads/")
        head, commit = git_facts.once(("head", str(repo)), lambda: self._here(repo, "HEAD")), ""
        if head:
            know_commit(repo, "HEAD", head)
        if wanted:
            self._plain(name, wanted)
            for ref in (f"refs/heads/{wanted}", f"refs/remotes/origin/{wanted}", wanted):
                if commit := self._here(repo, ref):
                    break
        else:
            commit = head
        if not commit:
            if not head and _is_empty(target):
                return None  # a new repository, as `git init` leaves it: a folder without texts, and no reason to stop
            if not head:
                raise SourceUnreachableError(
                    f"source {name!r}: its repository has no commit yet, so nothing of it was read; "
                    "commit the files (git add, git commit) and run update again"
                )
            how = f"; run: git -C {quoted(str(repo))} fetch origin {quoted(f'+refs/heads/{wanted}:refs/remotes/origin/{wanted}')}"
            raise SourceUnreachableError(
                f"source {name!r}: branch {wanted!r} not found in {repo}{how if repo == self._kb_repo else ''}"
            )
        dirty = self._note_left_out(name, repo, target, kb_dir, commit, ())
        if commit == head and not dirty and self._only_plain_files(repo, rel):
            return None
        if rel != "." and not self._git(repo, "ls-tree", commit, "--", rel).stdout:
            if not target.exists():
                return None  # it is gone, not merely uncommitted: said as for any folder that is away
            if require_path:
                raise SourceUnreachableError(
                    f"source {name!r}: {rel!r} is not committed (new, or named in .gitignore), so nothing of it was read; "
                    "commit it (git add, git commit) and run update again"
                )
        if (key := (repo, f"\0{wanted}")) not in self._trees:
            label = wanted
            if not label and repo != self._kb_repo:  # each branch somebody works on would write itself into all evidence
                label = self._git(repo, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
            tree = self._add(name, repo, commit)
            self._pinned[tree] = commit
            self._trees[key] = (tree, commit, label)
            git_facts.forget()
        tree = self._trees[key][0]
        if not is_inside(tree, tree / rel):
            self._fail(name, f"path {rel!r} is a link that leads out of the repository")
        if said := self._large_files.pop((repo, commit), ""):
            self._warn(f"source {name!r}: {said}")
        self._say_submodules(name, repo, rel, commit, kb_dir)
        self._note_read(name, repo, commit)
        return str(tree / rel)

    def _outer_of(self, name: str, repo: Path) -> Path | None:
        """The repository that pins a commit of `repo`. Its settings are judged like those of any source."""
        placed = placed_in(repo)
        return self._repo_root(name, placed[0]) if placed else None

    def _pin(self, name: str, repo: Path, outer: Path) -> str:
        """The commit of `repo` that `outer` pins, fetched when this clone does not have it yet."""
        at, label = self._state_of(name, outer)
        rel = repo.relative_to(outer).as_posix()
        commit = pins(self._require(name, outer, f"{outer} cannot be listed", "ls-tree", "-z", at, "--", rel)).get(rel)
        if commit is None:
            raise SourceUnreachableError(
                f"source {name!r}: {outer} at {label} pins no commit of its submodule {rel!r}, so nothing of it was read; "
                "commit it there (and push, where that repository has an origin) and run update again"
            )
        if not self._here(repo, commit) and self._has_origin(repo):
            self._tip(name, repo, self._default_branch(name, repo))  # with the login git has for it
        if not self._here(repo, commit):
            raise SourceUnreachableError(
                f"source {name!r}: {outer} pins commit {commit[:12]}, which this clone of the submodule does not have; "
                f"run: git -C {quoted(str(repo))} fetch origin, then update again"
            )
        return commit

    def _state_of(self, name: str, repo: Path) -> tuple[str, str]:
        """(commit, what to call it) of an outer repository, as a source in it would be read."""
        if around := self._outer_of(name, repo):
            commit = self._pin(name, repo, around)
            return commit, commit[:12]
        origin = repo != self._kb_repo and self._has_origin(repo)
        named = self._branches_of.get(repo, {""})
        default = ""
        if "" in named:  # a source that names no branch is read at the default one
            default = self._default_branch(name, repo) if origin else (
                self._git(repo, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip() or "HEAD")
        branches = sorted({branch or default for branch in named})
        if len(branches) > 1:
            raise SourceUnreachableError(
                f"source {name!r}: the sources of {repo} are read at different branches ({', '.join(branches)}), "
                "so it is not clear which commit of the submodule is meant"
            )
        wanted = branches[0]
        if origin:
            return self._tip(name, repo, wanted), f"origin/{wanted}"
        self._plain(name, wanted)
        refs = (f"refs/heads/{wanted}", f"refs/remotes/origin/{wanted}", wanted)
        commit = next((found for ref in refs if (found := self._here(repo, ref))), "")
        if not commit:
            raise SourceUnreachableError(f"source {name!r}: branch {wanted!r} not found in {repo}")
        return commit, wanted

    def _pinned_by(
        self, name: str, repo: Path, outer: Path, target: Path, branch: str | None, *, kb_dir: str, require_path: bool
    ) -> str:
        """A source in a submodule: what the outer repository pins, not the newest of the submodule."""
        if _short(branch):
            self._warn(f"source {name!r}: its branch {_short(branch)!r} is not used; {outer} pins the commit of this submodule")
        commit = self._pin(name, repo, outer)
        if (key := (repo, f"\0{commit}")) not in self._trees:
            tree = self._add(name, repo, commit)
            self._pinned[tree] = commit
            self._trees[key] = (tree, commit, "")
            git_facts.forget()
        tree, rel = self._trees[key][0], target.relative_to(repo).as_posix()
        if require_path and not (tree / rel).exists():
            self._fail(name, f"path {rel!r} does not exist in the pinned commit {commit[:12]}")
        if not is_inside(tree, tree / rel):
            self._fail(name, f"path {rel!r} is a link that leads out of the repository")
        if said := self._large_files.pop((repo, commit), ""):
            self._warn(f"source {name!r}: {said}")
        self._note_left_out(name, repo, target, kb_dir, commit, ())
        self._say_submodules(name, repo, rel, commit, kb_dir)
        self._note_read(name, repo, commit)
        return str(tree / rel)

    def _note_read(self, name: str, repo: Path, commit: str, known: tuple[str, str] | None = None) -> None:
        self._read[name] = known or self._commits(repo, (commit,)).get(commit, (commit, ""))

    def _commits(self, repo: Path, names: Sequence[str]) -> dict[str, tuple[str, str]]:
        """Name -> (its commit, when that was committed), from one start of git. One that names no commit here is left out."""
        asked = "".join(f"{name}^{{commit}}\n" for name in names).encode("utf-8", "surrogateescape")
        try:
            done = run_git(repo, ["cat-file", "--batch"], input=asked, timeout=_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired):
            return {}
        if done.returncode != 0:
            return {}
        found = {}
        for name, there in zip(names, objects_in(done.stdout, len(names)), strict=True):
            if there and there[0] == "commit":
                line = next((line for line in there[2].split(b"\n\n", 1)[0].split(b"\n") if line.startswith(b"committer ")), b"")
                when = line.rpartition(b"> ")[2].decode("ascii", "replace").split()
                found[name] = there[1], from_seconds(int(when[0]), when[1]) if len(when) == 2 and when[0].isdecimal() else ""
        return found

    def _only_plain_files(self, repo: Path, rel: str) -> bool:
        """No link or submodule, whose content git does not compare, and no file git was told not to look at."""
        listed = self._git(repo, "ls-files", "-z", "--stage", "-v", "--", rel)
        return listed.returncode == 0 and all(
            line.startswith(("H 100644 ", "H 100755 ")) for line in listed.stdout.split("\0") if line
        )

    def _note_left_out(
        self, name: str, repo: Path, target: Path, kb_dir: str, commit: str, ahead: Sequence[str]
    ) -> bool:
        """Keep what of `target` differs from the commit checked out, or stands only in the refs `ahead` of
        `commit`. True when the folder differs or git does not say."""
        rel = target.relative_to(repo).as_posix()
        status = self._git(
            repo, "status", "--porcelain", "-z", "--untracked-files=all", "--ignored=matching", "--", rel,
            env={"GIT_OPTIONAL_LOCKS": "0"},  # nothing of the user is written, the index neither
        )
        kb = Path(kb_dir).resolve() if kb_dir else None
        own = f"{kb.relative_to(repo).as_posix()}/" if kb and kb != target and kb.is_relative_to(target) else None

        def named(path: str) -> str:
            return target.name if path == rel else path.removeprefix("" if rel == "." else f"{rel}/")

        found: dict[str, set[str]] = {"changed": set(), "new": set(), "unpushed": set()}
        ignored, entries = 0, iter(status.stdout.split("\0"))
        for entry in entries:
            code, path = entry[:2], entry[3:]
            if "R" in code or "C" in code:
                next(entries, None)  # the name it had before
            if not entry or (own and path.startswith(own)):  # the files of the KB itself are no source
                continue
            if code == "!!":
                ignored += 1
            else:
                found["new" if code == "??" or code[0] == "A" else "changed"].add(named(path))
        for ref in ahead:
            log = self._git(repo, "log", "--format=%x00", "--name-only", "-z", f"{commit}..{ref}", "--", rel)
            if log.returncode == 0:
                found["unpushed"] |= {named(p) for line in log.stdout.split("\0") if (p := line.strip("\n"))}
        found["unpushed"] -= found["changed"] | found["new"]
        left = LeftOut(tuple(sorted(found["changed"])), tuple(sorted(found["new"])), tuple(sorted(found["unpushed"])), ignored)
        if left != LeftOut():
            self._left[name] = left
        return status.returncode != 0 or bool(status.stdout)

    def look(self, name: str, location: str, branch: str | None, *, kb_dir: str) -> None:
        """Only note what `snapshot` would leave out, from what is on this computer: nothing is fetched or copied."""
        target = Path(location).resolve()
        repo = self._repo_root(name, target)
        if repo is None:
            with suppress(PermissionError):  # whoever reads it says that it is out of reach
                if _there(target):
                    self._untracked.add(name)
            return
        if is_inside(Path(kb_dir), target):
            return
        if not self._here(repo, "HEAD"):
            if _is_empty(target):
                return
            raise SourceUnreachableError(
                f"source {name!r}: its repository has no commit yet, so nothing of it is read; "
                "commit the files (git add, git commit) and run update again"
            )
        kb_repo = self._repo_root("KB", Path(kb_dir).resolve())
        tracked = ""
        if repo != kb_repo and self._has_origin(repo):
            ref = f"refs/remotes/origin/{_short(branch)}" if _short(branch) else "@{upstream}"
            tracked = self._here(repo, ref)
        self._note_left_out(name, repo, target, kb_dir, tracked or "HEAD", ("HEAD",) if tracked else ())

    def left_out(self) -> dict[str, LeftOut]:
        return dict(self._left)

    def untracked(self) -> frozenset[str]:
        return frozenset(self._untracked)

    def prepare(self, kb_dir: str, places: Sequence[tuple[str, str | None]], in_use: Sequence[tuple[str, str]] = ()) -> None:
        """Ask the remotes of the KB and of every (location, branch) at once.

        `in_use`: (location, the branch that runs). It is asked and fetched along with what is read, so that the
        comparison of an answer is with what origin has now.

        Nothing is skipped: each remote is asked for its tips, in one connection for all branches of a
        repository, and a branch is fetched when its tip is not the commit that is already here.
        A failure is kept and raised by the `snapshot` of the source it belongs to.
        """
        from concurrent.futures import ThreadPoolExecutor

        jobs: dict[str, list[Callable[[], object]]] = {}
        try:
            self._kb_repo = self._repo_root("KB", Path(kb_dir).resolve())
        except UntrustedRepositoryError:
            raise
        except SourceUnreachableError:
            self._kb_repo = None
        if self._kb_repo is not None:
            jobs.setdefault(self._common_dir(self._kb_repo), []).append(lambda: self.check_kb_repo(kb_dir))
        self._note_in_use(in_use)
        wanted: dict[Path, set[str]] = {}
        groups: dict[Path, str] = {}
        for location, branch in places:
            self._places.append(Path(location).resolve())
            try:
                repo = self._repo_root("", self._places[-1])
                if repo is None:
                    continue
                if not placed_in(repo):
                    self._branches_of.setdefault(repo, set()).add(_short(branch))
                if repo == self._kb_repo or placed_in(repo) or not self._has_origin(repo):
                    continue  # what a submodule is read at, its outer repository says
                if _short(branch):
                    self._plain("", _short(branch))
                groups[repo] = self._common_dir(repo)
            except SourceUnreachableError:
                continue  # also a repository the user has not accepted: `snapshot` raises it with the source's name
            wanted.setdefault(repo, set()).add(_short(branch))
        for repo, branches in wanted.items():
            jobs.setdefault(groups[repo], []).append(partial(self._read_ahead, repo, sorted(branches)))
        if jobs:
            # Worktrees of one repository share its refs, so their jobs run one after another.
            with ThreadPoolExecutor(max_workers=min(server_turns.at_once(), len(jobs))) as pool:
                # A thread starts without the facts of this command and would examine the settings on every call.
                running = [pool.submit(copy_context().run, lambda m=mine: [job() for job in m]) for mine in jobs.values()]
            for done in running:
                done.result()
        if self._refs_moved:
            git_facts.forget()
            self._refs_moved = False

    def _note_in_use(self, in_use: Sequence[tuple[str, str]]) -> None:
        for location, branch in in_use:
            try:
                repo = self._repo_root("", Path(location).resolve())
                if repo is not None:
                    self._in_use.setdefault(repo, set()).add(plain_ref(_short(branch)))
            except (RuntimeError, SourceUnreachableError):
                continue  # the comparison says that nobody can tell, and `snapshot` says why a source cannot be read

    def _read_ahead(self, repo: Path, branches: list[str]) -> None:
        in_use = sorted(self._in_use.get(repo, ()))
        try:
            self._ask(repo, [*branches, *in_use])
            if in_use:
                self._fetch_together(repo, branches, in_use)
        except SourceUnreachableError:
            return  # `snapshot` raises it again for each source of this repository, and only for those
        for branch in branches:
            try:
                self._tree("", repo, branch)
            except SourceUnreachableError:
                pass  # the same

    def _fetch_together(self, repo: Path, branches: list[str], in_use: list[str]) -> None:
        """One fetch for all that is new at origin, of what is read and of what runs: `_tip` then finds its commit here."""
        read = [branch or self._default_branches.get(repo, "") for branch in branches]
        new = []
        for branch in dict.fromkeys((*read, *in_use)):
            tip = self._tips.get((repo, branch))  # a branch that origin does not have would break the whole fetch
            if tip and tip != self._here(repo, f"refs/remotes/origin/{branch}"):
                try:
                    new.append(f"+refs/heads/{plain_ref(branch)}:refs/remotes/origin/{branch}")
                except RuntimeError:
                    continue  # `_tip` refuses it where it is read
        if not new:
            return
        with server_turns.alone(self._common_dir(repo)):
            self._refs_moved = True
            cp = self._git(repo, *_FETCH, "origin", *new)
        if cp.returncode != 0:  # `_tip` tries what is read again, one branch at a time, and says why it cannot
            self._warn(one_line(f"{repo}: git fetch failed; the branch in use {', '.join(in_use)} is compared as it was fetched last: {cp.stderr.strip()}"))

    def _known(self, repo: Path) -> _Repository | None:
        """None too when the disk does not let it be looked at: closing goes on then. A refusal is no OSError and stands."""
        try:
            return repository_at(repo)
        except OSError:
            return None

    def _common_dir(self, repo: Path) -> str:
        if known := self._known(repo):
            return str(known.common)
        out = self._git(repo, "rev-parse", "--git-common-dir").stdout.strip()
        return str((repo / out).resolve())

    def _setting(self, repo: Path, key: str) -> str | None:
        """What `git config --get` says, from the look at the repository."""
        if known := self._known(repo):
            return known.settings.get(key)
        cp = self._git(repo, "config", "--get", key)  # it looks for itself, and does not start when that fails
        return cp.stdout.removesuffix("\n") if cp.returncode == 0 else None

    def _has_origin(self, repo: Path) -> bool:
        return self._setting(repo, "remote.origin.url") is not None

    def _ask(self, repo: Path, branches: Sequence[str]) -> str:
        """Ask origin once for its default branch and the tips of `branches`; the error text, if any."""
        if repo in self._unreachable:
            return self._unreachable[repo]  # do not wait for the same remote twice
        explicit = [b for b in branches if b]
        if explicit and len(explicit) == len(branches):
            origin = self._setting(repo, "remote.origin.url") or ""
            if found := self._tip_lookup.tips(origin, explicit):
                if all(is_commit(found.get(b, "")) for b in explicit):
                    for b in explicit:
                        self._tips[(repo, b)] = found[b]
                    return ""
        refs = [f"refs/heads/{b}" for b in explicit]
        cp = self._git(repo, "ls-remote", "--symref", "origin", "HEAD", *refs)
        if cp.returncode != 0:
            self._unreachable[repo] = cp.stderr.strip() or f"git ls-remote exit {cp.returncode}"
            return self._unreachable[repo]
        told = [line.split("\t") for line in cp.stdout.split("\n")]
        named = [(first, rest[0]) for first, *rest in told if len(rest) == 1]
        for first, name in named:
            if name == "HEAD" and first.startswith("ref: refs/heads/"):
                self._default_branches[repo] = first.removeprefix("ref: refs/heads/")
        for sha, name in named:
            if not is_commit(sha):
                continue
            if name == "HEAD" and repo in self._default_branches:
                self._tips[(repo, self._default_branches[repo])] = sha
            elif name.startswith("refs/heads/"):
                self._tips[(repo, name.removeprefix("refs/heads/"))] = sha
        return ""

    def _plain(self, name: str, branch: str) -> None:
        try:
            plain_ref(branch)
        except RuntimeError as exc:
            self._fail(name, str(exc))

    def _here(self, repo: Path, ref: str) -> str:
        """The commit `ref` names, "" when there is none or git does not have the commit itself."""
        cp = self._git(repo, "rev-parse", "--quiet", f"{ref}^{{commit}}")
        return cp.stdout.strip() if cp.returncode == 0 else ""

    def check_kb_repo(self, kb_dir: str) -> str | None:
        """Remember the KB's repository; return a note when it is behind or cannot be checked.

        Warning only: the KB checkout is never pulled or changed. The remote is asked once.
        """
        if kb_dir not in self._kb_notes:
            self._kb_notes[kb_dir] = self._check_kb_repo(kb_dir)
        return self._kb_notes[kb_dir]

    def _check_kb_repo(self, kb_dir: str) -> str | None:
        unchecked = "KB repository: the remote could not be checked; the KB may be out of date"
        try:
            repo = self._repo_root("KB", Path(kb_dir).resolve())
        except UntrustedRepositoryError:
            raise
        except SourceUnreachableError:
            return unchecked
        self._kb_repo = repo
        if repo is None:
            return None
        branch = self._git(repo, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
        remote = (self._setting(repo, f"branch.{branch}.remote") or "").strip()
        merge = (self._setting(repo, f"branch.{branch}.merge") or "").strip()
        if not (branch and remote and merge):
            return None
        try:
            for name in (branch, merge) if is_address(remote) else (branch, remote, merge):
                plain_ref(name)  # they are what the folder says, not what the user typed
        except RuntimeError:
            return unchecked
        if is_address(remote):
            return self._behind_address(repo, remote, merge, unchecked)
        tracking = self._git(repo, "rev-parse", "--symbolic-full-name", f"{branch}@{{upstream}}").stdout.strip()
        if not tracking:
            return unchecked
        if remote != ".":
            in_use = sorted(self._in_use.get(repo, ())) if remote == "origin" else []  # compared with `origin/<branch>`
            cp = self._git(repo, "ls-remote", remote, merge, *(f"refs/heads/{b}" for b in in_use))
            tips = {ref: sha for sha, _, ref in (line.partition("\t") for line in cp.stdout.splitlines())}
            tip = tips.get(merge, "")
            new = [] if tip and tip == self._here(repo, tracking) else [f"+{merge}:{tracking}"]
            new += [
                f"+refs/heads/{b}:refs/remotes/origin/{b}" for b in in_use
                if f"refs/heads/{b}" != merge and (there := tips.get(f"refs/heads/{b}")) and there != self._here(repo, f"refs/remotes/origin/{b}")]
            if cp.returncode == 0 and new:
                self._refs_moved = True
                cp = self._git(repo, *_FETCH, remote, *new)
            if cp.returncode != 0:
                return unchecked
        behind = self._git(repo, "rev-list", "--count", f"HEAD..{tracking}").stdout.strip()
        if behind in ("", "0"):
            return None
        if auto_pull.is_auto_pull_enabled(kb_dir):
            result = auto_pull.try_auto_pull(repo, Path(kb_dir).resolve(), tracking, validate=self._validate_kb)
            if result.pulled:
                self._refs_moved = True
                self.kb_pulled = True
                git_facts.forget()
                return result.note
            if result.note:
                return f"KB repository is {behind} commit(s) behind its upstream; {result.note}; the answer uses the local checkout"
        return f"KB repository is {behind} commit(s) behind its upstream; the answer uses the local checkout"

    def _behind_address(self, repo: Path, address: str, merge: str, unchecked: str) -> str | None:
        """`gh pr checkout` gives a branch the address of a fork, and no remote branch to compare with."""
        listed = self._git(repo, "ls-remote", address, merge)
        there = [sha for sha, _, ref in (line.partition("\t") for line in listed.stdout.splitlines()) if ref == merge]
        if listed.returncode != 0 or len(there) != 1 or not is_commit(there[0]):
            return unchecked
        if self._git(repo, "merge-base", "--is-ancestor", there[0], "HEAD").returncode == 0:
            return None
        return "KB repository is behind the branch it was checked out from; the answer uses the local checkout"

    def is_kb_repo(self, repo_root: str) -> bool:
        return self._kb_repo == Path(repo_root).resolve()

    def _default_branch(self, name: str, repo: Path) -> str:
        if repo not in self._default_branches and (error := self._ask(repo, ())):
            self._fail(name, f"cannot reach origin: {error}")
        if repo not in self._default_branches:
            self._fail(name, "origin has no default branch")
        return self._default_branches[repo]

    def _tree(self, name: str, repo: Path, branch: str | None) -> tuple[Path, str, str]:
        remote_branch = _short(branch) or self._default_branch(name, repo)
        self._plain(name, remote_branch)
        # Keyed by the remote branch, so "no branch" and its explicit name share one tree.
        if (repo, remote_branch) in self._trees:
            return self._trees[(repo, remote_branch)]
        commit = self._tip(name, repo, remote_branch)
        tree = self._add(name, repo, commit)
        self._pinned[tree] = commit
        self._trees[(repo, remote_branch)] = (tree, commit, remote_branch)
        git_facts.forget()
        return tree, commit, remote_branch

    def _tip(self, name: str, repo: Path, remote_branch: str) -> str:
        """The commit origin has for the branch, fetched when it is not the one that is here."""
        self._plain(name, remote_branch)
        tracking = f"refs/remotes/origin/{remote_branch}"
        if (repo, remote_branch) not in self._tips:
            if error := self._ask(repo, [remote_branch]):
                self._fail(name, f"cannot reach origin: {error}")
        tip = self._tips.get((repo, remote_branch), "")
        here = self._here(repo, tracking)
        if not tip or tip != here:
            fetch = (*_FETCH, "origin", f"+refs/heads/{remote_branch}:{tracking}")
            # Another command may hold the branch to write the same commit: then it is here, or the second try gets it.
            with server_turns.alone(self._common_dir(repo)):
                for left in (1, 0):
                    if tip and tip == self._here(repo, tracking):
                        break
                    self._refs_moved = True
                    cp = self._git(repo, *fetch)
                    if cp.returncode == 0:
                        break
                    if not left and not (tip and tip == self._here(repo, tracking)):
                        self._fail(name, f"git fetch of branch {remote_branch!r} failed: {cp.stderr.strip()}")
            here = ""  # read again: it was not the tip, or the fetch has moved it
        return here or self._require(
            name, repo, f"origin/{remote_branch} not found", "rev-parse", f"{tracking}^{{commit}}"
        )

    def _add(self, name: str, repo: Path, commit: str) -> Path:
        # `_note_names` needs all names on such a disk; asked for now, they also say whether there is a .lfsconfig.
        entries = self._entries(repo, commit) if names_here.forbids_names() or names_here.folds(repo) else {}
        env = {} if entries and ".lfsconfig" not in entries else self._lfs(repo, commit)
        forbidden = {path for path in entries if names_here.windows_forbids(path)} if names_here.forbids_names() else set()
        left = _TRIES
        while True:
            left -= 1
            tree = make_folder("kag-snapshot-")
            self._created.append((repo, tree))
            unfilled = ["--no-checkout"] if forbidden else []  # git would stop at the first of these names
            cp = self._git(repo, "worktree", "add", "--quiet", "--detach", *unfilled, str(tree), commit, env=env)
            if cp.returncode == 0 and forbidden:
                kept = "".join(f"{entry}\t{path}\0" for path, entry in entries.items() if path not in forbidden)
                cp = self._git(tree, "update-index", "-z", "--index-info", given=kept)
                cp = cp if cp.returncode else self._git(tree, "checkout-index", "--all", "--force", "--quiet", env=env)
            if cp.returncode == 0:
                self._note_names(repo, tree, commit, entries, forbidden)
                return tree
            if not left or any(tree.iterdir()):  # with files in it, it was not the start that failed
                break
        self._fail(name, f"git worktree add failed: {cp.stderr.strip()}")

    def _entries(self, repo: Path, commit: str) -> dict[str, str]:
        """Path -> `mode kind hash` of each file of a commit."""
        lines = self._listing(repo, commit).decode("utf-8", "replace").split("\0")
        return {path: entry for line in lines if line for entry, _, path in (line.partition("\t"),)}

    def _listing(self, repo: Path, commit: str) -> bytes:
        """All files of a commit as `ls-tree -r -z` prints them, b"" when git cannot."""
        if (repo, commit) not in self._listings:
            try:
                done = run_git(repo, ["ls-tree", "-r", "-z", commit], timeout=_TIMEOUT_SECONDS)
            except (OSError, subprocess.TimeoutExpired):
                return b""
            if done.returncode != 0:
                return b""
            self._listings[repo, commit] = done.stdout
        return self._listings[repo, commit]

    def _note_names(self, repo: Path, tree: Path, commit: str, entries: dict[str, str], forbidden: set[str]) -> None:
        if not names_here.folds(tree):
            names_here.note(tree, forbidden)
            return
        names = (entries or self._entries(repo, commit)).keys() - forbidden
        lost = names_here.not_kept(tree, names, lambda path: self._git(repo, "cat-file", "blob", f"{commit}:{path}").stdout)
        names_here.note(tree, forbidden | lost)

    def _remove(self, repo: Path, tree: Path) -> None:
        names_here.forget(tree)
        for _ in range(_TRIES):
            if self._git(repo, "worktree", "remove", "--force", str(tree)).returncode == 0:
                return
        # What a broken off add or remove leaves is no worktree to git. The random name is only ours.
        shutil.rmtree(Path(self._common_dir(repo)) / "worktrees" / tree.name, ignore_errors=True)

    def _lfs(self, repo: Path, commit: str) -> dict[str, str]:
        """git-lfs of the user takes addresses from a file in the repository: anyone who can push
        there could name another host. Then the pointers are read, not the large files."""
        named = self._git(repo, "cat-file", "blob", f"{commit}:.lfsconfig")
        lines = [s for line in named.stdout.splitlines() if (s := line.strip()) and not _PLAIN_LFS.fullmatch(s)]
        if named.returncode != 0 or not lines:
            return {}
        how = not_accepted(repo, [f".lfsconfig {line}" for line in lines])
        if not how:
            return {}
        # Said by `snapshot`, which knows the name of the source.
        self._large_files[(repo, commit)] = (
            f".lfsconfig in the repository names an address of its own ({shown(lines[-1])}), so large files were not loaded. {how}"
        )
        return {"GIT_LFS_SKIP_SMUDGE": "1"}

    def _say_submodules(self, name: str, repo: Path, rel: str, commit: str, kb_dir: str) -> None:
        """Name each submodule below `rel` that no source reads, with the command that registers it.
        One that is not cloned is never fetched here; a source that is such a folder stops."""
        whole = self._listings.get((repo, commit))
        listed = whole.decode("utf-8", "replace") if whole is not None else self._git(repo, "ls-tree", "-r", "-z", commit, "--", rel).stdout
        for path in pins(listed):
            if rel not in (".", path) and not path.startswith(f"{rel}/"):
                continue
            folder = repo / path
            clone = "" if (folder / ".git").exists() else f"git -C {quoted(str(repo))} submodule update --init -- {quoted(path)}"
            if path == rel and clone:
                raise SourceUnreachableError(one_line(f"source {name!r}: {folder} is a submodule that is not cloned on this computer; run: {clone}"))
            if any(place.is_relative_to(folder) for place in self._places):
                continue
            first = f"first run: {clone}; then " if clone else ""
            part = f"{name}-{path.replace('/', '-')}"
            self._warn(one_line(
                f"source {name!r}: submodule {path!r} was not read. To read it, {first}register it{in_powershell(part, str(folder), kb_dir)}: "
                f"uv run scripts/add_source.py {quoted(part)} {quoted(str(folder))} --kind code --kb {quoted(kb_dir or '<dir>')}"
            ))

    def branches_read(self) -> dict[str, str]:
        return dict(self._branches)

    def commits_read(self) -> dict[str, tuple[str, str]]:
        """Source -> the commit it is read at and when that was committed (ISO 8601)."""
        return dict(self._read)

    def pinned_commit(self, repo_root: str) -> str | None:
        return self._pinned.get(git_facts.once(("resolved", repo_root), Path(repo_root).resolve))

    def pinned_branch(self, repo_root: str) -> str | None:
        root = git_facts.once(("resolved", repo_root), Path(repo_root).resolve)
        return next((branch for tree, _, branch in self._trees.values() if tree == root), None)

    def close(self) -> None:
        temp_root = Path(tempfile.gettempdir()).resolve()
        mine: dict[Path, list[Path]] = {}
        while self._created:
            repo, tree = self._created.pop()
            mine.setdefault(repo, []).append(tree)

        def remove(repo: Path) -> None:
            for tree in mine[repo]:
                self._remove(repo, tree)

        if mine:
            try:
                from concurrent.futures import ThreadPoolExecutor

                with ThreadPoolExecutor(max_workers=min(server_turns.at_once(), len(mine))) as pool:
                    jobs = [pool.submit(copy_context().run, remove, repo) for repo in mine]
            except RuntimeError:  # the interpreter is ending (atexit): no pool can be loaded or takes work any more
                jobs = []
            for job in jobs:
                job.result()
            if not jobs:
                for repo in mine:
                    remove(repo)
        for tree in (t for trees in mine.values() for t in trees):
            if tree.exists() and tree.parent == temp_root:
                shutil.rmtree(tree, ignore_errors=True)
            let_go(tree)
            if tree.exists():
                self._warn(f"temporary worktree could not be removed: {tree}")
        self._trees.clear()
        self._default_branches.clear()
        self._kb_notes.clear()
        self._tips.clear()
        self._unreachable.clear()
        self._read.clear()
        self._listings.clear()
        self._branches.clear()
        self._left.clear()
        self._untracked.clear()
        self._pinned.clear()
        self._places.clear()
        self._branches_of.clear()
        git_facts.forget()
