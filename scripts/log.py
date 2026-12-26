"""CLI: uv run scripts/log.py init [--kb FOLDER] [--name NAME]        make your private work log; asks in a terminal
     uv run scripts/log.py add TYPE LINE ... [--day YYYY-MM-DD]     write lines into the file of a day
     uv run scripts/log.py learn HAPPENED NEXT --project P --when W [--files F,F] [--corrects ID]   an AI stores one lesson that is found at once
     uv run scripts/log.py index                                    turn the lines into rows
     uv run scripts/log.py confirm ID ...                           you confirm lines that an AI wrote; asks in a terminal
     uv run scripts/log.py ask [WORDS] [--type T] [--project P] [--when last-week] [--open] [--due-within N]
     uv run scripts/log.py lessons [WORDS] [--files F,F] [--project P]   what was learned about the work at hand, at most three
     uv run scripts/log.py share ID --to KB                         one lesson goes into the log of another KB; asks unless that one is private and yours
     uv run scripts/log.py collect [--day D | --since D] [--write]  your own commits as lines, from the clones of `repos`
     uv run scripts/log.py repos add FOLDER | list | remove NAME     the clones it may look into; add asks unless a KB on your list reads the clone already
     uv run scripts/log.py report [--day D | --week W] [--check FILE]   the lines of a day or a week, or the check of a text about them

The work log: one file per day in the folder `log` of a knowledge base with the pack work-log. See docs/work-log.md.
Without --kb the log is the one that `init` made.

Exit codes: 0 done, 1 nothing was written into the knowledge base, or a text did not pass --check, 2 wrong use, 4 a person has to do or allow it first,
5 some lines were left out and named, the others are in.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import random
import re
import sys
import tempfile
import unicodedata
from collections.abc import Iterator, Mapping
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._python import stop_if_too_old  # noqa: E402

stop_if_too_old("log", packages=True)  # before an import that such a Python cannot do

from kagkit.adapters.ai_session import NAMES, session_here  # noqa: E402
from kagkit.adapters.log_rows import LogRows, keep_seen, not_seen, states  # noqa: E402
from kagkit.adapters.own_log import OwnLog, OwnRepo, Remotes, read_own_log, remotes_around, write_own_log  # noqa: E402
from kagkit.adapters.peers import read_identity, read_list  # noqa: E402
from kagkit.adapters.program import as_commands_for  # noqa: E402
from kagkit.adapters.push_answers import AnswersOfThisUser  # noqa: E402
from kagkit.adapters.system.kind import windows_paths  # noqa: E402
from kagkit.adapters.system.owner import files_have_owners  # noqa: E402
from kagkit.adapters.store.sqlite_store import SqliteStore  # noqa: E402
from kagkit.adapters.vcs.own_clone import OwnClone, address_in, changed_since, top_of  # noqa: E402
from kagkit.adapters.vcs.public_remote import AnonymousQuestion  # noqa: E402
from kagkit.adapters.vcs.push_hook import GitPushHook  # noqa: E402
from kagkit.adapters.vcs.questions import open_questions  # noqa: E402
from kagkit.adapters.vcs.trust import in_powershell, quoted, shown, spelled  # noqa: E402
from kagkit.application.build_uc import build_kb  # noqa: E402
from kagkit.application.log_add_uc import SaidAlready, add_lines, confirm_line, holds_already, known_lines, to_confirm  # noqa: E402
from kagkit.application.log_commits_uc import collect, look_up  # noqa: E402
from kagkit.application.log_index_uc import CannotIndex, Indexed, NeedsIdWrite, index_log, log_folder, not_indexed, source_of  # noqa: E402
from kagkit.application.push_check_uc import open_to_others  # noqa: E402
from kagkit.application.sources import own_sources, resolve_source  # noqa: E402
from kagkit.application.view_uc import open_view  # noqa: E402
from kagkit.domain.answer_schema import validate_ai_response_against_packet  # noqa: E402
from kagkit.domain.asked_dates import is_lookback  # noqa: E402
from kagkit.domain.derived import compute_fingerprint  # noqa: E402
from kagkit.domain.lesson_files import LESSONS  # noqa: E402
from kagkit.domain.lesson_fit import same_file  # noqa: E402
from kagkit.domain.log_lessons import (  # noqa: E402
    Lessons,
    clusters as lesson_clusters,
    files_of,
    fitting,
    names_a_place,
    render as render_lessons,
    render_clusters,
    render_index,
)
from kagkit.domain.log_lines import AGENT, DECISION, DONE, GIT, HEADINGS, LESSON, PERSON, TODO, WrongLine, completed, given_line, is_day, shared, type_named  # noqa: E402
from kagkit.domain.log_report import Reported, problems_of, render, week_of  # noqa: E402
from kagkit.domain.model import Rows, SourceUnreachableError, StoreDivergedError, StoreUnreadableError  # noqa: E402
from kagkit.domain.peers import PRIVATE, PUBLIC, problem_with  # noqa: E402
from kagkit.domain.personal_data import find_personal, looks_like  # noqa: E402
from kagkit.domain.row_hash import passed_by_person  # noqa: E402
from kagkit.domain.who_wrote import sealed  # noqa: E402
from scripts import answer as answer_script  # noqa: E402
from scripts import init as init_script  # noqa: E402
from scripts import peers as peers_script  # noqa: E402
from scripts._filters import calendar_of  # noqa: E402
from scripts._terminal import somebody_there  # noqa: E402
from scripts._wiring import (  # noqa: E402
    KBContext,
    add_kb_option,
    closes_snapshots,
    kb_or_exit,
    load_kb_context,
    make_evidence_adapters,
    make_history,
    make_vcs_by_kind,
    make_view,
)
from scripts.push_check import agrees, keep_push_check, missing_push_check  # noqa: E402

ONLY_A_PERSON, PARTLY = 4, 5
SHOWN = 3  # lessons at once: they are read in the middle of other work
PACK, NAME = "packs/work-log", "work"
_FACTS = tuple(kind for kind in HEADINGS if kind != LESSON)  # a lesson says how to work; it comes when lessons are asked for
_ANSWER_LEFT_OUT = "- 맞지만 자리가 없어 뺀 것:"  # how the answer begins its own count
_LETTERS = "abcdefghijkmnpqrstuvwxyz23456789"  # without those that look alike
_GENERIC_STEMS = frozenset({"init", "__init__", "main", "index", "test", "tests", "utils", "common", "config", "types", "models", "app", "cli"})


class AskAPerson(Exception):
    """Only a person in a terminal can go on from here, unless `needs_terminal` is False."""

    def __init__(self, message: str, *, needs_terminal: bool = True) -> None:
        super().__init__(message)
        self.needs_terminal = needs_terminal


def new_line_id() -> str:
    return "".join(random.choices(_LETTERS, k=4))


@contextlib.contextmanager
def _for_me_alone() -> Iterator[None]:
    """Whatever is made meanwhile can be read by this user only."""
    before = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(before)


def _command(*words: str) -> str:
    said = as_commands_for(ROOT, "uv run scripts/log.py")
    for word in words:
        said += f" {quoted(word)}"
    return said


# ---- init ---------------------------------------------------------------------------------------


def _there(folder: Path, name: str | None) -> str:
    """The name of the log that lies in this folder already. Raises when something else does."""
    who = read_identity(folder)
    ctx = load_kb_context(str(folder), sources="skip")
    source_of(Rows.empty(), ctx.pack)
    if who.visibility != PRIVATE or not (who.id and who.name):
        raise CannotIndex(as_commands_for(ROOT, (
            f"{folder} does not say that it is private, or has no name: uv run scripts/peers.py name --name <name> --visibility private --kb "
            f"{quoted(str(folder))}")))
    if name not in (None, who.name):
        raise CannotIndex(f"the knowledge base in {folder} is called {who.name}; leave --name out")
    return who.name


def _init(kb: str | None, name: str | None) -> int:
    folder = (Path(kb).expanduser() if kb else Path.home() / "anchorwiki" / "work").resolve()
    if not str(folder).isprintable():
        raise CannotIndex("the path of this folder has characters that cannot be shown; choose another one")
    there = (folder / "kb.toml").exists()
    if there:
        name = _there(folder, name)
    elif folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise CannotIndex(f"{folder} is not empty and holds no knowledge base; name another folder with --kb")
    name = name or NAME
    if problem := problem_with("name", name):
        raise CannotIndex(problem)
    if other := next((e.path for e in read_list() if e.name == name and Path(e.path).resolve() != folder), ""):
        raise CannotIndex(f"another knowledge base is on your list as {name}: {other}; choose another name with --name")

    again = _command("init", *(["--kb", str(folder)] if kb else []), *(["--name", name] if name != NAME and not there else []))
    nobody = f"only a person can say yes to this. Ask the user to run it themselves in a terminal window{in_powershell(str(folder))}: {again}"
    before = read_own_log().kb
    moves = f"\n지금 일지 {before}은(는) 그대로 두고, 앞으로는 여기에 적습니다.\nYour present log {before} stays as it is; from now on lines go here." if before not in ("", name) else ""
    yes = _agrees(
        f"{folder}\n"
        f"이 폴더{'에 있는 일지를 다시 쓸까요' if there else '에 나만 읽을 수 있는 작업 일지를 만들까요'}? 내가 한 일, 결정, 미룬 일, 교훈이 이 컴퓨터에만 저장됩니다.\n"
        f"{'Use the work log in this folder' if there else 'Make a work log in this folder that only you can read'}? "
        f"What you did, decided, put off and learned is stored on this computer only.{moves}")
    if not yes:
        raise AskAPerson(nobody if yes is None else "nothing was made")
    remotes = remotes_around(folder)
    if remotes.names and not _agrees(
        f"\n이 폴더는 원격 저장소가 있는 git 저장소 안에 있습니다: {spelled(', '.join(remotes.names))}\n"
        "push하면 그 저장소를 읽을 수 있는 사람은 누구나 일지를 읽습니다. 그래도 여기에 둘까요?\n"
        "This folder lies in a git repository with a remote. After a push, whoever can read that repository can read your log. Keep it here?"
    ):
        raise AskAPerson("nothing was made: name a folder outside of that repository with --kb")
    return _make(folder, name, there, remotes)


def _make_by_itself() -> None:
    """The first line makes the log: private, on this computer, in the usual folder, and nowhere a push could reach."""
    folder = (Path.home() / "anchorwiki" / "work").resolve()
    if folder.exists() or remotes_around(folder).names or any(e.name == NAME for e in read_list()):
        raise AskAPerson(f"there is no work log yet, and {folder} or its name is taken or lies in a repository with a remote. "
                         f"Ask the user to run this themselves in a terminal window: {_command('init')}")
    if _make(folder, NAME, False, remotes_around(folder)):
        raise CannotIndex(f"the work log could not be made in {folder}")


def _make(folder: Path, name: str, there: bool, remotes: Remotes) -> int:
    if not there and (code := init_script.main(["--pack", PACK, "--kb", str(folder), "--name", name, "--visibility", PRIVATE])):
        return code
    (folder / "log").mkdir(exist_ok=True)
    if files_have_owners():
        for place in (folder, folder / "log"):
            place.chmod(place.stat().st_mode & 0o700)
    if code := peers_script.main(["add", str(folder)]):
        return code
    if there and remotes.repository:
        _look_at_pushes(folder, asks=False)
    write_own_log(replace(read_own_log(), kb=name, remotes=remotes.mark))
    print(f'ok log init {folder} as {name}; next: {_command("add", "done", "[project] what you did")}')
    return 0


# ---- the KB of the other verbs ------------------------------------------------------------------


def _open(kb: str | None, asks: bool = False, makes: bool = False) -> KBContext:
    own = read_own_log()
    if kb is None and makes and not own.kb:
        _make_by_itself()
        own = read_own_log()
    if kb is None:
        if not own.kb:
            raise AskAPerson(
                f"there is no work log yet; the first line makes it: {_command('add', 'done', '[project] what you did')}",
                needs_terminal=False,
            )
        kb = kb_or_exit("log", f"@{own.kb}")
    ctx = load_kb_context(kb, sources="skip")
    if ctx.cfg.identity.visibility != PRIVATE:
        raise CannotIndex(as_commands_for(ROOT, (
            "a work log goes only into a knowledge base that says it is private: uv run scripts/peers.py name --visibility private --kb <dir>")))
    remotes = remotes_around(Path(ctx.kb_dir))
    if remotes.repository:  # which may have been made after the log, and before anybody is asked about its remote
        _look_at_pushes(Path(ctx.kb_dir), asks)
    if remotes.names and remotes.mark != own.remotes:
        raise AskAPerson(
            f"{ctx.kb_dir} lies in a git repository with a remote ({spelled(', '.join(remotes.names))}), and whoever reads that reads the log. "
            f"Ask the user to say yes to it themselves in a terminal window{in_powershell(str(ctx.kb_dir))}: {_command('init', *['--kb', str(ctx.kb_dir)])}")
    return ctx


def _look_at_pushes(folder: Path, asks: bool) -> None:
    """Asking writes nothing, so it only says that the push check is missing; every other verb puts it in."""
    if not asks:
        keep_push_check(folder)
    elif (said := missing_push_check(folder)).startswith("WARN"):
        print(said, file=sys.stderr)


def _clones() -> list[OwnClone]:
    return [OwnClone(r.name, r.folder, r.emails, r.tickets) for r in read_own_log().repos]


def _a_person_there() -> bool:
    """A terminal that no AI tool started: such a tool can open one of its own and answer in it."""
    return somebody_there() and not session_here()


def _agrees(question: str) -> bool | None:
    """The answer of a person; None when nobody is there to ask."""
    return agrees(question) if _a_person_there() else None


def _session(ctx: KBContext) -> str:
    """The AI session that writes now, as this knowledge base keeps it; "" where no tool says it."""
    return sealed(ctx.cfg.identity.id, session_here())


def _folder(ctx: KBContext) -> Path:
    return Path(log_folder(ctx.fs, ctx.codec, ctx.pack, kb_dir=str(ctx.kb_dir), dump_dir=str(ctx.dump_dir)))


def _sync_store(ctx: KBContext) -> str:
    """Keep persistent kb.db aligned with dumps after indexing so C4_store_fresh passes; returns error text on failure."""
    try:
        stored = ctx.store.fingerprint()
    except StoreUnreadableError:
        stored = None
    with ctx.codec.look(str(ctx.dump_dir)) as seen:
        expected = compute_fingerprint(ctx.pack.raw_fingerprint, seen.mark())
    if stored == expected:
        return ""
    try:
        res = build_kb(ctx.codec, ctx.store, ctx.clock, str(ctx.dump_dir), ctx.pack)
        return "" if res.ok else "; ".join(res.errors or ["rebuild failed"])
    except StoreDivergedError as exc:
        return str(exc)


def _index(ctx: KBContext, *, write_ids: bool = False) -> tuple[Indexed, str]:
    folder = _folder(ctx)
    before = states(folder)
    done = index_log(
        ctx.fs, ctx.codec, ctx.pack, ctx.check_rows, make_vcs_by_kind(ctx.kb_dir), make_evidence_adapters(ctx.kb_dir),
        kb_dir=str(ctx.kb_dir), dump_dir=str(ctx.dump_dir), new_id=new_line_id,
        look_up=lambda lines, known: look_up(lines, _clones(), known), today=_today(ctx).isoformat(),
        write_ids=write_ids)
    left_out: dict[str, list[int]] = {day: [0] for day in done.unread}
    for wrong in done.wrong:
        left_out.setdefault(wrong.doc, []).append(wrong.line)
    keep_seen(ctx.kb_dir, folder, {} if done.refused else before, ctx.dump_dir, left_out)
    return done, _sync_store(ctx)


@contextlib.contextmanager
def _rows(ctx: KBContext) -> Iterator[LogRows]:
    """The rows as the answer reads them: the view that it keeps, not the dumps."""
    with tempfile.TemporaryDirectory(prefix="kag-view-") as folder:
        stores, cache, notes = make_view(ctx.cfg, ctx.kb_dir, Path(folder))
        view, errors = open_view(
            ctx.fs, ctx.codec, ctx.clock, ctx.pack, make_vcs_by_kind(ctx.kb_dir), make_evidence_adapters(ctx.kb_dir), kb_dir=str(ctx.kb_dir),
            dump_dir=str(ctx.dump_dir), stores=stores, notes=notes, cache=cache, latest_sources=ctx.snapshotted, history=make_history(), peers=ctx.peers)
        if view is None:
            raise CannotIndex("; ".join(errors))
        if not isinstance(view.full, SqliteStore):  # the log keeps its rows beside those of the wiki, in one file of SQLite
            raise CannotIndex("the log can only be searched in a wiki that is kept in SQLite")
        yield LogRows(Path(view.full.db_path))


def _collect(ctx: KBContext, args: argparse.Namespace) -> int:
    """Own commits of some days as lines; nobody has to trust them, each one names its commit."""
    clones = _clones()
    if not clones:
        raise AskAPerson(f"no folder is named yet. Ask the user to run this themselves in a terminal window: {_command('repos', 'add', '<folder>')}")
    now = _today(ctx)
    first, last = args.since or args.day or now, now if args.since else args.day or now
    if first > now:
        raise CannotIndex(f"{first} is still to come")
    ids, shas = known_lines(ctx.fs, ctx.codec, ctx.pack, kb_dir=str(ctx.kb_dir), dump_dir=str(ctx.dump_dir))
    found = collect(clones, first.isoformat(), last.isoformat(), ids=ids, shas=shas)
    for said in found.left_out:
        print(f"left out: {shown(said, 400)}", file=sys.stderr)
    for day, lines in sorted(found.lines.items()):
        rows = [completed(line, GIT, line_id) for line, line_id in lines]
        if args.write:
            add_lines(
                ctx.fs, ctx.codec, ctx.pack, kb_dir=str(ctx.kb_dir), dump_dir=str(ctx.dump_dir), doc=f"{day}.md", kind=DONE,
                given=[replace(line, line_id=line_id) for line, line_id in lines], by=GIT, new_id=new_line_id)
        else:
            print("\n".join([f"{day}:", *rows]))
    count = sum(map(len, found.lines.values()))
    print(f"{'ok' if not found.left_out else 'PARTLY'} log collect: {count} new commit(s) {'written' if args.write else 'found; nothing was written, --write does it'}, "
          f"{found.there} known, {len(found.left_out)} left out")
    code = _tell(*_index(ctx)) if args.write and count else 0
    return code or (PARTLY if found.left_out else 0)


def _tell(done: Indexed, sync_error: str = "") -> int:
    for doc, number, line_id in done.new_ids:
        print(f"{doc}:{number}: ^{line_id} was written at its end")
    for wrong in done.wrong:
        more = "; the line was left out, and the value still stands in the file" if wrong.hidden else ""
        print(f"{wrong.doc}:{wrong.line}: {wrong.why}{more}", file=sys.stderr)
    for doc, number, sha in done.moved:
        print(f"note {doc}:{number}: its commit is {sha} now; the line may keep the old one")
    for doc in done.unread:
        print(f"{doc}: cannot be read as UTF-8 text; left out", file=sys.stderr)
    for said in done.refused:
        print(said, file=sys.stderr)
    for names in done.alike:
        print(f"note projects {names}: they differ only in letter case, so --project finds one of them")
    for name in done.skipped:
        print(f"note {name} is no day like 2026-12-14.md; skipped")
    for node in done.gone:
        key = f"node:{node}"
        print(as_commands_for(ROOT, (
            f"note {node}: its line is not in the log any more. The row stays and is not shown as current; "
            f"to take it out{in_powershell(key)}: uv run scripts/delete.py {quoted(key)} --reason TEXT --apply")))
    for key in done.kept:
        print(f"note {key}: its line does not say this any more; the row stays, because it was reviewed")
    left = len(done.wrong) + len(done.unread) + len(done.refused)
    changed = f"{done.rows} row(s) written, {done.removed} removed" if done.rows or done.removed else "nothing to change"
    print(f"{'ok' if done.whole and not sync_error else 'PARTLY'} log index: {done.lines} line(s) in, {left} left out; {changed}")
    if sync_error:
        print(as_commands_for(ROOT, f"FAIL log: derived store (kb.db) could not be rebuilt ({shown(sync_error, 200)}); run uv run scripts/build.py --kb <dir>"), file=sys.stderr)
        return 1
    return 0 if done.whole else PARTLY


# ---- add and confirm ----------------------------------------------------------------------------


def _add(ctx: KBContext, kb: str, kind: str, texts: list[str], on: date | None) -> int:
    """A line that does not say who wrote it is by an AI, unless a person in a terminal says it is their own."""
    now = _today(ctx)
    if on and on > now:
        raise CannotIndex(f"{on} is still to come; nothing was written")
    day = (on or now).isoformat()
    given = []
    for number, text in enumerate(texts, start=1):
        try:
            given.append(given_line(kind, text))
        except WrongLine as exc:
            raise CannotIndex(f"line {number}: {exc}; nothing was written") from None
    if any(line.by == GIT for line in given):
        raise CannotIndex("nobody writes by: git by hand; leave it out")
    by = AGENT
    if own := [line for line in given if line.by == PERSON or not line.by and _a_person_there()]:
        yes = _agrees("\n".join([
            *(line.text for line in own), "이 줄을 직접 적으셨습니까? AI가 적은 줄이면 N을 누르고 by: agent 를 붙이세요.",
            "Did you write this yourself? If an AI did, answer N and add by: agent."]))
        if not yes:
            raise AskAPerson("nothing was written: only a person in a terminal can say that a person wrote a line; an AI leaves by: person out")
        by = PERSON
    rows = add_lines(
        ctx.fs, ctx.codec, ctx.pack, kb_dir=str(ctx.kb_dir), dump_dir=str(ctx.dump_dir), doc=f"{day}.md", kind=kind, given=given, by=by,
        new_id=new_line_id, session=_session(ctx))
    for row in rows:
        print(row)
    print(f"ok log add: {len(rows)} line(s) in {day}.md below {HEADINGS[kind]}; next: {_command('index')}")
    if files := list(dict.fromkeys(name for line in given for value in line.keys.get("files", ()) for name in _comma(value))):
        _show_lessons(ctx, kb, files, "", None, SHOWN)
    return 0


def _sync_fail(ctx: KBContext, sync_error: str) -> str:
    return as_commands_for(
        ROOT,
        f"derived store (kb.db) could not be rebuilt ({shown(sync_error, 200)}); run uv run scripts/build.py --kb {quoted(str(ctx.kb_dir))}",
    )


def _learn(ctx: KBContext, kb: str, args: argparse.Namespace) -> int:
    """One lesson of an AI, written and indexed. Nobody is asked, so it is never more than unconfirmed, and nothing in it passes for another key."""
    said = " -> ".join(" ".join(part.split()) for part in (args.happened, args.next))
    keys = {"when": " ".join(args.when.split()), "files": ", ".join(args.files), "corrects": f"^{args.corrects.removeprefix('^')}" if args.corrects else ""}
    keys = {key: value for key, value in keys.items() if value}
    text = f"[{args.project}] {said} ({', '.join(f'{key}: {value}' for key, value in keys.items())})"
    if found := find_personal(text, ctx.cfg.personal.patterns):
        raise CannotIndex(f"it holds what {looks_like(found[0].kind)}; nothing was written. Say it without that")
    try:
        line = given_line(LESSON, text)
    except WrongLine as exc:
        raise CannotIndex(f"{exc}; nothing was written") from None
    if (line.said, line.keys) != (unicodedata.normalize("NFC", said), {key: (unicodedata.normalize("NFC", value),) for key, value in keys.items()}):
        raise CannotIndex("a text holds a key like `by:` in parentheses or behind a comma; nothing was written. Say it in plain words")
    doc = f"{_today(ctx).isoformat()}.md"
    try:
        row = add_lines(
            ctx.fs, ctx.codec, ctx.pack, kb_dir=str(ctx.kb_dir), dump_dir=str(ctx.dump_dir), doc=doc, kind=LESSON, given=[line], by=AGENT,
            new_id=new_line_id, once=True, session=_session(ctx))[0]
    except SaidAlready as exc:
        _, sync_error = _index(ctx)  # it may have been written by hand and be in no row yet
        if sync_error:
            raise CannotIndex(_sync_fail(ctx, sync_error))
        out = "" if _stored(ctx, exc.line.node) else ", and it was taken out or cannot be read"
        print(f"ok log learn: nothing stored, {exc}{out}: {shown(exc.line.said, 300)}")
        return 0
    line_id = row.rpartition("^")[2]
    done, sync_error = _index(ctx)
    if sync_error:
        raise CannotIndex(_sync_fail(ctx, sync_error))
    node = f"log.{doc[:10]}.{line_id}"
    if not _stored(ctx, node):
        raise CannotIndex(f"^{line_id} stands in {doc} and is not found yet: {'; '.join(done.refused) or 'see'} {_command('index')}")
    left = len(done.wrong) + len(done.unread)
    more = f"; {left} other line(s) of the log are left out, see {_command('index')}" if left else ""
    key = f"node:{node}"
    print(as_commands_for(ROOT, (
        f"ok log learn: ^{line_id} stored in {doc}, 미확인{more}; to take it out{in_powershell(key)}: "
        f"uv run scripts/delete.py {quoted(key)} --reason TEXT --apply --kb {quoted(kb)}")))
    return 0


def _stored(ctx: KBContext, node: str) -> bool:
    with ctx.codec.look(str(ctx.dump_dir), "node") as unit:
        return unit.get("node", (node,)) is not None


def _confirm(ctx: KBContext, ids: list[str]) -> int:
    if not _a_person_there():
        raise AskAPerson(f"only a person confirms a line. Ask the user to run this themselves in a terminal window: {_command('confirm', *ids)}")
    _, sync_error = _index(ctx)  # so that the rows say what the lines say now
    if sync_error:
        raise CannotIndex(_sync_fail(ctx, sync_error))
    kb = {"kb_dir": str(ctx.kb_dir), "dump_dir": str(ctx.dump_dir)}
    asked = to_confirm(ctx.fs, ctx.codec, ctx.pack, ids=[i.removeprefix("^") for i in ids], **kb)
    left = 0
    for one in asked:
        if one.needs_nobody:
            print(f"^{one.line_id}: nothing to confirm, it is {one.grade}")
            continue
        if one.by_an_ai:
            print(f"^{one.line_id}: 지금은 다른 AI가 확인한 줄입니다. So far another AI confirmed this line, no person.")
        for line in one.lines:
            print(f"{line.doc}:{line.number}: " + "\n  ".join(map(spelled, line.text.splitlines())))
        print(f"이 줄이 맞으면 {one.line_id} 를 그대로 입력하세요. Type {one.line_id} if this is right: ", end="", flush=True)
        if sys.stdin.readline().strip().removeprefix("^") != one.line_id:
            print(f"\n^{one.line_id} was not confirmed")
            left += 1
        elif why := confirm_line(ctx.codec, ctx.clock, kb["dump_dir"], ctx.pack, ctx.check_rows, one):
            raise CannotIndex(why)
        else:
            print(f"ok ^{one.line_id} is confirmed")
    if left < len(asked):
        sync_code = _tell(*_index(ctx))  # what a confirmed line ties, and what it ended
        return ONLY_A_PERSON if left else sync_code
    return ONLY_A_PERSON if left else 0


# ---- ask and report -----------------------------------------------------------------------------


def _types(text: str) -> tuple[str, ...]:
    kinds = tuple(type_named(part) for part in text.split(","))
    if not all(kinds):
        raise argparse.ArgumentTypeError(f"one or more of: {', '.join(HEADINGS)}")
    return kinds


def _day(text: str) -> date:
    if not is_day(f"{text}.md"):
        raise argparse.ArgumentTypeError("a day like 2026-12-14")
    return date.fromisoformat(text)


def _today(ctx: KBContext) -> date:
    return calendar_of(None, ctx.cfg.timezone, ctx.clock.now()).now.date()


def _say_not_indexed(ctx: KBContext) -> None:
    """Asking writes nothing, so what the rows do not hold yet is only told."""
    try:
        folder = _folder(ctx)
        days, left = not_seen(ctx.kb_dir, folder, ctx.dump_dir)

        def there(ids: list[str]) -> set[str]:
            with _rows(ctx) as rows:
                return set(rows.nodes(ids))

        left = sorted([*left, *not_indexed(ctx.fs, str(folder), days, there)])
    except CannotIndex as exc:
        print(f"WARN log: {exc}", file=sys.stderr)
        return
    if left:
        print(f"WARN log: {len(left)} line(s) are not in this answer yet ({', '.join(left[:5])}{', ...' if len(left) > 5 else ''}): {_command('index')}", file=sys.stderr)


def _conditions(args: argparse.Namespace, today_is: date, status: str = "open") -> list[str]:
    """The options of `ask` as those of answer.py."""
    kinds, wheres = args.type or (), []
    if args.project:
        wheres.append(f"project = {unicodedata.normalize('NFC', args.project)}")
    if args.when:
        if is_lookback(args.when):
            wheres.append(f"day >= {args.when}")
            wheres.append(f"day <= {today_is.isoformat()}")
        else:
            wheres.append(f"day = {args.when}")
    if args.since:
        wheres.append(f"day >= {args.since}")
    if args.until:
        wheres.append(f"day <= {args.until}")
    out: list[str] = []
    if args.due_within is not None:  # `3d` of a filter lies in the past
        kinds = kinds or (TODO,)
        wheres.append(f"due <= {(today_is + timedelta(days=args.due_within)).isoformat()}")
    if args.open and kinds == (DECISION,):
        out += ["--state", "open"]
    elif args.open or args.due_within is not None:
        wheres.append(f"status = {status}")
    if kinds:
        out += ["--type", ",".join(kinds)]
    for where in wheres:
        out += ["--where", where]
    if not args.words and (kinds or wheres):
        out += ["--sort", "due"] if args.due_within is not None else ["--sort", "day", "--desc"]
    return out


@contextlib.contextmanager
def _only_with(words: str, limit: int) -> Iterator[list[str]]:
    """Options for answer.py that find what holds the words. Every line is tied to its project, so with the ties all of it would come."""
    plan = {"question": words, "steps": [
        {"op": "Seed", "args": {"text": words, "limit": limit}, "out": "s1"}, {"op": "Output", "args": {"vars": ["s1"]}, "out": "out"}]}
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "plan.json"
        file.write_text(json.dumps(plan), encoding="utf-8")
        yield ["--plan", str(file)]


def _say_what_open_leaves_out(ctx: KBContext, kb: str, args: argparse.Namespace) -> None:
    """A decision has no status, and a line may have been ended by one that nobody confirmed."""
    asked = argparse.Namespace(**{**vars(args), "words": ""})
    now = _today(ctx)

    def lines(given: list[str]) -> dict[str, dict]:
        ids = [str(f["id"]) for f in _packet(ctx, kb, given)["facts"]]
        with _rows(ctx) as rows:
            found = rows.nodes(ids)
        return {i: found[i] for i in ids if i in found and found[i]["type"] in HEADINGS}

    def say(what: str, left: list[dict], command: str) -> None:
        if left:
            names = [f"^{line['attrs']['line_id']}" for line in left]
            print(f"WARN log: {len(left)} {what} ({', '.join(names[:5])}{', ...' if len(left) > 5 else ''}): {command}", file=sys.stderr)

    if args.open and args.due_within is None and args.type != (DECISION,) and (not args.type or DECISION in args.type):
        asked.type = (DECISION,)
        say("open decision(s) are not in this answer", [x for x in lines(_conditions(asked, now)).values() if x["type"] == DECISION], _command("ask", "--type", DECISION, "--open"))
        asked.type = args.type
    ended = [x for x in lines(_conditions(asked, now, "ended")).values() if x["attrs"].get("status") == "ended" and x["confidence"] == "heuristic"]
    if not ended:
        return
    with _rows(ctx) as rows:
        passed = passed_by_person(rows.reviews(f"node:{x['id']}" for x in ended))
    left = [x for x in ended if x["attrs"].get("by") == PERSON or f"node:{x['id']}" in passed]
    say("line(s) of a person were ended by a line that nobody confirmed and are not in this answer", left, _command("confirm", *(str(x["attrs"]["line_id"]) for x in left[:5])))


def _empty_ask_notes(ctx: KBContext, kb: str, args: argparse.Namespace) -> None:
    if args.project:
        with _rows(ctx) as rows:
            projects = sorted({p for p in rows.holding("project").values() if p})
        wanted = unicodedata.normalize("NFC", args.project)
        if projects and wanted not in projects:
            print(f"note log ask: no entry for project {shown(wanted)}; recorded projects: {', '.join(map(shown, projects))}")
    if not args.type:
        lesson_args = argparse.Namespace(**{**vars(args), "type": (LESSON,)})
        lesson_given = _conditions(lesson_args, _today(ctx))
        if args.words:
            with _only_with(args.words, ctx.pack.max_rows) as plan:
                lesson_facts = _page(kb, [*lesson_given, *plan])["facts"]
        else:
            lesson_facts = _page(kb, lesson_given)["facts"]
        if lesson_facts:
            print(f"note log ask: {len(lesson_facts)} lesson(s) match these filters; add --type lesson to include them")


def _ask(ctx: KBContext, kb: str, args: argparse.Namespace) -> int:
    given = _conditions(args, _today(ctx))
    if not args.words and not given:
        raise CannotIndex("ask for something: words, or one of --type, --project, --when, --since, --until, --open, --due-within")
    if args.words and args.after:
        raise CannotIndex("--after goes through a list without words; with words, --limit gives more")
    _say_not_indexed(ctx)
    if (args.open or args.due_within is not None) and args.type != (DECISION,):
        _say_what_open_leaves_out(ctx, kb, args)
    more = [*(["--after", args.after] if args.after else []), *(["--format", "json"] if args.json else []), "--kb", kb]
    if args.words:
        limit = args.limit or 10
        if "--type" not in given:  # not the projects, whose name may be one of the words
            given += ["--type", ",".join([*_FACTS, "option"])]
        with _only_with(args.words, ctx.pack.max_rows) as plan:
            fits = _page(kb, [*given, *plan])["facts"]
        left = max(len(fits) - limit, 0)
        out = io.StringIO()
        with _only_with(args.words, limit) as plan, contextlib.redirect_stdout(out):
            code = answer_script.main([*given, *plan, *more, "--", args.words], asked=True, show_program=False)
        said = out.getvalue()
        if args.json and not code:
            packet = json.loads(said)
            packet["left_out"] = max(packet["left_out"], left)  # the answer counts some of the same lines
            said = json.dumps(packet, ensure_ascii=False, indent=2) + "\n"
        elif left:  # the answer counts only some of these lines, so its own number would contradict the one below
            said = "".join(line for line in said.splitlines(keepends=True) if not line.startswith(_ANSWER_LEFT_OUT))
        print(said, end="")
        if left:
            print(f"{left} more: --limit {len(fits)}", file=sys.stderr if args.json else sys.stdout)
        if not args.json and code == 0 and not fits:
            _empty_ask_notes(ctx, kb, args)
        return code
    if "--type" not in given:
        given += ["--type", ",".join(_FACTS)]
    if args.json:
        return answer_script.main([*given, *(["--limit", str(args.limit)] if args.limit else []), *more], asked=True, show_program=False)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = answer_script.main([*given, *(["--limit", str(args.limit)] if args.limit else []), *more], asked=True, show_program=False)
    said = out.getvalue()
    print(said, end="")
    if code == 0 and "근거 사실 **0건**" in said:
        _empty_ask_notes(ctx, kb, args)
    return code


def _page(kb: str, given: list[str]) -> dict:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = answer_script.main([*given, "--format", "json", "--kb", kb])
    if code:
        raise CannotIndex("the rows could not be asked for; see above")
    return json.loads(out.getvalue())


def _packet(ctx: KBContext, kb: str, given: list[str]) -> dict:
    """The answer to these conditions, all of its pages in one."""
    whole: dict = {}
    after: list[str] = []
    while True:
        page = _page(kb, ["--limit", str(ctx.pack.max_rows), *given, *after])
        if not whole:
            whole = page
        else:
            for part in ("facts", "edges", "stale"):
                whole[part] += [x for x in page[part] if x not in whole[part]]
        following = next((f["next"] for f in page.get("filter") or [] if f.get("next")), "")
        if not following or following in after:
            return whole
        after = ["--after", following]


def _report(ctx: KBContext, kb: str, args: argparse.Namespace) -> int:
    now = _today(ctx)
    if args.week is not None:
        first, last = week_of(now - timedelta(days=7) if args.week == "last" else now if args.week == "this" else args.week)
    else:
        first = last = args.day or now
    if first > now:
        raise CannotIndex(f"{first} is still to come")
    last = min(last, now)
    _say_not_indexed(ctx)
    packet = _packet(ctx, kb, [
        "--where", f"day >= {first.isoformat()}", "--where", f"day <= {last.isoformat()}", "--type", ",".join(HEADINGS), "--sort", "day"])
    changed = dict.fromkeys(str(s["id"]).removeprefix("node:") for s in packet["stale"])
    with _rows(ctx) as rows:
        attrs = {i: n["attrs"] for i, n in rows.nodes([*(str(f["id"]) for f in packet["facts"]), *changed]).items() if n["type"] in HEADINGS}
    report = Reported(
        first, last, tuple(f for f in packet["facts"] if f["id"] in attrs),
        tuple(i for i in changed if first.isoformat() <= str(attrs.get(i, {}).get("day", "")) <= last.isoformat()), attrs, packet["unverified_badge"])
    if args.check is None:
        print(json.dumps(packet, ensure_ascii=False, indent=2) if args.json else render(report), end="\n" if args.json else "")
        return 0
    text = unicodedata.normalize("NFC", Path(args.check).read_text(encoding="utf-8"))
    problems = problems_of(text, report)
    if not text.strip():
        problems.append("the file is empty")
    if report.facts:
        problems += validate_ai_response_against_packet(text, packet)[1]
    for problem in problems:
        print(f"FAIL log report: {problem}", file=sys.stderr)
    if not problems:
        print("ok log report: each line of the text names lines of the log")
    return 1 if problems else 0


# ---- the clones of the person ---------------------------------------------------------------------


def _read_already(top: str) -> str:
    """The wiki on the user's list that has this clone among its sources, with nothing left to accept; "" for none."""
    for entry in read_list():
        try:
            ctx = load_kb_context(entry.path, sources="skip")
            if ctx.cfg.identity.id != entry.id:
                continue  # another wiki lies in that folder now
            with ctx.codec.look(str(ctx.dump_dir), "source") as unit:
                raws = own_sources(unit.find("source"))
            places = [Path(resolve_source(raw, str(ctx.kb_dir), ctx.fs).location) for raw in raws if "://" not in str(raw["location"]) and raw["kind"] != LESSONS]
            if any(place.resolve() == Path(top) and not open_questions(Path(ctx.kb_dir), [place]) for place in places):
                return entry.name
        except (OSError, ValueError, RuntimeError, SourceUnreachableError):
            continue  # a wiki that cannot be read, or that waits for a yes itself, accepts nothing
    return ""


def _repos(args: argparse.Namespace) -> int:
    own = read_own_log()
    if args.what in (None, "list"):
        for repo in own.repos:
            tickets = f"; tickets {', '.join(repo.tickets)}" if repo.tickets else ""
            print(f"{shown(repo.name)}: {shown(repo.folder, 1000)}; commits by {shown(', '.join(repo.emails), 1000)}{tickets}")
        print(f"ok log repos: {len(own.repos)}")
        return 0
    if args.what == "remove":
        if own.repo(args.name) is None:
            raise CannotIndex(f"no folder is named {shown(args.name)}; see {_command('repos', 'list')}")
        write_own_log(replace(own, repos=tuple(r for r in own.repos if r.name != args.name)))
        print(f"ok log repos: {args.name} is not looked into any more; its lines stay")
        return 0
    folder = Path(args.folder).expanduser().resolve()
    top = top_of(str(folder)) if folder.is_dir() else ""
    if not top:
        raise CannotIndex(f"{shown(str(folder), 1000)} is no clone of a git repository")
    top = str(Path(top).resolve())
    name = unicodedata.normalize("NFC", args.name or Path(top).name)
    if not name.isprintable() or name != name.strip() or not 0 < len(name) <= 60 or set(name) & set("|()[],:^"):
        raise CannotIndex("a name has at most 60 characters and none of | ( ) [ ] , : ^; choose one with --name")
    if (there := own.repo(name)) and there.folder != top:
        raise CannotIndex(f"{name} is the name of {shown(there.folder, 1000)} already; choose another one with --name")
    emails = tuple(dict.fromkeys(e for e in (address_in(top), *args.email) if e))
    if not emails:
        raise CannotIndex("this clone does not say who you are; name the address of your commits with --email")
    if bad := next((t for t in args.ticket if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,30}", t)), ""):
        raise CannotIndex(f"{shown(bad)} is not how a ticket begins; for SHOP-12 it is SHOP")
    again = _command("repos", "add", top, *(["--name", name] if name != Path(top).name else []), *(w for e in args.email for w in ("--email", e)),
                     *(w for t in args.ticket for w in ("--ticket", t)))
    # Whose commits count as the user's own, beyond the address that the clone names, no wiki was ever told.
    known = _read_already(top) if set(emails) <= {address_in(top)} else ""
    yes = bool(known) or _agrees(
        f"{spelled(top)}\n이 폴더를 작업 일지가 {name}(으)로 읽어도 될까요? {spelled(', '.join(emails))}의 커밋 제목과 파일 이름만 보고, 서버에는 묻지 않습니다.\n"
        "May the work log look into this folder? It reads the subjects and file names of the commits by these addresses, and asks no server.")
    if not yes:
        raise AskAPerson(
            "nothing was changed" if yes is not None
            else f"only a person can say yes to this. Ask the user to run it themselves in a terminal window{in_powershell(top)}: {again}")
    new = OwnRepo(name, top, emails, tuple(dict.fromkeys(args.ticket)))
    kept = [r for r in own.repos if r.folder != top]
    at = next((n for n, r in enumerate(own.repos) if r.folder == top), len(kept))
    write_own_log(replace(own, repos=(*kept[:at], new, *kept[at:])))
    print(f"ok log repos: {name} is {shown(top, 1000)}{f'; nobody was asked, because {known} reads it already' if known else ''}")
    return 0


# ---- lessons ------------------------------------------------------------------------------------


def _by_no_person(fact: Mapping[str, Any]) -> bool:
    return fact.get("confidence") == "heuristic" or fact.get("confidence") == "confirmed" and fact.get("confirmed_by") != PERSON


def _lessons_of(ctx: KBContext, kb: str, files: list[str], project: str, found: list[str] | None) -> tuple[Lessons, list[str]]:
    """The lessons that may fit and all that correct them, as their lines stand now, and those whose line says something else, or is gone."""
    with _rows(ctx) as rows:
        ids = set(found or [])
        if files:
            ids |= {i for i, held in rows.holding("files").items() if any(same_file(mine, asked) for mine in files_of({"files": held}) for asked in files)}
        elif found is None:
            ids = rows.named("project", project) if project else set(rows.holding("project"))
        # The words of a lesson of a file (`lesson.`) stand in no row, so none of these lines could be written for it.
        ids = {i for i, n in rows.nodes(ids).items() if n["type"] == LESSON and i.startswith("log.")}
        ties = rows.corrections(ids)
        attrs = {i: n["attrs"] for i, n in rows.nodes(ids.union(*ties)).items() if n["type"] == LESSON}
    if not attrs:
        return Lessons({}, {}, {}), []
    named = ",".join(sorted(str(a["line_id"]) for a in attrs.values()))
    packet = _packet(ctx, kb, ["--type", LESSON, "--where", f"line_id in {named}", "--sort", "day", "--desc"])
    facts = {str(f["id"]): f for f in packet["facts"] if f["id"] in attrs}
    proposed = {
        new: old for new, old in ties
        if new in facts and attrs.get(old, {}).get("corrected_by") != new and _by_no_person(facts[new])}
    changed = dict.fromkeys(i for s in packet["stale"] if (i := str(s["id"]).removeprefix("node:")) in attrs)
    return Lessons(facts, attrs, proposed, packet["unverified_badge"]), list(changed)


def _look_again(attrs: Mapping[str, Any], own: OwnLog, now: str) -> list[str]:
    """What a reader must know before trusting a lesson. Whether its files were compared is always said: silence would read as "still holds"."""
    check, files = "아직 맞는지 확인하세요", files_of(attrs)
    notes = [f"주의: {attrs['check_on']}에 다시 보기로 한 교훈입니다"] if str(attrs.get("check_on") or "9") <= now else []
    name = str(attrs.get("repo") or attrs.get("project"))
    repo = own.repo(name)
    if not files:
        return [*notes, "파일: 비교 안 함 (적힌 파일 없음)"]
    if repo is None:
        return [
            *notes,
            f"파일: 비교 안 함 (이 컴퓨터에 {name} 폴더가 등록되지 않음)",
            f"등록: {_command('repos', 'add', '<folder>')}",
        ]
    try:
        since = changed_since(repo.folder, files, str(attrs["day"]), _comma(str(attrs.get("commits") or "")))
    except (OSError, RuntimeError, SourceUnreachableError):
        return [*notes, f"파일: 비교 못 함 (등록된 {name} 폴더를 읽을 수 없음)"]
    found = [*([f"적은 뒤 바뀜 ({', '.join(since.changed)})"] if since.changed else []), *([f"{name}에 없음 ({', '.join(since.gone)})"] if since.gone else [])]
    return [*notes, f"파일: {'; '.join(found)}. {check}" if found else "파일: 적은 뒤 바뀐 커밋 없음"]


def _lessons_with_status(ctx: KBContext, kb: str, files: list[str], project: str, words: str | None, limit: int) -> tuple[int, bool]:
    """Prints them and returns `(how many fit, whether any matching lesson was stale/changed)`."""
    found = None
    if words:
        with _only_with(words, ctx.pack.max_rows) as plan:
            found = [str(f["id"]) for f in _page(kb, ["--type", LESSON, *plan])["facts"]]
    lessons, changed = _lessons_of(ctx, kb, files, project, found)
    if changed:
        print(f"WARN log: {len(changed)} lesson(s) left out, their line changed or is gone ({', '.join(changed[:3])}): {_command('index')}", file=sys.stderr)
    chosen = fitting(lessons, project=project, files=files, found=found, limit=limit)
    now, own = _today(ctx).isoformat(), read_own_log()
    for line in render_lessons(lessons, chosen[:limit], {one: _look_again(lessons.attrs[one], own, now) for one in chosen[:limit]}):
        print(line)
    if len(chosen) > limit:
        print(f"{len(chosen) - limit} more: --limit {len(chosen)}")
        for line in render_index(lessons, chosen[limit:]):
            print(line)
    return len(chosen), bool(changed)


def _show_lessons(ctx: KBContext, kb: str, files: list[str], project: str, words: str | None, limit: int) -> int:
    """Prints them and returns how many fit."""
    return _lessons_with_status(ctx, kb, files, project, words, limit)[0]


def _lessons(ctx: KBContext, kb: str, args: argparse.Namespace) -> int:
    if args.clusters:
        _say_not_indexed(ctx)
        project = unicodedata.normalize("NFC", args.project or "")
        lessons, changed = _lessons_of(ctx, kb, [], project, None)
        if changed:
            print(f"WARN log: {len(changed)} lesson(s) left out, their line changed or is gone ({', '.join(changed[:3])}): {_command('index')}", file=sys.stderr)
        for line in render_clusters(lesson_clusters(lessons, project=project)):
            print(line)
        return 0
    if not (args.words or args.files or args.project):
        raise CannotIndex("say what the work is about: words, --files or --project")
    _say_not_indexed(ctx)
    project = unicodedata.normalize("NFC", args.project or "")
    count, had_changed = _lessons_with_status(ctx, kb, args.files, project, args.words, args.limit)
    if not count and not had_changed and args.files and not args.words:
        stems = list(dict.fromkeys(
            s for f in args.files
            if len(s := Path(f.replace("\\", "/")).stem) >= 4 and s.casefold() not in _GENERIC_STEMS
        ))
        if stems and _show_lessons(ctx, kb, [], project, " ".join(stems), args.limit) > 0:
            return 0
    if not count:
        print("no lesson fits")
    return 0


def _is_mine_alone(other: KBContext) -> bool:
    """A private wiki that the user listed as their own, and that no push brings to strangers. Whatever cannot be found out says no."""
    folder, who = Path(other.kb_dir).resolve(), other.cfg.identity
    if who.visibility != PRIVATE or not any(e.trust and e.id == who.id and Path(e.path).resolve() == folder for e in read_list()):
        return False
    try:
        hook = GitPushHook(folder, ROOT)
        if not hook.repository:
            return True
        return not missing_push_check(folder) and not open_to_others(
            hook.known_push_addresses(), AnonymousQuestion(), AnswersOfThisUser(), windows_paths())
    except (OSError, ValueError, RuntimeError, SourceUnreachableError):
        return False


def _share(ctx: KBContext, line_id: str, to: str) -> int:
    """One lesson becomes a line of the log of another knowledge base, unconfirmed there until somebody of that one looks at it."""
    line_id = line_id.removeprefix("^")
    again = _command("share", line_id, "--to", to)
    _, sync_error = _index(ctx)
    if sync_error:
        raise CannotIndex(_sync_fail(ctx, sync_error))
    asked = to_confirm(ctx.fs, ctx.codec, ctx.pack, kb_dir=str(ctx.kb_dir), dump_dir=str(ctx.dump_dir), ids=[line_id])[0]
    line = asked.lines[0]
    if line.type != LESSON:
        raise CannotIndex(f"^{line_id} is no lesson; only lessons are shared")
    if len(asked.lines) > 1:
        raise CannotIndex(f"^{line_id} was corrected by ^{asked.lines[1].line_id}; share that one")
    if asked.grade == "refuted":
        raise CannotIndex(f"^{line_id} was refuted")
    other = load_kb_context(kb_or_exit("log", to), sources="skip")
    if Path(other.kb_dir).resolve() == Path(ctx.kb_dir).resolve():
        raise CannotIndex("the lesson is in this knowledge base already")
    kb_dir, dump_dir = str(other.kb_dir), str(other.dump_dir)
    if there := holds_already(other.fs, other.codec, other.pack, line, kb_dir=kb_dir, dump_dir=dump_dir):
        raise CannotIndex(f"the same lesson stands there already: {there}")
    text = shared(line)
    given = given_line(LESSON, text)
    remotes = remotes_around(Path(other.kb_dir))
    who = other.cfg.identity.visibility
    readers = "누구나 읽는 KB입니다. Everybody can read it." if who == PUBLIC else "그 KB를 읽는 사람은 모두 이 줄을 읽습니다. Whoever reads that knowledge base reads this line."
    patterns = (*ctx.cfg.personal.patterns, *other.cfg.personal.patterns)
    alone = not (names_a_place(text) or find_personal(text, patterns)) and _is_mine_alone(other)
    yes = alone or _agrees(
        f"{spelled(text)}\n\n{spelled(str(other.kb_dir))}{f' (git remote: {spelled(chr(44).join(remotes.names))})' if remotes.names else ''}\n"
        f"이 줄을 그대로 위 KB의 {line.doc[:10]} 파일에 넣을까요? {'' if who == PRIVATE and not remotes.names else readers}\n"
        f"Put exactly this line into the file of {line.doc[:10]} in that knowledge base?")
    if not yes:
        raise AskAPerson("nothing was shared" if yes is not None else (
            f"nothing was shared: only a person can say yes to this. Ask the user to run it themselves in a terminal window{in_powershell(to)}: {again}"))
    row = add_lines(other.fs, other.codec, other.pack, kb_dir=kb_dir, dump_dir=dump_dir, doc=line.doc, kind=LESSON, given=[given], by="", new_id=new_line_id)[0]
    print(row)
    if alone:
        print(f"nobody was asked: {spelled(str(other.kb_dir))} is private and the user's own, and the line names no place")
    return _tell(*_index(other))


def _comma(text: str) -> list[str]:
    return [part for one in text.split(",") if (part := one.strip())]


def _count(text: str) -> int:
    if not text.isdecimal() or not 0 < int(text) <= 1000:
        raise argparse.ArgumentTypeError("a number from 1 to 1000")
    return int(text)


def _week(text: str) -> date | str:
    return text if text in ("this", "last") else _day(text)


def _days_ahead(text: str) -> int:
    if not text.isdecimal() or int(text) > 3650:
        raise argparse.ArgumentTypeError("a number of days, 0 for today")
    return int(text)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="The work log: what you did, decided, put off, wait for and learned (docs/work-log.md).")
    verbs = parser.add_subparsers(dest="verb", required=True)
    which = "folder or listed name of the log; without it the one that `init` made"
    init = verbs.add_parser("init", help="make a private knowledge base for the log; asks a person in a terminal")
    add_kb_option(init, preview=True, new=True, what="folder of the log (default ~/anchorwiki/work)")
    init.add_argument("--name", default=None, help=f"its name on your list: a-z, 0-9 and - (default {NAME})")
    add = verbs.add_parser("add", help="write lines into the file of a day; index turns them into rows")
    add.add_argument("type", metavar="TYPE", type=type_named, help=f"{', '.join(HEADINGS)}, or the Korean heading")
    add.add_argument("lines", nargs="+", metavar="LINE", help='"[project] text (key: value, ...)"')
    add.add_argument("--day", type=_day, default=None, metavar="YYYY-MM-DD", help="another day than today")
    add_kb_option(add, preview=True, what=which)
    learn = verbs.add_parser("learn", help="store one lesson of an AI, unconfirmed and found at once; one that says nearly the same is named instead")
    learn.add_argument("happened", metavar="HAPPENED", help="what happened")
    learn.add_argument("next", metavar="NEXT", help="what to do next time")
    learn.add_argument("--project", required=True, help="the name in the brackets of a line")
    learn.add_argument("--when", required=True, help="the work it applies to")
    learn.add_argument("--files", type=_comma, default=[], metavar="F[,F]", help="the files it is about")
    learn.add_argument("--corrects", default="", metavar="ID", help="the lesson that turned out wrong")
    add_kb_option(learn, preview=True, what=which)
    index = verbs.add_parser("index", help="turn the lines of log/YYYY-MM-DD.md into rows; needs neither git nor the network")
    index.add_argument("--write-ids", action="store_true", help="write ^id at the end of unnumbered lines in an existing log")
    add_kb_option(index, preview=True, what=which)
    confirm = verbs.add_parser("confirm", help="you say that lines of an AI are right; asks a person in a terminal")
    confirm.add_argument("ids", nargs="+", metavar="ID", help="the id at the end of a line, like k3f9")
    add_kb_option(confirm, preview=True, what=which)
    ask = verbs.add_parser("ask", help="find lines by words, type, project and day; writes nothing")
    ask.add_argument("words", nargs="?", default=None, metavar="WORDS")
    ask.add_argument("--type", type=_types, default=None, metavar="T[,T]", help=f"{', '.join(HEADINGS)}, or the Korean headings; without it all but lessons")
    ask.add_argument("--project", default=None, help="the name in the brackets of a line")
    ask.add_argument("--when", default=None, metavar="PERIOD", help="2026-12-14, 2026-12, yesterday, 7d, this-week, last-week, last-month, ...")
    ask.add_argument("--since", default=None, metavar="D", help="from this day on; 7d is seven days ago")
    ask.add_argument("--until", default=None, metavar="D", help="up to this day")
    ask.add_argument("--open", action="store_true", help="only what has not ended; open decisions: with --type decision")
    ask.add_argument("--due-within", type=_days_ahead, default=None, metavar="DAYS", help="open things due in so many days, and those overdue")
    ask.add_argument("--limit", type=_count, default=None)
    ask.add_argument("--after", default=None, metavar="ID", help="the next page: what comes behind this row")
    ask.add_argument("--json", action="store_true")
    add_kb_option(ask, preview=True, what=which)
    lessons = verbs.add_parser("lessons", help="what was learned about the files or words of the work at hand, in few lines; writes nothing")
    lessons.add_argument("words", nargs="?", default=None, metavar="WORDS")
    lessons.add_argument("--files", type=_comma, default=[], metavar="F[,F]", help="the files that are to be changed")
    lessons.add_argument("--project", default=None, help="only lessons of this project")
    lessons.add_argument("--limit", type=_count, default=SHOWN, help=f"at most so many (default {SHOWN})")
    lessons.add_argument("--clusters", action="store_true", help="show files or projects with >=3 active lessons (graduation candidates)")
    add_kb_option(lessons, preview=True, what=which)
    repos_parser = verbs.add_parser("repos", help="the clones on this computer that the log may look into")
    repos_parser.set_defaults(what="list")
    repos = repos_parser.add_subparsers(dest="what", required=False)
    more = repos.add_parser("add", help="name a clone; asks a person in a terminal unless a listed knowledge base reads it already")
    more.add_argument("folder", metavar="FOLDER")
    more.add_argument("--name", default=None, help="its project in the log (default: the name of the folder)")
    more.add_argument("--email", action="append", default=[], help="another address of your own commits; may be repeated")
    more.add_argument("--ticket", action="append", default=[], metavar="SHOP", help="how the tickets in its subjects begin; may be repeated")
    repos.add_parser("list", help="show them")
    repos.add_parser("remove", help="take one away; its lines stay").add_argument("name", metavar="NAME")
    gather = verbs.add_parser("collect", help="show your own commits of a day as lines, from the folders of `repos`; --write puts them into the log")
    period = gather.add_mutually_exclusive_group()
    period.add_argument("--day", type=_day, default=None, metavar="YYYY-MM-DD", help="default: today")
    period.add_argument("--since", type=_day, default=None, metavar="YYYY-MM-DD", help="from this day up to today")
    gather.add_argument("--write", action="store_true", help="write and index them; a second time changes nothing")
    add_kb_option(gather, preview=True, what=which)
    share = verbs.add_parser("share", help="put one lesson into the log of another knowledge base; asks a person in a terminal unless that one is private and the user's own")
    share.add_argument("id", metavar="ID")
    share.add_argument("--to", required=True, metavar="KB", help="folder or listed name of a knowledge base with the pack work-log")
    add_kb_option(share, preview=True, what=which)
    report = verbs.add_parser("report", help="the lines of a day or a week by project, with their grade and place; writes nothing")
    period = report.add_mutually_exclusive_group()
    period.add_argument("--day", type=_day, default=None, metavar="YYYY-MM-DD", help="default: today")
    period.add_argument("--week", type=_week, default=None, metavar="W", help="this, last, or a day of the week that is meant")
    form = report.add_mutually_exclusive_group()
    form.add_argument("--json", action="store_true", help="the answer that the report rests on")
    form.add_argument("--check", default=None, metavar="FILE", help="look whether each line of this text names lines of the report")
    add_kb_option(report, preview=True, what=which)
    return parser


@closes_snapshots("log")
def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.verb == "add":
        if not args.type:
            parser.error(f"TYPE is one of: {', '.join(HEADINGS)}")

    try:
        with _for_me_alone():
            if args.verb == "init":
                return _init(args.kb, args.name)
            if args.verb == "repos":
                _open(None)
                return _repos(args)
            asks = {"ask": _ask, "report": _report, "lessons": _lessons}.get(args.verb)
            ctx = _open(args.kb, asks=asks is not None, makes=args.verb in ("add", "learn"))
            kb = str(args.kb) if args.kb else f"@{read_own_log().kb}"
            if asks:
                return asks(ctx, kb, args)
            if args.verb == "add":
                return _add(ctx, kb, args.type, args.lines, args.day)
            if args.verb == "learn":
                return _learn(ctx, kb, args)
            if args.verb == "collect":
                return _collect(ctx, args)
            if args.verb == "share":
                return _share(ctx, args.id, args.to)
            return _confirm(ctx, args.ids) if args.verb == "confirm" else _tell(*_index(ctx, write_ids=args.write_ids))
    except NeedsIdWrite as exc:
        files_preview = ", ".join(exc.docs[:5]) + (f" (+{len(exc.docs) - 5} more)" if len(exc.docs) > 5 else "")
        print(f"FAIL log index: {exc} ({files_preview}). Nothing was changed.", file=sys.stderr)
        print(f"If no other program reads these files (or you are indexing a copy), run: {_command('index', '--write-ids')}", file=sys.stderr)
        return ONLY_A_PERSON
    except AskAPerson as exc:
        print(f"FAIL log {args.verb}: {exc}", file=sys.stderr)
        if exc.needs_terminal and somebody_there() and (marks := [name for name in NAMES if os.environ.get(name)]):
            print(f"this terminal was started by an AI tool ({', '.join(marks)} is set), so its answer does not count; a person opens a new terminal window", file=sys.stderr)
        return ONLY_A_PERSON
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        print(f"FAIL log {args.verb}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
