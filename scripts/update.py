"""Bring a KB up to date with its sources, in one command.

  uv run scripts/update.py [--kb DIR] [--full] [--no-map]      (short: anc update --kb DIR)

Runs what this KB needs, in this order, and says what each step did and how long it took:
  fetch     the latest commit of every source; every later step reads exactly this commit
  evidence  renames and deletes the rows of documents that a commit renamed or deleted;
            follows cited text that moved; a confirmed row whose text changed is unconfirmed again
  ingest    the text pieces of the sources that changed
  map       routes, calls and tables, when the KB has a map or web, Java or PHP code (as map.py)
  extract   the code, rule and design rows, and one row for each document with what it names, of the sources that changed
  group     the groups of the algorithm that kb.toml names, when the rows changed; none by default
  build     the search database, when the stored rows changed
  check     the same result as check.py
A source that did not change is not read again; `--full` reads them all.

One source, file, text piece or grouping that fails does not hold up the others: it keeps the rows it had, the
last lines name it with the command that shows more, and it is read again next time. A KB that is not
sound (its dumps cannot be read or written, or the database cannot be built) stops the run at once.

More than half of the documents of a source at once are not deleted before you say so with --let-documents-go.
It never confirms, reviews or deletes what a person wrote, asks no model, and does not download
pages, tickets or designs from other services (scripts/connect.py does). What only a person or a
model can do is counted at the end.
When the KB needs something that you have not accepted on this machine, it says so before it fetches
anything, and scripts/trust.py asks you about all of it.
A new KB has no confirmed row and no relation between concepts yet: these two checks are then shown as
NOT YET with the next step, not as passed. check.py does the same.
It also puts in the check that stops a push of this KB to a public repository, where it is missing
(scripts/push_check.py), and warns when the KB's own repository can be read by anyone already.
Exit codes: 0 = done, and every check passes or is NOT YET, 1 = something failed, 4 = a source cannot be fetched,
5 = a source that gave text gives none any more, and its passages were taken out. 5 goes before 4 and 1: it is said once.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Collection, Iterable, Iterator
from contextlib import AbstractContextManager, closing, contextmanager
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._python import stop_if_too_old  # noqa: E402

stop_if_too_old("update", packages=True)  # before an import that such a Python cannot do

from kagkit.adapters import parser_packages  # noqa: E402
from kagkit.adapters.grouper.child import TIME_LIMIT, ChildRun  # noqa: E402
from kagkit.adapters.lsp.pool import LocalServers  # noqa: E402
from kagkit.adapters.system.on_path import on_path  # noqa: E402
from kagkit.adapters.own_source import folders_of  # noqa: E402
from kagkit.adapters.seen_kbs import repository_of  # noqa: E402
from kagkit.adapters.slow_files import telling_slow_files  # noqa: E402
from kagkit.adapters.vcs.trust import in_powershell, may_read, quoted  # noqa: E402
from kagkit.application.evidence_gate_uc import stale_items  # noqa: E402
from kagkit.application.read_from_uc import fill_read_from  # noqa: E402
from kagkit.application.sources import own_sources, resolve_source  # noqa: E402
from kagkit.application.build_uc import build_kb  # noqa: E402
from kagkit.application.changed_evidence_uc import changed_rows  # noqa: E402
from kagkit.application.document_items_uc import what_waits  # noqa: E402
from kagkit.application.documents_uc import Followed, document_report, file_hashes, folders_moved, follow_documents  # noqa: E402
from kagkit.application.extract_uc import extract_sources  # noqa: E402
from kagkit.application.fetch_uc import fetch_sources  # noqa: E402
from kagkit.application.gap_uc import fillable_gaps, load_open_calls  # noqa: E402
from kagkit.application.gateway import record_row  # noqa: E402
from kagkit.application.group_uc import is_current, run_grouping  # noqa: E402
from kagkit.application.index_uc import source_status  # noqa: E402
from kagkit.domain.keyword_choice import Limits  # noqa: E402
from kagkit.domain.redaction import mask_values  # noqa: E402
from kagkit.domain.writer_rules import SOURCE_FIRST, unchecked_imports  # noqa: E402
from kagkit.application.ingest_uc import ingest_sources  # noqa: E402
from kagkit.application.keywords_uc import waiting_line  # noqa: E402
from kagkit.application.refresh_uc import refresh_evidence  # noqa: E402
from kagkit.application.source_address_uc import place_to_keep  # noqa: E402
from kagkit.application.update_uc import (  # noqa: E402
    corrected_by_hand,
    first_time,
    load_states,
    map_reason,
    save_states,
    source_states,
    what_is_left,
)
from kagkit.domain.repository import READ_FROM_A_FOLDER  # noqa: E402
from kagkit.domain.checks import C4  # noqa: E402
from kagkit.domain.derived import compute_fingerprint  # noqa: E402
from kagkit.domain.grouping import NO_GROUPER  # noqa: E402
from kagkit.domain.model import Rows, SourceUnreachableError  # noqa: E402
from kagkit.domain.repository import REPOSITORY, repository_in  # noqa: E402
from kagkit.domain.told import one_line  # noqa: E402
from scripts._copies import tell_cleared  # noqa: E402
from scripts._wiring import (  # noqa: E402
    GIVES_NONE_NOW,
    SOURCE_NOT_READ,
    KBContext,
    add_kb_option,
    close_snapshots,
    closes_snapshots,
    exit_4,
    load_kb_context,
    make_code_analyzers,
    make_evidence_adapters,
    make_readings,
    make_grouper,
    make_vcs_by_kind,
    program_version,
    tell_personal,
)
from scripts.check import check_results, print_checks  # noqa: E402
from scripts.map import draw_into_kb, make_readers  # noqa: E402
from scripts.push_check import already_public, keep_push_check  # noqa: E402

_AGAIN = "KAG_UPDATE_HAS_EXTRAS"  # set for the second start, so that there is never a third
_SHOWN = 10  # rows that need a look, by name
_BUILDS_AGAIN = 2  # times the database is made again when other commands store rows between the build and the check
_PARSERS = ("tree_sitter", "tree_sitter_html", "yaml", "sqlglot")


class NeedsParsers(Exception):
    """The map needs parser packages that this Python does not have."""


class Unsound(Exception):
    """The KB itself cannot be read, written or built: no later step may run."""


class SoundCodec:
    """The codec of the KB; what goes wrong in it is never the fault of one source."""

    def __init__(self, codec: Any) -> None:
        self._codec = codec

    def __getattr__(self, name: str) -> Any:
        found = getattr(self._codec, name)
        if not callable(found) or name == "locked":  # a lock also passes on what fails while it is held
            return found
        return partial(_sound, found)

    def look(self, dump_dir: str, *tables: str) -> AbstractContextManager[Any]:
        return _sound_unit(_sound(self._codec.look, dump_dir, *tables))

    def change(self, dump_dir: str) -> AbstractContextManager[Any]:
        return _sound_unit(_sound(self._codec.change, dump_dir))


def _sound(run: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    try:
        return run(*args, **kwargs)
    except Exception as exc:
        raise Unsound(str(exc)) from exc


@contextmanager
def _sound_unit(opened: AbstractContextManager[Any]) -> Iterator[Any]:
    """Opening, asking and keeping are the codec's; what fails in the block itself passes on as it is."""
    unit = SoundCodec(_sound(opened.__enter__))
    try:
        yield unit
    except BaseException:
        if not _sound(opened.__exit__, *sys.exc_info()):
            raise
    else:
        _sound(opened.__exit__, None, None, None)


@dataclass(frozen=True)
class Failure:
    step: str
    source: str  # "" when it cannot be laid to one source
    why: str


_SHOWS_MORE = {
    "fetch": "scripts/fetch.py --kb {kb}",
    "evidence": "scripts/refresh.py --kb {kb}",
    "documents": "scripts/update.py --kb {kb} --let-documents-go {name}",
    "ingest": "scripts/ingest.py --kb {kb}{source}",
    "map": "--extra map --extra ddl scripts/map.py --kb {kb}{source}",
    "extract": "scripts/extract.py --kb {kb}{source}",
    "group": "scripts/group.py --kb {kb}{source}",
}


class Update:
    """The steps on one loaded KB. Each reads the stored rows anew: it sees what the one before wrote."""

    def __init__(self, ctx: KBContext, full: bool, no_map: bool, unreached: dict[str, str], let_go: Collection[str] = ()) -> None:
        self.codec = ctx.codec
        self.ctx, self.full, self.no_map = replace(ctx, codec=SoundCodec(ctx.codec)), full, no_map
        self.kb_dir, self.dump_dir = str(ctx.kb_dir), str(ctx.dump_dir)
        self.vcs, self.adapters = make_vcs_by_kind(ctx.kb_dir), make_evidence_adapters(ctx.kb_dir)
        self.program, self.readings = program_version(), make_readings(ctx.cfg, ctx.kb_dir)
        self.known = {} if full else load_states(self.readings)
        self.stale = self.unchecked = 0
        self.unreached, self.let_go = unreached, let_go
        with ctx.codec.look(self.dump_dir) as look:
            self.followed, self.hashes = Followed(), file_hashes(look.everything())
        self.failures: list[Failure] = []
        self.emptied = False  # a source gives no text any more; it keeps nothing, so it is none of the failures
        self.out: dict[str, str] = {}  # sources that no later step opens, with the reason

    def rows(self) -> Rows:
        """The rows as they are stored now."""
        with self.ctx.codec.look(self.dump_dir) as look:
            return look.everything()

    def _sources(self) -> list[dict[str, Any]]:
        with self.ctx.codec.look(self.dump_dir, "source") as look:
            return own_sources(look.find("source"))

    def fail(self, step: str, source: str, why: str, out: bool = False) -> None:
        self.failures.append(Failure(step, source, " ".join(why.split())))
        if out:
            self.out[source] = why

    def _states(self, known: dict[str, tuple[str, str]], step: str) -> dict[str, tuple[str, str]]:
        ctx, broken = self.ctx, dict[str, str]()
        found = source_states(
            ctx.fs, ctx.pack, self.rows(), self.vcs, self.kb_dir, self.program, known, self.out, broken)
        for name, why in broken.items():
            self.fail(step, name, why, out=True)
        return found

    def _changed(self, step: str) -> list[str]:
        now = self._states(self.known, step)
        return sorted(name for name, (state, _) in now.items() if self.known.get(name, ("",))[0] != state)

    def _each(self, step: str, groups: Iterable[Collection[str]], run: Callable[[list[str]], Any]) -> list[Any]:
        """`run` for all sources at once; when that fails, for one group after the other, to find the one at fault."""
        groups = [sorted(group) for group in groups if group]
        if not groups:
            return []
        try:
            return [run(sorted({name for group in groups for name in group}))]
        except Unsound:
            raise
        except Exception as exc:  # noqa: BLE001
            if len(groups) == 1:
                self._group_failed(step, groups, str(exc))
                return []
        done, lost = [], dict[str, list[list[str]]]()
        for group in groups:
            try:
                done.append(run(group))
            except Unsound:
                raise
            except Exception as exc:  # noqa: BLE001
                lost.setdefault(str(exc), []).append(group)
        for why, failed in lost.items():
            self._group_failed(step, failed, why)
        return done

    def _group_failed(self, step: str, groups: list[list[str]], why: str) -> None:
        """One line for one reason, however many sources it stops."""
        names = [name for group in groups for name in group]
        self.fail(step, ", ".join(names), why)
        self.out |= dict.fromkeys(names, why)

    def _refused(self, step: str, refused: Iterable[Any]) -> None:
        for item in refused:
            print(item.format())
            self.fail(step, item.source, item.format())

    def fetch(self) -> str:
        ctx = self.ctx
        for name, why in self.unreached.items():
            self.fail("fetch", name, f"not checked, its latest state could not be read: {why}", out=True)
        if not self._sources():
            raise Unsound(f"empty input: zero sources registered; {SOURCE_FIRST}")
        res = fetch_sources(
            ctx.fs, ctx.codec, ctx.clock, self.vcs, kb_dir=self.kb_dir, dump_dir=self.dump_dir, go_on=True, leave=self.out)
        for name, why in res.failed.items():
            self.fail("fetch", name, f"not checked: {why}", out=True)
        self._fill_read_from()
        return f"{len(res.fetched)} sources, to read again: {', '.join(self._changed('fetch')) or 'none'}"

    def _fill_read_from(self) -> None:
        """The repository and the branch that sources and old evidence do not name yet."""
        ctx = self.ctx
        rows = [s for s in self._sources() if s["name"] not in self.out]
        code = {str(s["name"]): resolve_source(s, self.kb_dir, ctx.fs) for s in rows if self._adapter(str(s["kind"])) == "code"}

        def address(row: Any) -> tuple[str, str | None] | None:
            folder = folders_of(ctx.kb_dir, [row]).get(str(row["name"])) if self._adapter(str(row["kind"])) in READ_FROM_A_FOLDER else None
            return repository_of(folder) if folder else None

        done = fill_read_from(ctx.codec, self.dump_dir, ctx.cfg.identity, code, self.vcs["code"], dict(ctx.branches), address)
        if done.evidence:
            print(f"  the branch was added to {done.evidence} line(s) of evidence and passages")
        if done.sources:
            print(one_line(f"  repository or branch added to: {', '.join(done.sources)}"))
        for name, why in done.kept_out.items():
            if first_time(self.readings, f"no address of {name}"):
                print(one_line(f"  note: the address of the repository of {name} is not stored: {why}. This looks, and keeps it if it may: "
                               f"uv run scripts/add_source.py {quoted(name)} --address --kb {quoted(self.kb_dir)}"))

    def evidence(self) -> str:
        ctx = self.ctx
        self._follow()  # a commit can settle what became of a file that is gone, although no file changed since
        changed = self._changed("evidence")
        if not changed:
            return "nothing changed"

        def run(names: list[str]) -> Any:
            res = refresh_evidence(
                ctx.fs, ctx.codec, ctx.clock, ctx.pack, self.adapters, kb_dir=self.kb_dir, dump_dir=self.dump_dir,
                only=names, code_vcs=self.vcs["code"],
            )
            if not res.ok:
                raise ValueError("; ".join(res.errors))
            return res

        done = self._each("evidence", [[name] for name in changed], run)
        for res in done:
            for name, (count, reason) in res.unchecked.items():
                print(one_line(f"  WARN source {name!r}: {count} piece(s) of evidence were not compared: {reason}"))
            for key in res.downgraded:
                print(one_line(f"  no longer confirmed, its text changed: {key}"))
            for item in res.superseded:
                print(one_line(f"  superseded: {item}"))
            self._refused("evidence", res.refused)
        if any(res.downgraded for res in done):
            print(one_line(f"  what they said and say now{in_powershell(self.kb_dir)}: uv run scripts/review.py changed --kb {quoted(self.kb_dir)}"))
        return f"moved={sum(r.moved for r in done)} no_longer_confirmed={sum(len(r.downgraded) for r in done)}"

    def _follow(self) -> None:
        """Documents that git renamed or deleted, before their evidence is compared."""
        ctx = self.ctx
        self.followed = done = follow_documents(
            ctx.fs, ctx.codec, ctx.clock, ctx.pack, ctx.check_rows, self.vcs["doc"], self.vcs["code"], kb_dir=self.kb_dir, dump_dir=self.dump_dir,
            leave=self.out, let_go=self.let_go)
        for old, new in sorted(done.renamed.items()):
            print(one_line(f"  renamed: {old} -> {new}"))
        for key in done.deleted:
            print(one_line(f"  deleted, its document is gone (scripts/restore.py brings it back): {key}"))
        for key in done.kept:
            print(one_line(f"  its document is gone, and it stays for a relation written by hand: {key}"))
        for source, path in done.missing:
            print(one_line(f"  WARN source {source!r}: {path} is not there, and no commit says that it was deleted; its row stays"))
        for error in done.errors:
            self.fail("evidence", "", error)
        for source, (gone, had) in done.stopped.items():
            self.fail("documents", source, f"{gone} of its {had} documents are gone at once; nothing was deleted. If that is right, let them go", out=True)

    def ingest(self) -> str:
        ctx, changed = self.ctx, self._changed("ingest")
        if not changed:
            return "nothing changed"

        servers = LocalServers(store=self.readings, fresh=self.full)  # none starts before there is code to ask about
        adapters = make_evidence_adapters(ctx.kb_dir, servers=servers)

        def run(names: list[str]) -> Any:
            res = ingest_sources(
                ctx.fs, ctx.codec, ctx.pack, self.vcs, adapters, kb_dir=self.kb_dir, dump_dir=self.dump_dir,
                source_filter=names, go_on=True, settled=self.known,
            )
            if not res.ok:
                raise ValueError("; ".join(res.errors))
            return res

        with closing(servers):
            done = self._each("ingest", [[name] for name in changed], run)
        for res in done:
            for line in res.told:
                print(one_line(f"  note: {line}"))
            for (source, file), why in res.unread.items():
                self.fail("ingest", source, f"{file} cannot be read: {why}")
            self._refused("ingest", res.refused)
            for source, out in res.lost.items():
                self.emptied = True
                print(f"FAIL ingest source {source!r} gives no text any more, all its files were read: {out} piece(s) were taken out. Look at its folder", file=sys.stderr)
        # A document that was not stored counts like a file that could not be read: its source is read again next time.
        held = [one for res in done for one in res.personal]
        tell_personal(held)
        for source, document in dict.fromkeys((source, document) for source, document, _, _ in held):
            self.fail("ingest", source, f"{document} holds personal data and was not stored")
        tell_cleared(ctx, "update", sum(r.gone for r in done), [key for r in done for key in r.held], always=True, building=True)
        return f"read {self._read(changed)}: chunks={sum(r.chunks_written for r in done)}"

    def _read(self, names: Iterable[str]) -> str:
        return ", ".join(name for name in names if name not in self.out) or "nothing"

    def map(self) -> str:
        ctx = self.ctx
        if self.no_map:
            return "left out (--no-map)"
        readers = [r for r in make_readers() if r.language("x.py") is None]
        why = map_reason(
            self.rows(), ctx.pack, self.vcs["code"], ctx.fs, self.kb_dir,
            lambda path: any(r.language(path) for r in readers), self.out,
        )
        if not why:
            return "not needed: this KB has no map, and no web, Java or PHP code"
        if any(importlib.util.find_spec(name) is None for name in _PARSERS):
            if can_get_parsers():
                raise NeedsParsers
            self.fail("map", "", parser_packages.missing(ROOT, "the map") or "its parsers are missing")
            return why
        failed: list[tuple[str, str]] = []
        code = draw_into_kb(ctx, [], False, "auto", self.full, last=False, leave=self.out, failed=failed)
        for name, reason in dict.fromkeys(failed):
            if name not in self.out:
                self.fail("map", name, reason)
        if code and not failed:
            self.fail("map", "", "see the lines above")
        return why

    def extract(self) -> str:
        ctx, changed = self.ctx, self._changed("extract")
        if not changed:
            return "nothing changed"
        kinds = {str(s["name"]): self._adapter(str(s["kind"])) for s in self._sources()}
        # Rules may amend each other, and designs share ids, across sources: one of them reads its whole kind.
        groups = [
            [n for n, kind in kinds.items() if kind == whole and n not in self.out]
            for whole in ("law", "design") if whole in {kinds[name] for name in changed}
        ]
        groups += [[name] for name in changed if kinds[name] not in ("law", "design")]

        def run(names: list[str]) -> Any:
            res = extract_sources(
                ctx.fs, ctx.codec, ctx.clock, ctx.pack, self.vcs, self.adapters, analyzers=make_code_analyzers(ctx.pack),
                kb_dir=self.kb_dir, dump_dir=self.dump_dir, source_filter=names,
            )
            if not res.ok and not res.nothing_matched:
                raise ValueError("; ".join(res.errors))
            return res

        every = self._each("extract", groups, run)
        for source, file, why in (one for res in every for one in res.unread):
            said = f"{file} cannot be read: {why}"
            if not any((told.source, told.why) == (source, said) for told in self.failures):  # ingest names it too
                self.fail("extract", source, said)
        done = [res for res in every if not res.nothing_matched]
        for res in done:
            for label, items in (
                ("dropped (it was read from another file)", res.dropped), ("unparsed", res.unparsed),
                ("no longer confirmed", res.downgraded), ("its file is gone or moved", res.stranded),
            ):
                for item in items:
                    print(one_line(f"  {label}: {item}"))
            if res.stranded:
                print("  a file moved? uv run scripts/migrate.py --ids --resolve-path <source>:<old>=<new> --apply")
            self._refused("extract", res.refused)
        names = self._read(sorted(name for group in groups for name in group))
        if not done:
            return f"no rule of the pack reads {names}"
        return f"read {names}: nodes={sum(r.nodes_written for r in done)} edges={sum(r.edges_written for r in done)}"

    def _adapter(self, kind: str) -> str:
        spec = self.ctx.pack.evidence_kinds.get(kind)
        return spec.adapter if spec else kind

    def group(self) -> str:
        """The codec itself, not `SoundCodec`: a result that cannot be written is the fault of the algorithm."""
        name, codec, pack = self.ctx.cfg.grouper, self.codec, self.ctx.pack
        if name == NO_GROUPER:
            return "not needed: kb.toml names no algorithm"
        try:
            make_grouper(name)
        except ValueError as exc:  # an algorithm of somebody else's computer: the groups it stored can still be read
            print(one_line(f"  WARN the groups were not calculated anew: {exc}"))
            return "not calculated, and the stored groups stay as they are"
        run = ChildRun(ROOT / "scripts" / "group.py", name, TIME_LIMIT)
        if not self.full and is_current(self.rows(), pack, name, run):
            return f"the groups of {name} are current"
        done = run_grouping(codec, self.dump_dir, pack, self.ctx.check_rows, name, run)
        if not done.ok:
            self.fail("group", "", done.error)
            return ""
        for old, new in done.renamed:
            print(f"  same members under a new key: {old} -> {new}")
        return f"{name}@{done.version}: groups={done.groups} members={done.members}, calculated and not evidence"

    def _database(self) -> str:
        """Makes the search database again when it is not that of the stored rows."""
        ctx = self.ctx
        wanted = compute_fingerprint(ctx.pack.raw_fingerprint, ctx.codec.fingerprint(self.dump_dir))
        what = "the database is up to date"
        if ctx.store.fingerprint() != wanted:
            try:
                res = build_kb(ctx.codec, ctx.store, ctx.clock, self.dump_dir, ctx.pack)
                if res.warning:
                    print(f"WARN build {res.warning}", file=sys.stderr)
                if not res.ok:
                    raise Unsound("; ".join(res.errors or []) or "the database was not built")
            except Exception:
                tell_cleared(ctx, "build")  # no old text may wait for a build that did not come
                raise
            what = f"nodes={(res.counts or {}).get('node', 0)} chunks={(res.counts or {}).get('chunk', 0)}"
        tell_cleared(ctx, "build")
        return what

    def build(self) -> str:
        what = self._database()
        states = self._states({}, "build")
        failed = {name for failure in self.failures if failure.step != "group" for name in failure.source.split(", ")}
        # What cannot be laid to one source may concern each of them.
        save_states(self.readings, {} if "" in failed else {n: state for n, state in states.items() if n not in failed})
        return what

    def check(self) -> tuple[int, str, str]:
        missing = {f.source: f.why for f in self.failures if f.step == "fetch"}
        try:
            results = check_results(self.ctx, unreached=missing)
            for _ in range(_BUILDS_AGAIN):
                if all(result.ok for result in results if result.name == C4):
                    break
                print("note: another command stored rows after the build; the database is made again")
                self._database()
                results = check_results(self.ctx, unreached=missing)
        except Exception as exc:  # noqa: BLE001
            print(f"FAIL check {exc}", file=sys.stderr)
            return 1, "exit 1", "the FAIL lines above need someone"
        self.stale, self.unchecked = sum(r.stale for r in results), sum(r.unchecked for r in results)
        failed, waits = print_checks(self.ctx, results)
        if failed:
            return 1, "exit 1", "the FAIL lines above need someone"
        if waits:
            return 0, "NOT YET", f"{waits} check(s) had nothing to check, every other one passes"
        return 0, "ok", "every check passes"

    def _corrected(self, rows: Rows) -> str:
        """What the tools left alone because a hand had corrected it."""
        ctx, kept = self.ctx, corrected_by_hand(rows)
        proofs = [item for items in kept.values() for item in items]
        changed = {e["row_key"] for e, _ in stale_items(ctx.fs, rows, ctx.pack, self.adapters, proofs, kb_dir=str(ctx.kb_dir))}
        return f"; {len(kept)} item(s) corrected by hand and kept, {len(changed)} of them with a changed original" if kept else ""

    def _to_look_at(self, rows: Rows) -> Iterator[str]:
        """What people or models wrote and whose original changed or is gone: it is kept, and no certain answer uses it."""
        found = changed_rows(self.ctx.fs, rows, self.ctx.pack, self.adapters, kb_dir=self.kb_dir, limit=_SHOWN)
        if not found.rows:
            return
        yield f"need a look, their original changed or is gone: {len(found.rows) + found.more}"
        for row in found.rows:
            yield one_line(f"  {row.row_key}: {row.pieces[0].why}")
        if found.more:
            yield f"  and {found.more} more"
        yield f"  all of them{in_powershell(self.kb_dir)}: uv run scripts/review.py changed --kb {quoted(self.kb_dir)}"

    def left(self) -> Iterator[str]:
        ctx = self.ctx
        rows = self.rows()
        if said := document_report(self.hashes, file_hashes(rows), self.followed):
            yield said
            yield from self._to_look_at(rows)
        if said := what_waits(rows, ctx.pack).said:
            yield f"to read: {said} -> skill add-source"
        statuses = source_status(rows, ctx.pack, self.vcs["code"], ctx.fs, self.kb_dir, self.out, ctx.cfg.own_reader)
        gaps, _ = fillable_gaps(rows, ctx.pack, load_open_calls(ctx.fs, self.kb_dir), statuses)
        left = what_is_left(rows, statuses, len(gaps), self.stale, unchecked_imports(rows, ctx.pack))
        yield (
            f"left for a person or a model: open gaps {left.open_gaps} ({left.for_model} a model may fill),"
            f" unreviewed rows {left.unreviewed}, stale evidence {left.stale}"
            f"{f', evidence that could not be checked {self.unchecked}' if self.unchecked else ''}"
            f"{self._corrected(rows)}"
        )
        if self.failures:
            yield f"NOT UP TO DATE, {len(self.failures)} failed; the rest is stored, and these keep the rows they had:"
        for failure in self.failures:
            source = "" if not failure.source or ", " in failure.source else f" --source {quoted(failure.source)}"
            shows = _SHOWS_MORE[failure.step].format(kb=quoted(self.kb_dir), source=source, name=quoted(failure.source))
            yield f"  {failure.source or 'the KB'} ({failure.step}): {failure.why} | more{in_powershell(self.kb_dir, failure.source or 'kb')}: uv run {shows}"
        if said := already_public(ctx.kb_dir):
            yield said


STEPS = ("fetch", "evidence", "ingest", "map", "extract", "group", "build")


def run_steps(update: Update) -> int:
    for number, name in enumerate(STEPS):
        started, before = time.monotonic(), len(update.failures)
        step: Callable[[], str] = getattr(update, name)
        try:
            what = step()
        except (NeedsParsers, SourceUnreachableError):
            raise
        except Exception as exc:  # noqa: BLE001
            if not isinstance(exc, Unsound) and name in ("evidence", "ingest", "map", "extract", "group"):
                what = ""
                update.fail(name, "", str(exc) or type(exc).__name__)
            else:
                print(f"FAIL {name} {exc}", file=sys.stderr)
                print(f"[{name}] exit 1, {time.monotonic() - started:.1f} s", flush=True)
                print(
                    f"STOPPED at {name}: the KB itself is not sound. Stored: {', '.join(STEPS[:number]) or 'nothing'}."
                    f" Not run: {', '.join((*STEPS[number + 1:], 'check'))}.", file=sys.stderr,
                )
                return 1
        failed = len(update.failures) - before
        took = f"{time.monotonic() - started:.1f} s"
        print(f"[{name}] {f'{failed} FAILED' if failed else 'ok'}, {took}{': ' + what if what else ''}", flush=True)
    started = time.monotonic()
    code, how, what = update.check()
    print(f"[check] {how}, {time.monotonic() - started:.1f} s: {what}", flush=True)
    for line in update.left():
        print(line)
    if line := waiting_line(update.rows(), Limits()):
        print(mask_values(line))
    if update.emptied:
        return GIVES_NONE_NOW
    if update.failures:
        return exit_4(SOURCE_NOT_READ) if update.failures[0].step == "fetch" else 1
    return code


def can_get_parsers() -> bool:
    if os.environ.get(_AGAIN) or parser_packages.missing(ROOT, "the map"):
        return False
    return on_path("uv") is not None or parser_packages.environment(ROOT) is not None


def _with_parsers(argv: list[str]) -> int:
    """Start again with the parser packages."""
    print("the map needs its parsers: starting again with them", flush=True)
    command, env = parser_packages.start(ROOT, on_path("uv") or "", str(Path(__file__).resolve()))
    return subprocess.run([*command, *argv], env={**env, _AGAIN: "1"}, check=False).returncode


def _follow_folders(kb: str) -> None:
    """Writes the new place of a source whose folder was moved inside its repository; what is not clear is only named."""
    ctx = load_kb_context(kb, sources="skip")
    with ctx.codec.look(str(ctx.dump_dir)) as look:
        rows = look.everything()
    for gone in folders_moved(ctx.fs, rows, ctx.pack, make_vcs_by_kind()["code"], lambda place: may_read(ctx.kb_dir, Path(place)), kb_dir=str(ctx.kb_dir)):
        row, name = gone.source, gone.source["name"]
        settings = json.loads(row["settings_json"] or "{}")
        if gone.new:
            absolute = os.path.isabs(row["location"])
            place = (gone.new if absolute else os.path.relpath(gone.new, ctx.kb_dir)).replace("\\", "/")
            if before := repository_in(row):
                kept, _ = place_to_keep(ctx.cfg.identity, *repository_of(Path(gone.new)), before, None)
                settings = {k: v for k, v in settings.items() if k != REPOSITORY} | ({REPOSITORY: kept} if kept else {})
            done = record_row(ctx.codec, str(ctx.dump_dir), ctx.pack, ctx.check_rows, "source", {
                **row, "location": place, "settings_json": json.dumps(settings, ensure_ascii=False, sort_keys=True)})
            if done.ok:
                print(one_line(f"source {name!r}: its folder was moved, {row['location']} -> {place}; its rows stay"))
                continue
            print(one_line(f"WARN source {name!r}: its folder was moved to {place}, and that was not written: {done.error}"))
        own = {k: v for k, v in settings.items() if k != REPOSITORY}
        more = f" --settings {quoted(json.dumps(own, ensure_ascii=False))}" if own else ""
        print(one_line(f"source {name!r}: its folder is gone, and nothing was changed. Its files went to {', '.join(gone.places[:3])}. Name the one that is right:"))
        print(f"  uv run scripts/add_source.py {quoted(name)} {quoted(gone.places[0])} --kind {quoted(row['kind'])}{more} --move --kb {quoted(kb)}")


@closes_snapshots("update")
@telling_slow_files("update")
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_kb_option(parser)
    parser.add_argument("--full", action="store_true", help="read unchanged sources again too")
    parser.add_argument("--no-map", action="store_true", help="leave the map as it is")
    parser.add_argument("--let-documents-go", action="append", default=[], metavar="SOURCE", help="delete the rows of its documents that are gone, however many")
    args = parser.parse_args(argv)
    started = time.monotonic()
    try:
        _follow_folders(args.kb)
        unreached: dict[str, str] = {}
        ctx = load_kb_context(args.kb, unreached=unreached, left_out_at_length=True)
    except SourceUnreachableError:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL update {exc}; nothing was changed", file=sys.stderr)
        return 1
    print(f"[load] ok, {time.monotonic() - started:.1f} s: sources read at their latest commit", flush=True)
    keep_push_check(ctx.kb_dir)
    try:
        return run_steps(Update(ctx, args.full, args.no_map, unreached, args.let_documents_go))
    except NeedsParsers:
        close_snapshots()
        return _with_parsers(list(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    raise SystemExit(main())
