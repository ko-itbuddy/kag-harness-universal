"""Where a KB says who it is, and the user's own list of KBs.

The list belongs to one user on one machine and never lies in a KB: a KB that came from someone
else must not be able to name the folders that are read here.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import tomllib
from collections.abc import Callable, Collection, Iterable, Mapping
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kagkit.adapters.cache._paths import default_cache_dir
from kagkit.adapters.cache.kept_facts import KeptFacts
from kagkit.adapters.cache.view_cache import FolderViewCache
from kagkit.adapters.codec.deletions import TABLE as DELETIONS
from kagkit.adapters.codec.sqldump import Apart, parse_line
from kagkit.adapters.system.file_lock import take_lock
from kagkit.adapters.own_source import OwnSource, address_marks, addresses_of, folders_of
from kagkit.adapters.state_lock import state_lock
from kagkit.adapters.vcs.git_env import run_git, stream_git
from kagkit.adapters.vcs.inside import refuse_kb_link
from kagkit.adapters.vcs.trust import make_settings_dir, only_mine, settings_dir, shown
from kagkit.domain.disclosure import (
    KnownPeers,
    Peer,
    Readable,
    RowKey,
    changed_rows,
    claims,
    closed_rows,
    leave_out,
    peer_sources,
    peers_named,
    refuse_closed,
    why_closed,
)
from kagkit.domain.faults import ChangedMeanwhile
from kagkit.domain.model import TABLE_ORDER, Rows
from kagkit.domain.lesson_files import LESSONS, NOT_PRIVATE
from kagkit.domain.peers import PRIVATE, PUBLIC, Identity, ListedKB, identity_of, identity_problems, problem_with
from kagkit.domain.redaction import Refusal, describe
from kagkit.domain.removal import Deletions, Held
from kagkit.domain.repository import not_known_public, repository_in
from kagkit.domain.shell_words import in_powershell, quoted
from kagkit.domain.table_files import in_git
from kagkit.domain.telling import Facts, by_hand_among, facts_of, phrases_in, texts_of, told, written_by_hand

if TYPE_CHECKING:
    from kagkit.adapters.store.apart import StoredApart

_ADDED = re.compile(rb'[ +]*\+(?=INSERT INTO "([a-z_]+)" )')
_TABLE = re.compile(r"(?m)^[ \t]*\[[ \t]*kb[ \t]*\][ \t]*(?:#.*)?$")


def list_file() -> Path:
    return settings_dir() / "knowledge-bases.toml"


def _parsed(kb_dir: Path) -> tuple[str, dict[str, Any]]:
    refuse_kb_link(kb_dir, "kb.toml")
    text = (kb_dir / "kb.toml").read_text(encoding="utf-8")
    return text, tomllib.loads(text)


def read_identity(kb_dir: Path) -> Identity:
    """Raises ValueError or OSError when the KB cannot say who it is."""
    table = _parsed(kb_dir)[1].get("kb")
    if problems := identity_problems(table):
        raise ValueError(f"{shown(kb_dir / 'kb.toml', 400)}: {'; '.join(problems)}")
    return identity_of(table)


def identity_lines(identity: Identity) -> str:
    stated = (("id", identity.id), ("name", identity.name), ("visibility", identity.visibility))
    return "".join(f'{key} = "{value}"\n' for key, value in stated if value)


def change_identity(kb_dir: Path, change: Callable[[Identity], Identity]) -> Identity:
    """Reads who the KB is and writes what `change` makes of it, with no other write of this KB in between. Returns what it says now."""
    if change(now := read_identity(kb_dir)) == now:
        return now  # so it can be asked where nothing can be written
    with state_lock(kb_dir.resolve()):
        new = change(read_identity(kb_dir))
        write_identity(kb_dir, new)
        return new


def write_identity(kb_dir: Path, identity: Identity) -> None:
    """Change the table `[kb]` and nothing else of kb.toml: comments and other settings stay."""
    with state_lock(kb_dir.resolve()):
        _write_identity(kb_dir, identity)


def _write_identity(kb_dir: Path, identity: Identity) -> None:
    text, before = _parsed(kb_dir)
    lines = identity_lines(identity)
    if found := _TABLE.search(text):
        following = re.search(r"(?m)^[ \t]*\[", text[found.end():])
        end = found.end() + following.start() if following else len(text)
        kept = re.sub(r"(?m)^[ \t]*(?:id|name|visibility)[ \t]*=.*\n?", "", text[found.end():end].removeprefix("\n"))
        new = f"{text[:found.end()]}\n{lines}{kept}{text[end:]}"
    else:
        new = f"{text.rstrip()}\n\n[kb]\n{lines}"
    try:
        said = tomllib.loads(new)
    except tomllib.TOMLDecodeError:
        said = {}
    others = {key: value for key, value in before.get("kb", {}).items() if key not in ("id", "name", "visibility")}
    wanted = {**before, "kb": {**others, **tomllib.loads(lines)}}
    if said != wanted:
        raise ValueError(f"{shown(kb_dir / 'kb.toml', 400)}: [kb] is written in a form this command does not change; edit it by hand")
    if _parsed(kb_dir)[0] != text:  # an editor takes no lock
        raise ChangedMeanwhile(f"{shown(kb_dir / 'kb.toml', 400)} was changed while this ran; nothing was written, run this again")
    replace_file(kb_dir / "kb.toml", new)


def read_list() -> tuple[ListedKB, ...]:
    """The user's KBs. A list that is there and cannot be used raises ValueError: it is not an empty one."""
    file = list_file()
    try:
        if not (only_mine(file) and only_mine(file.parent)):
            raise ValueError(f"{file} can be written by others, so it does not say what you listed: take that right away")
        data = tomllib.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ()
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"{file} cannot be read: {exc}") from exc
    found = []
    for name, entry in data.items():
        if problem_with("name", name) or not isinstance(entry, dict):
            raise ValueError(f"{file}: {shown(name)!r} is not an entry [<name of a KB>]")
        path, trust = entry.get("path"), entry.get("trust", False)
        if not (isinstance(path, str) and os.path.isabs(path) and isinstance(trust, bool)) or problem_with("id", entry.get("id")):
            raise ValueError(f"{file}: [{name}] needs a whole path, an id and trust = true or false")
        found.append(ListedKB(name, path, entry["id"], trust, origin if isinstance(origin := entry.get("split_from"), str) else ""))
    return tuple(found)


def id_of(name: str) -> str:
    """The id of the KB that the user calls by this name, "" when there is none. For what a person types."""
    return next((kb.id for kb in read_list() if kb.name == name), "")


def _may_be_kept(kb_dir: Path) -> bool:
    """A KB with `cache = "null"` wants nothing of it kept on the machine."""
    return tomllib.loads((kb_dir / "kb.toml").read_text(encoding="utf-8")).get("cache") != "null"


class PeersOfThisMachine:
    """What a KB may say about others, by its own word and the user's list. Read once, when first needed."""

    def __init__(self, kb_dir: Path, me: Identity, problems: Iterable[str] = (), kept: KeptFacts | None = None) -> None:
        self._kb_dir, self._me, self._problems = kb_dir.resolve(), me, tuple(problems)
        self._kept = kept
        self._seen: dict[str, tuple[Apart | StoredApart | None, str]] = {}
        self._read: dict[str, tuple[Facts, str]] = {}

    @cached_property
    def known(self) -> KnownPeers:
        try:
            listed = read_list()
        except ValueError as exc:
            return KnownPeers(problem=f"your list of knowledge bases cannot be used: {exc}")
        if self._kept:
            self._kept.tidy([Path(entry.path) for entry in listed])
        return KnownPeers(tuple(_as_it_is(entry) for entry in listed))

    def itself(self) -> dict[str, str]:
        me = self._me
        return {"name": me.name, "id": me.id, "visibility": me.visibility} if me.id else {}

    def state(self) -> str:
        if self._me.visibility == PRIVATE:
            return PRIVATE
        return json.dumps([
            self.known.problem, [[p.name, p.id, p.visibility, p.problem] for p in self.known.peers], [files.mark() if files else why for files, why in map(self._files, self._closed)]])

    def compared(self, rows: Rows) -> Readable:
        """The rows without those that C18 of `check.py` names. What cannot be compared stays, and is counted."""
        if self._me.visibility == PRIVATE:
            return Readable(rows)
        open_to_us = [peer for peer in self._closed if not self._facts(peer)[1]]
        texts = {key: texts_of(key[0], row) for key, row in written_by_hand(rows, graded=True).items()} if open_to_us else {}
        gone = {*closed_rows(rows, self._me, self.known), *self._told(rows, texts, (), open_to_us)}
        return Readable(leave_out(rows, gone), len(gone), len(self._closed) - len(open_to_us) + bool(self.known.problem))

    def readable(self, rows: Rows) -> Rows:
        return self.compared(rows).rows

    def refuse(self, rows: Rows, stored: Rows, by_hand: Collection[RowKey] = ()) -> dict[RowKey, Refusal]:
        if self._me.visibility == PRIVATE:
            return {}
        changed = changed_rows(rows, stored)
        lessons = {key: describe(rows, "source", row, 1, NOT_PRIVATE) for key, row in changed.items() if key[0] == "source" and row["kind"] == LESSONS}
        hand = by_hand_among(rows, changed, by_hand)
        # Evidence that a tool brings up to date was looked at when it was given.
        look = {k: row for k, row in hand.items() if (k[0] != "evidence" or k in by_hand)}
        refused = {
            key: describe(rows, key[0], look[key], 1, said)
            for key, said in self.telling(rows, {k: texts_of(k[0], row) for k, row in look.items()}, by_hand).items()
        }
        refused |= {
            ("source", (name,)): describe(
                rows, "source", changed[("source", (name,))], 1,
                "keeps the address of a repository that is not known to be public, and this one does not state that it is private")
            for name in not_known_public(row for key, row in changed.items() if key[0] == "source")
        }
        return refused | refuse_closed(rows, changed, self._me, self.known) | lessons

    def telling(
        self, rows: Rows, texts: Mapping[RowKey, Iterable[str]], by_hand: Collection[RowKey] = ()
    ) -> dict[RowKey, str]:
        """The texts that must not stand here, and why. What cannot be compared must not either."""
        if self._me.visibility == PRIVATE or not texts:
            return {}
        if blind := self.blind():
            return {key: blind for key in texts}
        return self._told(rows, texts, by_hand, self._closed)

    def _told(
        self, rows: Rows, texts: Mapping[RowKey, Iterable[str]], by_hand: Collection[RowKey], others: Iterable[Peer]
    ) -> dict[RowKey, str]:
        texts = {key: list(said) for key, said in texts.items()}
        others = [peer for peer in others if any(phrases_in(text, self._facts(peer)[0]) for said in texts.values() for text in said)]
        if not others:  # what these rows know from their own sources is asked for nothing
            return {}
        unproven = written_by_hand(rows, by_hand, graded=True)
        own = OwnSource(self._kb_dir, rows)
        found: dict[RowKey, str] = {}
        for peer in others:
            for key, what in told(rows, texts, self._facts(peer)[0], unproven, own.has).items():
                found.setdefault(key, f"tells {shown(what)!r} of the knowledge base {peer.name}, which does not state that it is public")
        return found

    def refuse_unit(self, rows: Rows, source: str, unit_id: str, texts: Iterable[str]) -> Refusal | None:
        """The same for a unit that a person or a model writes into a folder of this KB: `ingest` makes chunks of it."""
        said = self.telling(rows, {("unit", (unit_id,)): list(texts)}).values()
        return next((Refusal("unit", unit_id, source, unit_id, why) for why in said), None)

    def _in_deletions(self, rows: Rows, held: Iterable[Held]) -> list[str]:
        """What a deletion keeps leaves with the repository as any row does."""
        problems = []
        for key, tables in held:
            its = Rows({**tables, "source": rows.table("source")})
            wrong = {k: f"names the knowledge base {name}, and {why}" for k, (name, why) in closed_rows(its, self._me, self.known).items()}
            if not self.blind():
                texts = {k: list(texts_of(k[0], row)) for k, row in written_by_hand(its, graded=True).items() if k[0] != "source"}
                wrong |= self.telling(rows, texts)
            problems += [f"the deletion of {shown(key)}: {what} (delete.py --purge)" for k, what in sorted(wrong.items(), key=repr) if k[0] != "source"]
        return problems

    def check(self, rows: Rows, held: Collection[Held] = (), purged: Collection[str] = ()) -> tuple[list[str], str, bool]:
        """What breaks the rules in all rows, in deletions (`held`), in the keys that a purge left and in the history, what was looked at, and whether a part was not."""
        problems = list(self._problems)
        if self._me.visibility == PRIVATE:
            return problems, "private, so it may name other knowledge bases", False
        closed = closed_rows(rows, self._me, self.known)
        problems += [f"{_shown_key(key)} names the knowledge base {name}, and {why}" for key, (name, why) in closed.items()]
        problems += [
            f"source:{shown(name)} keeps the address of a repository that is not known to be public; this looks again, and takes it out if it is not: "
            f"uv run scripts/add_source.py {quoted(name)} --address{in_powershell(name)}" for name in not_known_public(rows.table("source"))
        ]
        problems += [f"source:{shown(row['name'])}: {NOT_PRIVATE}" for row in rows.table("source") if row["kind"] == LESSONS]
        hand, looked_at = written_by_hand(rows), written_by_hand(rows, graded=True)
        if blind := self.blind():
            problems.append(f"{len(hand)} hand-written row(s) {blind}")
        else:
            problems += [f"{_shown_key(key)} {said}" for key, said in self.telling(rows, {k: texts_of(k[0], row) for k, row in looked_at.items()}).items()]
        problems += self._in_deletions(rows, held)
        claimed = claims(rows.table("source"))
        left = [(key, name) for key in purged for name in sorted(peers_named("review", {"row_key": key}))]
        if self._closed and not blind:
            said = f"{len(hand)} hand-written row(s) compared with {', '.join(p.name for p in self._closed)}"
            if unchecked := len(looked_at) - len(hand):
                said += f", and {unchecked} that give a tool as origin without its check"
        else:
            said = "names checked, text NOT compared: no private knowledge base is on the list of this machine"
        others = peer_sources(rows.table("source"))
        cut = False
        named = any(peers_named(table, row, others) for table in TABLE_ORDER for row in rows.table(table)) or any(
            peers_named(table, row, others) for _, tables in held for table, items in tables.items() for row in items)
        if self._closed or named or left or self._me.visibility == PUBLIC:
            public = {str(r["address"]) for s in rows.table("source") if (r := repository_in(s)).get("public") is True}
            found, looked, cut, once = self._in_history(claimed, public)
            problems += found
            # The purge took the row that states what the other one is: then an earlier commit or the list of this machine says it.
            stated = {p.name: (p.id, p.visibility) for p in self.known.peers} | once | claimed
            problems += [
                f"the purged deletion of {shown(key)} still names the knowledge base {name}, and {why}. No command takes that out: "
                "keep this one private, or begin a new one" for key, name in left if (why := why_closed(name, stated, self.known))
            ]
            said += f"; {looked}"
        return problems, said, cut

    def _in_history(self, claimed: dict[str, tuple[str, str]], public: Collection[str]) -> tuple[list[str], str, bool, dict[str, tuple[str, str]]]:
        """Names, and addresses not known to be public, that once stood in the dumps: with the repository they reach everyone who can clone it."""
        shallow = run_git(self._kb_dir, ["rev-parse", "--is-shallow-repository"], text=True)
        if shallow.returncode or run_git(self._kb_dir, ["rev-parse", "--quiet", "HEAD"]).returncode:
            return [], "no git history to look at", False, {}
        ids = {p.id.encode(): p.name for p in self._closed}
        seen: dict[str, str] = {}  # name -> the latest commit that brought it
        tells: dict[str, str] = {}
        kept: dict[str, str] = {}  # source with an address that was not known to be public -> the latest commit
        earlier: dict[str, set[tuple[str, str]]] = {}
        files = [f"dumps/{place}" for table in (*TABLE_ORDER, DELETIONS) for place in in_git(table)]
        commit = ""
        with stream_git(self._kb_dir, ["log", "-p", "--cc", "--no-color", "--no-renames", "--format=%x01%H", "HEAD", "--", *files]) as log:
            for line in log.out:
                if line.startswith(b"\x01"):
                    commit = line[1:11].decode("ascii")
                    continue
                if not (added := _ADDED.match(line)):
                    continue
                for peer_id in ids:
                    if peer_id in line:
                        tells.setdefault(ids[peer_id], commit)
                if b"kb" in line or b"repository" in line:
                    for table, row in _old_rows(line[added.end() :], added.group(1).decode("ascii")):
                        for name in peers_named(table, row):
                            seen.setdefault(name, commit)
                        if table == "source":
                            for name, address in not_known_public([row]).items():
                                if address not in public:
                                    kept.setdefault(name, commit)
                            for name, claim in claims([row]).items():
                                earlier.setdefault(name, set()).add(claim)
            if log.failed:
                return ["the git history of the dumps could not be read to its end"], "history not read", False, {}
        # A public KB that is no longer linked was named rightly at the time.
        once = {name: next(iter(said)) for name, said in earlier.items() if len(said) == 1}
        problems = [
            f"commit {at} in the git history names the knowledge base {shown(name)}, and {why}"
            for name, at in seen.items() if (why := why_closed(name, {**once, **claimed}, self.known))
        ]
        problems += [f"commit {at} in the git history holds the id of the knowledge base {name}" for name, at in tells.items()]
        problems += [f"commit {at} in the git history keeps the address of the repository of source {shown(name)}, which is not known to be public" for name, at in kept.items()]
        if shallow.stdout.strip() != "false":
            return problems, "git history NOT looked through: shallow clone (in GitHub Actions: fetch-depth: 0)", True, once
        return problems, "git history looked through for names", False, once

    @cached_property
    def _closed(self) -> tuple[Peer, ...]:
        """KBs of the list whose text must not stand in this one.

        One with the same id is a clone of this KB when both state the same. Otherwise one of them may be an
        open fork of the other.
        """
        return tuple(
            p for p in self.known.peers
            if p.visibility != PUBLIC and Path(p.path).resolve() != self._kb_dir
            and (p.id != self._me.id or p.problem or p.visibility != self._me.visibility)
        )

    def blind(self) -> str:
        """Why rows cannot be compared with the KBs of the list, or ""."""
        if self.known.problem:
            return f"cannot be compared: {self.known.problem}"
        for peer in self._closed:
            if problem := self._facts(peer)[1]:
                return (
                    f"cannot be compared with the knowledge base {peer.name} on your list, which cannot be read ({problem}); "
                    f"repair {peer.path}, or run: uv run scripts/peers.py remove {peer.name}"
                )
        return ""

    def _files(self, peer: Peer) -> tuple[Apart | StoredApart | None, str]:
        """Read once for the whole command, so the mark in `state` is of the very files that are compared."""
        if peer.name not in self._seen:
            from kagkit.adapters.store.apart import rows_apart  # only a public wiki beside a private one needs it

            files, problem = None, peer.problem
            if not problem:
                try:
                    place = Path(peer.path)
                    files = rows_apart(place, FolderViewCache(default_cache_dir() / "views", place, place).rows_there())
                except Exception as exc:  # noqa: BLE001  # whatever it is, nothing can be compared
                    problem = shown(f"{type(exc).__name__}: {exc}", 300)
            self._seen[peer.name] = files, problem
        return self._seen[peer.name]

    def _facts(self, peer: Peer) -> tuple[Facts, str]:
        if peer.name not in self._read:
            files, problem = self._files(peer)
            facts = Facts({}, ())
            if files is not None:
                try:
                    facts = self._taken_out(peer, files)
                except Exception as exc:  # noqa: BLE001  # whatever it is, nothing was compared
                    problem = shown(f"{type(exc).__name__}: {exc}", 300)
            self._read[peer.name] = facts, problem
        return self._read[peer.name]

    def _taken_out(self, peer: Peer, files: Apart | StoredApart) -> Facts:
        place = Path(peer.path)
        sources = files.rows("source").get("source", ())
        folders = folders_of(place, sources).values()
        # Facts differ by who is written to only where this peer links to it.
        written = self._me.id if any(who == self._me.id for who, _ in claims(sources).values()) else ""
        content = json.dumps([peer.id, files.mark(), address_marks(folders), written])
        if self._kept and (facts := self._kept.get(place, content)):
            return facts
        tables = files.rows()
        stored = [str(r["address"]) for s in tables.get("source", ()) if (r := repository_in(s))]  # its clone may not be on this machine
        facts = facts_of(tables, peer.id, [*addresses_of(folders), *stored], written)
        if self._kept and _may_be_kept(place):
            self._kept.put(place, content, facts)
        return facts


def _shown_key(key: RowKey) -> str:
    return shown(f"{key[0]}:{'|'.join(map(str, key[1]))}")


def _old_rows(statement: bytes, table: str) -> list[tuple[str, dict[str, Any]]]:
    """The row as some version wrote it, the ones in a deletion, or none when it cannot be read."""
    try:
        row = parse_line(statement.decode("utf-8").rstrip("\r\n"), table)
        rows = [(table, row)]
        if table == DELETIONS:
            rows = [(t, r) for _, tables in Deletions([row]).held() for t, items in tables.items() for r in items]
            rows.append(("review", {"row_key": row["row_key"]}))  # the key names a KB also when a purge took the rest
        for one in rows:
            peers_named(*one)
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        return []
    return rows


def _as_it_is(entry: ListedKB) -> Peer:
    try:
        who = read_identity(Path(entry.path))
    except (OSError, ValueError) as exc:
        return Peer(entry.name, entry.id, problem=shown(exc, 300), path=entry.path)
    if who.id != entry.id:
        return Peer(entry.name, entry.id, problem="another KB lies in this folder now (its id differs)", path=entry.path)
    return Peer(entry.name, entry.id, who.visibility, path=entry.path)


def write_list(change: Callable[[tuple[ListedKB, ...]], Iterable[ListedKB]]) -> None:
    """Writes what `change` makes of the list as it is now. One command at a time, so that none loses the entry of another."""
    make_settings_dir()
    file = list_file()
    with open(file.with_name(f"{file.name}.lock"), "a+b", opener=lambda name, how: os.open(name, how, 0o600)) as lock:
        take_lock(lock)
        replace_file(file, "# KBs of this machine, written by scripts/peers.py. Yours alone: it belongs in no KB.\n" + "".join(
            f"\n[{kb.name}]\npath = {json.dumps(kb.path, ensure_ascii=False)}\nid = \"{kb.id}\"\ntrust = {str(kb.trust).lower()}\n"
            + (f"split_from = {json.dumps(kb.split_from, ensure_ascii=False)}\n" if kb.split_from else "")
            for kb in sorted(change(read_list()), key=lambda kb: kb.name)), mode=0o600)


def replace_file(path: Path, text: str, mode: int | None = None) -> None:
    """The old content or the new, never half; a link the user made stays a link."""
    path = path.resolve()
    if mode is None:
        mode = path.stat().st_mode & 0o777
    handle, temporary = tempfile.mkstemp(prefix=f"{path.name}.", suffix=".tmp", dir=path.parent)  # of this command alone
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
            out.write(text)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise
