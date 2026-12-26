"""Fetch use case: run VersionControl.fetch per source and write fetch-stamp.json."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import Any

from kagkit.application.snapshot_uc import is_emptied
from kagkit.application.sources import own_sources, resolve_source
from kagkit.domain.lesson_files import LESSONS
from kagkit.domain.model import Rows
from kagkit.domain.not_seen import FOLDER_EMPTY
from kagkit.domain.writer_rules import SOURCE_FIRST
from kagkit.ports.protocols import Clock, DumpCodec, VersionControl, WorkspaceFS

STAMP = "fetch-stamp.json"
STAMP_REL = f".state/{STAMP}"
_CLOCKS_DIFFER = timedelta(minutes=5)  # the file can come from another computer


def all_rows(codec: DumpCodec, dump_dir: str) -> Rows:
    """Every row of the KB, as it is stored now."""
    with codec.look(dump_dir) as look:
        return look.everything()


def stored_table(codec: DumpCodec, dump_dir: str, table: str) -> list[dict[str, Any]]:
    """The rows of one table, as they are stored now."""
    with codec.look(dump_dir, table) as look:
        return look.find(table)


@dataclass(frozen=True)
class FetchOutcome:
    ok: bool
    fetched: dict[str, str]
    errors: list[str]
    failed: dict[str, str] = field(default_factory=dict)  # source -> why; the others were fetched


def _times(loaded: Mapping[object, object], now: datetime) -> dict[str, str]:
    """Source -> time. The file can have come with the folder: what is no time with a zone counts as not there,
    and so does a time that is still to come, which would call a source fresh that nobody fetched."""
    latest = (now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)) + _CLOCKS_DIFFER
    found = {}
    for name, said in loaded.items():
        try:
            at = datetime.fromisoformat(str(said))
        except ValueError:
            continue
        if at.tzinfo is not None and at <= latest:
            found[str(name)] = at.isoformat()
    return found


def fetch_sources(
    fs: WorkspaceFS,
    codec: DumpCodec,
    clock: Clock,
    vcs_by_kind: dict[str, VersionControl],
    *,
    kb_dir: str,
    dump_dir: str,
    go_on: bool = False,
    leave: Collection[str] = (),
) -> FetchOutcome:
    """With `go_on` a source that fails is only named; its stamp keeps the time it was last fetched.
    `leave` are sources not to touch."""
    with codec.look(dump_dir, "source") as look:
        sources = own_sources(look.find("source"))
    if not sources:
        return FetchOutcome(ok=False, fetched={}, errors=[f"empty input: zero sources registered; {SOURCE_FIRST}"])

    stamp = load_fetch_stamp(fs, kb_dir, clock.now()) or {}
    now_iso = clock.now().isoformat()
    fetched: dict[str, str] = {}
    failed: dict[str, str] = {}

    for raw in sources:
        if raw["name"] in leave:
            continue
        src = resolve_source(raw, kb_dir, fs)
        # Web sources are not re-fetched by fetch.py; stamp them if snapshots folder exists.
        if src.kind == "web":
            stamp[src.name] = now_iso
            fetched[src.name] = "snapshot"
            continue
        if src.kind == LESSONS:  # nothing is fetched: each use reads the file, and one that is closed stops no question about the others
            stamp[src.name] = now_iso
            fetched[src.name] = "here"
            continue
        if is_emptied(fs, raw, kb_dir, partial(stored_table, codec, dump_dir)):  # to read it again would drop all of it
            failed[src.name] = FOLDER_EMPTY
            continue
        vcs = vcs_by_kind.get(src.kind) or vcs_by_kind.get("none")
        if vcs is None:
            failed[src.name] = f"no VCS adapter for kind {src.kind!r}"
            continue
        try:
            ok, info = vcs.fetch(src)
        except (RuntimeError, OSError, ValueError) as exc:
            if not go_on:
                raise
            ok, info = False, str(exc)
        if not ok:
            failed[src.name] = info
            continue
        stamp[src.name] = now_iso
        fetched[src.name] = info

    errors = [f"source {name!r}: {why}" for name, why in failed.items()]
    if errors and not go_on:
        return FetchOutcome(ok=False, fetched=fetched, errors=errors, failed=failed)

    fs.write_note(kb_dir, STAMP, stamp)
    return FetchOutcome(ok=not errors, fetched=fetched, errors=errors, failed=failed)


def load_fetch_stamp(fs: WorkspaceFS, kb_dir: str, now: datetime) -> dict[str, str] | None:
    """Source -> when it was last fetched. None: no file says it."""
    found = [_times(note, now) for note in fs.read_notes(kb_dir, STAMP) if isinstance(note, dict)]
    if not found:
        return None
    return {name: max((times[name] for times in found if name in times), key=datetime.fromisoformat) for times in found for name in times}
