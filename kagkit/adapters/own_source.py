"""Whether something stands in the sources of a KB itself, read on this machine and not from its rows."""

from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping
from functools import cached_property
from os.path import isdir, isfile  # those of Path stop with an error below a closed folder
from pathlib import Path
from typing import Any

from kagkit.adapters.system.any_link import is_link
from kagkit.adapters.vcs.git_env import is_address, run_git
from kagkit.adapters.vcs.inside import is_inside
from kagkit.adapters.vcs.trust import may_read
from kagkit.domain.lesson_files import LESSONS
from kagkit.domain.model import Rows, SourceUnreachableError
from kagkit.domain.not_seen import closed_name
from kagkit.domain.signs import is_hex
from kagkit.domain.telling import PLACES, addresses_as_written

_FILES = ("path", "file", "doc_id")
_Cited = tuple[str, str, str]  # source, file, commit


def folders_of(kb_dir: Path, sources: Iterable[Mapping[str, Any]]) -> dict[str, Path]:
    """The folders on this machine that a KB reads, by the name of the source."""
    places = {
        str(row["name"]): kb_dir / str(row["location"])
        for row in sources if row["location"] and "://" not in str(row["location"]) and row.get("kind") != LESSONS  # git may be asked about a folder
    }
    return {name: place.resolve() for name, place in places.items() if isdir(place) and may_read(kb_dir, place)}


def _git_says(folder: Path, args: list[str]) -> str | None:
    try:
        said = run_git(folder, args, text=True, encoding="utf-8", errors="replace")
    except (OSError, ValueError, SourceUnreachableError):  # not accepted by the user: then it says nothing
        return None
    return said.stdout if said.returncode == 0 else None


def addresses_of(folders: Iterable[Path]) -> list[str]:
    found = (_git_says(folder, ["config", "--get", "remote.origin.url"]) for folder in folders)
    return [address.strip() for address in found if address and is_address(address.strip())]


def address_marks(folders: Iterable[Path]) -> list[str]:
    """Changes when `addresses_of` may say something else, mostly without starting git."""
    return [_address_mark(folder) for folder in folders]


def _address_mark(folder: Path) -> str:
    top = next((place / ".git" for place in (folder, *folder.parents) if os.path.lexists(place / ".git")), None)
    if top is None:
        return ""
    config = top / "config"
    if not is_link(top) and not config.is_symlink() and isfile(config):
        try:
            return hashlib.sha256(config.read_bytes()).hexdigest()
        except OSError:
            pass
    return f"says {addresses_of([folder])}"  # such as a worktree, whose settings lie elsewhere


def _even(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _whole(word: str) -> re.Pattern[str]:
    """The word itself, not a part of a longer one. `-`, `_` and a space inside it are the same."""
    parts = [re.escape(part) for part in re.split(r"[-_]+", _even(word)) if part]
    inside = r"[-_\s]+".join(parts)
    beside = r"[\w-]" if len(parts) > 1 else r"\w"
    return re.compile(rf"(?<!{beside})_*{inside}_*(?!{beside})")


class OwnSource:
    """Rows only say where to look. What counts is the file."""

    def __init__(self, kb_dir: Path, rows: Rows) -> None:
        self._rows = rows
        self._folders = folders_of(kb_dir, rows.table("source"))
        self._files: dict[_Cited, tuple[str, ...]] = {}

    def has(self, text: str) -> bool:
        """`text` is a file, a commit, an address, a name or the id of a node, as the other KB writes it."""
        folders = self._folders.values()
        if is_hex(text, 7, 40):
            return any(_git_says(folder, ["cat-file", "-e", text]) is not None for folder in folders)
        if "\0" not in text and len(text) < 1000 and any(is_inside(f, f / text) and isfile(f / text) for f in folders):
            return True
        if any(text.casefold() == form.casefold() for form in self._addresses):
            return True
        words = [w for w in re.split(r"[\s.:/|#]+", text) if w]
        if text in self._ids:
            words = words[1:]  # `fn.` is no word of the source
        whole = [_whole(word) for word in words]
        return bool(words) and any(
            all(word.search(there) for word in whole) for cited in self._cited.get(text, ()) for there in self._read(cited)
        )

    @cached_property
    def _addresses(self) -> list[str]:
        return [form for address in addresses_of(self._folders.values()) for form in addresses_as_written(address)]

    @cached_property
    def _ids(self) -> set[str]:
        return {str(node["id"]) for node in self._rows.table("node")}

    @cached_property
    def _cited(self) -> dict[str, set[_Cited]]:
        """Name or id -> the files that rows give for it."""
        found: dict[str, set[_Cited]] = defaultdict(set)
        for table in ("evidence", "chunk"):
            for row in self._rows.table(table):
                try:
                    place, anchor = json.loads(row["locator_json"] or "{}"), json.loads(row["anchor_json"] or "{}")
                except ValueError:
                    continue
                file = next((str(place[key]) for key in _FILES if place.get(key)), "")
                if not file:
                    continue
                cited = (str(row["source"]), file, str(anchor.get("commit") or ""))
                for key in ("symbol", *PLACES):
                    found[str(place.get(key) or "")].add(cited)
                for part in str(row.get("row_key") or "").partition(":")[2].split("|"):
                    found[part].add(cited)
        for node in self._rows.table("node"):
            found[str(node["label"])] |= found.get(str(node["id"]), set())
        return found

    def _read(self, cited: _Cited) -> tuple[str, ...]:
        """The file as it lies here, and at the commit the row was read from."""
        if cited not in self._files:
            source, file, commit = cited
            texts = []
            if (folder := self._folders.get(source)) and "\0" not in file and not closed_name(file) and not closed_name(str((folder / file).resolve())):
                try:
                    if is_inside(folder, folder / file):
                        texts.append((folder / file).read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    pass
                if is_hex(commit, 7, 40):
                    texts.append(_git_says(folder, ["cat-file", "blob", f"{commit}:./{file}"]) or "")
            self._files[cited] = tuple(_even(f"{source} {file} {text}") for text in texts if text)
        return self._files[cited]
