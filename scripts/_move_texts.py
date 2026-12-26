"""The originals of a wiki that `migrate.py --format` moves, and the database of this computer that takes its texts."""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

from kagkit.adapters.fs import LocalFS
from kagkit.adapters.store.first import RowsFirst
from kagkit.adapters.store.living import NotLiving
from kagkit.adapters.store.local_text import held_texts
from kagkit.adapters.store.refused import refused_texts
from kagkit.adapters.store.stamps import migrations
from kagkit.adapters.vcs.questions import open_questions, refusal
from kagkit.adapters.vcs.state_folder import STATE
from kagkit.adapters.vcs.worktree_snapshot import GitWorktreeSnapshotter
from kagkit.application.move_format_uc import NEW_FORMAT, NUMBERED
from kagkit.application.snapshot_uc import snapshot_sources
from kagkit.application.sources import own_sources
from kagkit.application.texts_uc import bring_texts
from kagkit.domain.model import UntrustedRepositoryError
from kagkit.domain.table_files import path_of
from scripts import _wiring

NOT_ACCEPTED = "you have not accepted its folder on this computer"
_TRY = "try-"


class OriginalsHere:
    """`Originals` of the move. The files are looked at in a folder of their own in `.state/move/`, so the wiki stays as it is."""

    def __init__(self, ctx: _wiring.KBContext) -> None:
        self._ctx = ctx

    def _codec(self) -> Any:
        """The codec of the new files, whose database lies in memory alone."""
        return _wiring.make_codec(NEW_FORMAT, None, self._ctx.clock, RowsFirst(lambda: None, self._ctx.pack))

    @contextmanager
    def _apart(self, files: Mapping[str, bytes]) -> Iterator[Path]:
        """A folder with these files, for this user alone. What a run that was ended left there goes first: the caller has the lock."""
        home = self._ctx.kb_dir / STATE / "move"
        home.mkdir(parents=True, exist_ok=True)
        os.chmod(home, 0o700)
        for left in home.glob(f"{_TRY}*"):
            shutil.rmtree(left)
        with tempfile.TemporaryDirectory(prefix=_TRY, dir=home) as folder:
            yield self._laid_out(Path(folder), files)

    def _laid_out(self, folder: Path, files: Mapping[str, bytes]) -> Path:
        dumps = folder / "dumps"
        dumps.mkdir(parents=True)
        for name, data in files.items():
            (dumps / path_of(name)).parent.mkdir(exist_ok=True)
            (dumps / path_of(name)).write_bytes(data)
        for table_of_ids in migrations(self._ctx.dump_dir):  # they say what the keys in the deletions mean
            shutil.copyfile(table_of_ids, folder / table_of_ids.name)
        return dumps

    def keep_here(self, files: Mapping[str, bytes], passages: Collection[str]) -> dict[str, str]:
        ctx = self._ctx
        if (first := _wiring.make_first(ctx.cfg, ctx.kb_dir, ctx.pack)) is None:
            return {}
        codec = _wiring.make_codec(NUMBERED, None, ctx.clock, first)
        asked = [{"chunk_id": passage, "text": None} for passage in passages]
        with self._apart(files) as dumps:
            for database in first.databases()[:-1]:  # the last one ends with this command
                try:
                    codec.way(database, str(dumps)).bring_up()
                    with database.reading() as conn:
                        return {**refused_texts(conn, asked), **held_texts(conn, asked)}
                except (NotLiving, sqlite3.Error):
                    continue
        return {}

    def read_again(self, files: Mapping[str, bytes], named: Collection[str]) -> tuple[dict[str, str | None], dict[str, str]]:
        ctx, kb_dir = self._ctx, self._ctx.kb_dir
        codec = self._codec()
        with self._apart(files) as dumps:
            with codec.look(str(dumps)) as look:
                cited = {str(row["source"]) for row in look.find("chunk")}
                sources = [row for row in own_sources(look.find("source")) if row["name"] in cited]
            closed = self._not_accepted(sources, named)
            snapshots, unreached = self._snapshots(dumps, {str(row["name"]) for row in sources} - closed.keys())
            here = replace(ctx, codec=codec, dump_dir=dumps, fs=snapshots["fs"], read=snapshots["read"], unreached=unreached)
            closed = {**here.closed(), **unreached, **closed}
            vcs = _wiring.make_vcs_by_kind(kb_dir)
            outcome = bring_texts(codec, codec, here.fs, ctx.pack, vcs, _wiring.make_evidence_adapters(kb_dir), vcs["code"],
                                  kb_dir=str(kb_dir), dump_dir=str(dumps), closed=closed)
            with codec.look(str(dumps)) as look:
                texts = {str(row["chunk_id"]): row["text"] for row in look.find("chunk")}
        return texts, dict(outcome.why)

    def _not_accepted(self, sources: Collection[Mapping[str, Any]], named: Collection[str]) -> dict[str, str]:
        """The named sources that stay closed. UntrustedRepositoryError for any other that the user has not accepted, all at once."""
        kb_dir = self._ctx.kb_dir
        if questions := open_questions(kb_dir, _wiring._local_sources(kb_dir, [dict(row) for row in sources if row["name"] not in named])):
            raise UntrustedRepositoryError(refusal(kb_dir, questions))
        return {str(row["name"]): NOT_ACCEPTED for row in sources
                if row["name"] in named and open_questions(kb_dir, _wiring._local_sources(kb_dir, [dict(row)]))}

    def _snapshots(self, dumps: Path, wanted: Collection[str]) -> tuple[dict[str, Any], dict[str, str]]:
        """What a command that reads originals reads them by, and the sources whose origin did not answer, with the reason."""
        lines = (dumps / path_of("source")).read_bytes().splitlines(keepends=True) if wanted else []
        codec, unreached = self._codec(), dict[str, str]()
        asked = self._laid_out(dumps.parent / "asked", {
            "source": b"".join(line for line in lines if codec.parse_table("source", line.decode("utf-8"))[0]["name"] in wanted)})
        snapshotter = GitWorktreeSnapshotter(_wiring._warn)
        _wiring._SNAPSHOTTERS.append(snapshotter)
        plan = snapshot_sources(self._ctx.fs, codec, snapshotter, kb_dir=str(self._ctx.kb_dir), dump_dir=str(asked), require_path=True,
                                unreached=unreached, nowhere=str(dumps.parent / "nowhere"))
        for note in plan.notes:
            _wiring._warn(note)
        return {"fs": LocalFS(_wiring.REPO_ROOT, plan.redirects), "read": plan.read}, unreached
