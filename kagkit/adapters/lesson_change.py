"""Changes a file of lessons where it lies, one writer at a time.

The lock lies in the cache folder of the user, since the file is in a repository of theirs. A program that knows nothing of this lock, such
as an editor, may write too: so the file is replaced only while it still holds what the change was made from, and else the change is
made again. What is left is the moment between that look and the rename."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from kagkit.adapters.cache._paths import default_cache_dir, kept_name
from kagkit.adapters.file_lock import take_lock
from kagkit.adapters.fs import LocalFS
from kagkit.domain.faults import ChangedMeanwhile

_TRIES = 20


def lock_of(place: Path) -> Path:
    return default_cache_dir() / "lesson-locks" / f"{kept_name(place)}.lock"


def change_lesson_file(place: Path, change: Callable[[bytes], bytes]) -> bytes:
    """What the file holds now. `change` gets what it held, nothing for a file that is not there yet; when it raises, nothing is written.

    FileNotFoundError where the folder is away: it may lie on a disk that is not connected, so it is not made."""
    lock = lock_of(place)
    lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with lock.open("a+b") as handle:  # closing it unlocks
        take_lock(handle)
        for _ in range(_TRIES):
            before = place.read_bytes() if place.exists() else b""
            after = change(before)
            if after == before:
                return before
            with suppress(FileExistsError):
                place.open("xb").close()
            if LocalFS().exchange_bytes(str(place), before, after):
                return after
    raise ChangedMeanwhile(f"{place} was changed by another program {_TRIES} times while this wrote; nothing was written, run this again")
