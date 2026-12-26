"""What the user of this machine accepted about a folder that may come from someone else.

One line `<sha256> <folder>` for each acceptance, in a file of the user's own, never in a KB or a
source. The hash covers the folder and what was found there. So a folder put in its place later,
or another setting in the same folder, is asked about again.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path

from kagkit.adapters.system.kind import windows_shells
from kagkit.adapters.system.owner import belongs_to_me, files_have_owners
from kagkit.domain import shell_words
from kagkit.domain.shell_words import in_powershell, quoted
from kagkit.domain.signs import is_hex

shell_words.on_windows = windows_shells()


def settings_dir() -> Path:
    base = os.environ.get("KAG_CONFIG_DIR")
    return Path(base) if base else Path.home() / ".config" / "anchorwiki"


def make_settings_dir() -> None:
    """The folder of the user's own lists, for them alone whatever their umask is. One that is there
    stays as it is: nobody knows who else was meant to write there."""
    folder = settings_dir()
    for place in (*reversed(folder.parents), folder):
        if not place.exists():
            place.mkdir(mode=0o700, exist_ok=True)


def add_to_own(file: Path, text: str) -> None:
    """Append to a file in that folder. A new one can be read and written by the user alone."""
    make_settings_dir()
    with os.fdopen(os.open(file, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "a", encoding="utf-8") as out:
        out.write(text)


def trust_file() -> Path:
    return settings_dir() / "trusted-folders.txt"


def shown(text: object, limit: int = 120) -> str:
    """Foreign text for a message: one line, nothing a terminal acts on."""
    return "".join(c if c.isprintable() else "\N{REPLACEMENT CHARACTER}" for c in str(text))[:limit]


def spelled(text: object) -> str:
    """All of it, on one line. When something cannot be shown it is written as its code, and a real backslash as two."""
    said = str(text)
    if said.isprintable():
        return said
    return "".join(c if c.isprintable() and c != "\\" else c.encode("unicode_escape").decode("ascii") for c in said)


def _line(folder: Path, facts: Iterable[str]) -> str:
    said = json.dumps([str(folder), *sorted(set(facts))])
    return f"{hashlib.sha256(said.encode('utf-8', 'surrogatepass')).hexdigest()} {folder}"


def _nameable(folder: Path) -> bool:
    return str(folder).isprintable() and str(folder) == str(folder).strip()


@dataclass(frozen=True)
class Question:
    """Something only the user can accept: the folder, what was found there, and why it is asked.

    `whole` says all that a yes accepts, when `why` is only a short form of it; `too_much` says why
    that cannot be shown on a screen, and then no yes is asked for.
    """

    folder: Path
    facts: tuple[str, ...]
    why: str
    whole: str = ""
    too_much: str = ""

    UNSHOWABLE = "The name of this folder has characters that cannot be shown, so it cannot be accepted: rename it first"

    @property
    def line(self) -> str:
        """The line of the list, "" for a name that cannot be shown truly: it is never offered."""
        return _line(self.folder, self.facts) if _nameable(self.folder) else ""


def only_mine(path: Path) -> bool:
    return not files_have_owners() or belongs_to_me(path.stat(), 0o022)


def written_by_others() -> str:
    """Why nothing in the list counts, "" when it does. A file made by hand may be open to the user's group."""
    file = trust_file()
    try:
        if only_mine(file) and only_mine(file.parent):
            return ""
    except OSError:
        return ""  # there is none, or it cannot be read: nothing to say about its writers
    return f"others can write to {file} or its folder, so the list does not count: `chmod go-w` both"


def is_trusted(folder: Path, facts: Iterable[str]) -> bool:
    file = trust_file()
    try:
        if not (_nameable(folder) and only_mine(file) and only_mine(file.parent)):
            return False  # others can write to the list, so it does not say what the user accepted
        lines = file.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return False
    return _line(folder, facts) in (line.strip() for line in lines)


def how_to_trust(folder: Path, facts: Iterable[str]) -> str:
    """The exact line to add. A name that cannot be shown truly is never offered."""
    if not _nameable(folder):
        return Question.UNSHOWABLE
    closed = f"\nBut {why}" if (why := written_by_others()) else ""
    return f"To accept it, add this line to {trust_file()} yourself:\n  {_line(folder, facts)}{closed}"


def how_to_accept(kb_dir: Path) -> str:
    """The command that asks about everything, or why there is none."""
    kb = str(kb_dir.resolve())
    if not kb.isprintable():
        return "The path of this knowledge base has characters that cannot be shown, so no command can be printed for it: rename the folder first"
    return (
        f"Run this yourself in a terminal window{in_powershell(kb)}. It shows each one and asks yes or no:\n"
        f"  uv run scripts/trust.py --kb {quoted(kb)}"
    )


def remember(folder: Path, facts: Iterable[str]) -> None:
    """Only for what the user has just named in a command of their own (`add_source.py`) or accepted (`trust.py`)."""
    if is_trusted(folder, facts) or not _nameable(folder):
        return
    file = trust_file()
    try:
        there = file.read_bytes()
        cut = there[-1:] not in (b"", b"\n")  # the last line was pasted without an end
        if not (only_mine(file) and only_mine(file.parent)):
            return  # others can write to the list: what is added does not count either
    except FileNotFoundError:
        cut = False
    add_to_own(file, "\n" * cut + _line(folder, facts) + "\n")


def _folder_in(line: str) -> str:
    """The folder that a line of the list accepts, "" for a line of another form."""
    seen, _, folder = line.strip().partition(" ")
    return folder if is_hex(seen, 64) else ""


def accepted() -> list[str]:
    """The folder of every line in the list."""
    try:
        lines = trust_file().read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    return [folder for line in lines if (folder := _folder_in(line))]


def missing(folders: Iterable[str]) -> list[str]:
    """Those that are not there. One that cannot be looked at (no permission, a drive that fails) is not missing."""
    gone = []
    for folder in dict.fromkeys(folders):
        try:
            os.lstat(folder)
        except (FileNotFoundError, NotADirectoryError):
            gone.append(folder)
        except (OSError, ValueError):
            pass
    return gone


def take_back(folders: Collection[str]) -> int:
    """Take out all lines of these folders; how many there were. Other lines and notes stay."""
    file = trust_file().resolve()  # people keep such files elsewhere and link to them
    if not file.exists():
        return 0
    lines = file.read_bytes().decode("utf-8").splitlines(keepends=True)  # line ends stay as they are
    kept = [x for x in lines if not ((folder := _folder_in(x)) and folder in folders)]
    if len(kept) < len(lines):
        handle, name = tempfile.mkstemp(dir=file.parent)  # only the user can read or write it
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as out:
            out.writelines(kept)
        os.replace(name, file)
    return len(lines) - len(kept)


def _own_area(kb_dir: Path) -> list[Path]:
    """The repository of the KB and the folder that holds the KB: what one gets together with it."""
    repo = next((d for d in (kb_dir, *kb_dir.parents) if (d / ".git").exists()), kb_dir)
    home = Path.home().resolve()
    # A KB right in the home folder does not open all of it.
    return [d for d in (kb_dir, repo, kb_dir.parent) if d == kb_dir or not home.is_relative_to(d)]


def outside_fact(kb_dir: Path) -> list[str]:
    return [f"read for {kb_dir}"]


def lesson_fact(kb_dir: Path) -> list[str]:
    """A yes to reading a folder as a source is none to this: what stands in a file of lessons is followed."""
    return [f"lessons read for {kb_dir}"]


def may_read(kb_dir: Path, place: Path) -> bool:
    """Whether a KB may name this place of the machine as a source or a pack."""
    kb_dir, place = kb_dir.resolve(), place.resolve()
    return any(place.is_relative_to(d) for d in _own_area(kb_dir)) or is_trusted(place, outside_fact(kb_dir))
