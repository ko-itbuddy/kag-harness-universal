"""What a clone on this computer says about the lines of the work log. Never asks a server."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from kagkit.adapters.vcs.git_env import run_git
from kagkit.domain.lesson_fit import same_file
from kagkit.domain.log_commits import Commit
from kagkit.domain.signs import is_hex

_ALONE = {"GIT_NO_LAZY_FETCH": "1"}  # a partial clone would load what is missing by itself


def ask_clone(folder: str, *args: str) -> str | None:
    """What git says, None when it says no."""
    said = run_git(Path(folder), list(args), _ALONE, text=True, encoding="utf-8", errors="replace")
    return said.stdout if said.returncode == 0 else None


def top_of(folder: str) -> str:
    """The folder of the clone that this one lies in, "" for none."""
    return (ask_clone(folder, "rev-parse", "--show-toplevel") or "").removesuffix("\n")


def address_in(folder: str) -> str:
    return (ask_clone(folder, "config", "--get", "user.email") or "").strip()


@dataclass(frozen=True)
class Since:
    changed: tuple[str, ...] = ()
    gone: tuple[str, ...] = ()


def changed_since(folder: str, files: Sequence[str], day: str, commits: Sequence[str] = ()) -> Since:
    """Which of these files a later commit touched, or the clone does not hold. The names may be the last part of a path.

    Later than the last of `commits` that is there, else than the day. OSError or RuntimeError when nobody can tell.
    """
    listed = ask_clone(folder, "ls-files", "-z")
    if listed is None or ask_clone(folder, "rev-parse", "--quiet", "HEAD^{commit}") is None:
        raise RuntimeError("git cannot read it")
    held = [name for name in listed.split("\0") if name]
    start = next((c for c in reversed(commits) if is_hex(c, 7, 64) and ask_clone(folder, "rev-parse", "--quiet", f"{c}^{{commit}}")), "")
    changed, gone = [], []
    for file in files:
        paths = [name for name in held if same_file(name, file)]
        if not paths:
            gone.append(file)
        elif start:
            if ask_clone(folder, "log", "-1", "--format=%H", f"{start}..HEAD", "--", *paths):
                changed.append(file)
        elif (ask_clone(folder, "log", "-1", "--format=%cI", "HEAD", "--", *paths) or "")[:10] > day:
            changed.append(file)
    return Since(tuple(changed), tuple(gone))


_FIELDS = "--format=%H%x00%P%x00%ae%x00%at%x00%aI%x00%ct%x00%s%x00"


def _commits(said: str) -> list[Commit]:
    """Cut at the one sign that no commit can hold: a colleague may have written any other into a subject."""
    parts, found = said.split("\0"), []
    for n in range(0, len(parts) - 7, 7):
        sha, parents, email, at, day, stored, subject = parts[n:n + 7]
        if at and stored:  # a broken commit has no time, and proves nothing
            found.append(Commit(sha.lstrip("\n"), tuple(parents.split()), email, int(at), day[:10], int(stored), subject))
    return found


@dataclass(frozen=True)
class OwnClone:
    """The commits of a clone that the user named: on its own branches, without merges."""

    name: str
    folder: str
    emails: tuple[str, ...] = ()
    tickets: tuple[str, ...] = ()

    def commits(self) -> list[Commit]:
        shallow = ask_clone(self.folder, "rev-parse", "--is-shallow-repository")
        if shallow is None:
            raise RuntimeError("git cannot read it")
        if shallow.strip() != "false":
            raise RuntimeError("it holds only the newest commits; run `git fetch --unshallow` there first")
        said = ask_clone(self.folder, "log", "--branches", "--no-merges", _FIELDS, "HEAD")
        if said is None:
            raise RuntimeError("it has no commit yet")
        return _commits(said)

    def commit(self, sha: str) -> Commit | None:
        """Also one that no branch holds any more."""
        if ask_clone(self.folder, "rev-parse", "--quiet", f"{sha}^{{commit}}") is None:
            return None
        said = ask_clone(self.folder, "log", "-1", _FIELDS, sha)
        return next(iter(_commits(said or "")), None)

    def files(self, sha: str) -> list[str]:
        said = ask_clone(self.folder, "log", "-1", "--name-only", "--no-renames", "--format=%x00", "-z", sha)
        if said is None:
            raise RuntimeError("the files of this commit are not on this computer")
        return [name for part in said.split("\0") if (name := part.strip("\n"))]
