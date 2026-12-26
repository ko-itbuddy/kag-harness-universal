"""The guard that the plugin brings into every session, whatever folder it is in: `guard.py --plugin`.

It refuses
1. writes by hand to the dumps and the store of a knowledge base, wherever that lies, to the days of a work log, and
   to the user's own lists;
2. answers that only a person gives: what a knowledge base may read, a verdict in a person's name, that anyone
   may read a knowledge base, a push without the check that this program put in, and to make a work log or confirm its lines;
3. reading files of keys and passwords (`REFUSE_KEY_FILES`, the one switch for it).

Most sessions have nothing to do with a knowledge base. So a call is refused for the file or the program that it
really names, found from the folder it runs in, and never for a word in a text. What cannot be told is allowed:
a path in a variable that nobody set, what a program text does (`python -c`), names that a program finds while it
runs. On Windows it is not told which shell runs a text, so it is read as sh and as
PowerShell, and either reading can refuse it; the tool named PowerShell is read as PowerShell alone.
Whatever fails in here allows the call too, but a call that names something of ours or a file of keys and is not judged in 5 seconds is refused. The exit code is always 0; the decision stands in the JSON, which all
four programs read. Runs with any Python from 3.8 on, so that no uv is needed.
"""

from __future__ import annotations

import base64
import fnmatch
import json
import os
import re
import sys
import time
from collections.abc import Iterator, Sequence
from itertools import dropwhile, islice, product, takewhile
from pathlib import Path
from typing import Any

import bounds  # beside this file

REFUSE_KEY_FILES = True  # the owner has not decided yet whether the plugin does this in folders that are not ours

_WRITE_TOOLS = frozenset({
    "Write", "Edit", "MultiEdit", "NotebookEdit", "write_file", "edit_file", "replace", "apply_patch", "write_to_file", "replace_file_content",
    "multi_replace_file_content", "notebook_edit", "notebook_execution", "sed_file", "delete_file",
})
_READ_TOOLS = frozenset({
    "Read", "Grep", "NotebookRead", "LSP", "Artifact", "SendUserFile", "read_file", "read_many_files", "view_file", "grep_search",
    "search_file_content",
})
_SHELL_TOOLS = frozenset({
    "Bash", "PowerShell", "Monitor", "run_command", "shell", "local_shell", "exec_command", "run_shell_command", "manage_task",
    "send_command_input",
})
_PATH_KEYS = (
    "file_path", "path", "Path", "TargetFile", "AbsolutePath", "absolute_path", "notebook_path", "NotebookPath", "filePath", "SearchPath",
    "dir_path", "paths", "Paths", "files",
)
_LISTS = frozenset({"knowledge-bases.toml", "trusted-folders.txt", "search-folders.txt", "defaults.toml", "push-check.txt", "work-log.toml", "auto-pull.toml"})
_SHIM = "anchorwiki shim"
_PUSH_CHECK = "AnchorWiki push check"
_WINDOWS = os.name == "nt"
_SAME_NAME = os.name == "nt" or sys.platform == "darwin"  # `DUMPS/` is `dumps/` there

_BY_HAND = "{} belongs to the knowledge base {}. Its rows are written by the commands only (anc record, review, promote, delete, build), never by hand"
_CHOSEN = "{} holds what the user of this computer has chosen; it is changed with a command (anc peers, anc default; anc log init by the user alone), never by hand"
_TRUST = "what a knowledge base may read on this computer is accepted by a person: ask the user to run this command in their own terminal window"
_FILE_REVIEWS = "--with-reviews confirms rows on the word of a file: ask the user to run this command in their own terminal window"
_PERSON = "--by-person records a person's verdict: ask the user to run this command in their own terminal window"
_PUBLIC = "only a person declares a knowledge base public, because it cannot be taken back: ask the user to run the command in their own terminal window. For a private one write the word private itself"
_WRITE_IT_OUT = (
    "what a variable says cannot be told here, and it may declare a knowledge base public, which only a person does: write the arguments out "
    "in the command itself, without $"
)
_PUSH = "this would leave out the check that keeps a knowledge base out of a public repository; only a person decides that. Show the user what the check said"
_TOO_MUCH = "this changes a kb.toml in more steps, or makes it longer, than is followed here, so it is not let through; change it in a few plain steps"
_TOO_LATE = "this call names something of a knowledge base or a file of keys and was not judged in time, so it is not let through; write it shorter or in parts"
_LOG_BY_HAND = (
    "{} is a day of the user's work log; an AI does not change it by hand, because nobody could tell its lines from the user's own. "
    "Add a line with: anc log add TYPE '[project] text' (uv run scripts/log.py add in a clone). A line that is wrong is for the user to change")
_LOG_PERSON = "a work log is made, confirmed and left to run by itself by a person only: ask the user to run this command in their own terminal window"
_SELF_PERSON = "whether AnchorWiki installs new versions by itself is turned on by a person only: ask the user to run this command in their own terminal window"
_KEYS = "{} is a file of keys or passwords; it is not read by an AI. Ask the user for the one thing you need to know from it"


# --- Which file is meant ---------------------------------------------------------------------


def _same(one: str, other: str) -> bool:
    return one.lower() == other.lower() if _SAME_NAME else one == other


def _is_ours(folder: Path) -> bool:
    """A kb.toml of this program: others may have a file of that name."""
    try:
        with open(folder / "kb.toml", encoding="utf-8", errors="replace") as file:
            return bool(re.search(r"^[ \t]*pack[ \t]*=", file.read(20_000), re.MULTILINE))
    except OSError:
        return False


def _local(path: str) -> str:
    """A path in one of the forms of Windows, as Python opens it: `D:\\x`, `/d/x` of Git Bash, `\\\\?\\D:\\x`. A share stays `//server/share`."""
    path = path.replace("\\", "/")
    if _WINDOWS:
        path = re.sub(r"^(?:[\w.]+/)?filesystem::", "", path, flags=re.IGNORECASE)
        path = re.sub(r"^//[?.]/(unc/)?", lambda found: "//" if found[1] else "", path, flags=re.IGNORECASE)
        path = re.sub(r"^/(?:cygdrive/|mnt/)?([A-Za-z])(?:/|$)", r"\1:/", path)
    return path


def _too_long(path: str) -> bool:
    """No system opens such a path, and looking at each of its folders takes time."""
    return len(path) > 4096 or any(len(part) > 255 for part in re.split(r"[/\\]", path))


def _is_work_log(folder: Path) -> bool:
    """A knowledge base with the pack work-log, however the way to the pack is written."""
    return _is_ours(folder) and bool(re.search(r"""^[ \t]*pack[ \t]*=[ \t]*["'](?:[^"'\n]*[/\\])?work-log/?["']""", _text(folder / "kb.toml"), re.MULTILINE))


_DAY = re.compile(r"\d{4}-\d{2}-\d{2}\.md", re.IGNORECASE)


def _is_day(folder: Path, name: str) -> bool:
    """A day, there already or not, or a pattern like `*.md` that takes one in."""
    if re.search(r"[*?\[]", name):
        try:
            days = [one for one in os.listdir(folder) if _DAY.fullmatch(one)]
        except OSError:
            return False
        return bool(fnmatch.filter(days, name))
    return bool(_DAY.fullmatch(name))


def _both_ways(path: str, cwd: str) -> list[Path]:
    """The file as it is written, and what it leads to through links."""
    path = _local(path) if _WINDOWS else path
    named = Path(os.path.abspath(os.path.join(cwd, os.path.expanduser(path))))
    return list(dict.fromkeys((named, Path(os.path.realpath(named)))))


def _settings_dir() -> Path:
    base = os.environ.get("KAG_CONFIG_DIR")
    return Path(base) if base else Path.home() / ".config" / "anchorwiki"


def _by_hand(path: str, cwd: str, whole: bool = False) -> str | None:
    """Why this file is not changed by hand. `whole`: a folder goes with all that is in it."""
    for place in _both_ways(path, cwd):
        parts = place.parts  # `relative_to` of Python 3.12 looks at all folders for each folder
        for at in range(len(parts) - 1, 0, -1):
            below = len(parts) - at
            guarded = _same(parts[at], "dumps") or parts[at].lower().startswith("kb.db") or (
                _same(parts[at], ".state") and (below == 1 and whole or _same(parts[-1], "jsonstore.json") and below == 2))
            if guarded and _is_ours(folder := Path(*parts[:at])):
                return _BY_HAND.format(place, folder)
            if _same(parts[at], "log") and (below == 1 and whole or below == 2 and _is_day(place.parent, parts[-1])) and _is_work_log(Path(*parts[:at])):
                return _LOG_BY_HAND.format(place)
        if whole and _is_ours(place):
            return _BY_HAND.format(place, place) + "; to take a whole knowledge base away, let the user do it"
        for own in _both_ways(str(_settings_dir()), cwd):
            if place.parent == own and place.name.lower() in _LISTS or whole and place == own:
                return _CHOSEN.format(place)
    return None


# Looser than kagkit/domain/key_files.py on purpose: it runs in the folders of other projects, where `credentials.py` is code.
_KEY_FILE = re.compile(
    r"\.env(?:\..+)?|.+\.(?:pem|key|p12|pfx|jks|keystore)|id_(?:rsa|dsa|ecdsa|ed25519)|[._]netrc|\.npmrc|\.pypirc|\.pgpass|\.git-credentials", re.IGNORECASE)
_CALLED_SO = re.compile(r"secret|credential", re.IGNORECASE)
_OF_DATA = frozenset({"", ".json", ".yml", ".yaml", ".toml", ".ini", ".env", ".txt", ".conf", ".cfg", ".properties", ".csv", ".xml"})  # `credentials.py` is code
_NO_KEY_FILE = re.compile(r"\.env\.(?:example|sample|template|dist)", re.IGNORECASE)


def _holds_keys(name: str) -> bool:
    if _NO_KEY_FILE.fullmatch(name):
        return False
    return bool(_KEY_FILE.fullmatch(name) or _CALLED_SO.search(name) and os.path.splitext(name)[1].lower() in _OF_DATA)


def _keys(path: str, cwd: str) -> str | None:
    """The one place that says whether a file of keys and passwords may be read. Only a file that is there is opened."""
    if REFUSE_KEY_FILES:
        for place in _both_ways(path, cwd):
            if _holds_keys(place.name) and place.is_file():
                return _KEYS.format(place)
    return None


def _repository(cwd: str) -> Path | None:
    """The folder with the hooks of the repository around `cwd`, read without git."""
    for top in (Path(cwd), *Path(cwd).parents):
        entry = top / ".git"
        if entry.is_dir():
            return entry
        if entry.is_file():
            named = (top / _text(entry).partition("gitdir:")[2].strip()).resolve()
            return (named / (_text(named / "commondir").strip() or ".")).resolve()
    return None


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:100_000]
    except OSError:
        return ""


def _is_push_hook(path: str, cwd: str) -> bool:
    place = _both_ways(path, cwd)[0]
    return place.name in ("pre-push", "anchorwiki-pre-push") and _PUSH_CHECK in _text(place)


def _push_is_checked(cwd: str) -> bool:
    folder = _repository(cwd)
    return folder is not None and any(_PUSH_CHECK in _text(folder / name) for name in ("hooks/pre-push", "anchorwiki-pre-push"))


# --- What a shell text runs ------------------------------------------------------------------

_LITERAL = "\x01"  # a `$` that the shell does not look into
_DEEPEST = 5
_MOST_NAMES = 2000  # of one folder, for a star


class _Unclear(Exception):
    """Not read: the call is allowed."""


class _Command:
    def __init__(self) -> None:
        self.words: list[str] = []
        self.writes: list[str] = []
        self.reads: list[str] = []
        self.given = ""  # a here-document, or the word behind `<<<`
        self.begins = True  # takes nothing from a pipe, and stands in no block
        self.piped = False  # in sh: takes what the command before it prints


def _end_of(text: str, start: int, escape: str = "\\") -> int:
    """The place of the `)` that ends what began before `start`."""
    depth, quote, i = 1, "", start
    while i < len(text):
        c = text[i]
        if c == escape and quote != "'":
            i += 2
            continue
        if quote:
            quote = "" if c == quote else quote
        elif c in "'\"":
            quote = c
        else:
            depth += (c == "(") - (c == ")")
            if not depth:
                return i
        i += 1
    return len(text)


def _end_of_escaped(text: str, i: int) -> int:
    """The place of the quote that ends what began before `i` with `$'`."""
    while i < len(text) and text[i] != "'":
        i += 2 if text[i] == "\\" else 1
    return min(i, len(text))


def _unescaped(text: str) -> str:
    """What stands in `$'...'`."""
    try:
        return text.encode("latin-1", "backslashreplace").decode("unicode_escape")
    except UnicodeDecodeError:
        return text


def _commands(text: str, depth: int = 0) -> Iterator[_Command]:
    """Each command of a shell text in order. Quoted text stays one word; what runs inside of `$(...)` comes first."""
    if depth > _DEEPEST:
        raise _Unclear
    now, word, into = _Command(), None, "words"  # type: _Command, str | None, str
    waiting: list[tuple[_Command, str]] = []  # here-documents that begin on the next line
    done: list[_Command] = []
    i, size = 0, len(text)

    def close() -> None:
        nonlocal word, into
        if word is not None:
            if into == "given":
                now.given, into = word.replace(_LITERAL, "$"), "words"
            getattr(now, into).append(word)
            word, into = None, "words"

    while i <= size:
        c = text[i] if i < size else "\n"
        if c == "\\" and i + 1 < size:
            if text[i + 1] != "\n":
                word = (word or "") + (text[i + 1] if text[i + 1] != "$" else _LITERAL)
            i += 2
        elif text.startswith("$'", i):
            end = _end_of_escaped(text, i + 2)
            word, i = (word or "") + _unescaped(text[i + 2 : end]).replace("$", _LITERAL), end + 1
        elif c == "'":
            end = text.find("'", i + 1)
            end = size if end < 0 else end
            word, i = (word or "") + text[i + 1 : end].replace("$", _LITERAL), end + 1
        elif c == '"':
            word, i = word or "", i + 1
            while i < size and text[i] != '"':
                if text[i] == "\\" and i + 1 < size:
                    after = text[i + 1]
                    word += {"$": _LITERAL, "\n": ""}.get(after, after if after in '"\\`' else "\\" + after)
                    i += 2
                elif text.startswith("$(", i) or text[i] == "`":
                    begin = i + (2 if text[i] == "$" else 1)
                    end = _end_of(text, begin) if text[i] == "$" else text.find("`", begin) % (size + 1)
                    yield from _commands(text[begin:end], depth + 1)
                    word, i = word + f"$({text[begin:end]})", end + 1
                else:
                    word, i = word + text[i], i + 1
            i += 1
        elif c == "`" or text.startswith(("$(", "<(", ">("), i):
            begin = i + (1 if c == "`" else 2)
            end = text.find("`", begin) % (size + 1) if c == "`" else _end_of(text, begin)
            yield from _commands(text[begin:end], depth + 1)
            word, i = (word or "") + f"$({text[begin:end]})", end + 1
        elif c == "<" and (here := re.compile(r"<<-?[ \t]*(['\"]?)([\w.-]+)\1").match(text, i)):
            close()
            waiting.append((now, here[2]))
            i = here.end()
        elif c == "#" and word is None:
            end = text.find("\n", i)
            i = size if end < 0 else end
        elif c in "<>" or c == "&" and text.startswith("&>", i):
            if word is not None and word.isdigit():
                word = None  # `2>`
            close()
            sign = re.compile(r"&?>>?[|!]?|<<<|<>?").match(text, i)[0]  # type: ignore[index]
            i += len(sign)
            if same := re.compile(r"&[\d-]").match(text, i):
                i = same.end()  # `2>&1`
            else:
                i += text.startswith("&", i)
                into = "given" if sign == "<<<" else "writes" if ">" in sign else "reads"
        elif c in " \t\r":
            close()
            i += 1
        elif c in ";|&()\n":
            close()
            if now.words or now.writes or now.reads:
                done.append(now)
                now = _Command()
            now.piped = c == "|" and text[i - 1 : i] != "|" and text[i + 1 : i + 2] != "|"
            i += 1
            if c == "\n":
                for owner, name in waiting:
                    closed = re.compile(rf"^[ \t]*{re.escape(name)}[ \t]*$", re.MULTILINE).search(text, i)
                    owner.given = text[i : closed.start() if closed else size]
                    i = min(closed.end() + 1, size) if closed else size
                waiting = []
                if i >= size:
                    i = size + 1
            if not waiting:
                yield from done
                done = []
        else:
            word, i = (word or "") + c, i + 1
    yield from done


_LIST = "\x02"  # the comma between the values of a list


def _commands_of_windows(text: str, depth: int = 0) -> Iterator[_Command]:
    """The same for PowerShell, and for whoever writes a path with backslashes: they are signs of the path, a backtick takes their part.

    A here-document is none of PowerShell; it is known here too, so that its text is not taken for commands.
    """
    if depth > _DEEPEST:
        raise _Unclear
    now, word, into, blocks = _Command(), None, "words", 0  # type: _Command, str | None, str, int
    waiting: list[tuple[_Command, str]] = []
    i, size = 0, len(text)

    def close() -> None:
        nonlocal word, into
        if word is not None:
            getattr(now, into).append(word)
            word, into = None, "words"

    while i <= size:
        c = text[i] if i < size else "\n"
        if c == "`" and i + 1 < size:
            if text[i + 1] not in "\r\n":
                word, i = (word or "") + (_LITERAL if text[i + 1] == "$" else text[i + 1]), i + 2
            else:
                i += 3 if text.startswith("\r\n", i + 1) else 2
        elif c == "@" and word is None and (here := re.compile(r"@(['\"])[ \t]*\r?\n(.*?)\r?\n\1@", re.DOTALL).match(text, i)):
            word, i = here[2].replace("$", _LITERAL) if here[1] == "'" else here[2], here.end()
        elif c == "'":
            end = i + 1
            while (end := text.find("'", end) % (size + 1)) < size and text.startswith("''", end):
                end += 2
            word, i = (word or "") + text[i + 1 : end].replace("''", "'").replace("$", _LITERAL), end + 1
        elif c == '"':
            word, i = word or "", i + 1
            while i < size and (text[i] != '"' or text.startswith('""', i)):
                if text[i] in '`"' and i + 1 < size:
                    word, i = word + (_LITERAL if text[i + 1] == "$" else text[i + 1]), i + 2
                elif text.startswith("$(", i):
                    end = _end_of(text, i + 2, "`")
                    yield from _commands_of_windows(text[i + 2 : end], depth + 1)
                    word, i = word + text[i : end + 1], end + 1
                else:
                    word, i = word + text[i], i + 1
            i += 1
        elif text.startswith("$(", i) or c == "(" and word is None and re.compile(r"\(\s*Join-Path\s", re.IGNORECASE).match(text, i):
            begin = i + (2 if c == "$" else 1)
            end = _end_of(text, begin, "`")
            inner = list(_commands_of_windows(text[begin:end], depth + 1))
            yield from inner
            if c == "(":
                word = "/".join(part for part in inner[0].words[1:] if not part.startswith("-")) if inner else ""
            else:
                word = (word or "") + text[i : end + 1]
            i = end + 1
        elif c == "(" and (word == "@" or word is None and now.words and re.compile(r"\(\s*['\"$]").match(text, i) or re.search(r"\]::\w+$", word or "")):
            if word != "@":
                close()  # what is given to `[IO.File]::WriteAllText(...)`
            word, i = None, i + 1
        elif c == "<" and (sign := re.compile(r"<#.*?(?:#>|\Z)", re.DOTALL).match(text, i)):
            i = sign.end()
        elif c == "<" and (here := re.compile(r"<<-?[ \t]*(['\"]?)([\w.-]+)\1").match(text, i)):
            close()
            waiting.append((now, here[2]))
            i = here.end()
        elif c == "#" and word is None:
            end = text.find("\n", i)
            i = size if end < 0 else end
        elif c in "<>":
            if word is not None and re.fullmatch(r"\d|\*|&", word):
                word = None  # `2>`, `*>`
            close()
            i += 2 if text.startswith((">>", ">|"), i) else 1
            if same := re.compile(r"&[\d-]").match(text, i):
                i = same.end()
            else:
                into = "writes" if c == ">" else "reads"
        elif c == "," and "{" not in (word or "").rpartition("}")[2] and (word is not None or now.words):
            word, i = (word or "") + _LIST, re.compile(r",\s*").match(text, i).end()  # type: ignore[union-attr]
        elif c in " \t\r":
            after = re.compile(r"[ \t\r]+").match(text, i).end()  # type: ignore[union-attr]
            if not text.startswith(",", after):
                close()
            i = after
        elif c in ";|&()\n" or c == "}" and "{" not in (word or "") or (
                c == "{" and (word is None or word in "%?") and not re.compile(r"\{[^{}\s]*,[^{}\s]*\}").match(text, i)):
            close()
            if now.words or now.writes or now.reads:
                if c != "\n" or not waiting:
                    yield now
                    now = _Command()
            blocks = max(0, blocks + (c == "{") - (c == "}"))
            i += 1
            if c == "\n" and waiting:
                for owner, name in waiting:
                    closed = re.compile(rf"^[ \t]*{re.escape(name)}[ \t]*$", re.MULTILINE).search(text, i)
                    owner.given = text[i : closed.start() if closed else size]
                    i = min(closed.end() + 1, size) if closed else size
                waiting = []
                if now.words or now.writes or now.reads:
                    yield now
                    now = _Command()
                if i >= size:
                    i = size + 1
            now.begins = not blocks and (c != "|" or text.startswith("|", i) or text.startswith("||", i - 2))
        else:
            word, i = (word or "") + c, i + 1


_VARIABLE = re.compile(r"\$(?:(\w+)|\{(\w+)(?::?-([^{}$]*))?\}|\((pwd|git rev-parse --show-toplevel|date [\"']?\+[\"']?(?:%F|%Y-%m-%d)[\"']?|(?i:Get-Date -(?:Format|f|UFormat) [\"']?(?:yyyy-MM-dd|%F|%Y-%m-%d)[\"']?))\))")
_KEYWORDS = frozenset({"do", "then", "else", "elif", "if", "while", "until", "!", "{", "time", "command", "exec", "builtin", "nohup", "spawn", "unbuffer", "sudo", "env", "nice", "timeout", "stdbuf", "coproc", "setsid"})
_WITH_VALUE = {"sudo": {"-u", "-g", "-C", "-D"}, "env": {"-u", "-C", "-S"}, "nice": {"-n"}, "timeout": {"-k", "-s"}, "stdbuf": set()}
_UV_VALUES = frozenset({
    "--project", "--directory", "--python", "-p", "--extra", "--group", "--with", "--with-editable", "--with-requirements", "--env-file", "--index", "--index-url",
    "--default-index", "--cache-dir", "--config-file", "--package", "--color", "--no-group", "--only-group", "--no-extra", "--find-links", "-f"})
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "ash", "fish", "tcsh", "csh"})
_GONE = frozenset({"rm", "unlink", "shred", "rmdir", "trash"})
_RUNS_OTHERS = _SHELLS | {"script", "expect", "eval", "trap", "watch", "su", "flock", "xargs"}
_CHANGED = frozenset({"truncate", "touch", "tee", "patch"})
# program -> the options behind which the file stands that it writes
_WRITES_INTO = {"sort": ("-o", "--output"), "curl": ("-o", "--output"), "wget": ("-O", "--output-document"), "iconv": ("-o", "--output"), "openssl": ("-out",)}
# Options of programs that send files, whose value is no file that is sent: a key to sign in with, a pattern.
_NOT_SENT = frozenset({"--cert", "-E", "--key", "--cacert", "--capath", "--netrc-file", "-o", "--output", "-i", "-F", "-e", "--rsh", "-J", "-l", "-P", "-c",
                       "--exclude", "--include", "--filter", "-f", "--exclude-from", "--include-from"})
_NOT_SENT_BY = {"curl": _NOT_SENT - {"-F", "-f", "-i", "-e"}, "scp": _NOT_SENT, "sftp": _NOT_SENT, "rsync": _NOT_SENT - {"-i", "-F", "-l", "-P", "-c", "-E", "-J"}}
_NOT_SENT_IN_ONE = tuple(f"--{name}=" for name in ("certificate", "private-key", "ca-certificate", "cert", "key", "cacert", "exclude", "include", "exclude-from", "include-from", "filter"))
_NAMES_ONLY = frozenset({"--stat", "--name-only", "--name-status", "--shortstat", "--numstat", "--quiet"})
_COPIED = frozenset({"cp", "mv", "install", "ln", "rsync", "ditto"})
# program -> how many words before the files (a pattern, a script)
_READERS = {**dict.fromkeys(("cat", "head", "tail", "less", "more", "bat", "nl", "tac", "strings", "xxd", "hexdump", "od", "base64", "source", ".", "diff", "cut", "sort", "uniq", "rev", "paste", "fold", "tar", "zip", "gzip"), 0),
            **dict.fromkeys(("grep", "egrep", "fgrep", "rg", "sed", "awk", "gawk", "jq", "yq"), 1)}
# options that take the next word; for a reader that is not named here those of grep
_VALUES = {
    **dict.fromkeys(("head", "tail"), "-[nc]"), **dict.fromkeys(("sed", "jq", "yq"), "-[ef]"), **dict.fromkeys(("awk", "gawk"), "-[Fvf]"), "cut": "-[dfc]", "sort": "-[kto]",
    **dict.fromkeys(("cat", "less", "more", "bat", "nl", "tac", "base64", "source", ".", "diff", "uniq", "xxd", "strings"), "-$"),
}


# What PowerShell and cmd.exe call the programs that are judged below. `rm`, `cp`, `mv`, `cat` and `tee` are names of PowerShell too.
_CALLED = {
    **dict.fromkeys(("remove-item", "ri", "del", "erase", "rd"), "rm"),
    **dict.fromkeys(("set-content", "sc", "add-content", "ac", "clear-content", "clc", "clear-item", "cli", "set-item", "si", "out-file", "tee-object", "new-item", "ni",
                     "export-csv", "epcsv", "export-clixml", "start-transcript"), "tee"),
    **dict.fromkeys(("invoke-webrequest", "iwr", "invoke-restmethod", "irm"), "fetch"),
    **dict.fromkeys(("copy-item", "copy", "cpi", "xcopy", "robocopy"), "cp"), **dict.fromkeys(("move-item", "move", "mi"), "mv"), **dict.fromkeys(("rename-item", "ren", "rni"), "rename"),
    **dict.fromkeys(("set-location", "sl", "chdir", "cd", "push-location", "pushd"), "cd"), **dict.fromkeys(("get-content", "gc", "type", "import-csv", "ipcsv"), "cat"),
    **dict.fromkeys(("select-string", "sls"), "search"), **dict.fromkeys(("invoke-expression", "iex"), "eval"), **dict.fromkeys(("start-process", "saps", "start"), "start"),
    **dict.fromkeys(("get-childitem", "gci", "ls", "dir", "get-item", "gi", "resolve-path"), "list"), **dict.fromkeys(("where-object", "where", "?"), "where"),
}
_ALONE = ("recurse", "force", "confirm", "whatif", "verbose", "debug", "append", "noclobber", "nonewline", "passthru", "asbytestream", "raw", "wait", "container", "file",
          "directory", "hidden", "simplematch", "casesensitive", "usebasicparsing", "notypeinformation", "nonewwindow")
_PLACES = ("path", "literalpath", "lp", "pspath", "filepath", "outfile")
_OF_FILES = re.compile(r"\[(?:System\.)?IO\.(?:File|Directory)\]::(\w+)", re.IGNORECASE)


class _Shell:
    """Follows a shell text as far as it can be told: the folder it is in, and variables that it sets.

    `windows`: the text is read as PowerShell does it, with the backslash as a sign of a path.
    """

    def __init__(self, cwd: str, windows: bool = False) -> None:
        self.cwd, self.known, self.windows = cwd, {}, windows  # type: str, dict[str, list[str]], bool

    def _values(self, found: re.Match[str]) -> list[str]:
        name = found[1] or found[2]
        if not name and "date" in found[4].lower():
            return [time.strftime("%Y-%m-%d")]  # the file of today
        if not name:
            top = _repository(self.cwd) if "git" in found[4] else None
            return [self.cwd if "git" not in found[4] else str(top.parent) if top and top.name == ".git" else ""]
        if self.windows and name not in self.known:  # PowerShell knows no upper and lower case in a name
            small = name.lower()
            if small in self.known or small == "_":
                return self.known.get(small, [])
            if small in ("home", "pwd"):
                return [str(Path.home()) if small == "home" else self.cwd]
        if name in self.known:
            return self.known[name]
        if name in os.environ:
            return [os.environ[name]]
        if found[3] is not None:
            return [found[3]]
        raise _Unclear

    def spelled(self, word: str) -> list[str]:
        """What a word stands for; nothing when that cannot be told."""
        if self.windows:
            word = re.sub(r"\$\{?env:(\w+)\}?", r"${\1}", word, flags=re.IGNORECASE)
            word = re.sub(r"\$(_|\w+(?=\.))(?:\.(?:FullName|PSPath|Path|Name)\b)?", r"${\1}", word.replace("$PSItem", "$_"), flags=re.IGNORECASE)
        try:
            parts, at = [], 0  # type: list[list[str]], int
            for found in _VARIABLE.finditer(word):
                parts += [[word[at : found.start()]], self._values(found)]
                at = found.end()
            parts.append([word[at:]])
        except _Unclear:
            return []
        all_of = ["".join(chosen) for chosen in islice(product(*parts), 50)]
        told = [one.replace(_LITERAL, "$") for one in all_of if not (re.search(r"\$[\w({]", one) if self.windows else "$" in one)]
        return list(map(_local, told)) if self.windows or _WINDOWS else told

    def files(self, words: list[str]) -> list[str]:
        found = []
        for word in words:
            for one in self.spelled(word):
                folder = os.path.dirname(one)
                if len(one) > 4096:
                    continue
                name = os.path.basename(one)
                if re.search(r"[*?\[]", folder):
                    found += self._starred(os.path.expanduser(one))
                else:
                    found += [f"{folder or '.'}/{name}" for name in re.findall(r"[^{},]+", name)] if "," in name[name.find("{") + 1 : max(name.rfind("}"), 0)] and "{" in name else [one]
        return [one for one in dict.fromkeys(found) if not _too_long(one)]

    def _starred(self, path: str) -> list[str]:
        """The files that a path with a star in a folder names. A star can lead over the whole disk, so only so many names are looked at."""
        path = _local(path) if self.windows else path
        drive, rest = os.path.splitdrive(path)
        parts, left = [part for part in rest.split("/") if part], 10 * _MOST_NAMES
        if len(parts) > 100:
            return []
        places = [f"{drive}/" if rest.startswith("/") else os.path.join(self.cwd, drive)]
        for part in parts:
            if not re.search(r"[*?\[]", part):
                places = [os.path.join(place, part) for place in places]
                continue
            fits, found = re.compile(fnmatch.translate(part), re.IGNORECASE if self.windows else 0).match, []
            for place in places:
                try:
                    with os.scandir(place) as entries:
                        names = [entry.name for entry in islice(entries, left)]
                except (OSError, ValueError):
                    continue
                left -= len(names)
                found += [os.path.join(place, name) for name in names if fits(name) and (self.windows or part[0] == "." or name[0] != ".")]
            places = found[:1000]
        return [place for place in places if os.path.lexists(place)][:50]

    def _opened(self, paths: list[str]) -> list[str]:
        """The paths, and for a star in the last part of one those of the names it takes along that are guarded."""
        found = list(paths)
        for path in paths:
            folder, last = os.path.split(path)
            if not re.search(r"[*?\[]", last):
                continue
            fits = re.compile(fnmatch.translate(last), re.IGNORECASE if self.windows else 0).match
            try:
                with os.scandir(_both_ways(folder or ".", self.cwd)[0]) as entries:
                    names = [entry.name for entry in islice(entries, _MOST_NAMES)]
            except OSError:
                continue
            found += [one for name in names if fits(name) and (self.windows or last[0] == "." or name[0] != ".")  # a star of sh leaves out `.state`
                      for one in [os.path.join(folder, name)] if _by_hand(one, self.cwd, whole=True) or _is_push_hook(one, self.cwd)]
        return found

    def judge(self, text: str, depth: int = 0) -> str | None:
        try:
            before = None
            for command in (_commands_of_windows if self.windows else _commands)(text, depth):
                if command.piped and before is not None and not command.given:
                    command.given = _printed(before)
                if why := self._judge(command, text, depth):
                    return why
                before = command
            return None
        except _Unclear:
            return None

    def _judge(self, command: _Command, text: str, depth: int) -> str | None:
        words = self._as_sh(command) if self.windows else command.words
        if why := self._started(words, text, depth):
            return why
        words = self._program(words)
        name = _name(words[0]) if words else ""
        rest = words[1:]
        plain = [word for word in rest if not word.startswith("-")]
        changed, gone = list(command.writes), []  # type: list[str], list[str]
        if name == "for" and len(words) > 3 and words[2] == "in":
            self.known[words[1]] = [f for w in words[3:] for f in ([w] if re.search(r"[*?\[]", w) else self.spelled(w))][:50]
        elif name in ("cd", "pushd"):
            self.cwd = os.path.abspath(os.path.join(self.cwd, os.path.expanduser(next(iter(self.spelled(plain[0])), ".")))) if plain else str(Path.home())
        elif name in _GONE:
            gone += plain
        elif name in _CHANGED:
            changed += plain
        elif name in _COPIED:
            changed += self._copied(rest, plain)
            gone += plain[:-1] if name == "mv" and "-t" not in rest else plain if name == "mv" else []
        elif name == "dd":
            changed += [word[3:] for word in rest if word.startswith("of=")]
        elif name in ("sed", "perl", "gsed", "ruby") and any(re.match(r"-[a-zA-Z]*i|--in-place", word) for word in rest):
            changed += plain
        elif name == "find" and ("-delete" in rest or any(_name(after) in _GONE for word, after in zip(rest, rest[1:]) if word in ("-exec", "-execdir"))):
            if why := self._found(rest) or self._executed(rest, text, depth):
                return why
        elif name == "find" and (why := self._executed(rest, text, depth)):
            return why
        elif name == "sqlite3" and any(re.search(r"(?:^|;)\s*(?:insert|update|delete|drop|create|alter|replace|vacuum)\b", word, re.IGNORECASE) for word in [*plain[1:], command.given]):
            changed += plain[:1]
        elif name == "apply_patch":
            return _patched("\n".join([command.given, *rest]), self.cwd)
        elif name in _RUNS_OTHERS or name.lower() in ("powershell", "pwsh", "cmd"):
            if why := self._runs_inside(name, rest, command.given, text, depth):
                return why
        elif name == "git":
            if why := self._git(rest) or self._git_shows(rest):
                return why
            changed += self._git_changes(rest)
        elif said := self._ours(words):
            if why := _answers(*said):
                return why
        changed += _written_into(name, rest)
        changed += plain[1:2] if name == "uniq" else []
        gone = self._opened(self.files(gone))
        for path in gone:
            if not name == "mv" or not _is_ours(_both_ways(path, self.cwd)[0]):  # a KB that is moved is whole
                if why := _by_hand(path, self.cwd, whole=True):
                    return why
        for path in [*self._opened(self.files(changed)), *gone]:
            if why := _by_hand(path, self.cwd):
                return why
            if _is_push_hook(path, self.cwd):
                return _PUSH
            place = _both_ways(path, self.cwd)[-1]
            if place.name == "kb.toml" and _is_ours(place.parent) and not _is_public(before := _text(place)):
                try:
                    if _SAYS_PUBLIC.search(text) or _is_public(_substituted(name, rest, text, before)):
                        return _PUBLIC
                except bounds.TooMuch:
                    return _TOO_MUCH
        opened = [*command.reads, *(self._read(name, rest) if name in _READERS else plain[:-1] if name in ("cp", "mv") else self._handed_on(name, rest))]
        return next((why for path in self.files(opened) if (why := _keys(path, self.cwd))), None)

    def _as_sh(self, command: _Command) -> list[str]:
        """The words of a command of PowerShell or cmd.exe as sh would have them: `Remove-Item -Path x -Force` is `rm x`."""
        words = command.words
        if command.begins:
            self.known.pop("_", None)
        if len(words) > 2 and words[0].lower() == "foreach":
            words = words[1:]
        if words and (found := re.fullmatch(r"\$(?:env:)?(\w+)(?:\+?=(.*))?", words[0], re.DOTALL | re.IGNORECASE)):
            if found[2] is not None:
                words = ["$", "=", *([found[2]] if found[2] else []), *words[1:]]
            if words[1:2] == ["="]:
                if len(words) == 3:
                    self.known[found[1].lower()] = [one for part in words[2].split(_LIST) for one in self.spelled(part)]
                elif len(words) == 5 and words[2].lower() == "get-date" and words[4] in ("yyyy-MM-dd", "%F", "%Y-%m-%d"):
                    self.known[found[1].lower()] = [time.strftime("%Y-%m-%d")]
                elif len(words) > 3 and _name(words[2]).lower() == "join-path":
                    self.known[found[1].lower()] = self.spelled("/".join(word for word in words[3:] if not word.startswith("-")))
                words = words[2:] if len(words) > 3 else []
            elif words[1:2] == ["in"]:  # foreach ($f in ...)
                self.known[found[1].lower()] = self._listed(words[2:])
                return []
        if command.begins and len(words) == 1:
            self.known["_"] = [one for part in words[0].split(_LIST) for one in self.spelled(part)]
        if not words:
            return []
        if inside := _OF_FILES.fullmatch(words[0]):
            given = _LIST.join(words[1:]).split(_LIST)
            verb = inside[1].lower()
            return (["cat", given[0]] if verb.startswith(("read", "open")) else ["rm", given[0]] if verb == "delete" else ["cp", *given[:2]] if verb.startswith("copy")
                    else ["mv", *given[:2]] if verb.startswith(("move", "replace")) else ["tee", given[0]] if verb.startswith(("write", "append", "create")) else [])
        name = _name(words[0]).lower()
        called = _CALLED.get(name, "")
        named, plain = _parameters(words[1:])
        if not called and name in ("cp", "mv") and any(any(known.startswith(key) for known in (*_PLACES, "destination")) for key in named if len(key) > 2):
            called = name

        def of(*names: str) -> list[str]:
            return [value for key, values in named.items() if any(one.startswith(key) for one in names) for value in values]

        places = of(*_PLACES)
        flat = [part for word in words[1:] for part in word.split(_LIST)]
        if called == "list":
            self.known["_"] = self._listed(words)
        elif called == "where":
            self.known["_"] = [f"{one}/?" for one in self.known.get("_", [])]
        elif called == "rm" or name in ("rm", "rmdir"):
            gone = [word for word in flat if not word.startswith("-")]
            return ["rm", *(gone or (["$_"] if not command.begins else []))]
        elif called == "tee":
            first = places or [part for word in plain[:1] for part in word.split(_LIST)] or ([""] if of("name") else [])
            return ["tee", *(f"{place or '.'}/{end}" if end else place for place in first for end in (of("name") or [""]))]
        elif called == "fetch":
            command.reads += of("infile")
            return ["tee", *of("outfile")]
        elif called in ("cp", "mv", "rename"):
            plain = [word for word in plain if not re.fullmatch(r"/[A-Za-z]+(?::\S*)?", word)] if name in ("copy", "move", "xcopy", "robocopy") else plain
            to = of("destination", "newname") or (plain[0 if places else 1 :][:1])
            sources = places or [part for word in plain[:1] for part in word.split(_LIST)] or ["$_"]
            if called == "rename":
                return ["mv", *sources, *(re.sub(r"[^\\/]*$", "", sources[0]) + one for one in to)]
            if name == "robocopy" and {"/mir", "/purge"} & {word.lower() for word in words}:
                return ["rm", *to]
            return [called, *sources, *(to or ["."])]
        elif called == "cd":
            return ["cd", *(places or [word for word in plain if word.lower() != "/d"])[:1]]
        elif called == "cat":
            return ["cat", *places, *(part for word in plain for part in word.split(_LIST))]
        elif called == "search":
            return ["cat", *places, *(part for word in plain[0 if of("pattern") else 1 :] for part in word.split(_LIST))]
        elif called == "eval":
            return ["eval", *of("command"), *plain]
        elif called == "start":
            started = [*of("filepath"), *plain, *of("argumentlist")]
            return self._as_sh(_made([*started[:1], *(one for word in started[1:] for part in word.split(_LIST) for one in part.split())])) if started else []
        elif name in _READERS or name in _CHANGED or name in _COPIED:
            return [words[0], *flat]
        return [word.replace(_LIST, ",") for word in words]

    def _listed(self, words: list[str]) -> list[str]:
        """The files that `Get-ChildItem` hands on, as far as its words tell it."""
        if _CALLED.get(_name(words[0]).lower() if words else "") != "list":
            return [one for word in words for part in word.split(_LIST) for one in self.spelled(part)]
        named, plain = _parameters(words[1:])
        where = [value for key, values in named.items() if any(one.startswith(key) for one in _PLACES) for value in values] or plain[:1] or ["."]
        only = [value for key, values in named.items() if len(key) > 2 and ("filter".startswith(key) or "include".startswith(key)) for value in values] or plain[1:2]
        return [f"{one}/{end}" if end else one for word in where for part in word.split(_LIST) for one in self.spelled(part) for end in (only or [""])]

    def _shell_of_windows(self, rest: list[str], given: str, depth: int) -> str | None:
        """`powershell -Command ...` and `cmd /c ...`, from any shell."""
        while rest and (rest[0].startswith("-") or re.fullmatch(r"//?[A-Za-z](?::\w+)?", rest[0])):
            option = rest[0].lower().lstrip("-")
            if is_encoded(rest[0]):
                told = _decoded(rest[1]) if len(rest) > 1 else ""
                return _Shell(self.cwd, True).judge(told, depth + 1) if told else None
            takes = rest[0].startswith("-") and any(one.startswith(option) for one in ("executionpolicy", "ep", "version", "windowstyle", "inputformat", "outputformat", "workingdirectory", "configurationname"))
            rest = rest[2 if takes and not "command".startswith(option) else 1 :]
        text = " ".join(rest) if rest and rest != ["-"] else given
        return _Shell(self.cwd, True).judge(text.replace(_LITERAL, "$"), depth + 1) if text else None

    def _started(self, words: list[str], text: str, depth: int) -> str | None:
        """`env -C FOLDER program ...` and `env -S 'program ...'`."""
        if words[:1] != ["env"] or depth > _DEEPEST:
            return None
        for flag, told in zip(words[1:], words[2:]):
            if not flag.startswith("-"):
                return None
            behind = words[words.index(told, 2) + 1 :]
            if flag in ("-C", "--chdir"):
                there = _Shell(os.path.join(self.cwd, next(iter(self.spelled(told)), ".")), self.windows)
                there.known = dict(self.known)
                return there._judge(_made(behind), text, depth + 1)
            if flag in ("-S", "--split-string"):
                return self.judge(" ".join([told, *behind]).replace(_LITERAL, "$"), depth + 1)
        return None

    def _runs_inside(self, name: str, rest: list[str], given: str, text: str, depth: int) -> str | None:
        """What a program that runs others is given to run."""
        if name in _SHELLS:
            return self._shell(rest, given, depth)
        if name.lower() in ("powershell", "pwsh", "cmd"):
            return self._shell_of_windows(rest, given, depth)
        if name == "script":
            return self._in_a_terminal(rest, text, depth)
        if name in ("flock", "xargs"):
            behind = _behind_options(rest, ("-w", "-E", "-n", "-I", "-L", "-P", "-s", "-d", "-a"))
            started = _made(behind[1:] if name == "flock" else [*behind, *given.split()])
            return self._judge(started, text, depth + 1) if started.words and depth <= _DEEPEST else None
        if name in ("expect", "su"):
            told = next((after for word, after in zip(rest, rest[1:]) if word in ("-c", "--command")), given if name == "expect" else "")
            return _Shell(self.cwd).judge(told.replace(_LITERAL, "$"), depth + 1)
        behind = _behind_options(rest, ("-n", "--interval")) if name != "eval" else rest
        return self.judge(" ".join(behind[:1] if name == "trap" else behind).replace(_LITERAL, "$"), depth + 1)

    def _handed_on(self, name: str, rest: list[str]) -> list[str]:
        """The files whose text a program prints or sends elsewhere, and that is no plain reader."""
        plain = [word for word in rest if not word.startswith("-")]
        if name == "dd":
            return [word[3:] for word in rest if word.startswith("if=")]
        if name in ("perl", "ruby"):
            return plain
        if name.startswith("python"):
            return rest[2:3] if rest[:2] == ["-m", "json.tool"] else []
        if name == "gh" and plain[:1] not in (["api"], ["gist"], ["release"], ["issue"], ["pr"]) or name not in ("gh", "wget", *_NOT_SENT_BY):
            return []
        skipped, before, found = _NOT_SENT_BY.get(name, frozenset()), "", []
        for word in rest:
            if before not in skipped and not word.startswith(_NOT_SENT_IN_ONE):
                found += [word, word.replace("<", "@").replace("=", "@").rpartition("@")[2].partition(";")[0]]  # `f=@FILE;type=x`
            before = word
        return [word for word in found if word and not word.startswith("-")]

    def _git_shows(self, rest: list[str]) -> str | None:
        """A file of keys that git prints, from a commit or as it is."""
        _, (verb, *given) = _of_git(rest)
        if not REFUSE_KEY_FILES or verb not in ("show", "diff", "log", "blame", "cat-file") or _NAMES_ONLY & set(given):
            return None
        if verb == "log" and not {"-p", "-u", "--patch"} & set(given):
            return None
        for word in given:
            _, colon, path = word.rpartition(":")
            if colon and path[:1] not in ("!", "(", "^") and _holds_keys(path.rsplit("/", 1)[-1]):
                return _KEYS.format(path)
            if not colon and (why := next((why for one in self.files([word]) if (why := _keys(one, self.cwd))), None)):
                return why
        return None

    def _git_changes(self, rest: list[str]) -> list[str]:
        """The files that `git rm` and `git mv` take away, and the one that git writes its answer into."""
        folder, (verb, *given) = _of_git(rest)
        found = [word.partition("=")[2] for word in given if word.startswith("--output=")]
        if verb in ("rm", "mv") and "--cached" not in given:
            found += [word for word in given if not word.startswith("-")]
        return [os.path.join(folder, word) for word in found]

    def _program(self, words: list[str]) -> list[str]:
        """The words from the program on: without what is set for it and what only starts it."""
        words = list(words)
        while words:
            if found := re.match(r"(\w+)=(.*)", words[0], re.DOTALL):
                if len(words) == 1:
                    self.known[found[1]] = self.spelled(found[2])
                words = words[1:]
            elif words[0] in ("export", "local", "declare", "readonly") and len(words) > 1:
                words = words[1:]
            elif words[0] in _KEYWORDS:
                values = _WITH_VALUE.get(words[0])
                limit = words[0] == "timeout"
                words = words[1:]
                while values is not None and words and words[0].startswith("-"):
                    words = words[2 if words[0] in values else 1 :]
                words = words[1:] if limit else words
            else:
                break
        return words

    def _copied(self, rest: list[str], plain: list[str]) -> list[str]:
        """Where a copy goes: the last word, or the name of each file in that folder."""
        slash = r"[/\\]" if self.windows else "/"
        target = next((after for word, after in zip(rest, rest[1:]) if word == "-t"), "") or next(
            (word.partition("=")[2] for word in rest if word.startswith("--target-directory=")), "")
        sources = [word for word in plain if word != target] if target else plain[:-1]
        if not target:
            target = plain[-1] if len(plain) > 1 else ""
        return [target, *(f"{target}/{re.split(slash, source.rstrip('/'))[-1]}" for source in sources)] if target else []

    def _found(self, rest: list[str]) -> str | None:
        """`find ... -delete`: only when the search begins in a knowledge base and is not turned to other files."""
        begin = [word for word in rest[: next((i for i, word in enumerate(rest) if word.startswith("-")), len(rest))]]
        for path in self.files(begin or ["."]):
            if why := _by_hand(path, self.cwd):
                return why
        return None

    def _executed(self, rest: list[str], text: str, depth: int) -> str | None:
        """The commands that `find ... -exec` runs."""
        if depth > _DEEPEST:
            raise _Unclear
        for at, word in enumerate(rest):
            if word in ("-exec", "-execdir", "-ok", "-okdir"):
                command = _Command()
                command.words = list(takewhile(lambda part: part not in (";", "+"), rest[at + 1 :]))
                if command.words and (why := self._judge(command, text, depth + 1)):
                    return why
        return None

    def _shell(self, rest: list[str], given: str, depth: int) -> str | None:
        at = next((i for i, word in enumerate(rest) if re.fullmatch(r"-\w*c\w*", word)), None)
        if at is not None:  # other options may stand between `-c` and its text, and `-o` takes a name
            texts = [word for before, word in zip(rest[at:], rest[at + 1 :]) if word[:1] not in ("-", "+") and not re.fullmatch(r"[-+]\w*[oO]", before)]
            return _Shell(self.cwd, self.windows).judge(texts[0].replace(_LITERAL, "$"), depth + 1) if texts else None
        if given and (why := _Shell(self.cwd, self.windows).judge(given, depth + 1)):
            return why
        files = rest[next((i for i, word in enumerate(rest) if not word.startswith("-")), len(rest)) :]
        if files:  # `sh <folder>/scripts/anc ...`
            said = self._ours(files)
            return _answers(*said) if said else None
        return None

    def _in_a_terminal(self, rest: list[str], text: str, depth: int) -> str | None:
        """`script -q /dev/null anc ...` (macOS) and `script -qc 'anc ...'` (Linux) stand in for the person's terminal."""
        for flag, told in zip(rest, rest[1:]):
            if re.fullmatch(r"-\w*c|--command", flag):
                return _Shell(self.cwd).judge(told.replace(_LITERAL, "$"), depth + 1)
        while rest and rest[0].startswith("-"):
            rest = rest[2 if rest[0] in ("-t", "-F") else 1 :]
        started = _Command()
        started.words = rest[1:]  # the first word is the file with the record
        return self._judge(started, text, depth) if started.words else None

    def _git(self, rest: list[str]) -> str | None:
        """`git push` without its hook, and another folder for hooks: only where the check of this program is in place."""
        folder, no_hooks = self.cwd, False
        while rest and rest[0].startswith("-"):
            two = rest[0] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env")
            if rest[0] == "-C" and len(rest) > 1:
                folder = os.path.join(folder, next(iter(self.spelled(rest[1])), "."))
            no_hooks |= "core.hookspath" in " ".join(rest[: 2 if two else 1]).lower()
            rest = rest[2 if two else 1 :]
        if rest[:1] == ["config"]:
            key = next((i for i, word in enumerate(rest) if word.lower() == "core.hookspath"), len(rest))
            leaves = any(not word.startswith("-") for word in rest[key + 1 :]) and not {"--get", "get", "--unset", "unset"} & set(rest[:key])
        else:
            leaves = rest[:1] == ["push"] and (no_hooks or any(word.startswith("--no-veri") for word in rest))
        return _PUSH if leaves and _push_is_checked(os.path.abspath(folder)) else None

    def _read(self, name: str, rest: list[str]) -> list[str]:
        """The files that a reader opens; its pattern or script is no file."""
        plain, before = [], ""
        if name == "zip" and "-x" in rest:
            rest = rest[: rest.index("-x")]  # what it leaves out
        script = any(re.match(r"-[a-zA-Z]*[ef]$|--(?:regexp|file|expression)", word) for word in rest)
        valued = _VALUES.get(name, "-[ABCefgmt]")
        for word in rest:
            if not word.startswith("-") and not re.fullmatch(valued + r"|--(?:glob|include|exclude|type|regexp|expression|max-count|context|lines|bytes)", before):
                plain.append(word)
            before = word
        return plain[0 if script else _READERS[name] :]

    def _ours(self, words: list[str]) -> tuple[str, list[str]] | None:
        """(name of our command, what is given to it) when these words start one: found by its file, not by its name."""
        name, rest = _name(words[0]) if words else "", words[1:]
        if name == "uv" and rest[:1] == ["run"] or name == "uvx":
            rest = rest[1:]
            while rest and rest[0].startswith("-") and rest[0] not in ("-m", "--module"):
                rest = rest[2 if rest[0] in _UV_VALUES else 1 :]
            return self._ours(["python", *rest]) if rest and (rest[0] in ("-m", "--module") or rest[0].endswith(".py")) else self._ours(rest)
        if re.fullmatch(r"python[\d.]*|py|pypy3?", name):
            while rest and rest[0].startswith("-") and rest[0] not in ("-m", "--module", "-c"):
                rest = rest[2 if rest[0] in ("-X", "-W") else 1 :]
            if rest[:1] == ["-c"]:
                return None
            if rest[:1] and rest[0] in ("-m", "--module"):
                found = re.fullmatch(r"scripts\.(\w+)", rest[1]) if len(rest) > 1 else None
                return self._named(Path(self.cwd) / "scripts" / f"{found[1]}.py", rest[2:]) if found else None
            words = rest
        if not words:
            return None
        for path in self.spelled(words[0]):
            if name == "anc" and "/" not in path:
                return self._shim(words[1:])
            return self._named(_both_ways(path, self.cwd)[-1], words[1:])
        return None

    @staticmethod
    def _named(script: Path, given: list[str]) -> tuple[str, list[str]] | None:
        if script.parent.name != "scripts" or not (script.parent.parent / "kagkit" / "__init__.py").is_file():
            return None
        if script.stem == "anc":  # anc.py, and the files beside it that start it
            return (given[0], given[1:]) if given else None
        return script.stem, given

    @staticmethod
    def _shim(given: list[str]) -> tuple[str, list[str]] | None:
        """The command `anc` of a terminal, when it is the one that `anc setup` wrote."""
        for folder in os.environ.get("PATH", "").split(os.pathsep):
            for name in ("anc", "anc.cmd"):
                if (file := Path(folder) / name).is_file():
                    return (given[0], given[1:]) if given and _SHIM in _text(file)[:300] else None
        return None


def is_encoded(option: str) -> bool:
    """`-EncodedCommand`, which PowerShell also takes shortened."""
    said = option.lower()
    return said[:1] == "-" and len(said) > 1 and ("-encodedcommand".startswith(said) or said == "-ec")


def _decoded(word: str) -> str:
    try:
        return base64.b64decode(word).decode("utf-16-le")
    except ValueError:
        return ""


def _printed(command: _Command) -> str:
    """What a command hands to the next one through a pipe, as far as its words tell it."""
    name, plain = _name(command.words[0]) if command.words else "", [word for word in command.words[1:] if not word.startswith("-")]
    if name == "cat" and not plain:
        return command.given
    if name in ("echo", "printf"):
        said = list(dropwhile(lambda word: word in ("-n", "-e", "-E", "-ne", "-en", "--"), command.words[1:]))
        return _unescaped(" ".join(said)).replace(_LITERAL, "$")
    if name == "find":
        plain = list(takewhile(lambda word: not word.startswith("-"), command.words[1:]))
    return "\n".join(plain) if name in ("ls", "find") else ""


def _behind_options(words: list[str], valued: Sequence[str]) -> list[str]:
    while words and words[0].startswith("-"):
        words = words[2 if words[0] in valued else 1 :]
    return words


def _written_into(name: str, rest: list[str]) -> list[str]:
    """The file that an option of this program names as its output; `-sSLo x`, `-ox` and `--output=x` are `-o x`."""
    found = []
    for option in _WRITES_INTO.get(name, ()):
        for word, after in zip(rest, [*rest[1:], ""]):
            if word == option or len(option) == 2 and word[:1] == "-" != word[1:2] and word.endswith(option[1]):
                found.append(after)
            elif word.startswith(option if len(option) == 2 else f"{option}="):
                found.append(word[2:] if len(option) == 2 else word.partition("=")[2])
    return found


def _of_git(rest: list[str]) -> tuple[str, list[str]]:
    """The folder that `git -C` names, and the words from the subcommand on."""
    folder = ""
    while rest and rest[0].startswith("-"):
        two = rest[0] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env")
        folder = os.path.join(folder, *rest[1:2]) if rest[0] == "-C" else folder
        rest = rest[2 if two else 1 :]
    return folder, rest or [""]


def _made(words: list[str]) -> _Command:
    command = _Command()
    command.words = words
    return command


def _parameters(words: list[str]) -> tuple[dict[str, list[str]], list[str]]:
    """({parameter: its values}, the other words) of a command of PowerShell; `-Path:x` and `-Path x` are one."""
    named: dict[str, list[str]] = {}
    plain, key = [], ""
    for word in words:
        if found := re.fullmatch(r"-([A-Za-z]+)(?::(.*))?", word, re.DOTALL):
            key = found[1].lower()
            if found[2] or any(one.startswith(key) for one in _ALONE):
                named[key], key = (found[2] or "").split(_LIST) if found[2] else [], ""
        elif key:
            named[key], key = word.split(_LIST), ""
        else:
            plain.append(word)
    return named, plain


def _name(word: str) -> str:
    return re.sub(r"\.(?:exe|cmd)$", "", word.replace("\\", "/").rsplit("/", 1)[-1])


def _option(given: list[str], option: str, shortest: int) -> list[str]:
    """The values that stand after an option, "" for one without; argparse also takes it shortened and with `=`."""
    found = []
    for word, after in zip(given, [*given[1:], ""]):
        said, equals, value = word.partition("=")
        if len(said) >= shortest and option.startswith(said):
            found.append(value if equals else after)
    return found


def _varies(word: str) -> bool:
    """Whether a variable stands in the word, or what another command prints."""
    return "`" in word or any(not after or after[0].isalnum() or after[0] in "_{(@*" for after in word.split("$")[1:])


def _answers(command: str, given: list[str]) -> str | None:
    """Whether one of our commands is told what only a person says."""
    if {"-h", "--help"} & set(given):
        return None
    if command == "trust":
        return _TRUST
    if command == "review" and given[:1] == ["add"] and _option(given, "--by-person", 4):
        return _PERSON
    if command == "import_items" and _option(given, "--with-reviews", 3):
        return _FILE_REVIEWS
    if command == "peers" and given[:1] == ["add"] and _option(given, "--trust", 3):
        return _TRUST
    if command in ("peers", "init", "split") and set(_option(given, "--visibility", 3)) - {"private"}:
        return _PUBLIC
    if command in ("peers", "init", "split") and any(map(_varies, given)):
        return _WRITE_IT_OUT
    if command in ("log", "self") and any(map(_varies, given[:2 if given[:1] == ["auto"] else 1])):
        return _WRITE_IT_OUT
    if command == "log" and (given[:1] in (["init"], ["confirm"]) or given[:2] == ["auto", "on"]):
        return _LOG_PERSON
    if command == "self" and given[:2] == ["auto", "on"]:
        return _SELF_PERSON
    if command == "push_check" and ("--off" in given or _option(given, "--not-public", 5)):
        return _PUSH
    return None


# --- What a tool writes ----------------------------------------------------------------------

_SAYS_PUBLIC = re.compile(r"""\bvisibility\\?["']?\s*=\s*\\?["']*public\b""")
_PATCHED = re.compile(r"^\*\*\* (?:(Update|Add|Delete) File|(Move) to):[ \t]*(.+?)[ \t]*$", re.MULTILINE)


def _declares(text: str) -> bool:
    return any(_SAYS_PUBLIC.search(line.partition("#")[0]) for line in text.splitlines())


def _is_public(text: str) -> bool:
    """Whether a kb.toml with this text declares its knowledge base public."""
    try:
        import tomllib  # from Python 3.11 on

        table = tomllib.loads(text).get("kb")
    except (ImportError, ValueError, RecursionError):
        return _declares(text)
    return isinstance(table, dict) and table.get("visibility") == "public"


_SED = re.compile(r"(?:^|(?<=[;{}/$,\d\s]))s([^\w\s\\;])((?:\\.|(?!\1)[^\\\n])*)\1((?:\\.|(?!\1)[^\\\n])*)\1(\w*)")
_REPLACE = re.compile(r"""(-[ic]?replace|\.Replace)\s*\(?\s*(['"])(.*?)\2\s*,\s*(['"])(.*?)\4""", re.IGNORECASE)


_MOST_READ = 10_000  # signs of a command that changes a kb.toml


def _substituted(name: str, words: list[str], text: str, before: str) -> str:
    """The file after every `s/old/new/` of sed or perl and every `-replace 'old', 'new'` of PowerShell, whatever lines they are for."""
    if sum(map(len, words)) > _MOST_READ or len(text) > _MOST_READ and re.search(r"replace", text, re.IGNORECASE):
        raise bounds.TooMuch
    basic = name in ("sed", "gsed") and not any(re.match(r"-[a-zA-Z]*[Er]|--regexp-extended", word) for word in words)
    steps = [(old, new, "i" in flags.lower()) for word in words for _, old, new, flags in _SED.findall(word.replace(_LITERAL, "$"))] if name in ("sed", "gsed", "perl") else []
    if basic:  # there `(` is a letter and `\\(` begins a group
        steps = [(re.sub(r"\\?[(){}|+?]", lambda sign: sign[0][1:] or "\\" + sign[0], old), new, small) for old, new, small in steps]
    steps += [(re.escape(old) if how[0] == "." else old, new, how[0] != ".") for how, _, old, _, new in _REPLACE.findall(text)]
    after, whole = bounds.followed(before, steps)
    if not whole and any("public" in new for _, new, _ in steps):
        return '[kb]\nvisibility = "public"'
    return after


def _edited(given: dict[str, Any], before: str) -> str | None:
    """The file as Write, Edit and the tools like them leave it; None when that cannot be told."""
    for key in ("content", "CodeContent"):
        if isinstance(given.get(key), str):
            return given[key]
    edits = given.get("edits") or given.get("ReplacementChunks") or [given]
    if isinstance(edits, list) and len(edits) > bounds.STEPS:
        raise bounds.TooMuch
    for edit in edits if isinstance(edits, list) else [None]:
        said = edit if isinstance(edit, dict) else {}
        old, new = said.get("old_string", said.get("TargetContent")), said.get("new_string", said.get("ReplacementContent"))
        if not (isinstance(old, str) and isinstance(new, str) and old and old in before):
            return None
        before = bounds.swapped(before, old, new)  # when it stands there more than once, the tool changes all or none
    return before


def _written(path: str, cwd: str, added: str, given: dict[str, Any] | None = None) -> str | None:
    """`added`: the text that comes into the file; `given`: what the tool was told, when the whole file can be told from it."""
    if why := _by_hand(path, cwd):
        return why
    if _is_push_hook(path, cwd):
        return _PUSH
    place = _both_ways(path, cwd)[-1]
    if place.name == "kb.toml" and not _is_public(before := _text(place)):
        try:
            ways = [_edited(given, before), *bounds.readings(given, before)] if given else [None]
        except bounds.TooMuch:
            return _TOO_MUCH
        if any(_declares(added) if after is None else _is_public(after) for after in ways):  # one bad way is enough
            return _PUBLIC
    return None


def _patched(patch: str, cwd: str) -> str | None:
    files = list(_PATCHED.finditer(patch))
    for found, after in zip(files, [*files[1:], None]):
        body = patch[found.end() : after.start() if after else len(patch)]
        added = "\n".join(line[1:] for line in body.splitlines() if line.startswith("+"))
        if why := _written(found[3], cwd, added):
            return why
    return None


def _new_text(value: Any) -> str:
    """All that a tool brings in, without what it replaces."""
    if isinstance(value, dict):
        return "\n".join(_new_text(part) for key, part in value.items() if not str(key).lower().startswith(("old", "target")))
    if isinstance(value, list):
        return "\n".join(map(_new_text, value))
    return value if isinstance(value, str) else ""


def _paths(given: dict[str, Any]) -> list[str]:
    found = [given[key] for key in _PATH_KEYS if given.get(key)]
    return [str(path) for one in found for path in (one if isinstance(one, list) else [one]) if not _too_long(str(path))]


def judge(tool: str, given: dict[str, Any], cwd: str) -> str | None:
    """Why this call is refused; None lets it go on."""
    cwd = _local(cwd) if _WINDOWS else cwd
    if tool in _SHELL_TOOLS:
        named = [str(given[key]) for key in ("cwd", "Cwd", "workdir", "dir_path") if given.get(key)]
        folders = dict.fromkeys(os.path.join(cwd, _local(where) if _WINDOWS else where) for where in named or [""])
        # Which shell runs the text is not told on Windows, only that `PowerShell` is no sh. What one of them would do counts.
        readings = (True,) if tool == "PowerShell" else (False, True) if _WINDOWS else (False,)
        ways = product(bounds.commands(given), folders, readings)
        return next((why for text, folder, windows in ways if (why := _Shell(folder, windows).judge(text))), None)
    if tool == "apply_patch":
        return _patched(_new_text(given), cwd)
    if tool in _WRITE_TOOLS:
        return next((why for path in _paths(given) if (why := _written(path, cwd, _new_text(given), given))), None)
    if tool in _READ_TOOLS:
        return next((why for path in _paths(given) if (why := _keys(path, cwd))), None)
    return None


_OURS = re.compile(r"kb\.toml|dumps|kb\.db|jsonstore|anchorwiki|pre-push|hookspath|--no-veri|\banc\b|(?:peers|init|review|trust|push_check)\.py|scripts\.\w", re.IGNORECASE)

_BETWEEN_NAMES = re.compile(r"""\\\\|\\u[0-9a-fA-F]{4}|\\.|[\s"'`/;|&<>(){}\[\],=:@$]+""")  # in JSON as the hook gets it, where a line end is two signs


def _names_ours(raw: str, folder: str) -> bool:
    """Whether a call that nobody could judge may be about a knowledge base or a file of keys; most calls in most folders are not."""
    if any(len(name) < 256 and _holds_keys(name) for name in set(_BETWEEN_NAMES.split(raw))):
        return True
    place = Path(os.path.abspath(folder))
    return bool(_OURS.search(raw)) or any(name in raw for name in (*_LISTS, str(_settings_dir()))) or any(map(_is_ours, (place, *place.parents)))


def _late(raw: str, folder: str) -> str | None:
    """What is said of a call that was not judged in time. `cwd` of the call counts, when it can be read."""
    try:
        folder = os.path.join(folder, str(json.loads(raw).get("cwd") or ""))
    except Exception:  # noqa: BLE001
        pass
    return _TOO_LATE if _names_ours(raw, folder) else None


def in_a_clone(tool: str, given: dict[str, Any], cwd: str) -> str | None:
    """The same for what a shell runs and for the work log; `guard.py` asks this beside its own rules."""
    try:
        why = judge(tool, given, cwd)
    except Exception:  # noqa: BLE001 - a call that cannot be read is left to the other rules
        return None
    return why if why and (tool in _SHELL_TOOLS or why == _LOG_PERSON or why.startswith(_LOG_BY_HAND.partition("{}")[0]) and _LOG_BY_HAND.partition("{}")[2] in why) else None


def decide(raw: str, folder: str, args: Sequence[str] = ()) -> str | None:
    """`raw` is what the program hands to its hook, `folder` where the session is. Whatever goes wrong allows the call."""
    try:
        data = json.loads(raw)
        call = data.get("toolCall") or {"name": data.get("tool_name"), "args": data.get("tool_input")}
        tool, given = call.get("name"), call.get("args")
        if not isinstance(tool, str) or not isinstance(given, dict):
            return None
        folder = os.path.join(folder, str(data["cwd"])) if data.get("cwd") else folder
        return bounds.in_time(lambda: judge(tool, given, folder), [*args])
    except bounds.Late:
        return _late(raw, folder)
    except Exception:  # noqa: BLE001
        return None


def answer(agent: str, why: str | None) -> str:
    if agent in ("agy", "gemini"):
        return json.dumps({"decision": "deny", "reason": f"AnchorWiki: {why}"} if why else {"decision": "allow"}, ensure_ascii=False)
    if not why:
        return ""
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": f"AnchorWiki: {why}"}}, ensure_ascii=False)


def main(argv: list[str]) -> int:
    said_of = dict(zip(argv, argv[1:]))  # the command goes into the folder of the plugin, so it names the one of the session
    agent, folder = said_of.get("--agent", "claude"), said_of.get("--folder") or os.getcwd()
    raw = sys.stdin.buffer.read()
    text = raw.decode("utf-8", errors="replace")
    try:
        if bounds.needs_child(argv):
            code, out, _ = bounds.ask_child(raw, argv)
            if code:
                raise bounds.Late
            sys.stdout.buffer.write(out)
            sys.stdout.flush()
            return 0
        why = decide(text, folder, argv)
    except bounds.Late:
        why = _late(text, folder)
    said = answer(agent, why)
    if said:
        sys.stdout.buffer.write(said.encode("utf-8") + b"\n")
        sys.stdout.flush()
    return 0
