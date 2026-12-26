"""The one place that starts git.

A folder that came from someone else brings git settings of its own, and git runs programs, sends
logins and opens other folders as they say. A list of dangerous settings always misses one. So a
repository is used only when its own settings hold nothing but what `_HARMLESS` names, and when
its git folder is its own. Anything else needs a line in the user's trust list (`trust.py`).
Looking at the settings starts nothing. The settings of the user (global, system, environment)
are theirs and go on working.

Values from a KB or a repository never become options: `_COMMANDS` holds the options that exist
here, and everything else is passed after `--end-of-options`.
"""

from __future__ import annotations

import os
import functools
import re
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from kagkit.adapters.system.any_link import is_link
from kagkit.adapters.system.on_path import on_path, program_file
from kagkit.adapters.vcs import git_facts, settings_files
from kagkit.adapters.vcs.all_settings import everything, short_name, short_place
from kagkit.adapters.vcs.server_turns import ask_server
from kagkit.adapters.vcs.trust import Question, add_to_own, how_to_trust, is_trusted, settings_dir, shown, spelled
from kagkit.domain.git_address import on_a_drive
from kagkit.domain.model import UntrustedRepositoryError
from kagkit.domain.signs import is_number
from kagkit.domain.steps import in_step, step

_REDIRECT_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
)
_SAFE_CONFIG = {
    # A bare repository committed inside a checkout can carry settings: never discover one.
    "safe.bareRepository": "explicit",
    "core.hooksPath": os.devnull,
    "core.fsmonitor": "false",
    "core.sparseCheckout": "false",
    "filter.annex.process": "",  # snapshot worktrees must not let git-annex turn .git into a symlink
    "filter.annex.smudge": "",
    "filter.annex.clean": "",
    "filter.annex.required": "false",
    "core.longpaths": "true",  # a snapshot lies deeper than the repository, and Windows ends at 260 letters without it
    "gc.auto": "0",  # it also prunes worktrees
    "maintenance.auto": "false",
    "log.showSignature": "false",  # starts gpg
    "log.follow": "false",
    "log.diffMerges": "separate",  # what `log -m` means
    "color.ui": "false",  # "always" would put colours into what is read here
    "color.diff": "false",
    "diff.algorithm": "default",  # the same on every machine
    "diff.indentHeuristic": "true",  # with it, which of two equal lines is the new one: `blame` follows it
    "blame.showRoot": "false",  # "true" hides that the lines may be older than the first commit
    # Settings given here do not reach git inside a submodule, and its own settings are not checked.
    "submodule.recurse": "false",
    "fetch.recurseSubmodules": "false",
}
_TELLING = threading.Lock()
_PROTOCOLS = "file:git:http:https:ssh"

# Command -> (options always given, further options that may be given). An option that is not here
# is refused, so no value can turn into one.
_COMMANDS: dict[str, tuple[tuple[str, ...], frozenset[str]]] = {
    # The last option empties the user's list of commits to skip.
    "blame": (("--porcelain", "--no-textconv", "--ignore-revs-file="), frozenset({"-C"})),
    "cat-file": ((), frozenset({"-e", "blob", "--batch", "--batch-all-objects", "--batch-check=%(objecttype) %(objectname)"})),
    "check-ignore": ((), frozenset({"-q"})),
    "checkout-index": ((), frozenset({"--all", "--force", "--quiet"})),
    "config": ((), frozenset({"--get", "--get-all", "--type=path"})),
    "diff-tree": (
        ("--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", "--text"),
        frozenset({"--stdin", "--root", "-m", "-r", "-p", "-U0", "--relative", "--src-prefix=a/", "--dst-prefix=b/", "--format=%x01%H"}),
    ),
    "clone": (("--no-recurse-submodules",), frozenset({"--quiet"})),
    "fetch": (("--no-recurse-submodules",), frozenset({"--quiet", "--no-prune", "--no-tags", "--refmap="})),
    "log": (
        ("--no-ext-diff", "--no-textconv"),
        frozenset({
            "-1", "-n30", "-m", "-p", "-z", "--cc", "--all", "--full-history", "--name-only", "--no-color", "--no-renames",
            "--first-parent", "--raw", "--no-abbrev", "--format=%x01%H", "--format=%H", "--format=%cI", "--format=%x00", "--pretty=format:__COMMIT__%h",
            "--reverse", "--topo-order", "--parents", "--format=%H %cI", "--format=%x01%H %cI %P",
            "--branches", "--no-merges", "--format=%H%x00%P%x00%ae%x00%at%x00%aI%x00%ct%x00%s%x00",  # own_clone.py
        }),
    ),
    "ls-files": ((), frozenset({"-z", "--stage", "-v"})),
    "ls-remote": ((), frozenset({"--symref"})),
    "ls-tree": ((), frozenset({"-r", "-z", "--name-only"})),
    "merge-base": ((), frozenset({"--is-ancestor"})),
    "remote": ((), frozenset()),
    # rev-parse repeats `--end-of-options` in its answer unless it has to verify one name.
    "rev-parse": (("--verify",), frozenset({"--quiet", "--is-shallow-repository", "--symbolic-full-name"})),
    "rev-list": ((), frozenset({"-1", "--count", "--full-history"})),
    # Git would run the filters of a submodule by the settings of that submodule.
    "status": (("--ignore-submodules=all",), frozenset({"--porcelain", "-z", "--untracked-files=all", "--ignored=matching"})),
    "symbolic-ref": ((), frozenset({"--quiet", "--short"})),
    "update-index": ((), frozenset({"-z", "--index-info"})),
    "worktree add": ((), frozenset({"--quiet", "--detach", "--no-checkout"})),
    "worktree remove": ((), frozenset({"--force"})),
}

_ASKS_ALONE = {("rev-parse", "--show-toplevel"), ("rev-parse", "--git-common-dir"), ("rev-parse", "--is-shallow-repository")}

_NAME = r"(?!-)[^\0-\x20\x7f~^:?*\[\\]+"  # of a remote or a branch, in any script: never an option
_BOOL = r"true|false|yes|no|on|off|0|1|"
_ANY = r"[^\0]*"
_NOTE = r"(?!-)[^\0-\x1f\x7f]*"  # one line of text for another tool
_REMOTE_ADDRESS = (
    r"(?:https?|ssh|git)://(?:(?!-)[^/@\s]*@)?[A-Za-z0-9\[][^/\s\\]*(?:/[^\0-\x1f]*)?"
    r"|(?:(?!-)[\w.+-]+@)?[A-Za-z0-9][\w.-]+:(?!:|//)[^\0-\x1f]*"  # user@host:path; no `C:\path`, `file://` or `helper::`
)
_LFS = "git-lfs (?:clean -- %f|smudge (?:--skip )?-- %f|filter-process(?: --skip)?)"
# Key -> the values it may have without a question. Both must match in full.
_HARMLESS: tuple[tuple[str, str], ...] = (
    # Written by `git init` and `git clone`, also for shallow, sparse and partial clones.
    (r"core\.repositoryformatversion", r"[01]"),
    (r"core\.(?:filemode|bare|symlinks|ignorecase|precomposeunicode|logallrefupdates)", _BOOL + "|always"),
    (r"core\.sparsecheckout(?:cone)?", _BOOL),  # switched off by `_SAFE_CONFIG`
    (r"index\.sparse", _BOOL),  # the form of the index
    (r"extensions\.(?:worktreeconfig|relativeworktrees|preciousobjects|noop)", _BOOL),
    (r"extensions\.objectformat", "sha1|sha256"),
    (r"extensions\.refstorage", "files|reftable"),
    (r"extensions\.partialclone", _NAME),
    (rf"remote\.{_NAME}\.url", _REMOTE_ADDRESS),
    (rf"remote\.{_NAME}\.pushurl", _ANY),  # nothing is ever pushed; people write "DISABLED" here
    (rf"remote\.{_NAME}\.(?:fetch|push)", r"[+^]?(?!-)[^\0-\x20\x7f~^:?\[\\]+(?::(?!-)[^\0-\x20\x7f~^:?\[\\]+)?"),
    (rf"remote\.{_NAME}\.(?:promisor|prune|prunetags|mirror|skipfetchall|skipdefaultupdate)", _BOOL),
    (rf"remote\.{_NAME}\.partialclonefilter", r"[a-z]+:[A-Za-z0-9:=+]+"),
    (rf"remote\.{_NAME}\.(?:tagopt|followremotehead)", r"[A-Za-z-]*"),
    (r"branch\..+\.(?:remote|pushremote)", rf"\.|{_NAME}|{_REMOTE_ADDRESS}"),  # an address: `gh pr checkout`
    (r"branch\..+\.merge", rf"refs/{_NAME}"),
    (r"branch\..+\.rebase", _BOOL + "|merges|interactive"),
    # Submodules are never read, updated or fetched.
    (r"submodule\.active", _ANY),
    (r"submodule\..+\.(?:url|active|branch)", _ANY),
    (r"submodule\..+\.update", "checkout|rebase|merge|none"),
    # Names and habits for committing, pushing, pulling and merging, which is never done here.
    (r"user\.(?:name|email|signingkey)", _ANY),
    (r"(?:commit|tag)\.gpgsign", _BOOL),
    (r"push\.(?:default|autosetupremote|followtags)", "[a-z]*"),
    (r"pull\.(?:rebase|ff)", "[a-z]*"),
    (r"(?:fetch\.prune|rebase\.auto(?:stash|squash)|rerere\.enabled)", _BOOL),
    (r"merge\.conflictstyle", "[a-z0-9]*"),
    (r"init\.defaultbranch", _ANY),
    # How git itself turns line ends and long names; no program takes part.
    (r"core\.(?:autocrlf|safecrlf|longpaths|quotepath|untrackedcache)", _BOOL + "|input|warn|keep"),
    (r"core\.eol", "lf|crlf|native"),
    # `scalar register` writes these: how git stores and speeds up its own data, in numbers and yes or no.
    (r"(?:am\.keepcr|commitgraph\.changedpaths|feature\.(?:experimental|manyfiles)|fetch\.(?:showforcedupdates|writecommitgraph)"
     r"|index\.skiphash|merge\.(?:renames|stat)|pack\.use(?:bitmaps|pathwalk)|receive\.autogc|status\.aheadbehind)", _BOOL),
    (r"(?:commitgraph\.generationversion|fetch\.unpacklimit|index\.(?:threads|version))", "[0-9]*|true|false"),
    (r"log\.excludedecoration", rf"refs/(?:{_NAME}|prefetch/\*)"),  # which names `log` shows beside a commit
    # The user's own login helper is told the path of the address too; this names no helper and no host to contact.
    (r"credential\.https://dev\.azure\.com\.usehttppath", _BOOL),
    # How lists and changes look. Colours and the way to compare are fixed by `_SAFE_CONFIG`.
    (r"color\.[a-z.]+", r"[A-Za-z0-9# -]*"),
    (r"diff\.algorithm", "default|myers|minimal|patience|histogram"),
    (r"branch\.sort", r"-?[a-z]+(?::[a-z]+)*"),  # only `git branch`, which is not used here
    # For pushing and committing, which is never done here. Programs are named by `gpg.program`: not in this list.
    (r"remote\.pushdefault", _NAME),
    (r"gpg\.format", "openpgp|x509|ssh"),
    (r"commit\.template", _ANY),  # a file that only `git commit` opens
    (r"windows\.appendatomically", _BOOL),  # how git for Windows writes its own logs
    # Names of branches for git-flow, and the look of git-gui. Git does not know them; commands of
    # git-gui are `guitool.*`: not in this list. For `gitflow.path.hooks` see `_INSIDE`.
    (r"gitflow\.(?:origin|(?:branch|prefix)\.[a-z]+)", _NOTE),
    (r"gui\.(?:wmstate|geometry|encoding|commitmsgwidth|diffcontext|displayuntracked|matchtrackingbranch|newbranchtemplate"
     r"|pruneduringfetch|trustmtime|spellingdictionary|fastcopyblame|copyblamethreshold|blamehistoryctx|gcwarning)", _NOTE),
    # Switched off by `_SAFE_CONFIG`: husky writes the first, `git maintenance` and scalar the others.
    (r"core\.hookspath", _ANY),
    (r"core\.fsmonitor", _BOOL),
    (r"gc\.auto", "[0-9]*"),
    (r"maintenance\.(?:auto|strategy)", "[a-z]*"),
    # What `git lfs install --local` and git-lfs itself write.
    (r"filter\.lfs\.(?:clean|smudge|process)", _LFS),
    (r"filter\.lfs\.required", _BOOL),
    (r"lfs\.repositoryformatversion", "[01]"),
    (r"lfs\.https?://[^\s]+\.access", "basic|none|negotiate|ntlm"),
    (r"lfs\.https?://[^\s]+\.locksverify", _BOOL),  # asked before a push, which is never done here
    # Notes of editors and of the GitHub command line; git does not know them.
    (r"branch\..+\.(?:vscode-merge-base|gh-merge-base|github-pr-owner-number|gk-[a-z-]+|description)", _ANY),
    (rf"remote\.{_NAME}\.gh-resolved", _ANY),
)
# These name a file or folder: harmless only when it lies in the repository. The first is written by
# `git flow init` and used by git-flow alone, the second lists commits that `git blame` skips.
_INSIDE = ("gitflow.path.hooks", "blame.ignorerevsfile")


@functools.cache
def _pattern_harmless() -> tuple:
    """Compiled when settings of git are judged."""
    return tuple(
        (re.compile(key, re.IGNORECASE | re.DOTALL), re.compile(value, re.DOTALL)) for key, value in _HARMLESS
    )


_REMOTE_KEY = re.compile(rf"remote\.({_NAME})\.(url|promisor)", re.IGNORECASE)


def _is_range(option: str) -> bool:
    """`-L3,7`: the only option with a value of its own, and only for `blame`."""
    first, comma, last = option.removeprefix("-L").partition(",")
    return option.startswith("-L") and bool(comma) and is_number(first) and is_number(last)


def _names_where_it_pulls(key: str) -> bool:
    small = key.lower()
    return small.startswith("branch.") and small.endswith(".remote") and len(small) > len("branch..remote")


def _is_folder(address: str) -> bool:
    return (address.lower().startswith(("file://", "/", "\\", "./", ".\\", "../", "..\\")) or on_a_drive(address)
            or bool(address) and ":" not in address and not address.startswith("-"))


@dataclass(frozen=True)
class _Repository:
    folder: Path  # the folder a trust line names
    addresses: frozenset[str]  # those in the settings of the repository
    trusted: bool
    lazy: bool  # a partial clone: reading may fetch
    own_protocols: bool  # the user has rules for protocols
    top: Path  # of the checkout, as git names it
    common: Path  # the git folder that all worktrees share
    settings: dict[str, str]  # the last value of each, whoever gave it: what `git config --get` says


def git_env() -> dict[str, str]:
    """A commit id must always mean the same files and history: no replaced objects, no grafts."""
    env = {k: v for k, v in os.environ.items() if k not in _REDIRECT_VARS}
    env.update(LC_ALL="C", GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    env.update(GIT_NO_REPLACE_OBJECTS="1", GIT_GRAFT_FILE=os.path.join(os.devnull, "none"))
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_LITERAL_PATHSPECS="1")
    return env


def _program() -> str:
    name = program_file("git")
    if found := on_path(name):
        return found
    raise FileNotFoundError(f"{name} is not on PATH")


def _command(args: list[str]) -> list[str]:
    config = [part for key, value in _SAFE_CONFIG.items() for part in ("-c", f"{key}={value}")]
    return [_program(), "--no-pager", *config, *args]


def _checked(args: list[str]) -> list[str]:
    """The arguments with every value behind `--end-of-options`."""
    words = 2 if args[0] == "worktree" else 1
    name = " ".join(args[:words])
    if name not in _COMMANDS:
        raise ValueError(f"git {shown(name)} is not a command used here")
    always, known = _COMMANDS[name]
    rest = args[words:]
    if tuple(args) in _ASKS_ALONE:
        return list(args)
    if any("\0" in value for value in rest):
        raise ValueError(f"git {name}: a value holds a zero byte")
    cut = rest.index("--") if "--" in rest else len(rest)
    options = 0
    while options < cut and (rest[options] in known or name == "blame" and _is_range(rest[options])):
        options += 1
    values, paths = rest[options:cut], rest[cut:]
    if any(value.startswith("-") for value in values):
        raise ValueError(f"git {name}: {shown(next(v for v in values if v.startswith('-')))!r} is not a value")
    # `blame` does not know the marker; what looks like an option was refused above.
    end = ["--end-of-options"] if values and name != "blame" else []
    return [*args[:words], *always, *rest[:options], *end, *values, *paths]


def run_git(cwd: Path | str, args: list[str], env: dict[str, str] | None = None, **how: Any) -> subprocess.CompletedProcess[Any]:
    """Run git in `cwd`, unless that repository holds something the user has not accepted."""
    command, given = _prepared(cwd, args)

    def start(more: dict[str, str]) -> subprocess.CompletedProcess[Any]:
        with step("git"):
            return subprocess.run(
                command, cwd=str(cwd), env={**given, **(env or {}), **more}, capture_output=True, check=False, **how
            )

    if args[0] not in ("fetch", "ls-remote"):
        return start({})
    return ask_server(*_asked(Path(cwd), args), args, start)


def _asked(cwd: Path, args: list[str]) -> tuple[str, str]:
    """(the address git will ask, all settings that could decide what the server shows)."""
    remote = next(arg for arg in args[1:] if not arg.startswith("-"))
    address = _ask(cwd, "ls-remote", "--get-url", remote).stdout.strip()
    repo = repository_at(cwd)
    kept = [f"{k}={v}" for k, v in sorted(repo.settings.items() if repo else ()) if not k.startswith(("branch.", "remote."))]
    return address, "\0".join([*kept, *(f"{k}={v}" for k, v in sorted(os.environ.items()) if k.startswith(("GIT_", "SSH_")) or k == "HOME")])


@dataclass(frozen=True)
class Answer:
    out: IO[bytes]
    _process: subprocess.Popen[bytes]

    @property
    def failed(self) -> bool:
        """An answer that git broke off looks like a short one: ask after reading `out` to its end.
        With something left to read the answer is not whole, and that counts as failed too."""
        if not self.out.closed and self.out.read(1):
            return True
        return self._process.wait() != 0


@contextmanager
def stream_git(cwd: Path | str, args: list[str], given: IO[bytes] | None = None) -> Iterator[Answer]:
    """The same for a long answer: its output as it comes. Git is stopped when the block ends.

    `given` is an open file for its standard input, written by the caller itself.
    """
    command, env = _prepared(cwd, args)
    with step("git"), subprocess.Popen(
        command, cwd=str(cwd), env=env, stdin=given or subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as process:
        assert process.stdout is not None
        try:
            yield Answer(process.stdout, process)
        finally:
            process.kill()


def _prepared(cwd: Path | str, args: list[str]) -> tuple[list[str], dict[str, str]]:
    command = _command(_checked(args))
    repo = repository_at(Path(cwd))
    given = git_env()
    if args[0] == "clone":  # there is no repository yet whose settings could say which transports count
        given.setdefault("GIT_ALLOW_PROTOCOL", _PROTOCOLS)
    if repo is not None:
        if not (repo.trusted or repo.own_protocols):
            given.setdefault("GIT_ALLOW_PROTOCOL", _PROTOCOLS)
        if repo.lazy or args[0] in ("fetch", "ls-remote"):
            _tell_first_contact(repo)
    if args[0] == "blame":
        if repo is None or "blame.ignorerevsfile" in repo.settings:
            _refuse_skip_list_elsewhere(Path(cwd))
    return command, given


def _refuse_skip_list_elsewhere(cwd: Path) -> None:
    """`blame` opens the file of `blame.ignoreRevsFile` even when an option empties the list. People
    set a plain name for all their repositories, and a pushed link can stand under that name."""
    named = _ask(cwd, "config", "--get-all", "--type=path", "-z", "blame.ignoreRevsFile").stdout.split("\0")
    names = [name for name in named if name and not os.path.isabs(name)]
    if names:
        top = Path(_where(cwd).stdout.split("\n")[0]).resolve()
        if not all((top / name).resolve().is_relative_to(top) for name in names):
            raise RuntimeError("the object name list of blame.ignoreRevsFile leads out of the checkout; git blame was not started")


class NotAccepted(UntrustedRepositoryError):
    """The settings of a repository are waiting for the user."""

    def __init__(self, question: Question) -> None:
        super().__init__(
            f"{question.why}\nIf a knowledge base uses it, `uv run scripts/trust.py --kb <dir>` asks you about everything "
            f"it needs. {how_to_trust(question.folder, question.facts)}"
        )
        self.question = question


def question_about(cwd: Path) -> Question | None:
    """What the user has to accept before git starts in `cwd`. Other obstacles are told when it starts."""
    try:
        repository_at(cwd)
    except NotAccepted as exc:
        return exc.question
    except (UntrustedRepositoryError, OSError):
        pass
    return None


def repository_at(cwd: Path) -> _Repository | None:
    """The accepted repository that `cwd` lies in, None outside of one. Raises when the user has not accepted it."""
    return git_facts.once(("git-trust", str(cwd)), lambda: _examine(cwd))


def _where(cwd: Path) -> subprocess.CompletedProcess[str]:
    def holds(said: subprocess.CompletedProcess[str]) -> bool:
        return said.returncode == 0 and settings_files.is_nearest(said.stdout.partition("\n")[0], cwd)

    return git_facts.once(("git-where", str(cwd)), lambda: git_facts.while_same(
        ("where", str(cwd)), lambda: settings_files.proof(cwd, git_env()),
        lambda: _ask(cwd, "rev-parse", "--show-toplevel", "--absolute-git-dir", "--git-common-dir"), holds))


def _listed(cwd: Path) -> subprocess.CompletedProcess[str]:
    """The settings, of which the caller judges those of the repository each time it looks."""
    def holds(said: subprocess.CompletedProcess[str]) -> bool:
        return said.returncode == 0 and settings_files.all_were_in_the_proof(said.stdout, git_env())

    return git_facts.while_same(
        ("listed", str(cwd)), lambda: settings_files.proof(cwd, git_env()),
        lambda: _ask(cwd, "config", "--list", "--show-scope", "--show-origin", "-z"), holds)


def _examine(cwd: Path) -> _Repository | None:
    """None outside a repository. Git says for every folder which repository it lies in, so a nested one is never
    taken for the one around it; the folders of one repository share one look, until the next `git_facts.forget`."""
    where = _where(cwd)
    lines = where.stdout.removesuffix("\n").split("\n")
    if where.returncode != 0 or len(lines) != 3:
        return _look(cwd, where, lines)
    result = git_facts.once(("git-look", *lines[:2], str((cwd / lines[2]).resolve())), lambda: _look(cwd, where, lines))
    if result is not None and str(result.top) != str(cwd):
        git_facts.know(("git-trust", str(result.top)), result)
        git_facts.know(("git-where", str(result.top)), where)
    return result


def _look(cwd: Path, where: subprocess.CompletedProcess[str], lines: list[str]) -> _Repository | None:
    listed = _listed(cwd)
    if listed.returncode != 0:
        said = [line for line in listed.stderr.splitlines() if line.strip()]
        cause = next((line for line in said if line.startswith(("fatal:", "error:"))), said[0] if said else "it gave no reason")
        raise UntrustedRepositoryError(
            f"git could not list its settings in {shown(cwd)} (exit {listed.returncode}): {shown(cause.strip(), 200)}; "
            "git 2.30 or newer is needed"
        )
    parts = listed.stdout.split("\0")
    entries = [(scope, origin, *entry.partition("\n")[::2]) for scope, origin, entry in zip(parts[::3], parts[1::3], parts[2::3])]
    repository = [cwd, *(cwd / line for line in lines if where.returncode == 0)]
    own = [
        (key, value) for scope, origin, key, value in entries
        if scope not in ("system", "global", "command") and not (scope == "unknown" and _came_with_git(origin, cwd, repository))
    ]
    if where.returncode != 0 or len(lines) != 3:
        if own or where.returncode == 0:
            raise UntrustedRepositoryError(
                f"git was not started in {shown(cwd)}: this is not an ordinary checkout ({shown(where.stderr.strip(), 200)})"
            )
        return None
    top, git_dir = Path(lines[0]).resolve(), Path(lines[1])
    common = (cwd / lines[2]).resolve()
    folder = top if git_dir.resolve() == common else common.parent if common.name == ".git" else common
    odd: dict[str, tuple[str, str]] = {}  # as it is remembered -> name and value
    local = set()  # remotes that are a folder on this computer
    for key, value in own:
        if key.lower() == "core.worktree" and _is_checkout_of((common / value).resolve(), common):
            folder = (common / value).resolve()  # a submodule: the settings and the checkout name each other
        elif key.lower() in _INSIDE and _is_in_repository(value, top, common):
            continue
        elif not any(k.fullmatch(key) and v.fullmatch(value) for k, v in _pattern_harmless()):
            odd[_as_fact(key, value)] = (key, value)
            if (m := _REMOTE_KEY.fullmatch(key)) and m.group(2).lower() == "url" and _is_folder(value):
                local.add(key)
    places = list(dict.fromkeys(_odd_places(top, git_dir, common)))
    facts = (*odd, *places)
    trusted = bool(facts) and is_trusted(folder, facts)
    if facts and not trusted:
        settings = [*(short_name(key) for key in sorted({key for key, _ in odd.values()} - local)), *map(short_place, places)]
        start = f"git was not started in {spelled(folder)}: "
        whole, too_much = everything(list(odd.values()), places)
        if too_much:
            too_much += f". Look at {spelled(common / 'config')} yourself, and at the files it names"
        raise NotAccepted(Question(
            folder, facts, start + _why(settings, local), whole=(
                f"{start}{_why(settings, local, 'listed below')}\nA yes accepts all of this. "
                f"This can contain passwords from your own git settings. Do not share this screen.\n{whole}"
            ), too_much=too_much,
        ))
    found = [(m, value) for key, value in own if (m := _REMOTE_KEY.fullmatch(key))]
    return _Repository(
        folder,
        frozenset(
            [value for m, value in found if m.group(2).lower() == "url"]
            + [value for key, value in own if _names_where_it_pulls(key) and is_address(value)]
        ),
        trusted,
        lazy=any(m.group(2).lower() == "promisor" for m, _ in found),
        own_protocols=any(key.lower().startswith("protocol.") for _, _, key, _ in entries),
        top=Path(lines[0]),
        common=common,
        settings={key: value for _, _, key, value in entries},
    )


def _came_with_git(origin: str, cwd: Path, repository: list[Path]) -> bool:
    """Apple's git reads one more file, which lies beside its own programs, and calls its scope "unknown".

    Only exactly that file of the git that runs here is the computer's own, and never one that lies
    in the repository. What the repository includes keeps the scope of the repository."""
    kind, _, name = origin.partition(":")
    if kind != "file" or not os.path.isabs(name) or name.endswith((" ", ".")):  # Windows drops these from a name
        return False
    own = git_facts.once(("git-own-settings",), lambda: _settings_beside_git(cwd))
    if own is None or Path(name).resolve() != own.resolve():
        return False
    return not any(_lies_in(file, folder) for file in (Path(name), own.resolve()) for folder in repository)


_PROGRAMS_OF_GIT: dict[tuple[Any, ...], str] = {}


def _settings_beside_git(cwd: Path) -> Path | None:
    """<prefix>/share/git-core/gitconfig of the git whose programs lie in <prefix>/libexec/git-core."""
    env = {k: v for k, v in git_env().items() if k != "GIT_EXEC_PATH"}  # git would only repeat it
    program = Path(_program()).resolve()
    now = program.stat()
    # Where git keeps its programs is no fact about a repository: one answer holds as long as the program is the same file.
    same = (str(program), now.st_ino, now.st_size, now.st_mtime_ns, tuple(sorted(env.items())))
    if same not in _PROGRAMS_OF_GIT:
        said = _ask(cwd, "--exec-path", env=env)
        _PROGRAMS_OF_GIT[same] = said.stdout.removesuffix("\n") if said.returncode == 0 else ""
    programs = Path(_PROGRAMS_OF_GIT[same])
    if not programs.is_absolute() or programs.parts[-2:] != ("libexec", "git-core"):
        return None
    return programs.parent.parent / "share" / "git-core" / "gitconfig"


def _lies_in(file: Path, folder: Path) -> bool:
    """Also when the name of the folder is written in another way. What cannot be compared counts as inside."""
    try:
        return any(above.samefile(folder) for above in file.parents)
    except OSError:
        return True


def _as_fact(key: str, value: str) -> str:
    """No two settings may give the same text. A name rarely holds a "=", and all others keep the form
    of the lines that were accepted before; none of them can begin with a number and a colon."""
    return f"{len(key)}:{key}={value}" if "=" in key else f"{key}={value}"


def _why(settings: list[str], local: set[str], instead: str = "") -> str:
    """What was found and what to do about it, for someone who does not know these settings."""
    said = []
    if local:
        said.append(
            f"its address ({instead or _names([short_name(key) for key in sorted(local)])}) is a folder on this computer, not on a server, and git would open that folder "
            "too. If the project lies on a server, run `git remote set-url <remote> <address on the server>` in this "
            "folder. If you cloned from a folder of your own on purpose, accept it."
        )
    if settings:
        said.append(
            f"the folder holds git settings that a plain clone does not have ({instead or _names(settings)}). Such settings can start "
            "programs, send logins elsewhere or open other folders. If someone else gave you this folder, clone the "
            "repository yourself instead. Accept them only when you, or a tool you use, wrote them (for example a deploy "
            "key, a login helper or a filter)."
        )
    return " Also, ".join(said)


def _names(names: list[str]) -> str:
    more = f" and {len(names) - 5} more, {len(names)} in all; scripts/trust.py shows each with its value" if len(names) > 5 else ""
    return ", ".join(names[:5]) + more


def is_address(value: str) -> bool:
    """An address on a server, in one of the forms that start no program."""
    return re.fullmatch(_REMOTE_ADDRESS, value) is not None


def _is_in_repository(value: str, top: Path, common: Path) -> bool:
    if not value or value[0] in "~%-":  # git puts another folder in the place of the first two
        return False
    place = (top / value).resolve()
    return place.is_relative_to(top) or place.is_relative_to(common)


def _is_checkout_of(checkout: Path, git_dir: Path) -> bool:
    try:
        said = (checkout / ".git").read_text(encoding="utf-8").rstrip("\n")
    except (OSError, UnicodeDecodeError):
        return False
    return said.startswith("gitdir: ") and (checkout / said.removeprefix("gitdir: ")).resolve() == git_dir


def _odd_places(top: Path, git_dir: Path, common: Path) -> list[str]:
    """Ways in which the git folder is not the folder's own: pointers, links, borrowed objects."""
    odd = []
    entry, real = top / ".git", git_dir.resolve()
    if is_link(entry) or not (entry.is_dir() and entry.resolve() == real or _points_back(real, entry)):
        odd.append(f".git leads to {real}")
    linked = real.parent.name == "worktrees" and real.parent.parent == common and _points_back(real, entry)
    if common != real and not linked:
        odd.append(f"commondir leads to {common}")
    for name in ("alternates", "http-alternates"):
        try:
            lines = (common / "objects" / "info" / name).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        odd += [f"objects/info/{name} leads to {line}" for line in lines if line and not line.startswith("#")]
    for place in {real, common}:
        odd += [f".git/{link.relative_to(place).as_posix()} leads to {target}" for link, target in _links_out(place)]
    return odd


def _points_back(git_dir: Path, entry: Path) -> bool:
    """A linked worktree or a submodule: the repository it leads to names this checkout itself."""
    if not entry.is_file():
        return False
    try:
        back = (git_dir / "gitdir").read_text(encoding="utf-8").rstrip("\n")
        return (git_dir / back).resolve() == entry.resolve()
    except (OSError, UnicodeDecodeError):
        pass
    said = _ask(git_dir, "config", "--file", str(git_dir / "config"), "--get", "core.worktree").stdout.rstrip("\n")
    return bool(said) and (git_dir / said).resolve() == entry.parent.resolve()


def _entries(folder: Path) -> list[os.DirEntry[str]]:
    """What lies in a folder, nothing when it is gone. Windows denies access to one that is just being deleted."""
    for wait in (*[0.05] * 10, 0):
        try:
            return list(os.scandir(folder))
        except FileNotFoundError:
            return []
        except PermissionError:
            if not wait:
                raise
            time.sleep(wait)
    raise AssertionError("not reached")


def _links_out(git_dir: Path) -> list[tuple[Path, Path]]:
    """Links below the git folder that lead out of it, and where to. Git would read and write through them.

    Other commands add and remove worktrees meanwhile: a folder that is gone holds no link. Any other
    error is raised, since then nobody knows what lies there.
    """
    found, waiting = [], [git_dir]
    while waiting:
        folder = waiting.pop()
        for entry in _entries(folder):  # a `Path` only for folders and links: there are thousands of files
            if is_link(entry):
                if not (target := Path(entry.path).resolve()).is_relative_to(git_dir):
                    found.append((Path(entry.path), target))
            elif entry.is_dir(follow_symlinks=False) and not (entry.name == "modules" and folder == git_dir):
                waiting.append(Path(entry.path))
    return sorted(found)


@in_step("git")
def _ask(cwd: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Only for questions that start nothing, whatever the settings say."""
    return subprocess.run(
        _command(list(args)), cwd=str(cwd), env=env or git_env(), capture_output=True, check=False,
        text=True, encoding="utf-8", errors="surrogateescape",
    )


def not_accepted(cwd: Path, facts: list[str]) -> str:
    """How the user can accept something else found in this repository; "" when they did."""
    repo = repository_at(cwd)
    folder = repo.folder if repo is not None else cwd
    return "" if is_trusted(folder, facts) else how_to_trust(folder, facts)


def _host(address: str) -> str:
    rest = address.partition("://")[2] or address.partition(":")[0]
    return rest.partition("/")[0].rpartition("@")[2]


def _tell_first_contact(repo: _Repository) -> None:
    """Opening a KB contacts the addresses its folders name. Say which, once for each folder."""
    if repo.trusted:
        return
    with _TELLING:  # remotes are asked from several threads
        _tell_new_hosts(repo)


def _tell_new_hosts(repo: _Repository) -> None:
    seen = settings_dir() / "contacted-hosts.txt"
    try:
        known = set(seen.read_text(encoding="utf-8").splitlines())
    except (OSError, UnicodeDecodeError):
        known = set()
    fresh = sorted({f"{shown(_host(a))} {shown(repo.folder, 400)}" for a in repo.addresses} - known)
    for line in fresh:
        host, _, folder = line.partition(" ")
        print(f"NOTE first contact with {host}: the git settings in {folder} name this address", file=sys.stderr, flush=True)
    if fresh:
        try:
            add_to_own(seen, "".join(f"{line}\n" for line in fresh))
        except OSError:
            pass  # it is said again next time
