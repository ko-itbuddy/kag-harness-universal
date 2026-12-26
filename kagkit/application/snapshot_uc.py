"""Snapshot every registered git source before anything reads it."""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kagkit.application.sources import own_sources, source_place
from kagkit.domain.left_out import LeftOut
from kagkit.domain.lesson_files import LESSONS
from kagkit.domain.model import SourceUnreachableError
from kagkit.domain.redaction import mask_values
from kagkit.domain.source_state import ENDED, RUNNING
from kagkit.domain.told import one_line
from kagkit.ports.protocols import DumpCodec, SourceSnapshotter, WorkspaceFS


@dataclass(frozen=True)
class SnapshotPlan:
    redirects: dict[str, str]
    names: frozenset[str]
    notes: tuple[str, ...] = ()
    read: tuple[tuple[str, str, str], ...] = ()  # (source, commit, when it was committed)
    branches: tuple[tuple[str, str], ...] = ()  # (source, the branch that was read)
    left: tuple[tuple[str, LeftOut], ...] = ()
    untracked: frozenset[str] = frozenset()


def _ago(then: str, now: datetime) -> str:
    try:
        seconds = (now - datetime.fromisoformat(then)).total_seconds()
    except (ValueError, TypeError):  # no date, or one without a time zone
        return "at an unknown time"
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = int(seconds // size)
            return f"{count} {unit}{'s' if count > 1 else ''} ago"
    return "just now"


def age_of_read(
    read: Sequence[tuple[str, str, str]], stamp: Mapping[str, str] | None, names: Collection[str], now: datetime,
    unread: Collection[str] = (), notes: Mapping[str, str] | None = None,
) -> str:
    """One line: which commit of each source was read and how old it is, "" without sources.

    A folder that is read in place (no git, or nothing in it differs from the commit) is told as from this machine.
    `unread` could not be read and are left to `age_of_unread`.
    """
    notes = notes or {}
    parts = [f"{name}@{commit[:7]}{notes.get(name, '')} committed {_ago(when, now)}" for name, commit, when in read]
    known = {name for name, _, _ in read}
    parts += [
        f"{name} from this machine{notes.get(name, '')}, last checked {_ago(at, now) if (at := (stamp or {}).get(name)) else 'never'}"
        for name in sorted(set(names) - known - set(unread))
    ]
    return one_line(mask_values("; ".join(parts)))


def is_emptied(fs: WorkspaceFS, source: Mapping[str, Any], kb_dir: str, table: Callable[[str], Iterable[Mapping[str, Any]]]) -> bool:
    """Whether the folder of this source holds nothing at all although something was read from it before."""
    return fs.is_empty(source_place(source, kb_dir, fs)) and any(
        row["source"] == source["name"] for name in ("chunk", "evidence") for row in table(name))


def folders_away(
    fs: WorkspaceFS, sources: Collection[Mapping[str, Any]], kb_dir: str, table: Callable[[str], Iterable[Mapping[str, Any]]],
    at_origin: Collection[str] = (),
) -> list[str]:
    """The sources whose folder cannot be read on this computer, or is there and emptied. `table` gives the stored rows
    of a table; `at_origin` were read from the state of their origin."""
    return [
        str(s["name"]) for s in sources
        if s["name"] not in at_origin and s["kind"] != "web" and not str(s["location"]).startswith(("http://", "https://"))
        and (not fs.can_be_read(source_place(s, kb_dir, fs)) or is_emptied(fs, s, kb_dir, table))]


def age_of_unread(unread: Collection[str], stamp: Mapping[str, str] | None, now: datetime, closed: Mapping[str, str] | None = None,
                  places: Mapping[str, str] | None = None) -> str:
    """One line: when each source that cannot be read now was last read, "" without such a source. `closed`: why, for those that are not gone.

    `places`: where one that is not here belongs, for who never had it."""
    parts = []
    for name in sorted(unread):
        at = (stamp or {}).get(name)
        ago = _ago(at, now).replace("just now", "less than a minute ago") if at else ""
        said = f"{name} ({closed[name]})" if closed and name in closed else name
        if not ago and places and name in places:
            parts.append(f"{name}, not on this computer: put it at {places[name]}")
            continue
        parts.append(f"{said}, last read {ago}" if ago else f"{said}, not known when it was last read")
    return one_line(mask_values("; ".join(parts)))


def _in_use(fs: WorkspaceFS, kb_dir: str, rows: Sequence[Mapping[str, Any]]) -> list[tuple[str, str]]:
    """(folder, the branch that runs) of the sources that have it written; an ended service is not compared any more."""
    found = []
    for raw in rows:
        settings = json.loads(str(raw.get("settings_json") or "{}"))
        if (branch := settings.get(RUNNING)) and not settings.get(ENDED):
            found.append((fs.resolve_path(kb_dir, str(raw["location"])), str(branch)))
    return found


def snapshot_sources(
    fs: WorkspaceFS,
    codec: DumpCodec,
    snapshotter: SourceSnapshotter,
    *,
    kb_dir: str,
    dump_dir: str,
    require_path: bool,
    unreached: dict[str, str] | None = None,
    nowhere: str = "",
) -> SnapshotPlan:
    """One source that cannot be reached stops everything, unless `unreached` is given: then its
    reason is put there, and its place is `nowhere`, so that its local content is not read by mistake."""
    redirects: dict[str, str] = {}
    names: set[str] = set()
    in_place: set[str] = set()
    with codec.look(dump_dir, "source") as look:
        rows = own_sources(look.find("source"))
    places = [
        (str(raw["name"]), str(raw["location"]), fs.resolve_path(kb_dir, str(raw["location"])),
         str(raw["main_branch"]) if raw.get("main_branch") is not None else None)
        for raw in rows
        if str(raw["kind"]) not in ("web", LESSONS) and not str(raw["location"]).startswith(("http://", "https://"))
    ]
    snapshotter.prepare(kb_dir, [(resolved, branch) for _, _, resolved, branch in places], _in_use(fs, kb_dir, rows))
    note = snapshotter.check_kb_repo(kb_dir)
    for name, location, resolved, branch in places:
        try:
            path = snapshotter.snapshot(name, resolved, branch, kb_dir=kb_dir, require_path=require_path)
        except SourceUnreachableError as exc:
            if unreached is None:
                raise
            unreached[name] = str(exc).removeprefix(f"source {name!r}: ")
            path = nowhere
        if path is None:
            in_place.add(resolved)
        if resolved in (redirects if path is None else in_place) or path is not None and redirects.get(resolved, path) != path:
            raise SourceUnreachableError(
                f"source {name!r}: another source reads {location!r} from a different branch"
            )
        if path is not None:
            redirects[resolved] = path
            names.add(name)
    return SnapshotPlan(redirects, frozenset(names), (note,) if note else (), read=tuple((name, *at) for name, at in sorted(snapshotter.commits_read().items())),
                        branches=tuple(sorted(snapshotter.branches_read().items())),
                        left=tuple(sorted(snapshotter.left_out().items())), untracked=snapshotter.untracked())
